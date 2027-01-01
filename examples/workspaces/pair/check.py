"""Run against the released application, SDK and compiled services only."""
import base64
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
RELEASE = Path(sys.argv[1] if len(sys.argv) > 1 else "out/releases/Cutrans 0.46 · 构建 109").resolve()
SDK = RELEASE / "SDK"
BIN = RELEASE / "Cutrans 0.46.app/Contents/MacOS"
HOST, DESKTOP = BIN / "cutrans-headless", BIN / "cutrans"
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"])
sys.path.insert(0, str(SDK))
from client import Client, ToolError, install_services

ENV = "双时取景"
EDITOR = "tide.scene/arrange"
ORIGINAL = dict(daySun=.31, dayBoat=.69, lateSun=.72, lateBoat=.27)
BACKUP = dict(daySun=.63, dayBoat=.19, lateSun=.41, lateBoat=.81)


class Attached(Client):
    """Retry an explicit ViewBusy rejection only. Never replay lost replies."""
    def __init__(self, report):
        super().__init__(HOST, mode="attach")
        self.retries = report.setdefault("viewBusyRetries", {})

    def call(self, op, **args):
        for attempt in range(31):
            try:
                return super().call(op, **args)
            except ToolError as exc:
                if exc.payload["err"] != "ViewBusy" or attempt == 30:
                    raise
                name = op + ("." + args["phase"] if "phase" in args else "")
                self.retries[name] = self.retries.get(name, 0) + 1
                time.sleep(.015)


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def setup(work, report):
    os.environ.update(CUTRANS_HOME=str(work / "home"), CUTRANS_SCRATCH_DIR=str(work),
                      TMPDIR=str(work), ZIG_GLOBAL_CACHE_DIR=str(work / "zig"),
                      ZIG_LOCAL_CACHE_DIR=str(work / "local"), CLANG_MODULE_CACHE_PATH=str(work / "modules"))
    os.environ.pop("CUTRANS_RUNTIME", None)
    os.environ.pop("CUTRANS_PROVIDERS", None)
    request = dict(width=240, height=200, t=1.25)
    stroke = [dict(phase="down", x=64, y=150), dict(phase="up", x=180, y=40)]
    mock = subprocess.check_output([sys.executable, "-B", SDK / "mock.py", HERE / "tide.scene",
                                    "--request", json.dumps(request), "--interact", json.dumps(stroke)],
                                   cwd=work)
    report["offline"] = json.loads(mock)["result"]["values"]
    assert report["offline"] == dict(ORIGINAL, lateBoat=.75)
    for name in ("tide.scene", "tide.desk"):
        source = HERE / name
        cmd = [sys.executable, "-B", SDK / "pack.py", source, work / (name + ".cti")]
        if name == "tide.desk":
            cmd += ["--lib", HERE / "tide.scene"]
        subprocess.run(cmd, cwd=work, check=True)
        report[name] = digest(work / (name + ".cti"))
    report["services"] = install_services(HOST, work/"home", RELEASE/"Plugins",
                                         services=["canvas", "mcp", "encode.png"])
    with Client(HOST, mode="isolated") as c:
        for name in ("tide.scene", "tide.desk"):
            assert c.call("install", path=str(work / (name + ".cti")))["name"] == name
        c.call("env.create", environment=ENV)
        s = c.call("open", environment=ENV)["space"]
        for i, values in enumerate((ORIGINAL, BACKUP), 1):
            r = c.call("create", plugin="tide.scene", space=s, title="潮汐", values=values)
            assert r["id"] == i
        status = c.call("env.flush", space=s)
        assert status["revision"] == status["savedRevision"]
        report["start"] = status["revision"]
    os.environ["CUTRANS_PROVIDERS"] = json.dumps(dict(gui="tide.desk"))


@contextmanager
def studio(work, name, actions, dark=False):
    args = [DESKTOP, "--studio", "--environment", ENV, "--silent",
            f"--nanoui-snapshot={work/name}.png", "--nanoui-script=" + ";".join(actions)]
    if dark:
        args.append("--nanoui-dark")
    with subprocess.Popen(args, cwd=work, text=True, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT) as proc:
        try:
            yield proc
        finally:
            try:
                log = proc.communicate(timeout=35)[0]
            except subprocess.TimeoutExpired:
                proc.kill()
                print(proc.communicate()[0][-1500:])
                raise
            if proc.returncode or sys.exc_info()[0]:
                print(log[-1500:])
            if not sys.exc_info()[0]:
                assert proc.returncode == 0, log[-1500:]
                output = json.loads(log.strip().splitlines()[-1])
                assert not output.get("layoutIssue"), output
                assert (work / (name + ".png")).is_file()


def targets(work, name, proc):
    target_file = work / (name + ".json")
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if target_file.exists():
            try:
                rows = json.loads(target_file.read_bytes())
                return {row["id"]: row for row in rows}
            except json.JSONDecodeError:
                pass
        if proc.poll() is not None:
            break
        time.sleep(.01)
    raise RuntimeError(f"Missing GUI marker {name}")


def point(item, u, v):
    p, scale = item["pixels"], item["deviceScale"]
    x, y = p["x"] + p["w"] * u, p["y"] + p["h"] * v

    def inside(r):
        return r["x"] <= x < r["x"] + r["w"] and r["y"] <= y < r["y"] + r["h"]

    assert item["available"] and item["action"] == "editSurface", item
    assert inside(item["visiblePixels"]) and not any(map(inside, item["occludedPixels"]))
    return f"{round(x/scale)},{round(y/scale)}"


def check_values(c, space, expect, i=1):
    row = c.call("read", space=space, id=i)
    assert row["value"].keys() == expect.keys(), row
    for k, v in expect.items():
        assert abs(row["value"][k] - v) < .006, (row, expect)
    return row


def observe(c, key, work, name, selected):
    view = c.call("view.attach", **key)
    assert view["connections"] == 2, view
    r = c.call("observe", **key, id=view["id"], editor=EDITOR,
               request=dict(width=480, height=400, t=view["position"]["t"]))
    assert r["pointer"] and not r["preview"] and r["observation"] > 0
    assert r["view"]["selected"] == selected, r["view"]
    raw = base64.b64decode(r["image"], validate=True)
    assert raw.startswith(b"\x89PNG")
    (work / (name + ".png")).write_bytes(raw)
    return dict(key, observation=r["observation"])


def projection(c, key, i, t, draft=False):
    r = c.call("observe", **key, id=i, preview=True, request=dict(width=240, height=200, t=t),
               delivery={"encoding": "rgba"})
    assert r["preview"] == draft
    pixels = base64.b64decode(r["rgba"])
    assert len(pixels) == 240 * 200 * 4
    return sha256(pixels).hexdigest()


def desktop_frames(c, s, a, b):
    deadline = time.monotonic() + 2
    views = {"A": a, "B": b}
    while time.monotonic() < deadline:
        frames = c.call("frame.list", space=s)["frames"]
        active = {r["viewId"]: r for r in frames if r["desktop"] and r["observer"] == "harbour"}
        if all(k in active and (active[k]["id"], active[k]["request"]["t"]) == v for k, v in views.items()):
            break
        time.sleep(.04)
    else:
        raise AssertionError(active)
    result = {}
    for k in views:
        r = active[k]
        picture = c.call("frame.get", space=s, frame=r["frame"], delivery={"maxWidth": 240})
        result[k] = dict(id=r["id"], t=r["request"]["t"], revision=r["revision"],
                         sha256=sha256(base64.b64decode(picture["image"])).hexdigest())
    assert result["A"]["sha256"] != result["B"]["sha256"]
    return result


def attach(c):
    spaces = c.call("env.list")["spaces"]
    s, = [e["space"] for e in spaces if e["environment"] == ENV]
    keys = [dict(space=s, observer="harbour", viewId=k) for k in "AB"]
    assert {v["viewId"] for v in c.call("view.list", space=s, observer="harbour")["views"]} == {"A","B"}
    for key in keys:
        assert c.call("view.attach", **key)["connections"] == 2
    return s, *keys


def check_gestures(c, work, report):
    s, a, b = attach(c)
    c.call("frame.watch", space=s, enabled=True)
    initial = report["start"]
    row = check_values(c, s, dict(ORIGINAL, daySun=.47, lateBoat=.61))
    assert row["revision"] == initial + 2
    report["gui"] = row
    report["initialFrames"] = desktop_frames(c, s, (1, .25), (1, 1.25))
    published = projection(c, b, 1, .25)
    stroke = observe(c, a, work, "A", "sun")
    observe(c, b, work, "B", "boat")
    # An MCP drag in the sky may cross the water without changing its target.
    c.call("pointer", **stroke, phase="down", x=305, y=95)
    draft = c.call("pointer", **stroke, phase="drag", x=360, y=310, includeValues=True)
    assert draft["values"] == dict(row["value"], daySun=.75)
    with Attached(report) as peer:
        peer.call("view.attach", **a)
        try:
            peer.call("pointer", **stroke, phase="up", x=250, y=310)
        except ToolError as exc:
            report["foreignGesture"] = exc.payload["err"]
        else:
            raise AssertionError("A second MCP connection completed a foreign gesture")
    local = projection(c, a, 1, .25, draft=True)
    assert local != published and projection(c, b, 1, .25) == published
    report["duringGesture"] = dict(a=local, b=published)
    assert check_values(c, s, row["value"])["value"] == row["value"]
    assert c.call("pointer", **stroke, phase="cancel")["cancelled"]
    assert projection(c, a, 1, .25) == published
    assert c.call("env.status", space=s)["revision"] == initial+2

    stroke = observe(c, a, work, "after-cancel", "sun")
    assert digest(work / "A.png") == digest(work / "after-cancel.png")
    c.call("pointer", **stroke, phase="down", x=316, y=308)
    c.call("pointer", **stroke, phase="up", x=120, y=308)
    revised = dict(row["value"], dayBoat=.25)
    assert check_values(c, s, revised)["revision"] == initial+3
    c.call("undo", space=s, revision=initial+3)
    assert check_values(c, s, row["value"])["value"] == row["value"]
    c.call("redo", space=s, revision=initial+4)
    report["mcp"] = check_values(c, s, revised)
    assert report["mcp"]["revision"] == initial+5
    # Disconnect in the middle of another stroke. Neither the selection nor
    # the position of the late sun should be committed on disconnect.
    stroke = observe(c, b, work, "unfinished", "boat")
    r = c.call("pointer", **stroke, phase="down", x=72, y=50, includeValues=True)
    assert r["values"]["lateSun"] == .15
    report["cancelledPreview"] = draft["values"]
    report["disconnectedPreview"] = r["values"]


def run(work, report):
    setup(work, report)
    mark = lambda name: f"targets:{work/name}.json"
    start = ["resize:1200x710", "live:0.4"]
    with studio(work, "probe", start + [mark("probe")]) as p:
        controls = targets(work, "probe", p)
    if "image/A" not in controls:
        assert "composition/1" in controls, list(controls)
        start += ["id:composition/1", "live:0.5"]
        with studio(work, "selected", start + [mark("selected")]) as p:
            controls = targets(work, "selected", p)

    left, right = [controls["image/" + k] for k in "AB"]
    report["geometry"] = [r["pixels"] for r in (left, right)]
    actions = start + [
        mark("ready"), "down:" + point(left,.22,.3), "move:" + point(left,.47,.79), "up", "live:0.25",
        "down:" + point(right,.21,.76), "move:" + point(right,.61,.29), "up", "live:0.25",
        f"snap:{work}/gui.png", mark("committed"), "live:4",
        "down:" + point(left,.8,.25), "move:" + point(left,.93,.33), "live:0.2",
        f"snap:{work}/drag.png", mark("drag"), "live:1", "key:escape", "live:0.2",
        mark("escaped"), "live:2.5", "up", "live:0.3",
        mark("changed"), "live:1", "down:" + point(left,.71,.23), "move:" + point(left,.34,.79),
        "up", "live:0.35", "id:swap", "live:0.4", mark("swapped"), "live:2"]
    with studio(work, "swapped", actions) as p:
        ready = targets(work, "ready", p)
        assert [ready["image/"+k]["pixels"] for k in "AB"] == report["geometry"]
        targets(work, "committed", p)
        with Attached(report) as c:
            check_gestures(c, work, report)
        with Attached(report) as c:
            s, a, b = attach(c)
            c.call("frame.watch", space=s, enabled=True)
            observe(c, b, work, "reconnected", "boat")
            assert digest(work / "B.png") == digest(work / "reconnected.png")
            observe(c, a, work, "takeover", "boat")
            unchanged = report["mcp"]["value"]
            baseline = report["mcp"]["revision"]
            assert check_values(c, s, unchanged)["revision"] == baseline
            targets(work, "drag", p)
            v = c.call("view.attach", **a)
            assert (v["position"]["t"], v["id"]) == (.25, 1)
            assert check_values(c, s, unchanged)["revision"] == baseline
            try:
                c.call("view.update", **a, generation=v["generation"], id=2, position={"t":1.75})
                raise AssertionError("Target changed during a live GUI drag")
            except ToolError as exc:
                assert exc.payload["err"] == "GestureInProgress"
                report["duringGuiDrag"] = exc.payload["err"]
            targets(work, "escaped", p)
            assert c.call("view.attach", **a)["generation"] == v["generation"]
            assert check_values(c, s, unchanged)["revision"] == baseline
            c.call("view.update", **a, generation=v["generation"], id=2, position={"t":1.75})
            report["switchedFrames"] = desktop_frames(c, s, (2,1.75), (1,1.25))
            targets(work, "changed", p)
            assert check_values(c, s, unchanged)["value"] == unchanged
            assert check_values(c, s, BACKUP, 2)["revision"] == baseline
            swapped = targets(work, "swapped", p)
            assert swapped["image/A"]["pixels"]["x"] > swapped["image/B"]["pixels"]["x"]
            report["afterSwitch"] = check_values(c, s, dict(BACKUP, lateSun=.34), 2)
            assert check_values(c, s, unchanged)["value"] == unchanged
            assert report["afterSwitch"]["revision"] == baseline+1
            observe(c, a, work, "finalA", "sun")
            observe(c, b, work, "finalB", "boat")
            report["finalFrames"] = desktop_frames(c, s, (2,1.75), (1,1.25))
            report["projections"] = [projection(c, b, 1, .25), projection(c, a, 2, 1.75)]
            assert digest(work / "B.png") == digest(work / "finalB.png")
            assert report["finalFrames"]["A"]["sha256"] != report["switchedFrames"]["A"]["sha256"]
            c.call("frame.watch", space=s, enabled=False)
            status = c.call("env.flush", space=s)
            assert status["savedRevision"] == baseline+1 and not status["pending"]
            report["saved"] = status["savedRevision"]
    with studio(work, "reopened", start + ["resize:680x880", "live:0.5", mark("narrow"), "live:2"],
                dark=True) as p:
        narrow = targets(work, "narrow", p)
        assert narrow["image/A"]["pixels"]["y"] < narrow["image/B"]["pixels"]["y"]
        with Attached(report) as c:
            s, a, b = attach(c)
            for key, t in [(a,.25), (b,1.25)]:
                v = c.call("view.attach", **key)
                assert (v["id"], v["position"]["t"]) == (1,t)
                observe(c, key, work, "reset"+key["viewId"], "none")
            for i, key in enumerate(["mcp","afterSwitch"], 1):
                expected = report[key]["value"]
                actual = check_values(c, s, expected, i)
                assert actual["value"] == expected and actual["revision"] == report["saved"]
            assert [projection(c, a, 1, .25), projection(c, b, 2, 1.75)] == report["projections"]
            c.call("env.export", space=s, path=str(work / "export"))
    export = work / "export"
    index = json.loads((export / "environment.json").read_bytes())
    assert list(index["plugins"]) == ["tide.scene"]
    for i, key in enumerate(["mcp","afterSwitch"], 1):
        cut = json.loads((export / "Compositions" / f"{i}.cut").read_bytes())
        assert cut["values"] == report[key]["value"]
    report["dependencies"] = index["plugins"]
    images = ["gui", "drag", "swapped", "reopened", "A", "B", "finalA", "finalB"]
    report["screenshots"] = {name+".png":digest(work / (name+".png")) for name in images}
    for name in report["screenshots"]:
        shutil.copyfile(work / name, PROOF / name)


if __name__ == "__main__":
    archive, = RELEASE.glob("*SDK*.zip")
    result = dict(desktop=digest(DESKTOP), host=digest(HOST), sdk=digest(archive), scenarios=[3,6])
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as directory:
        run(Path(directory), result)
    result["ok"] = True
    (PROOF / "report.json").write_text(json.dumps(result, ensure_ascii=False, indent=2)+"\n")
    print("ok", PROOF / "report.json")
