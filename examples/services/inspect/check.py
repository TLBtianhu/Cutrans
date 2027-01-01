"""Verify the desk, its canvas and simultaneous observers against a released SDK."""
import base64
import contextlib
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time


SOURCE = Path(__file__).resolve().parent
SDK = Path(sys.argv[1]).resolve()
BIN = SDK.parent / "Cutrans 0.46.app/Contents/MacOS"
HOST = BIN / "cutrans-headless"
APP = BIN / "cutrans"
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"]) / SDK.parent.name
PACKAGE = "inspect.station"
PROVIDERS = json.dumps({key: PACKAGE for key in ("mcp", "schema", "canvas", "gui")})
EDITOR = "demo.dial/main"
ENV = "双人校样"
sys.path.insert(0, str(SDK))
from client import Client, ToolError, install_services
from pixels import dial_box


def cmd(op, **args):
    return json.dumps(dict(op=op, args=args), ensure_ascii=False, separators=(",", ":"))


def run(*args, lines=None):
    p = subprocess.run(args, input=lines, text=True, stdout=subprocess.PIPE, timeout=120)
    if p.returncode:
        raise RuntimeError((args, p.stdout[-1000:]))
    return p.stdout


def record(label, value):
    print(label, value, flush=True)
    report[label] = value


def call_checked(c, op, **args):
    try:
        return c.call(op, **args)
    except ToolError as e:
        return e.payload


def provision():
    archives = []
    for path, deps in [(SOURCE / "station", []), (SDK / "example/demo.scale", []),
                       (SDK / "example/demo.dial", ["--lib", SDK / "example/demo.scale"])]:
        dest = work / (path.name + ".cti")
        run(sys.executable, "-B", SDK / "pack.py", path, dest, *deps)
        archives.append(dest)
    outputs = run(HOST, "run", "--isolated", lines="".join(
        cmd("install", path=str(f)) + "\n" for f in archives) + cmd("service.list") + "\n")
    items = [json.loads(line) for line in outputs.splitlines()]
    record("providers", items[-1])
    assert {r["name"] for r in items[-1]["services"]} == {PACKAGE}, items


def variant(definitions):
    path = work / ("provider-"+"-".join(definitions))
    shutil.copytree(SOURCE/"station", path)
    c = path/"plugin.c"
    c.write_text("".join("#define "+d+"\n" for d in definitions) + c.read_text())
    dest = path.with_suffix(".cti")
    run(sys.executable, "-B", SDK/"pack.py", path, dest)
    out = run(HOST, "run","--isolated", lines=cmd("uninstall",plugin=PACKAGE)+"\n"+
              cmd("install",path=str(dest))+"\n")
    assert json.loads(out.splitlines()[-1])["name"] == PACKAGE


@contextlib.contextmanager
def runtime():
    with subprocess.Popen([HOST, "serve"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as p:
        try:
            print(cmd("service.list"), file=p.stdin, flush=True)
            assert "services" in json.loads(p.stdout.readline())
            yield
        finally:
            p.stdin.close()
            assert p.wait(timeout=20) == 0


def observe(c, key, i):
    return c.call("observe", **key, id=i, editor=EDITOR, request=dict(width=200, height=40),
                  delivery=dict(encoding="rgba", crop=dict(x=50, y=0, width=100, height=40), maxWidth=50))


def press(c, key, f, phase, x=48):
    return call_checked(c, "pointer", **key, phase=phase, observation=f["observation"], x=x, y=20)


def reading(c, key, i):
    r = c.call("observe", **key, id=i, preview=True)
    return [r.get("preview"), r["value"]["fraction"]]


def session():
    return Client(HOST, mode="attach")


def views():
    with runtime():
        with session() as a, session() as b:
            record("handshake", a.server)
            assert a.server["serverInfo"]["name"] == PACKAGE
            assert "view.update" in {t["name"] for t in a.tools()}
            a.call("env.create", environment=ENV)
            space = a.call("open", environment=ENV)["space"]
            i, j = [a.call("create", space=space, plugin="demo.dial", title="色阶")["id"] for _ in range(2)]
            key = dict(space=space, observer="校样", viewId="左")
            other = dict(key, viewId="右")
            v = a.call("view.create", **key, id=i, position={"t":3},
                       states={"window":{"type":"inspect.station/window", "value":{"first":0, "span":2}}})
            b.call("view.attach", **key)
            a.call("view.create", **other, id=i)
            a.call("view", **key, id=i, editor=EDITOR, settings={"guides": False})
            a.call("view", **other, id=i, editor=EDITOR)
            record("share", [client.call("state", **k)["view"] for client,k in [(b,key),(a,other)]])
            responses = run(APP, "frontend", PACKAGE, cmd("view.attach", **key),
                            cmd("view.update", **key, position={"t":6}, generation=v["generation"]),
                            cmd("state", **key))
            replies = [json.loads(line) for line in responses.splitlines()]
            record("frontend", [replies[0], replies[1], replies[2]["view"]])
            assert replies[0]["connections"] == 3 and replies[1]["position"]["t"] == 6
            record("release", a.call("view.attach", **key))
            record("stale", call_checked(b,"view.update", **key, generation=v["generation"], position={"t":7}))
            f = observe(a,key,i)
            assert len(base64.b64decode(f["rgba"])) == 50*20*4
            p = b.call("frame.point", space=space, frame=f["frame"], x=30, y=10)
            record("frame from peer", p)
            assert p["x"] == 111
            record("first down", press(a,key,f,"down",p["x"]))
            record("peer preview", [reading(a,key,i), reading(b,key,i), reading(a,other,i)])
            g = observe(b,key,i)
            record("peer editor", {k:g[k] for k in ("observation","pointer","view","preview")})
            record("peer up using shared frame", press(b,key,p,"up",120))
            record("after peer up", [reading(a,key,i), reading(b,key,i)])
            record("leave", b.call("view.detach", **key))
            b.call("view.attach", **key)
            record("reattach", [reading(a,key,i),reading(b,key,i),press(b,key,p,"up",120)])
            record("first commit", press(a,key,f,"up",111))
            record("after commit", [reading(a,key,i),reading(b,key,i)])
            if reading(a,key,i)[1] != .25:
                a.call("undo", space=space)
            # The observer has not touched the screen when the other operator switches target.
            old = observe(a,key,i)
            b.call("view.update", **key, id=j)
            record("switch before touch", {"now":b.call("view.attach", **key)["id"],
                   "currentEditor": b.call("state", **key)["view"], "down":press(a,key,old,"down",105)})
            if "err" not in report["switch before touch"]["down"]:
                press(a,key,old,"cancel")
            a.call("view.update", **key, id=i, position={"t":6})
            a.call("view", **key,id=i,editor=EDITOR,settings={"guides":False})
            # Change target on the paired display between touching and releasing.
            h = observe(a,key,i)
            record("down before switch", press(a,key,h,"down",130))
            record("switch", call_checked(b,"view.update", **key, id=j))
            record("state after switch", b.call("state", **key)["view"])
            record("up after switch", press(a,key,h,"up",140))
            record("targets after switch", [reading(a,key,i), reading(a,key,j)])
            if reading(a,key,i)[1] != .25:
                a.call("undo", space=space)
            a.call("view.update", **key, id=i, position={"t":6})
            a.call("view", **key, id=i, editor=EDITOR, settings={"guides":False})
            k = observe(a,key,i)
            record("changed guides", b.call("view", **key, id=i, editor=EDITOR, settings={"guides":True}))
            record("old image down", press(a,key,k,"down",122))
            if "err" not in report["old image down"]:
                press(a,key,k,"cancel")
            ephemeral = dict(key, viewId="本地")
            a.call("view", **ephemeral, id=i, editor=EDITOR, settings={"guides":False})
            b.call("view", **ephemeral, id=j, editor=EDITOR)
            record("unregistered", [c.call("state", **ephemeral)["view"] for c in (a,b)])
            l = observe(a,key,i)
            record("disconnect draft", press(a,key,l,"down",155))
        with session() as c:
            record("rejoin", c.call("view.attach", **key))
            record("draft after reconnect", reading(c,key,i))
            record("old up", press(c,key,l,"up",172))
            record("flush", c.call("env.flush", space=space))
            d = work / "exported"
            c.call("env.export", space=space, path=str(d), includePackages=True)
            record("deps", sorted(p.name for p in (d/"Packages").iterdir()))
            assert PACKAGE not in report["deps"]


def studio(stem, steps, dark=False):
    dest = work / (stem+".json")
    shot = (work if stem.startswith("hit-") else PROOF) / (stem+".png")
    actions = ["resize:1000x680", "id:composition/1", *steps, "live:0.2", "targets:"+str(dest)]
    result = run(APP, "--studio", "--silent", "--environment", ENV, *(["--nanoui-dark"] if dark else []),
                 "--nanoui-script="+";".join(actions), "--nanoui-snapshot="+str(shot))
    summary = json.loads(result.splitlines()[-1])
    record(stem+" run", {k:summary[k] for k in ("services","route","revision","id","message","layoutIssue")})
    if stem.endswith("fractional"):
        field = "ui.height" if stem == "gui-fractional" else "ui.children[1].height"
        assert all(key in summary["layoutIssue"] for key in
                   (PACKAGE, "demo.dial", "InvalidCanvasHeight", field)), summary["layoutIssue"]
    else:
        assert not summary["layoutIssue"], summary["layoutIssue"]
    t = json.loads(dest.read_text())
    if isinstance(t, dict):
        t = t.get("targets", [])
    if not stem.startswith("hit-"):
        keep = ("tab/","field/","surface/","stage/","view/","image/stage","bounds/")
        record(stem, [{k:r[k] for k in ("id","label","rect","value","action","role","available","enabled") if k in r}
                      for r in t if r.get("id","").startswith(keep)])
    return t


def desktop():
    with Client(HOST, mode="isolated") as c:
        schema = c.call("discover",plugin="demo.dial")
        sample = {k:schema.get(k) for k in ("schema","actions","editors","ui")}
        sample["plugin"] = "demo.dial"
        record("layout", c.call("service.call", service="schema", input=sample))
        record("geometry", c.call("service.call",service="canvas",input=dict(width=390,height=386,aspect=390/386)))
    studio("dynamic", ["id:tab/inspector"])
    variant(["SKIP_SURFACE"])
    studio("inspector", ["id:tab/inspector"])
    studio("stage", ["id:tab/stage"], True)
    area = measure("stage","visible bounds")
    share_desktop()
    clicks("stage", area)


def share_desktop():
    ready = work/"visible.json"
    actions = ["resize:1000x680","id:composition/1","id:tab/stage",
               "live:0.2","targets:"+str(ready),"live:2.5"]
    with subprocess.Popen([APP, "--studio","--silent","--environment",ENV,"--nanoui-dark",
                           "--nanoui-script="+";".join(actions),
                           "--nanoui-snapshot="+str(PROOF/"attached.png")],
                          text=True,stdout=subprocess.PIPE) as app:
        until = time.monotonic()+20
        while not ready.exists() and time.monotonic()<until and app.poll() is None:
            time.sleep(.02)
        assert ready.is_file()
        with session() as c:
            s = c.call("env.list")["spaces"][0]["space"]
            v = c.call("view.list",space=s)["views"][0]
            key = {k:v[k] for k in ("space","observer","viewId")}
            record("desktop before",c.call("view.attach",**key))
            args = cmd("view.update",**key, position={"t":4.75}, generation=v["generation"])
            replies = run(APP,"frontend",PACKAGE,cmd("view.attach",**key),args)
            record("desktop frontend", [json.loads(r) for r in replies.splitlines()])
            c.call("view",**key,id=1,editor=EDITOR,settings={"guides":False})
            time.sleep(.3)
            record("desktop after", c.call("view.attach",**key))
            record("desktop settings", c.call("state",**key)["view"])
            c.call("view.detach",**key)
        result = app.communicate(timeout=12)[0]
    assert app.returncode==0
    d = json.loads(result.splitlines()[-1])
    record("desktop confirmed", {k:d[k] for k in ("time","revision","id","observer","viewId")})


def geometry(rows, stem):
    id_prefix = "image/stage" if stem == "stage" else "surface/"
    tile = next(r for r in rows if r["id"].startswith(id_prefix))
    bounds = next(r for r in rows if r["id"] == "bounds/"+tile["id"])
    return tile, bounds


def rect(row):
    return tuple(row["rect"][k] for k in ("x","y","w","h"))


def measure(stem, key):
    tile, bounds = geometry(report[stem], stem)
    area = rect(bounds)
    x,y,w,h = rect(tile)
    record(stem+" automation bounds",[x,y,x+w,y+h])
    observed, scale = dial_box(PROOF/(stem+".png"), area)
    record(key, observed)
    record(stem+" scale",scale)
    return area


def clicks(tab, container):
    before = report[("stage" if tab=="stage" else "declared")+" run"]["revision"]
    expected = .25
    left,top,w,h = container
    bounds = [left+.50*w,top+.05*h,left+.95*w,top+.50*h]
    record(tab+" requested bounds", bounds)
    scale = report[("stage" if tab=="stage" else "declared")+" scale"]
    x,y,cw,ch = [math.floor(v*scale+.5)/scale for v in (bounds[0],bounds[1],.45*w,.45*h)]
    bounds = [x,y,x+cw,y+ch]
    record(tab+" pixel bounds",bounds)
    seen = report["visible bounds" if tab=="stage" else "embedded bounds"]
    comparisons = []
    # Probe a left and a lower margin plus three distinct positions inside.
    points = [(.4, .25), (.71, .24), (.87, .36), (.62, .10), (.60, .66)]
    for index, (u,v) in enumerate(points):
        x, y = round(left + u*w), round(top + v*h)
        stem = f"hit-{tab}-{index}"
        studio(stem, ["id:tab/"+tab,"live:0.2",f"down:{x},{y}", "up"], tab=="stage")
        with Client(HOST, mode="isolated") as c:
            space=c.call("open", environment=ENV)["space"]
            record(stem+" sample", c.call("observe",space=space,id=1)["value"])
        in_picture = seen[0] <= x < seen[2] and seen[1] <= y < seen[3]
        in_service = bounds[0] <= x < bounds[2] and bounds[1] <= y < bounds[3]
        if in_service:
            expected = (x-bounds[0])/(bounds[2]-bounds[0])
        after = report[stem+" run"]["revision"]
        actual = report[stem+" sample"]["fraction"]
        comparisons.append(dict(x=x,y=y,visible=in_picture,requested=in_service,
                                edits=after-before,expected=expected,actual=actual))
        before = after
    record(tab+" points",comparisons)


def test_layout():
    # Feed exactly the same node back through a manifest. Keep the profile separate.
    os.environ["CUTRANS_HOME"] = str(work/"control")
    os.environ["CUTRANS_PROVIDERS"] = PROVIDERS
    source = work / "demo.dial"
    shutil.copytree(SDK/"example/demo.dial",source)
    spec = source/"plugin.json"
    profile = json.loads(spec.read_text())
    profile["ui"]=report["layout"]["value"]["layout"]
    spec.write_text(json.dumps(profile,ensure_ascii=False))
    dest = work / "ui.cti"
    run(sys.executable,"-B",SDK/"pack.py",source,dest,"--lib",SDK/"example/demo.scale")
    out = run(HOST,"run","--isolated",lines="".join(cmd("install",path=str(f))+"\n"
                   for f in (work/"station.cti",work/"demo.scale.cti",dest)))
    assert json.loads(out.splitlines()[-1])["ui"]==profile["ui"]
    with Client(HOST, mode="isolated") as c:
        c.call("env.create", environment=ENV)
        s = c.call("open",environment=ENV)["space"]
        c.call("create",space=s,plugin="demo.dial",title="色阶")
        c.call("env.flush",space=s)
    for stem, defs in (("constant",None),("copied",["COPY_HEIGHT"]),("declared",["USE_DECLARED_UI"])):
        if defs:
            variant(defs)
        with Client(HOST, mode="isolated") as c:
            r = c.call("service.call", service="schema", input=dict(plugin="demo.dial",ui=profile["ui"],
                        schema=profile["schema"],actions=profile["actions"],editors=profile["editors"]))
            assert r == report["layout"], (r,report["layout"])
        studio(stem, ["id:tab/inspector"])
    area = measure("declared","embedded bounds")
    clicks("inspector", area)
    variant(["HALF_POINT"])
    studio("fractional", ["id:tab/inspector"])
    variant(["GUI_LAYOUT","HALF_POINT"])
    studio("gui-fractional", ["id:tab/inspector"])
    variant(["GUI_LAYOUT","SKIP_SURFACE"])
    studio("gui-layout", ["id:tab/inspector"])


def switch_provider():
    del os.environ["CUTRANS_PROVIDERS"]
    out = run(HOST, "run", "--isolated", lines=cmd("uninstall", plugin=PACKAGE)+"\n"+
              cmd("service.list")+"\n")
    after = json.loads(out.splitlines()[-1])
    record("after uninstall", after)
    assert after["services"] == []
    record("factory", install_services(HOST, work/"profile", SDK.parent/"Plugins", services="mcp"))
    with Client(HOST, mode="isolated") as c:
        s = c.call("open", environment=ENV)["space"]
        record("reopen", {"server": c.server["serverInfo"], "editor":c.call("editors",space=s,id=1),
                          "projection": c.call("observe", space=s,id=1)["value"],
                          "views": c.call("view.list", space=s)["views"]})


def check():
    assert [r["settings"]["guides"] for r in report["share"]] == [False,True]
    assert report["release"]["connections"] == 2
    assert report["stale"]["err"] == "StaleView"
    assert report["peer preview"] == [[True,.555],[True,.555],[False,.25]]
    assert not report["peer editor"]["pointer"]
    assert report["peer up using shared frame"]["err"] == "InvalidObservation"
    assert report["reattach"][2]["err"] == "InvalidObservation"
    assert report["after commit"] == [[False,.555],[False,.555]]
    assert report["switch before touch"]["down"]["err"] == "InvalidObservation"
    assert report["switch"]["err"] == "GestureInProgress"
    assert report["targets after switch"] == [[False,.7],[False,.25]]
    assert report["old image down"]["err"] == "InvalidObservation"
    assert [r["id"] for r in report["unregistered"]] == [1,2]
    assert report["rejoin"]["connections"] == 1 and report["rejoin"]["position"]["t"] == 6
    assert report["draft after reconnect"] == [False,.25]
    assert report["old up"]["err"] == "InvalidObservation"
    assert report["flush"]["savedRevision"] == report["flush"]["revision"]
    assert report["deps"] == ["demo.dial","demo.scale"]
    assert report["desktop frontend"][0]["connections"] == 3
    assert report["desktop confirmed"]["time"] == 4.75
    assert report["desktop confirmed"]["revision"] == report["stage run"]["revision"]
    assert not report["desktop settings"]["settings"]["guides"]
    assert report["reopen"]["projection"] == report["hit-stage-4 sample"]
    assert report["reopen"]["views"] == []
    diagnostics = {}
    for name in ("dynamic","constant","copied","declared","fractional","gui-fractional","gui-layout"):
        prefix = "bounds/surface/"
        diagnostics[name] = [r["rect"]["h"] for r in report[name] if r["id"].startswith(prefix)]
        if not name.endswith("fractional"):
            tile, bounds = geometry(report[name], name)
            assert not bounds.get("available"), bounds
            assert tile.get("available") and tile.get("action") == "editSurface", tile
            x,y,w,h = rect(bounds)
            expected = (x+.50*w,y+.05*h,.45*w,.45*h)
            assert max(abs(a-b) for a,b in zip(rect(tile),expected)) <= 1, (name,tile,expected)
    for tab,key in [("stage","visible bounds"),("inspector","embedded bounds")]:
        points = report[tab+" points"]
        assert all(p["requested"] == p["edits"] and abs(p["expected"]-p["actual"]) < .005
                   for p in points), points
        diagnostics[tab+" mismatches"] = sum(p["visible"] != bool(p["edits"]) for p in points)
        diagnostics[tab+" max error"] = max(abs(a-b) for a,b in
            zip(report[tab+" requested bounds"],report[key]))
        stem = "stage" if tab=="stage" else "declared"
        tile, bounds = geometry(report[stem],stem)
        assert not bounds.get("available"), bounds
        delta = max(abs(a-b) for a,b in zip(report[stem+" automation bounds"],report[key]))
        diagnostics[tab+" target error"] = delta
        pixel_delta = max(abs(a-b) for a,b in zip(report[tab+" pixel bounds"],report[key]))
        diagnostics[tab+" snapped error"] = pixel_delta
        assert delta <= 1 and pixel_delta <= 1/report[stem+" scale"], (stem,delta,pixel_delta)
    record("audit",diagnostics)
    assert diagnostics["fractional"] == diagnostics["gui-fractional"] == []
    for name in ("copied","declared"):
        assert diagnostics[name] == [128]
    for name in ("dynamic","constant","gui-layout"):
        assert diagnostics[name] == [128], name
    for tab in ("stage","inspector"):
        assert diagnostics[tab+" mismatches"] == 0
        assert diagnostics[tab+" max error"] <= 1


if __name__ == "__main__":
    PROOF.mkdir(exist_ok=True)
    report = {"build": SDK.parent.name}
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as scratch:
        work = Path(scratch)
        os.environ.update(CUTRANS_HOME=str(work/"profile"), TMPDIR=str(work), CUTRANS_SCRATCH_DIR=str(work))
        os.environ["CUTRANS_PROVIDERS"] = PROVIDERS
        try:
            provision()
            views()
            desktop()
            switch_provider()
            test_layout()
            check()
        finally:
            (PROOF/"checks.json").write_text(json.dumps(report, ensure_ascii=False, indent=2)+"\n")
            print(PROOF)
