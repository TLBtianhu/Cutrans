"""Build against a frozen SDK, drive the matching signed desktop, and reopen."""
import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
DIST = Path(sys.argv[1] if len(sys.argv)>1 else "out/releases/Cutrans 0.49 · 构建 116").resolve()
SDK = DIST / "SDK"
BIN = DIST / "Cutrans 0.49.app" / "Contents" / "MacOS"
HOST, DESK = BIN / "cutrans-headless", BIN / "cutrans"
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"]).resolve()
sys.path.insert(0, str(SDK))
from client import Client, ToolError, install_services

ENV = "晚渡"
PAPER, GUI = "tide.paper", "tide.desk"
EDITOR = f"{PAPER}/place"
VIEW = dict(observer="tide",viewId="paper")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def cmdline(path, steps, dark):
    command = [DESK, "--studio", "--silent", "--environment", ENV,
               f"--nanoui-snapshot={path}", "--nanoui-script=" + ";".join(steps)]
    return command + (["--nanoui-dark"] if dark else [])


def finish(proc):
    out, err = proc.communicate(timeout=40)
    if proc.returncode:
        raise RuntimeError(f"窗口退出 {proc.returncode}\n{out[-1500:]}\n{err[-1500:]}")
    r = json.loads(out.strip().splitlines()[-1])
    assert not r.get("layoutIssue") and r["route"] == "harbour", r
    return {key:r[key] for key in ("id","revision","route","layoutIssue") if key in r}


def targets(path):
    rows = json.loads(path.read_bytes())
    if isinstance(rows,dict):
        rows = rows["targets"]
    ids = [t["id"] for t in rows]
    assert not any(i.startswith(("tab/", "studio/")) for i in ids), ids
    image, = [t for t in rows if t["id"] == "image/harbour"]
    assert image["available"] and image["action"] == "editSurface", image
    return image


def coordinate(target, u, v):
    p, k = target["pixels"], target["deviceScale"]
    x, y = round((p["x"] + p["w"]*u)/k), round((p["y"] + p["h"]*v)/k)
    def inside(a):
        return a["x"] <= x*k < a["x"]+a["w"] and a["y"] <= y*k < a["y"]+a["h"]
    assert inside(target["visiblePixels"]) and not any(map(inside,target["occludedPixels"]))
    return f"{x},{y}"


def read(c, target):
    r = c.call("read",**target)
    return dict(revision=r["revision"],value=r["value"])


def projection(c, target, **extra):
    frame = c.call("observe",**target,**extra,request=dict(width=480,height=300),
                   delivery=dict(encoding="rgba"))
    data = base64.b64decode(frame["rgba"])
    assert len(data) == 480*300*4 and min(data[3::4]) == 255
    return digest(data)


def shown(c, target, revision):
    deadline = time.monotonic()+1.2
    while time.monotonic() < deadline:
        frames = c.call("frame.list",space=target["space"])["frames"]
        for f in frames:
            if (f["desktop"] and f["id"] == target["id"] and f["revision"] == revision
                    and all(f.get(k) == v for k,v in VIEW.items())):
                return {k:f[k] for k in ("id","observer","viewId","revision","width","height") if k in f}
        time.sleep(.02)
    raise AssertionError([f for f in frames if f["desktop"]])


def begin_boat(c, target, key, report):
    # Never retry a drag or an up. A refused down must start from a fresh observation.
    for attempt in range(4):
        frame = c.call("observe",**target,editor=EDITOR,**VIEW,
                       request=dict(width=800,height=500),delivery=dict(encoding="none"))
        stroke = dict(**key,observation=frame["observation"])
        try:
            c.call("pointer",**stroke,phase="down",x=264,y=380)
            return stroke
        except ToolError as exc:
            if exc.payload.get("err") != "ViewBusy" or attempt == 3:
                raise
            report["busyRetries"] += 1
            time.sleep(.05)


def validate_attached(c, report, number):
    s, = [r["space"] for r in c.call("env.list")["spaces"] if r["environment"] == ENV]
    target = dict(space=s,id=number)
    key = dict(space=s,**VIEW)
    named = c.call("view.attach", **key)
    assert named["connections"] >= 2 and named["id"] == number, named
    report["attached"] = named
    gui = read(c,target)
    print("GUI",gui,flush=True)
    report["guiEdit"] = gui
    val = gui["value"]
    assert gui["revision"] == report["initial"]["revision"]+1
    assert abs(val["sunX"]-.50)<.005 and abs(val["sunY"]-.28)<.005
    assert val["boatX"] == .33 and val["boatY"] == .76
    changed = projection(c,target)
    assert changed != report["initialImage"]
    report["guiImage"] = changed
    c.call("frame.watch",space=s,enabled=True)
    c.call("undo",space=s)
    report["undoShown"] = shown(c,target,gui["revision"]+1)
    assert read(c,target)["value"] == report["initial"]["value"]
    assert projection(c,target) == report["initialImage"]
    c.call("redo",space=s)
    report["redoShown"] = shown(c,target,gui["revision"]+2)
    assert read(c,target)["value"] == val and projection(c,target) == changed
    report["undoRedo"] = True
    peer = dict(observer="print",viewId="clean")
    c.call("view",**target,**peer,editor=EDITOR,settings=dict(handles=False))
    assert projection(c,target,editor=EDITOR,**peer) == changed
    assert projection(c,target,editor=EDITOR,**VIEW) != changed
    base = read(c,target)
    assert base["revision"] == gui["revision"]+2
    report["handlesIndependent"] = True
    report["busyRetries"] = 0
    for cancel in (True,False):
        stroke = begin_boat(c,target,key,report)
        draft = c.call("pointer",**stroke,phase="drag",x=480,y=400,includeValues=True)
        assert draft["preview"] and draft["values"]["boatX"] == .6
        assert projection(c,target,**peer) == changed
        assert read(c,target) == base
        if cancel:
            c.call("pointer",**stroke,phase="cancel")
            assert read(c,target) == base and projection(c,target,**VIEW,preview=True) == changed
            report["cancelled"] = True
        else:
            c.call("pointer",**stroke,phase="up",x=480,y=400)
    end = read(c,target)
    assert end["revision"] == base["revision"]+1, end
    assert end["value"] == dict(val,boatX=.6,boatY=.8)
    report["mcpEdit"] = end
    report["mcpShown"] = shown(c,target,end["revision"])
    c.call("frame.watch",space=s,enabled=False)
    report["mcpImage"] = projection(c,target)
    assert report["mcpImage"] != changed
    saved = c.call("env.flush",space=s)
    assert saved["savedRevision"] == end["revision"] and not saved["pending"]
    report["savedRevision"] = saved["savedRevision"]
    c.call("view.detach",**key)


def check(tmp):
    os.environ.update(CUTRANS_HOME=str(tmp/"user"),CUTRANS_PROVIDERS="{}",
                      TMPDIR=str(tmp),ZIG_GLOBAL_CACHE_DIR=str(tmp/"global"),
                      ZIG_LOCAL_CACHE_DIR=str(tmp/"local"))
    archive, = DIST.glob("*SDK*.zip")
    report = dict(scenarios=[1], desktop=digest(DESK.read_bytes()),host=digest(HOST.read_bytes()),
                  sdk=digest(archive.read_bytes()))
    for name in (PAPER, GUI):
        args = [sys.executable,"-B",SDK/"pack.py",HERE/name,tmp/(name+".cti"),"--lib",SDK/"deps/ct.media"]
        if name == GUI:
            args.extend(["--lib",HERE/PAPER])
        subprocess.run(args,cwd=tmp,check=True,timeout=180)
    report["services"] = install_services(HOST,tmp/"user",DIST/"Plugins",services=["canvas","mcp"])
    with Client(HOST,mode="isolated") as c:
        for package in [DIST/"Plugins"/"ct.media.cti",tmp/(PAPER+".cti"),tmp/(GUI+".cti")]:
            c.call("install",path=str(package))
        c.call("env.create",environment=ENV)
        s = c.call("open",environment=ENV)["space"]
        n = c.call("create",space=s,plugin=PAPER)["id"]
        target = dict(space=s,id=n)
        report["initial"] = read(c,target)
        report["initialImage"] = projection(c,target)
        layout = c.call("service.call", service="gui",
                        input=dict(width=960,height=600,dark=False,id=n,route="",event=""))["value"]
        assert layout["chrome"] is False and layout["root"]["kind"] == "surface"
        assert "children" not in layout["root"]
        report["layout"] = layout
        c.call("env.flush",space=s)

    baseline = ["resize:960x600","live:0.6"]
    probe = tmp/"geometry.json"
    with subprocess.Popen(cmdline(PROOF/"before.png",[*baseline,f"targets:{probe}"],False),
                          text=True,stdout=subprocess.PIPE,stderr=subprocess.PIPE) as proc:
        report["before"] = finish(proc)
    t = targets(probe)
    report["geometry"] = t
    start = coordinate(t,.68,.34)
    stop = coordinate(t,.50,.28)
    marker = tmp/"edited.json"
    steps = [*baseline,f"down:{start}",f"move:{stop}","key:escape","live:0.25",
             f"snap:{tmp/'cancelled.png'}",f"down:{start}",f"move:{stop}","up","live:0.45",
             f"snap:{PROOF/'gui.png'}",f"targets:{marker}","live:5.0"]
    with subprocess.Popen(cmdline(PROOF/"attached.png",steps,False),text=True,
                          stdout=subprocess.PIPE,stderr=subprocess.PIPE) as proc:
        deadline = time.monotonic()+24
        while not marker.exists() and proc.poll() is None and time.monotonic()<deadline:
            time.sleep(.02)
        if not marker.exists():
            raise RuntimeError(finish(proc))
        with Client(HOST,mode="attach") as c:
            validate_attached(c,report,n)
        assert targets(marker)["pixels"] == t["pixels"]
        report["after"] = finish(proc)
    assert report["after"]["revision"] == report["savedRevision"]
    assert (tmp/"cancelled.png").read_bytes() == (PROOF/"before.png").read_bytes()
    report["guiEscape"] = True
    tiny = tmp/"narrow.json"
    with subprocess.Popen(cmdline(PROOF/"reopen-dark.png",
                          ["resize:620x460","live:0.6",f"targets:{tiny}"],True),
                          text=True,stdout=subprocess.PIPE,stderr=subprocess.PIPE) as proc:
        report["reopenWindow"] = finish(proc)
    assert report["reopenWindow"]["revision"] == report["savedRevision"]
    report["narrow"] = targets(tiny)
    with Client(HOST,mode="isolated") as c:
        s = c.call("open",environment=ENV)["space"]
        target = dict(space=s,id=n)
        assert read(c,target) == report["mcpEdit"]
        assert projection(c,target) == report["mcpImage"]
        c.call("env.export", space=s,path=str(tmp/"portable"),includePackages=True)
        manifest = json.loads((tmp/"portable"/"Environments"/ENV/"environment.json").read_bytes())
        report["workPackages"] = sorted(manifest["plugins"])
        assert set(report["workPackages"]) == {PAPER,"ct.media"}
        assert sorted(d.name for d in (tmp/"portable"/"Packages").iterdir()) == report["workPackages"]
        c.call("uninstall", plugin=GUI)
    with Client(HOST,mode="isolated") as c:
        s = c.call("open",environment=ENV)["space"]
        target = dict(space=s,id=n)
        assert not c.call("service.list",service="gui")["providers"]
        assert read(c,target) == report["mcpEdit"]
        assert projection(c,target) == report["mcpImage"]
    report["reopenedWithoutGui"] = True
    report["screens"] = {name:digest((PROOF/name).read_bytes()) for name in
                         ["before.png","gui.png","attached.png","reopen-dark.png"]}
    assert len(set(report["screens"].values())) == 4
    report["experience"] = ("独立 surface 可直接作为根节点。拖动点按完整画面换算后检查遮挡。"
                            "早期复测曾在撤销重做后遇到一次 ViewBusy。现通过 frame.watch 确认窗口显示目标修订，"
                            "只在按下被 ViewBusy 拒绝后重新观察，次数见 busyRetries。")
    report["limits"] = "针对已有一份晚渡合成的环境。测试签名应用内的离屏窗口，未测实体鼠标、不同显示器或多合成切换。"
    report["ok"] = True
    (PROOF/"report.json").write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n")
    print(PROOF/"report.json")


if __name__ == "__main__":
    PROOF.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as folder:
        check(Path(folder))
