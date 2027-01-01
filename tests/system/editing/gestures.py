"""Exercise editor rendering and shared pointer transactions through real MCP."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services

ROOT = Path(__file__).resolve().parents[3]
SDK = ROOT / "sdk"
sys.path.insert(0, str(SDK))
from client import Client, ToolError
import disk


def editor_probe(folder):
    """An external editor for two targets, built with the public SDK alone."""
    folder.mkdir()
    schema = {"type":"object", "fields":{"mark":{"type":"boolean"}}}
    def entry(target):
        view = schema
        if target == "demo.rows":
            view = dict(type="object", fields=dict(selected=dict(type="local", target="/rows")))
        return dict(target=target, title="probe", pointer=True, schema=view, **{"as":"image"})
    manifest = dict(abi=46, name="test.stroke", title="stroke",
                    requires=["demo.dial", "demo.rows"],
                    editors={"action":entry("demo.dial"), "selection":entry("demo.dial"),
                             "rows":entry("demo.rows")})
    (folder / "plugin.json").write_text(json.dumps(manifest))
    (folder / "plugin.c").write_text(r'''
#include "Cutrans.h"
CTV ct_draw(CT *c, CTV values, CTV view) {
    size_t w = c->number(c->get(c->request,"width")), h = c->number(c->get(c->request,"height"));
    void *pixels;
    return c->buffer(c,w*h*4,&pixels);
}
CTV ct_interact(CT *c, CTV values, CTV view, CTV event, CTV gesture) {
    CTV out = c->object(c);
    if (!strcmp(c->editor,"test.stroke/selection")) {
        CTV next = c->clone(c,view);
        c->put(c,next,"mark",c->boolean(c,1));
        c->put(c,out,"view",next);
    } else if (!strcmp(c->editor,"test.stroke/action")) {
        CTV action = c->object(c), args = c->object(c);
        c->put(c,args,"value",c->get(event,"pressure"));
        c->put(c,action,"name",c->str(c,"set"));
        c->put(c,action,"args",args);
        c->put(c,out,"action",action);
    } else {
        CTV rows = c->get(values,"rows");
        if (!strcmp(c->text(c->get(event,"phase")),"down")) {
            gesture = c->object(c);
            c->put(c,gesture,"key",c->get(view,"selected"));
            c->put(c,out,"gesture",gesture);
        }
        const char *key = c->text(c->get(gesture,"key"));
        CTV found = c->byKey(rows,key);
        if (!found) return c->fail(c,"lost target");
        CTV changed = c->clone(c,found), list = c->clone(c,rows), next = c->clone(c,values);
        c->put(c,changed,"level",c->get(event,"pressure"));
        c->setByKey(c,list,key,changed);
        c->put(c,next,"rows",list);
        c->put(c,out,"values",next);
    }
    return out;
}
''')


def asset_probe(folder):
    folder.mkdir()
    view_fields = {"zoom":{"type":"number", "default":1},
                   "selected":{"type":"member", "source":"/table", "collection":"rows"}}
    editor = {"target":"test.ink", "title":"ink", "as":"image", "pointer":True,
              "schema":{"type":"object", "fields":view_fields}}
    manifest = dict(abi=46, name="test.ink", title="ink", editors={"main":editor},
                    requires=["demo.rows"],
                    projection="test.point", formats={"test.point":{"present":"value"}},
                    schema={"type":"object", "fields":{"sample":{"type":"asset"},
                                                       "table":{"type":"ref", "format":"demo.total"}}})
    (folder / "plugin.json").write_text(json.dumps(manifest))
    (folder / "plugin.c").write_text(r'''
#include "Cutrans.h"
CTV ct_render(CT *c, CTV values) { return values; }
CTV ct_draw(CT *c, CTV values, CTV view) {
    size_t w = c->number(c->get(c->request,"width")), h = c->number(c->get(c->request,"height"));
    void *pixels;
    return c->buffer(c,w*h*4,&pixels);
}
CTV ct_interact(CT *c, CTV values, CTV view, CTV event, CTV gesture) {
    CTV out = c->object(c);
    if (!strcmp(c->text(c->get(event,"phase")),"down")) {
        void *pixels;
        CTV bytes = c->buffer(c,1,&pixels);
        *(unsigned char *)pixels = 69;
        uint64_t id = c->store(c,"sample",bytes);
        CTV v = c->clone(c,values);
        c->put(c,v,"sample",c->num(c,id));
        c->put(c,out,"values",v);
    } else {
        CTV bytes = c->asset(c,c->number(c->get(values,"sample")));
        size_t size = 0;
        const unsigned char *p = c->data(bytes,&size);
        if (!p || size != 1 || *p != 69) return c->fail(c,"lost staged bytes");
    }
    return out;
}
''')


def check(exe, runtime, tmp):
    home = tmp / "home"
    extra = tmp / "test.stroke"
    editor_probe(extra)
    ink = tmp / "test.ink"
    asset_probe(ink)
    paths = []
    scale, dial = SDK / "example/demo.scale", SDK / "example/demo.dial"
    table = ROOT / "tests/system/fixtures/demo.rows"
    for source, deps in ((scale, ()), (dial, (scale,)), (table, ()),
                         (extra, (dial, scale, table)), (ink, (table,))):
        path = tmp / (source.name + ".cti")
        libs = [flag for dep in deps for flag in ("--lib", dep)]
        subprocess.run([sys.executable, "-B", SDK / "pack.py", source, path, *libs],
                       cwd=tmp, check=True, stdout=subprocess.DEVNULL)
        paths.append(path)
    prepare_services(exe, home, runtime=runtime)
    def connection():
        client = Client(exe, home=home, mode="isolated")
        client.env.update(CUTRANS_RUNTIME=str(runtime), HOME=str(tmp), TMPDIR=str(tmp) + "/")
        return client

    editor = "demo.dial/main"
    request = dict(width=200, height=40, unit="percent")
    rejected = []
    def reject(reason, op, **kwargs):
        c.call("env.flush", space=s)
        before = disk.files(path)
        try:
            c.call(op, **kwargs)
        except ToolError as err:
            assert reason in str(err), (reason, err.payload)
            rejected.append(reason)
        else:
            raise AssertionError((reason, op, kwargs))
        assert disk.files(path) == before
    def read():
        return c.call("observe", space=s, id=dial)["value"]["fraction"]
    def state():
        return c.call("state", **left)
    def frame(ctx, name=editor, *, demand="exact"):
        return c.call("observe", **ctx, id=dial, request=request, editor=name, demand=demand)
    def event(token, phase, x=10, y=8, pressure=1, ctx=None, **options):
        return c.call("pointer", **(ctx or left), observation=token, phase=phase,
                      x=x, y=y, pressure=pressure, **options)

    with connection() as c:
        for archive in paths:
            c.call("install", path=str(archive))
        c.call("env.create", environment="gestures")
        s = c.call("open", environment="gestures")["space"]
        path = home / "Environments/gestures"
        dial = c.call("create", space=s, plugin="demo.dial")["id"]
        rows = c.call("create", space=s, plugin="demo.rows")["id"]
        left = dict(space=s, observer="alice", viewId="one")
        right = dict(left, viewId="two")
        peer = dict(left, observer="bob")
        c.call("env.flush", space=s)
        old, saved = state()["revision"], disk.files(path)
        c.call("view", **left, id=dial, settings={"guides":False})
        c.call("view", **right, id=dial, editor=editor)
        assert state()["view"]["settings"] == {"guides":False}
        assert c.call("state", **right)["view"]["settings"]["guides"] is True
        reject("ExpectedBoolean", "view", **left, id=dial, editor=editor, settings={"guides":0})
        reject("AmbiguousPresentation", "observe", **left, id=dial, editor=editor, player="demo.dial")
        reject("EditorTargetMismatch", "observe", **left, id=rows, editor=editor)
        static = c.call("observe", **left, id=rows, editor="demo.rows/main", request={"width":8, "height":8})
        assert not static["pointer"] and static["observation"] == 0
        first, second = frame(left, demand="latest"), frame(right)
        player = c.call("observe", space=s, id=dial, player="demo.dial", request=request)
        assert first["image"] == player["image"] != second["image"]
        f, other = first["observation"], second["observation"]
        assert first["pointer"] and not first["preview"] and f != other
        c.call("env.create", environment="other")
        remote = dict(left, space=c.call("open", environment="other")["space"])
        assert c.call("create", space=remote["space"], plugin="demo.dial")["id"] == dial
        assert frame(remote)["view"]["guides"]
        for ctx in (right, peer, remote):
            reject("InvalidObservation", "pointer", **ctx, observation=f, phase="down", x=20, y=0)
        c.call("close", space=remote["space"])
        reject("OutsideCanvas", "pointer", **left, observation=f, phase="down", x=200, y=0)
        reject("ExpectedBoolean", "pointer", **left, observation=f, phase="down", x=20, y=0, includeValues=1)
        # Pick from a delivered thumbnail, not from the window. The point
        # must still start the original view's gesture at the source pixel.
        crop = dict(x=29, y=3, width=160, height=32)
        before = c.call("frame.stats", space=s)
        thumb = c.call("frame.get", space=s, frame=first["frame"], delivery=dict(crop=crop, maxWidth=80))
        shared = c.call("frame.stats", space=s)
        assert shared["frames"] == before["frames"] + 1
        assert shared["blocks"] == before["blocks"] and shared["pixelBytes"] == before["pixelBytes"]
        retained = {item["frame"]: item for item in c.call("frame.list", space=s)["frames"]}
        original, alias = retained[first["frame"]], retained[thumb["frame"]]
        assert original["sourceId"] == alias["sourceId"] and original["editor"] == alias["editor"] == editor
        assert thumb["frame"] != first["frame"] and (thumb["width"], thumb["height"]) == (80,16)
        pick = c.call("frame.point", space=s, frame=thumb["frame"], x=10, y=2)
        assert (pick["x"], pick["y"], pick["observation"]) == (50, 8, f), pick
        assert c.call("frame.release", space=s, frame=thumb["frame"])["released"]
        reject("InvalidFrame", "frame.point", space=s, frame=thumb["frame"], x=10, y=2)
        assert c.call("frame.stats", space=s)["chargedBytes"] == before["chargedBytes"]
        receipt = dict(id=dial, observation=f, revision=old, preview=True)
        down = event(pick["observation"], "down", x=pick["x"], y=pick["y"], includeValues=True)
        assert down == dict(receipt, values={"amount":.25})
        # Opting in affects one reply only. A compact drag still updates the private draft.
        drag = event(f, "drag", x=100)
        assert drag == receipt
        assert c.call("observe", **left, id=dial, preview=True)["value"]["fraction"] == .5
        full = event(f, "drag", x=135, includeValues=True)
        assert full == dict(receipt, values={"amount":.675})
        assert event(other, "down", x=120, ctx=right, includeValues=True)["values"]["amount"] == .6
        preview = frame(left)
        assert preview["preview"] and preview["observation"] == f and preview["image"] != first["image"]
        assert c.call("observe", **left, id=dial, preview=True)["value"]["fraction"] == .675
        assert c.call("observe", **right, id=dial, preview=True)["value"]["fraction"] == .6
        assert c.call("observe", **peer, id=dial, preview=True)["value"]["fraction"] == .25
        cancelled = c.call("pointer", **right, observation=other, phase="cancel")
        assert cancelled["cancelled"] and "values" not in cancelled
        assert read() == .25 and state()["revision"] == old and disk.files(path) == saved
        reject("ExpectedBoolean", "pointer", **left, observation=f, phase="drag", x=10, y=8, includeValues="true")
        assert event(f, "drag", x=-1) == receipt
        assert event(f, "drag", x=-1, includeValues=True) == full
        released = event(f, "up", x=205)
        assert released["revision"] == old + 1 and "values" not in released and read() == .675
        reject("InvalidObservation", "pointer", **left, observation=f, phase="up", x=20, y=0)
        c.call("undo", space=s)
        assert read() == .25
        c.call("redo", space=s)
        assert read() == .675
        c.call("env.flush", space=s)
        saved = disk.files(path)
        seen = frame(left)
        f = seen["observation"]
        compact = dict(id=dial, observation=f, revision=seen["revision"], preview=True)
        assert event(f, "down", x=110) == compact
        assert event(f, "drag", x=115, includeValues=False) == compact
        event(f, "up", x=135)
        assert saved == disk.files(path)
        f = frame(left)["observation"]
        event(f, "down")
        reject("InvalidPressure", "pointer", **left, observation=f, phase="drag", x=1, y=1, pressure=1.01)
        assert not c.call("observe", **left, id=dial, preview=True)["preview"]
        f = frame(left)["observation"]
        event(f, "down")
        c.call("view", **left, id=dial, editor="test.stroke/selection")
        reject("InvalidObservation", "pointer", **left, observation=f, phase="up", x=20, y=0)
        f = frame(left, "test.stroke/selection")["observation"]
        event(f, "down")
        assert state()["view"]["settings"]["mark"] is False
        assert frame(left, "test.stroke/selection")["view"]["mark"]
        c.call("pointer", **left, observation=f, phase="cancel")
        assert state()["view"]["settings"]["mark"] is False
        f = frame(left, "test.stroke/selection")["observation"]
        event(f, "down")
        event(f, "up")
        assert state()["view"]["settings"]["mark"] and disk.files(path) == saved
        assert "test.stroke" not in state()["packages"]
        f = frame(left, "test.stroke/action")["observation"]
        event(f, "down", pressure=.5)
        event(f, "drag", pressure=.82)
        event(f, "up", y=40, pressure=.1)
        assert read() == .82
        # Before down, the observed image depends on the original value.
        f = frame(left)["observation"]
        c.call("write", space=s, id=dial, values={"amount":.5})
        reject("StaleInput", "pointer", **left, observation=f, phase="down", x=30, y=1)
        assert read() == .5
        # Once captured, an absolute drag only reads x and span. Another
        # write to the same field now collides at merge time.
        f = frame(left)["observation"]
        event(f, "down")
        c.call("write", space=s, id=dial, values={"amount":.375})
        reject("Conflict", "pointer", **left, observation=f, phase="up", x=30, y=1)
        assert read() == .375
        c.call("view", **left, id=rows, editor="test.stroke/rows", settings={"selected":"a"})
        f = c.call("observe", **left, id=rows, editor="test.stroke/rows",
                   request={"width":20, "height":20})["observation"]
        event(f, "down", pressure=.55)
        data = c.call("read", space=s, id=rows)["value"]
        data["rows"].reverse()
        data["factor"] = .9
        c.call("write", space=s, id=rows, values=data)
        event(f, "up", pressure=.66)
        current = c.call("read", space=s, id=rows)["value"]
        assert current["factor"] == .9 and [x["$id"] for x in current["rows"]] == ["b","a"]
        assert [x["level"] for x in current["rows"]] == [.1,.66]
        c.call("view", **right, id=rows, editor="demo.rows/main", settings={"selected":"a"})
        c.call("patch", space=s, id=rows, patches=[dict(op="remove", path="/rows/@a")])
        assert c.call("state", **right)["view"]["settings"] == {"selected":""}
        assert c.call("view", **right, id=rows)["settings"] == {"selected":""}
        reject("DanglingLocal", "view", **right, id=rows, settings={"selected":"a"})
        c.call("env.flush", space=s)
        assert set(disk.files(path)) == {"environment.json", "next", *(f"Compositions/{n}.cut" for n in state()["comps"])}
        assert "view" not in json.loads((path / "environment.json").read_text())
        c.call("uninstall", plugin="test.stroke")
        assert state()["view"] == {} and read() == .375
        stroke = c.call("create", space=s, plugin="test.ink", values={"table":rows})["id"]
        c.call("view", **left, id=stroke, settings={"selected":"b", "zoom":2})
        assert state()["view"]["settings"] == {"selected":"b", "zoom":2}
        other_rows = c.call("create", space=s, plugin="demo.rows")["id"]
        c.call("patch", space=s, id=stroke, patches=[dict(op="replace", path="/table", value=other_rows)])
        switched = state()["view"]["settings"]
        assert switched == {"selected":"", "zoom":2}
        def ink_frame():
            return c.call("observe", **left, id=stroke, request=dict(width=40,height=20),
                          editor="test.ink/main")["observation"]
        c.call("env.flush", space=s)
        saved = disk.files(path)
        f = ink_frame()
        event(f, "down")
        event(f, "drag")
        c.call("pointer", **left, observation=f, phase="cancel")
        assert not state()["assets"] and saved == disk.files(path)
        f = ink_frame()
        staged = event(f, "down", includeValues=True)["values"]["sample"]
        assert c.call("create", space=s, plugin="demo.dial")["id"] == staged
        event(f, "drag")
        assigned = event(f, "up")["createdAssets"][0]
        assert assigned == staged + 1
        assert c.call("read", space=s, id=stroke)["value"]["sample"] == assigned
        assert state()["assets"][str(assigned)]["size"] == 1
        c.call("undo", space=s)
        assert not state()["assets"] and c.call("read", space=s, id=stroke)["value"]["sample"] == 0
        f = frame(left)["observation"]
        event(f, "down", x=125)
        c.call("close", space=s)
    with connection() as c:
        s = c.call("open", environment="gestures")["space"]
        left["space"] = s
        assert state()["view"] == {} and read() == .375
        assert frame(left)["view"]["guides"]
        c.call("close", space=s)
    return dict(rejected=rejected, thumbnail_point=[10,2], source_point=[pick["x"],pick["y"]],
                shared_crop=dict(editor=editor, source=alias["sourceId"], blocks=shared["blocks"],
                                 original_bytes=before["pixelBytes"], aliased_bytes=shared["pixelBytes"]),
                pointer_fields=dict(compact=sorted(drag), full=sorted(full)),
                independent_previews=[.675,.6], outside_release=.675, pressure=.82,
                reordered=current["rows"], switched=switched, staged=staged, adopted=assigned, reopened=.375)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as temp:
        result = check(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), Path(temp))
        report = json.dumps(result, ensure_ascii=False, indent=2)
        (Path(os.environ["CUTRANS_PROOF_DIR"]) / "gestures32.json").write_text(report + "\n")
        print(report)
