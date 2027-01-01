"""Build with the published SDK. Use fresh private profiles for every run."""
import base64
import hashlib
import json
import math
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parent
RELEASE = Path(sys.argv[1]).resolve()
SDK = RELEASE / "SDK"
APP = RELEASE / "Cutrans 0.49.app/Contents/MacOS"
HOST = APP / "cutrans-headless"
PLUGINS = RELEASE / "Plugins"
SCRATCH = Path(os.environ["CUTRANS_SCRATCH_DIR"])
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"])
TMP = tempfile.TemporaryDirectory(dir=SCRATCH)
WORK = Path(TMP.name)
HOME = WORK / "profile"
os.environ.update(CUTRANS_HOME=str(HOME), TMPDIR=str(WORK))
sys.path.insert(0, str(SDK))
from client import Client, ToolError, install_services

ENV = "脉冲对时"
SOURCE, RULER, WAVE = "scope.calibration", "scope.ruler", "scope.wave"
R, W = RULER + "/main", WAVE + "/main"
PACKAGES = [SOURCE, RULER, WAVE]
REPORT = {"release": RELEASE.name}


def install():
    hashes = {}
    for package in PACKAGES:
        dependencies = [SDK / "deps/ct.media"]
        if package != SOURCE:
            dependencies += [ROOT / SOURCE, SDK / "deps/ct.timeline"]
        output = WORK / (package + ".cti")
        subprocess.run([sys.executable, "-B", SDK / "pack.py", ROOT / package, output,
                        *(a for dep in dependencies for a in ["--lib", dep])], check=True)
        hashes[package] = hashlib.sha256(output.read_bytes()).hexdigest()
    REPORT["archives"] = hashes
    installed = install_services(HOST, HOME, PLUGINS, services=["gui", "mcp", "encode.png", "encode.wav"])
    REPORT["services"] = installed
    print(installed)
    with Client(HOST, mode="isolated") as c:
        for name in ["ct.media", "ct.timeline", *PACKAGES]:
            if name not in installed:
                path = (WORK if name in PACKAGES else PLUGINS) / (name + ".cti")
                assert c.call("install", path=str(path))["name"] == name
        c.call("env.create", environment=ENV)
        s = c.call("open", environment=ENV)["space"]
        i = c.call("create", space=s, plugin=SOURCE)["id"]
        assert c.call("editors", space=s, id=i)["editors"] == [W, R]
        snapshot = c.call("read", space=s, id=i)
        print(snapshot)
        print(c.call("env.flush", space=s))
        return i


def studio(script, image, dark=False):
    command = [APP / "cutrans", "--studio", "--silent", "--environment", ENV,
               "--nanoui-snapshot=" + str(image), "--nanoui-script=" + script]
    if dark:
        command.append("--nanoui-dark")
    return subprocess.Popen(command, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def sound(c, s, i):
    raw = c.call("observe", space=s, id=i, request=dict(t=-0.125, rate=48000, frames=24000))
    wav = base64.b64decode(raw["audio"])
    assert wav[:4] == b"RIFF" and wav[8:12] == b"WAVE"
    offset = wav.index(b"data") + 8
    pcm = wav[offset:]
    samples = struct.unpack("<24000f", pcm)
    for index, actual in enumerate(samples):
        phase = ((index - 6000) % 30000) / 30000
        expect = 0.8 * (max(0, 0.5 - 2 * abs(phase - 0.25)) - max(0, 1 - 8 * abs(phase - 0.625)))
        assert abs(actual - expect) < 1e-7, (index, actual, expect)
    return hashlib.sha256(pcm).hexdigest()


def extent(first, span):
    return dict(type="ct.timeline/range", value=dict(first=first, span=span))


def read_range(c, key):
    return c.call("view.attach", **key)["states"]["timeline"]["value"]


def near(actual, expect):
    assert abs(actual - expect) < 1e-10, (actual, expect)


def draw(c, key, i, editor, *, save=None, theme="dark"):
    r = c.call("observe", **key, id=i, editor=editor, appearance=theme,
               request=dict(t=321.012, width=1000, height=400, scale=2),
               delivery=dict(encoding="png" if save else "none"))
    if save:
        (PROOF / save).write_bytes(base64.b64decode(r["image"]))
    assert r["pointer"] and not r["preview"] and r["observation"]
    return r


def ptr(c, key, frame, phase, x, y=200):
    return c.call("pointer", **key, observation=frame["observation"], phase=phase, x=x, y=y)


def reject(c, op, **options):
    try:
        c.call(op, **options)
    except ToolError as err:
        return err.payload["err"]
    raise AssertionError(f"Unexpected success {op}")


def pixel_check(c, key, i, first, span):
    # Read the two original images at scale 2, in the same view with no navigation
    # between draws. The one-shot request t is deliberately far outside the viewport.
    positions = {}
    for editor in (R, W):
        frame = draw(c, key, i, editor, save="ruler.png" if editor == R else "wave.png")
        raw = c.call("frame.get", space=key["space"], frame=frame["frame"],
                     delivery=dict(encoding="rgba"))
        rgba = base64.b64decode(raw["rgba"])

        def pixel(x, y):
            index = 4 * (y * 1000 + x)
            return tuple(rgba[index:index + 3])

        # The ruler has its guides turned off. Its only vertical feature at
        # the very bottom is the cursor. Both editors must use the same ink.
        if editor == R:
            cursor = max((pixel(x, 395) for x in range(1000)), key=lambda rgb: rgb[1])
        columns = [x for x in range(1000) if pixel(x, 395) == cursor]
        assert columns, editor
        positions[editor] = (columns[0] + columns[-1] + 1) / 2
        assert abs(positions[editor] - (0.125 - first) * 1000 / span) <= 1
        zero_x = round(-first * 1000 / span)
        tick_y = 164 if editor == R else 47
        assert any(pixel(zero_x + dx, tick_y) != pixel(zero_x - 6, tick_y)
                   for dx in (-1, 0, 1))
    assert positions[W] == positions[R]
    # The lowest tips reach y = 348.8. Check each against the analytical
    # time n * period + 0.625 * period, independent of tick labels.
    tips = []
    for n in range(math.floor(first / 0.625), math.ceil((first + span) / 0.625)):
        x = ((n + 0.625) * 0.625 - first) * 1000 / span
        if 2 < x < 998:
            assert max(pixel(round(x) + dx, 347)[0] for dx in (-2, -1, 0, 1, 2)) > 180
            tips.append(x)
    assert len(tips) >= 5
    REPORT["pixels"] = dict(cursor=positions, zero=zero_x, negativePeakColumns=tips)


def two_clients(i):
    owner = subprocess.Popen([HOST, "serve"], text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        owner.stdin.write('{"op":"service.list","args":{}}\n')
        owner.stdin.flush()
        assert json.loads(owner.stdout.readline())["services"]
        with Client(HOST, mode="attach") as a, Client(HOST, mode="attach") as b:
            s = a.call("open", environment=ENV)["space"]
            before = a.call("read", space=s, id=i)
            REPORT["pcm"] = sound(a, s, i)
            key = dict(space=s, observer="author", viewId="detail")
            other = dict(key, viewId="near")
            separate = dict(key, observer="assistant")
            first, span = -1.183019, 3.871903
            overview = extent(-20, 40)
            start = extent(first, span)
            v = a.call("view.create", **key, id=i, states=dict(timeline=start, overview=overview),
                       position=dict(t=0.125))
            for independent in (other, separate):
                b.call("view.create", **independent, id=i, states=dict(timeline=overview))
            assert b.call("view.attach", **key)["connections"] == 2
            assert a.call("view", **key, id=i, editor=R, settings=dict(guides=False))["settings"]["range"] == start["value"]
            assert b.call("view", **key, id=i, editor=W)["settings"]["guides"]
            pixel_check(a, key, i, first, span)
            timings = []
            for editor in (R, W):
                for x in (0, 500, 999.99):
                    frame = draw(a, key, i, editor)
                    assert frame["view"]["range"] == start["value"]
                    assert "values" not in ptr(a, key, frame, "down", x)
                    ptr(a, key, frame, "up", x)
                    t = b.call("view.attach", **key)["position"]["t"]
                    near(t, first + span * x / 1000)
                    timings.append(t)
            REPORT["times"] = timings
            assert reject(b, "view.update", **key, generation=v["generation"], position=dict(t=1)) == "StaleView"
            assert not a.call("view", **key, id=i, editor=R)["settings"]["guides"]
            start_frame = draw(a, key, i, R, theme="light")
            ptr(a, key, start_frame, "down", 500)
            ptr(a, key, start_frame, "drag", 600)
            ptr(a, key, start_frame, "drag", 650)
            assert b.call("view.attach", **key)["busy"] == "gesture"
            busy = b.call("observe", **key, id=i, editor=R, request=dict(width=300,height=80), delivery=dict(encoding="none"))
            assert busy["preview"] and not busy["pointer"] and not busy["observation"]
            near(busy["view"]["range"]["first"], first - span * 0.15)
            assert read_range(b, key) == start["value"]
            ptr(a, key, start_frame, "up", 1500)
            now = b.wait_view_ready(**key)
            pan = now["states"]["timeline"]["value"]
            near(pan["first"], first - span * 0.15)
            near(pan["span"], span)
            assert now["states"]["overview"] == overview
            REPORT["oldGesture"] = reject(b, "pointer", **key, phase="down", observation=start_frame["observation"], x=5, y=5)
            assert REPORT["oldGesture"] == "InvalidObservation"
            assert b.call("view", **key, id=i, editor=W)["settings"]["range"] == pan
            wave = draw(b, key, i, W)
            ptr(b, key, wave, "down", 250, 180)
            ptr(b, key, wave, "drag", 250, 100)
            ptr(b, key, wave, "up", 250, 20)
            zoom = read_range(a, key)
            near(zoom["span"], span / 2)
            near(zoom["first"], pan["first"] + span / 8)
            assert a.call("view", **key, id=i, editor=R)["settings"]["range"] == zoom
            for k in (other, separate):
                assert read_range(b, k) == overview["value"]
            for cancel in ("cancel", "detach"):
                frame = draw(a, key, i, R)
                ptr(a, key, frame, "down", 40)
                ptr(a, key, frame, "drag", 740)
                if cancel == "cancel":
                    assert a.call("pointer", **key, phase="cancel", observation=frame["observation"])["cancelled"]
                else:
                    a.call("view.detach", **key)
                assert b.wait_view_ready(**key)["states"]["timeline"]["value"] == zoom
            REPORT["pan"] = pan
            REPORT["zoom"] = zoom
            assert b.call("read", space=s, id=i) == before
            assert sound(b, s, i) == REPORT["pcm"]
            print("MCP", REPORT)
    finally:
        owner.stdin.close()
        assert owner.wait(timeout=20) == 0


def reopen(i):
    with Client(HOST, mode="isolated") as c:
        s = c.call("open", environment=ENV)["space"]
        before = c.call("read", space=s, id=i)
        assert before["revision"] == 1 and before["value"] == dict(period=0.625, level=0.8)
        assert sound(c, s, i) == REPORT["pcm"]
        c.call("close", space=s)
        c.call("uninstall", plugin=WAVE)
        s = c.call("open", environment=ENV)["space"]
        assert c.call("editors", space=s, id=i)["editors"] == [R]
        assert sound(c, s, i) == REPORT["pcm"]
        c.call("close", space=s)
        c.call("uninstall", plugin=RULER)
        s = c.call("open", environment=ENV)["space"]
        assert c.call("editors", space=s, id=i)["editors"] == []
        assert c.call("read", space=s, id=i) == before
        assert sound(c, s, i) == REPORT["pcm"]
        REPORT["saved"] = c.call("env.status", space=s)
        assert REPORT["saved"]["savedRevision"] == 1
        assert not REPORT["saved"]["pending"] and not REPORT["saved"]["error"]


def target_point(target, fx, fy):
    p = target["pixels"]
    x, y = p["x"] + fx * p["w"], p["y"] + fy * p["h"]

    def includes(rect):
        return rect["x"] <= x < rect["x"] + rect["w"] and rect["y"] <= y < rect["y"] + rect["h"]

    assert includes(target["visiblePixels"])
    assert not any(includes(rect) for rect in target["occludedPixels"])
    k = target["deviceScale"]
    return f"{x / k},{y / k}"


def wait_targets(path, process):
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if path.exists():
            try:
                return {row["id"]: row for row in json.loads(path.read_bytes())}
            except json.JSONDecodeError:
                pass
        if process.poll() is not None:
            raise RuntimeError(process.communicate())
        time.sleep(0.02)
    raise TimeoutError(path)


def desktop_frame(c, key, editor):
    frames = c.call("frame.list", space=key["space"])["frames"]
    for entry in frames:
        if (entry["desktop"] and entry["surface"] == "image/stage" and entry["editor"] == editor
                and entry["observer"] == key["observer"] and entry["viewId"] == key["viewId"]):
            reply = c.call("frame.targets", space=key["space"], frame=entry["frame"])
            return {row["action"]: row.get("value") for row in reply["targets"]}
    raise AssertionError(frames)


def desktop(i, width, height, dark):
    name = "dark" if dark else "light"
    target = WORK / f"{name}-target.json"
    first = WORK / f"{name}-start.json"
    after = WORK / f"{name}-after.json"
    last = WORK / f"{name}-last.json"
    launch = f"resize:{width}x{height};id:composition/{i};id:stage/views;id:menu/views/{W};live:0.2"
    probe = studio(f"{launch};targets:{target}", WORK / "probe.png", dark)
    stdout, stderr = probe.communicate(timeout=20)
    assert probe.returncode == 0, stderr
    stage = wait_targets(target, probe)["image/stage"]
    assert stage["label"] == W
    start = target_point(stage, 0.5, 0.5)
    end = target_point(stage, 0.625, 0.5)
    snap = PROOF / f"gui-{name}-wave.png"
    script = (f"{launch};targets:{first};live:1.5;snap:{snap};down:{start};move:{end};up;live:0.2;"
              f"id:stage/views;id:menu/views/{R};live:0.2;at:{start};live:0.3;"
              f"targets:{after};live:1.3;targets:{last};live:0.7")
    process = studio(script, PROOF / f"gui-{name}-ruler.png", dark)
    try:
        targets = wait_targets(first, process)
        assert targets["image/stage"]["pixels"] == stage["pixels"]
        assert "transport/ruler" not in targets and "transport/waveform" not in targets
        with Client(HOST, mode="attach") as c:
            s = next(row["space"] for row in c.call("env.list")["spaces"] if row["environment"] == ENV)
            rec = next(row for row in c.call("view.list", space=s)["views"] if row["id"] == i)
            key = dict(space=s, observer=rec["observer"], viewId=rec["viewId"])
            v = c.call("view.attach", **key)
            c.call("frame.watch", space=s, enabled=True)
            first_s, span = 0.137213, 3.871903
            c.call("view.update", **key, generation=v["generation"], position=dict(t=1.23),
                   states=dict(timeline=extent(first_s, span)))
            time.sleep(0.45)
            data = desktop_frame(c, key, W)
            print("GUI received", data)
            near(data["pan"], first_s)
            near(data["zoom"], span)
            near(data["seek"], 1.23)
            switched = wait_targets(after, process)
            assert switched["image/stage"]["label"] == R
            assert switched["image/stage"]["pixels"] == stage["pixels"]
            assert "transport/ruler" not in switched and "transport/waveform" not in switched
            v = c.call("view.attach", **key)
            print("MCP received", v)
            after_pan = v["states"]["timeline"]["value"]
            near(after_pan["first"], first_s - span / 8)
            near(after_pan["span"], span)
            near(v["position"]["t"], first_s + span * 3 / 8)
            frame = draw(c, key, i, R)
            ptr(c, key, frame, "down", 500)
            ptr(c, key, frame, "drag", 500, 40)
            ptr(c, key, frame, "up", 500, 40)
            end_range = read_range(c, key)
            near(end_range["first"], first_s + span / 8)
            near(end_range["span"], span / 2)
            wait_targets(last, process)
            final = desktop_frame(c, key, R)
            print("Final GUI", final)
            near(final["pan"], end_range["first"])
            near(final["zoom"], end_range["span"])
            near(final["seek"], v["position"]["t"])
            c.call("frame.watch", space=s, enabled=False)
            REPORT[name] = dict(pixels=stage["pixels"], scale=stage["deviceScale"], input=data,
                                pan=after_pan, seek=v["position"]["t"], output=final)
    finally:
        stdout, stderr = process.communicate(timeout=20)
        print(stdout, stderr)
        assert process.returncode == 0
    out = json.loads(stdout)
    assert out["revision"] == 1 and out["view"] == R
    near(out["rulerFirst"], final["pan"])
    near(out["rulerSpan"], final["zoom"])
    near(out["time"], final["seek"])


if __name__ == "__main__":
    i = install()
    two_clients(i)
    desktop(i, 960, 640, False)
    desktop(i, 840, 600, True)
    reopen(i)
    (PROOF / "scope.json").write_text(json.dumps(REPORT, ensure_ascii=False, indent=2) + "\n")
