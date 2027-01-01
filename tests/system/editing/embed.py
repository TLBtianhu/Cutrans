"""Exercise slot binding, nested EQ editing, MCP and independent editor removal.

Use a managed task. Supply --desktop, --host, --runtime, --sdk and --plugins with
the factory archives. Only the public SDK and manifests are needed at runtime.
"""
import argparse
import base64
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services
from sdk_fixture import dependency

ENVIRONMENT = "查看来源"
EQUALIZER = "ct.fx.equalizer"
PROVIDER = EQUALIZER + ".editor"
STANDARD = PROVIDER + "/main"
THIRD = "probe.meter/embedded"


def manifest(archive):
    return json.loads(json.loads(archive.read_bytes())["manifest"])


def extra_provider(sdk, work, plugins):
    # The provider knows the public target Schema but nothing about the mixer.
    extra = work / "meter"
    extra.mkdir()
    spec = dict(abi=49, name="probe.meter", title="表头", requires=[EQUALIZER], editors={
        "embedded": dict(target=EQUALIZER, title="内嵌表头", primary=True, slot="processor",
                         embeddedOnly=True, schema={"type":"object","fields":{}}, **{"as":"image"})
    })
    (extra / "plugin.json").write_text(json.dumps(spec))
    (extra / "plugin.c").write_text("""
#include "Cutrans.h"
CTV ct_draw(CT *c, CTV values, CTV view) {
    int w=c->number(c->get(c->request,"width")), h=c->number(c->get(c->request,"height"));
    int fill = w*(24+c->number(c->get(values,"db2")))/48;
    void *ptr = 0;
    CTV buf=c->buffer(c,4*w*h,&ptr);
    if (!buf || !ptr) return c->fail(c,"meter");
    for(int y=0; y<h; ++y) for(int x=0; x<w; ++x) {
        unsigned char *p=(unsigned char*)ptr + (y*w+x)*4;
        p[0]=25; p[1]=x<fill?170:40; p[2]=x<fill?215:55; p[3]=255;
    }
    return buf;
}
""")
    schema = work / "target"
    schema.mkdir()
    target = manifest(plugins / (EQUALIZER + ".cti"))
    (schema / "plugin.json").write_text(json.dumps({**{k:target[k] for k in ("abi","name","title","projection","schema")},"requires":["ct.processor"]}))
    archive = work / "extra.cti"
    subprocess.run([sys.executable, "-B", sdk / "pack.py", extra, archive, "--lib", schema, "--lib", dependency(sdk, "ct.processor")], cwd=work, check=True)
    return archive


def fork_provider(sdk, work):
    """This package knows a role and a format, no effect or editor names."""
    folder = work / "fork"
    folder.mkdir()
    spec = dict(abi=49, name="probe.fork", title="分支选择", requires=["ct.processor"],
                formats={"probe.marker":{"present":"value"}}, projection="probe.marker",
                schema=dict(type="object", fields={"input":dict(type="ref",required=True,
                            format="ct.processor",locate="custom",title="需要定位的输入"),
                            "fixed":dict(type="ref",required=True,format="ct.processor",locate="identity")}),
                ui=dict(kind="column",children=[
                    dict(kind="canvas",slot="processor",path=path,height=120)
                    for path in ("/input","/fixed","/fixed")]))
    (folder / "plugin.json").write_text(json.dumps(spec))
    (folder / "plugin.c").write_text("""
#include "Cutrans.h"
CTV ct_render(CT *c, CTV values) { return c->object(c); }
CTV ct_locate(CT *c, CTV values) {
    CTV positions = c->array(c);
    for (int i=0; i<2; ++i) {
        CTV point = c->object(c), p = ct_location_hit(c, point);
        c->put(c,point,"t",c->num(c,1+6*i));
        c->put(c,p,"branch",c->str(c,i ? "late" : "early"));
        c->append(c,positions,p);
    }
    return positions;
}
""")
    archive = work / "fork.cti"
    subprocess.run([sys.executable, "-B", sdk/"pack.py", folder, archive, "--lib", dependency(sdk, "ct.processor")],
                   cwd=work, check=True)
    return archive


def check(args, work, proof):
    sys.path.insert(0, str(args.sdk))
    from client import Client
    home = work / "profile"
    env = dict(HOME=str(work), TMPDIR=str(work)+"/", CFFIXED_USER_HOME=str(work), PATH="/no-tools",
               CUTRANS_HOME=str(home), CUTRANS_RUNTIME=str(args.runtime))
    record = {}
    prepare_services(args.host, home, env=env)
    def connect():
        c = Client(args.host, home=home, mode="isolated")
        c.env.update(env)
        return c

    def listen(c, s):
        return hashlib.sha256(c.call("observe", space=s, id=mix,
                                    request=dict(t=.1, rate=48000, frames=2048))["audio"].encode()).hexdigest()

    def read(c, s, id_):
        return c.call("read", space=s, id=id_)["value"]

    def open_space(c):
        return c.call("open", environment=ENVIRONMENT)["space"]

    def window(tag, id_, script, theme="light"):
        shot = proof / f"{tag}.png"
        targets = work / f"{tag}.json"
        result = subprocess.run([args.desktop, "--id", str(id_), "--environment", ENVIRONMENT,
                                 f"--nanoui-{theme}", f"--nanoui-snapshot={shot}",
                                 f"--nanoui-script={script};live:0.20;targets:{targets};"], env=env, cwd=work,
                                text=True, capture_output=True, timeout=60)
        assert not result.returncode, (tag,result.stderr[-1400:])
        body = json.loads(result.stdout)
        surfaces = [x for x in json.loads(targets.read_bytes()) if x["id"].startswith("surface/")]
        assert len({x["id"] for x in surfaces}) == len(surfaces)
        for x in surfaces:
            assert (x["role"],x["scope"],x["action"]) == ("image","inspector","editSurface"), x
        body["surfaces"] = {x["id"]:x["rect"] for x in surfaces}
        record[tag] = {"revision":body["revision"],"preview":body["preview"],
                       "surfaces":body["surfaces"],
                       "controls":[x["label"] for x in body["controls"] if "/" in x["label"]]}
        print(tag,record[tag],flush=True)
        return body

    def box(body, name):
        labels = {x["label"]:x for x in body["controls"]}
        assert name in labels, list(labels)
        return labels[name]

    extra = extra_provider(args.sdk, work, args.plugins)
    fork = fork_provider(args.sdk, work)
    with connect() as c:
        installed = set()

        def install(name):
            if name in installed:
                return
            file = args.plugins / (name + ".cti")
            for dep in manifest(file).get("requires", []):
                install(dep)
            c.call("install", path=str(file))
            installed.add(name)

        for name in ("ct.mixer", PROVIDER, "ct.score", "ct.rack"):
            install(name)
        c.call("install",path=str(fork))
        c.call("env.create",environment=ENVIRONMENT)
        s = open_space(c)
        def make(plugin, **values):
            return c.call("create", space=s, plugin=plugin, values=values)["id"]
        sheet = make("ct.score.sheet", notes=[dict(beat=0,duration=2,pitch=59)])
        audio = make("ct.score",source=sheet,instrument="synth")
        eq = make(EQUALIZER)
        eq_b = make(EQUALIZER)
        mix = make("ct.mixer",tracks=[{"$id":"one","name":"输入","source":audio,
                                      "inserts":[{"$id":"effect","processor":eq},
                                                 {"$id":"second","processor":eq_b}]}])
        rack = make("ct.rack",source=audio,chain=[{"$id":"fx","effect":"processor","processor":eq_b}])
        branched = make("probe.fork",input=eq,fixed=eq)
        before = c.call("state", space=s)
        assert EQUALIZER in before["packages"] and PROVIDER not in before["packages"]
        assert c.call("editors",space=s,id=eq,slot="processor")["editors"] == [STANDARD]
        assert c.call("editors",space=s,id=mix,slot="processor")["editors"] == []
        assert c.call("editors",space=s,id=eq,slot="other")["editors"] == []
        original = read(c,s,eq)
        parent = read(c,s,mix)
        clean = listen(c,s)
        positions = c.call("locate",space=s,id=branched,path="/input",request={"position":{"t":0}})["positions"]
        assert [p["position"]["t"] for p in positions] == [1,7]

    prompt = proof / "choose-time.png"
    branch = proof / "time-options.png"
    script = (f"id:tab/inspector;snap:{prompt};id:locate/{STANDARD}/input;live:0.15;"
              f"snap:{branch};id:navigation/choice/1;live:0.15;")
    result = subprocess.run([args.desktop, "--studio", "--silent", "--environment", ENVIRONMENT,
                             "--id", str(branched), f"--nanoui-snapshot={work/'selected.png'}",
                             f"--nanoui-script={script}"], env=env, cwd=work,
                            text=True,capture_output=True,timeout=60)
    assert not result.returncode, result.stderr[-1000:]
    choice = json.loads(result.stdout)
    assert (choice["id"], choice["depth"], choice["time"], choice["revision"]) == (eq,1,7,before["revision"]), choice
    record["custom"] = dict(positions=positions,selected=choice["time"],target=choice["id"])

    # The same composition can show both the actual canvas and a stage button.
    targets = work / "promotion.json"
    script = f"id:tab/inspector;live:0.2;targets:{targets};id:canvas/{STANDARD};live:0.2"
    result = subprocess.run([args.desktop, "--studio", "--silent", "--environment", ENVIRONMENT,
                             "--id", str(eq), f"--nanoui-snapshot={proof/'promoted.png'}",
                             f"--nanoui-script={script}"], env=env, cwd=work,
                            text=True, capture_output=True, timeout=60)
    assert not result.returncode, result.stderr[-1000:]
    rows = {r["id"]:r for r in json.loads(targets.read_bytes())}
    surface = rows[f"surface/{eq}/{eq}/{STANDARD}/root.0"]
    promote = rows[f"canvas/{STANDARD}"]
    assert surface["action"] == "editSurface" and promote["action"] == "editOnStage"
    assert surface["rect"]["w"] > promote["rect"]["w"] and promote["available"]
    assert json.loads(result.stdout)["revision"] == before["revision"]
    record["promote"] = [surface,promote]

    twins = window("twins",branched,"resize:468x820")["surfaces"]
    assert set(twins) == {f"surface/{branched}/{eq}/{STANDARD}/root.{i}/fixed" for i in (1,2)}, twins
    assert len({r["y"] for r in twins.values()}) == 2
    select = "resize:468x1120;click:插入效果;id:row/tracks/@one/inserts/@effect"
    controls = window("nested", mix, select)
    prefix = f"surface/{mix}/{eq}/{STANDARD}/"
    source = "/tracks/@one/inserts/@effect/processor"
    [key] = [k for k in controls["surfaces"] if k.startswith(prefix) and k.endswith(source)]
    curve = controls["surfaces"][key]
    assert controls["revision"] == before["revision"]
    x_ratio = math.log(original["hz2"] / 20) / math.log(1000)
    x = curve["x"] + x_ratio*curve["w"]
    y = curve["y"] + .5*curve["h"]
    drag = select + f";down:{x},{y};move:{x},{y-curve['h']/6}"
    cancel = window("cancel",mix,drag + ";key:escape;up")
    assert cancel["revision"] == controls["revision"]
    changed = window("changed",mix,drag + ";up","dark")
    assert changed["revision"] == controls["revision"] + 1, changed["revision"]
    standalone = window("standalone",eq,"resize:600x520;click:编辑器;id:menu/inspectors/" + STANDARD)
    assert standalone["editor"] == STANDARD
    box(standalone, STANDARD)
    box(window("rack",rack,"resize:468x940"),STANDARD)

    with connect() as c:
        s = open_space(c)
        adjusted = read(c,s,eq)
        assert read(c,s,eq_b) == original
        assert read(c,s,mix) == parent
        assert abs(adjusted["db2"] - 9) < .4, adjusted
        assert listen(c,s) != clean
        # Desktop closed, so restore the same values in this new session before an MCP drag.
        c.call("write",space=s,id=eq,values=original)
        assert read(c,s,eq) == original
        assert listen(c,s) == clean
        context = dict(space=s,observer="client",viewId="standalone")
        out = c.call("observe", **context, id=eq, editor=STANDARD, request=dict(width=480,height=216))
        for phase, py in (("down",108),("drag",72),("up",72)):
            c.call("pointer",**context,observation=out["observation"],phase=phase,x=x_ratio*480,y=py)
        updated = read(c,s,eq)
        assert updated["db2"] == 9 and read(c,s,mix) == parent
        changed_audio = listen(c,s)
        assert changed_audio != clean
        c.call("undo",space=s)
        assert read(c,s,eq) == original and listen(c,s) == clean
        c.call("redo",space=s)
        assert read(c,s,eq) == updated and listen(c,s) == changed_audio
        record["db2"] = {"gui":adjusted["db2"],"mcp":updated["db2"]}
        last = c.call("state",space=s)
        c.call("install",path=str(extra))
        assert c.call("editors",space=s,id=eq,slot="processor")["editors"] == [THIRD,STANDARD]
        assert c.call("view",space=s,id=eq,observer="other",viewId="independent")["editor"] == STANDARD
        assert c.call("observe",space=s,id=eq,editor=THIRD)["editor"] == THIRD
        assert c.call("state",space=s)["revision"] == last["revision"]
        assert listen(c,s) == changed_audio

    replacement = window("provider",mix,select)
    assert key.replace(STANDARD,THIRD) in replacement["surfaces"]
    box(replacement,THIRD)
    assert STANDARD not in {x["label"] for x in replacement["controls"]}
    with connect() as c:
        s = open_space(c)
        c.call("uninstall",plugin=THIRD.split("/")[0])
        assert c.call("editors",space=s,id=eq,slot="processor")["editors"] == [STANDARD]
        assert c.call("state",space=s)["revision"] == last["revision"]
        assert read(c,s,eq) == updated and read(c,s,mix) == parent and listen(c,s) == changed_audio
    restored = window("restored",mix,select)
    assert key in restored["surfaces"]
    box(restored,STANDARD)
    assert restored["revision"] == last["revision"]
    # Reuse the very same panel for a different target with the same editor.
    second = select + ";id:row/tracks/@one/inserts/@second;live:0.2"
    other = window("second",mix,second+f";down:{x},{y};move:{x},{y+curve['h']/6};up")
    assert key.replace(prefix,f"surface/{mix}/{eq_b}/{STANDARD}/").replace("@effect","@second") in other["surfaces"]
    assert other["revision"] == restored["revision"]+1
    with connect() as c:
        s = open_space(c)
        assert read(c,s,eq) == updated and read(c,s,mix) == parent
        adjusted_b = read(c,s,eq_b)
        assert abs(adjusted_b["db2"]+9) < .4, adjusted_b
        record["twoTargets"] = {str(eq): updated["db2"], str(eq_b): adjusted_b["db2"]}
        second_audio = listen(c,s)
        c.call("plugin.set",plugin=PROVIDER,enabled=False)
        assert c.call("editors",space=s,id=eq_b,slot="processor")["editors"] == []
        assert listen(c,s) == second_audio
    fallback = window("without-provider",mix,select)
    assert key not in fallback["surfaces"]
    assert STANDARD not in {x["label"] for x in fallback["controls"]}
    box(fallback, "旁通")
    assert fallback["revision"] == other["revision"]
    with connect() as c:
        s = open_space(c)
        c.call("plugin.set",plugin=PROVIDER,enabled=True)
        providers = {}
        samples = {}
        for archive in sorted(args.plugins.glob("ct.fx.*.cti")):
            spec = manifest(archive)
            if not spec.get("editors"):
                continue
            install(spec["name"])
            target = spec["editors"]["main"]["target"]
            key = make(target)
            editors = c.call("editors",space=s,id=key,slot="processor")["editors"]
            assert editors == [spec["name"]+"/main"], editors
            frame = c.call("observe",space=s,id=key,editor=editors[0],request=dict(width=340,height=190))
            assert frame["editor"] == editors[0]
            assert base64.b64decode(frame["image"], validate=True).startswith(b"\x89PNG")
            providers[target] = editors[0]
            channel = make("ct.mixer",tracks=[{"$id":"one","name":spec["title"],"source":audio,
                                               "inserts":[{"$id":"effect","processor":key}]}])
            request = c.call("observe",space=s,id=channel,request=dict(t=0))
            samples[target] = channel, base64.b64decode(request["audio"],validate=True)
        assert len(providers) == 14, providers
        record["providers"] = providers
        end_revision = c.call("state",space=s)["revision"]
    for i, (name, (channel, samples_mcp)) in enumerate(samples.items()):
        opened = window(name, channel, select, "dark" if i % 2 else "light")
        box(opened, providers[name])
        assert any(f"/{providers[name]}/" in k and k.endswith(source) for k in opened["surfaces"])
        assert opened["revision"] == end_revision and not opened["preview"]
        samples_gui = base64.b64decode(opened["observation"]["audio"],validate=True)
        assert samples_gui == samples_mcp and samples_gui.startswith(b"RIFF"), name
        record[name]["matchingWav"] = hashlib.sha256(samples_gui).hexdigest()
    record["audio"] = {"before":clean, "after":changed_audio}
    (proof/"report.json").write_text(json.dumps(record,ensure_ascii=False,indent=2)+"\n")
    print("PASS embedded EQ + independent EQ + replacement + removal,",record["db2"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("sdk","desktop","host","runtime","plugins"):
        parser.add_argument("--"+name,required=True,type=lambda x:Path(x).resolve())
    args = parser.parse_args()
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])/"embedded"
    proof.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        check(args,Path(tmp),proof)
