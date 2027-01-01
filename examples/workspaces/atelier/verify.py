"""Build the two independent packages, then exercise the signed desktop and MCP."""
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile

HERE = Path(__file__).resolve().parent
RELEASE = Path(sys.argv[1] if len(sys.argv) > 1 else "out/releases/Cutrans 0.46 · 构建 109").resolve()
SDK = RELEASE / "SDK"
APP, = RELEASE.glob("*.app")
HOST = APP / "Contents/MacOS/cutrans-headless"
DESKTOP = HOST.with_name("cutrans")
ARCHIVE, = (p for p in RELEASE.glob("*.zip") if "sdk" in p.name.lower())
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"]).resolve()
PROOF.mkdir(parents=True, exist_ok=True)
ENVIRONMENT = "花版"
EDITOR = "atelier.print/press"
VIEW = dict(observer="atelier", viewId="print")
sys.path.insert(0, str(SDK))
from client import Client, install_services


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def projection(c, target, **kwargs):
    r = c.call("observe", **target, request=dict(width=240, height=240), delivery=dict(encoding="rgba"), **kwargs)
    rgba = base64.b64decode(r["rgba"], validate=True)
    assert len(rgba) == 240 * 240 * 4
    assert all(alpha == 255 for alpha in rgba[3::4])
    # Check every pixel of each 80x80 repeat, including antialiased edges.
    for row in range(240):
        strip = rgba[row*960:(row+1)*960]
        original = (row % 80)*960
        assert strip == rgba[original:original+320]*3
    return hashlib.sha256(rgba).hexdigest()


def read(c, target):
    values = c.call("read", **target)
    assert set(values["value"]) == {"tiles"}
    return dict(tiles=values["value"]["tiles"], revision=values["revision"], rgba=projection(c, target))


def saved(c, target):
    status = c.call("env.flush", space=target["space"])
    assert status["revision"] == status["savedRevision"] and not status["pending"], status
    return status["savedRevision"]


def cancel_test(c, target, before):
    left = dict(observer="maker",viewId="block")
    right = dict(observer="reader",viewId="block")
    for view, stamp in [(left, 6), (right, 3)]:
        c.call("view.create", **target, **view)
        c.call("view", **target, **view, editor=EDITOR, settings=dict(stamp=stamp))
    assert read(c,target) == before
    for view, stamp in [(left, 6), (right, 3)]:
        status = c.call("state", space=target["space"], **view)
        assert status["view"]["settings"]["stamp"] == stamp
    r = c.call("observe", **target, **left, editor=EDITOR, request=dict(width=1120,height=680),
               delivery=dict(encoding="none"))
    pointer = dict(space=target["space"], **left, observation=r["observation"])
    rect = dict(x=0,y=0,w=1120,h=680)
    surface = dict(pixels=rect,visiblePixels=rect,occludedPixels=[],deviceScale=1)
    for phase, tile in [("down",0),("drag",3)]:
        x, y = map(int, point(surface,tile=tile).split(","))
        preview = c.call("pointer", **pointer, phase=phase, x=x, y=y)
    assert preview["values"]["tiles"] == [6]*4 + before["tiles"][4:]
    draft = projection(c,target,**left,preview=True)
    other = projection(c,target,**right,preview=True)
    assert draft != before["rgba"] and other == before["rgba"]
    assert c.call("pointer", **pointer, phase="cancel")["cancelled"]
    assert read(c,target) == before
    return dict(draft=draft, other=other, revision=before["revision"])


def query_surface(path):
    targets = json.loads(path.read_text())
    assert not any(t["id"].startswith(("tab/", "studio/", "stage/")) for t in targets), targets
    matches = [t for t in targets if t["id"] == "image/press"]
    assert len(matches) == 1 and matches[0]["available"], str(targets)[:1000]
    return matches[0]


def point(surface, *, tile=None, stamp=None):
    # Mirror the normalized editor geometry. The target is the actual rendered
    # image; it can have a different origin and scale from the desktop window.
    p, scale = surface["pixels"], surface["deviceScale"]
    w, h = p["w"], p["h"]
    if w >= h*1.1:
        w = min(w*.51, h*.93)
    else:
        h = min(h*.69, w*1.22)
    side = min(w*.84,h*.73)
    x, y = p["x"]+(w-side)/2, p["y"]+(h-side*1.2)/2
    if stamp is not None:
        x += side*((stamp-1)%8+.5)/8
        y += side*(1.092+.78/16)
    else:
        x += side*(tile%4+.5)/4
        y += side*(tile//4+.5)/4
    x, y = round(x/scale), round(y/scale)

    def inside(box):
        return (box["x"] <= x*scale < box["x"]+box["w"] and
                box["y"] <= y*scale < box["y"]+box["h"])

    assert inside(surface["visiblePixels"]) and not any(map(inside, surface["occludedPixels"]))
    return f"{x},{y}"


def studio(root, name, size, steps, inspect=None, dark=False):
    snap = root / (name+".png")
    done = root / (name+".json")
    script = [f"resize:{size}", "live:0.65", *steps, f"targets:{done}"]
    if inspect:
        script.append("live:2.5")
    cmd = [DESKTOP, "--studio", "--silent", "--environment", ENVIRONMENT,
           "--nanoui-snapshot="+str(snap), "--nanoui-script="+";".join(script)]
    if dark:
        cmd.append("--nanoui-dark")
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True, cwd=root) as proc:
        try:
            if inspect:
                start = time.monotonic()
                while not done.exists() and proc.poll() is None and time.monotonic()-start < 60:
                    time.sleep(.015)
                if done.exists():
                    with Client(HOST, mode="attach") as c:
                        space, = [s["space"] for s in c.call("env.list")["spaces"]
                                  if s["environment"] == ENVIRONMENT]
                        attached = c.call("view.attach", space=space, **VIEW)
                        assert attached["connections"] >= 2, attached
                        inspect(c, dict(space=space, id=attached["id"]))
            output, _ = proc.communicate(timeout=90)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        assert proc.returncode == 0, output[-1500:]
    summary = json.loads(output.strip().splitlines()[-1])
    assert not summary.get("layoutIssue") and summary.get("route") == "print", summary
    surface = query_surface(done)
    assert snap.stat().st_size > 2000
    return dict(surface=surface, revision=summary["revision"], route=summary["route"])


def run(root):
    profile = root / "profile"
    os.environ.update(HOME=str(root), TMPDIR=str(root), CUTRANS_HOME=str(profile),
                      ZIG_GLOBAL_CACHE_DIR=str(root/"zig-global"), ZIG_LOCAL_CACHE_DIR=str(root/"zig-local"),
                      CLANG_MODULE_CACHE_PATH=str(root/"clang-cache"))
    os.environ.pop("CUTRANS_PROVIDERS", None)
    os.environ.pop("CUTRANS_RUNTIME", None)
    subprocess.run(["codesign", "--verify", "--strict", APP], check=True)
    with zipfile.ZipFile(ARCHIVE) as archive:
        for filename in ["api/Workspace.h", "api/Canvas.h", "api/Cutrans.h", "pack.py", "client.py"]:
            member = "SDK/" + filename
            assert archive.read(member) == (SDK/filename).read_bytes(), filename
    report = dict(desktop=sha(DESKTOP), host=sha(HOST), sdk=sha(ARCHIVE), scenarios=[1], packages={})
    for name in ["atelier.print", "atelier.frame"]:
        package = root / (name+".cti")
        cmd = [sys.executable, "-B", SDK/"pack.py", HERE/name, package]
        if name == "atelier.frame":
            cmd += ["--lib", HERE/"atelier.print"]
        subprocess.run(cmd, cwd=root, check=True)
        report["packages"][name] = sha(package)
    report["services"] = install_services(HOST, profile, RELEASE/"Plugins", services=["mcp", "canvas"])
    with Client(HOST, mode="isolated") as c:
        for name in report["packages"]:
            c.call("install", path=str(root / (name+".cti")))
        c.call("env.create", environment=ENVIRONMENT)
        space = c.call("open", environment=ENVIRONMENT)["space"]
        number = c.call("create", space=space, plugin="atelier.print")["id"]
        target = dict(space=space, id=number)
        before = report["initial"] = read(c, target)
        report["canceledDrag"] = cancel_test(c,target,before)
        assert saved(c, target) == before["revision"]
        layout = c.call("service.call", service="gui", name="atelier.frame",
                        input=dict(width=1120,height=680,id=number,dark=False,route="",event=""))["value"]
        assert layout["chrome"] is False and layout["root"]["kind"] == "surface"
        assert "children" not in layout["root"] and layout["root"]["editor"] == EDITOR
        report["layout"] = layout

    os.environ["CUTRANS_PROVIDERS"] = json.dumps({"gui": "atelier.frame"})
    wide = "1120x680"
    calibration = studio(root,"initial",wide,[])
    assert calibration["revision"] == before["revision"]
    surface = calibration["surface"]
    stamp = point(surface, stamp=7)
    tile = point(surface, tile=5)
    cancel = point(surface, tile=11)
    steps = ["at:"+stamp, "live:0.22",
             "down:"+cancel, "key:escape", "live:0.25", f"snap:{root}/cancel.png",
             "at:"+tile, "live:0.35"]
    expected = list(before["tiles"])
    expected[5] = 7

    def edited(c, target):
        assert target["id"] == number
        after = report["edited"] = read(c,target)
        assert after["tiles"] == expected and after["revision"] == before["revision"]+1, after
        assert after["rgba"] != before["rgba"]
        c.call("undo", space=target["space"], revision=after["revision"])
        undo = report["undo"] = read(c,target)
        assert undo["tiles"] == before["tiles"] and undo["rgba"] == before["rgba"]
        c.call("redo", space=target["space"], revision=undo["revision"])
        redo = report["redo"] = read(c,target)
        assert redo["tiles"] == expected and redo["rgba"] == after["rgba"]
        assert saved(c,target) == redo["revision"]

    report["window"] = studio(root,"edited",wide,steps,edited)
    assert report["window"]["surface"]["pixels"] == surface["pixels"]
    assert report["window"]["revision"] == report["redo"]["revision"]
    report["clicks"] = [s for s in steps if not s.startswith(("snap:", "live:"))]

    def reopened(c, target):
        assert target["id"] == number
        report["reopened"] = read(c,target)
        assert report["reopened"] == report["redo"]
        assert saved(c,target) == report["redo"]["revision"]

    report["narrow"] = studio(root,"reopened","740x720",[],reopened,dark=True)
    assert report["narrow"]["revision"] == report["redo"]["revision"]
    with Client(HOST, mode="isolated") as c:
        space = c.call("open", environment=ENVIRONMENT)["space"]
        assert read(c, dict(space=space,id=number)) == report["redo"]
        exported = root / "export"
        c.call("env.export", space=space, path=str(exported))
        packages = json.loads((exported/"environment.json").read_bytes())["plugins"]
        assert set(packages) == {"atelier.print"}, packages
        report["dependencies"] = packages
    report["screenshots"] = {}
    for name in ["initial.png","cancel.png","edited.png","reopened.png"]:
        shutil.copyfile(root/name, PROOF/name)
        report["screenshots"][name] = sha(PROOF/name)
    report["ok"] = True
    (PROOF/"report.json").write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n")
    print("OK", PROOF/"report.json")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as directory:
        run(Path(directory).resolve())
