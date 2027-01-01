"""Exercise the two color selectors against the packaged desktop and two MCP connections."""
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

root = Path(sys.argv[1]).resolve()
src = Path(__file__).resolve().parent
sdk = root / "SDK"
sys.path.insert(0, str(sdk))
from client import Client, ToolError, install_services

gui = root / "Cutrans 0.46.app/Contents/MacOS/cutrans"
cmd = gui.with_name("cutrans-headless")
proof = Path(os.environ["CUTRANS_PROOF_DIR"])
env_name = "校样"
wash, chips = "pair.ink/wash", "pair.ink/chips"


def test(tmp):
    os.environ["TMPDIR"] = str(tmp)
    home = tmp / "user"
    package = tmp / "pair.ink.cti"
    subprocess.run([sys.executable, "-B", sdk / "pack.py", src, package], check=True, cwd=tmp)
    install_services(cmd, home, root / "Plugins", services=["gui", "mcp", "encode.png"])
    with Client(cmd, home=home, mode="isolated") as c:
        c.call("install", path=str(package))
        c.call("env.create", environment=env_name)
        s = c.call("open", environment=env_name)["space"]
        i = c.call("create", space=s, plugin="pair.ink")["id"]
        baseline = c.call("env.flush", space=s)["revision"]

    def desktop(script, name, dark=False):
        return subprocess.Popen([gui, "--studio", "--silent", "--environment", env_name,
                                 f"--nanoui-snapshot={proof / name}.png",
                                 f"--nanoui-script=resize:960x660;id:composition/{i};{script}",
                                 *(["--nanoui-dark"] if dark else [])],
                                env=dict(os.environ, CUTRANS_HOME=str(home)), cwd=tmp)

    targets = tmp / "targets.json"
    assert desktop(f"live:0.6;targets:{targets}", "wash").wait(timeout=40) == 0
    controls = json.loads(targets.read_text())
    image = next(t for t in controls if t["id"] == "image/stage")
    assert image["label"] == wash
    assert not any(t["id"].startswith("transport/") for t in controls)

    def point(fx, fy):
        p, scale = image["pixels"], image["deviceScale"]
        x = round((p["x"] + p["w"] * fx) / scale)
        y = round((p["y"] + p["h"] * fy) / scale)

        def inside(r):
            return (r["x"] <= x * scale < r["x"] + r["w"] and
                    r["y"] <= y * scale < r["y"] + r["h"])

        assert inside(image["visiblePixels"]) and not any(map(inside, image["occludedPixels"]))
        return f"{x},{y}"

    ready = tmp / "chips.json"
    process = desktop(f"live:0.3;down:{point(.1,.1)};move:{point(.8,.5)};up;"
                      f"live:0.3;id:stage/next;live:0.3;targets:{ready};live:6", "chips", True)
    try:
        deadline = time.monotonic() + 15
        while not ready.exists():
            assert process.poll() is None and time.monotonic() < deadline
            time.sleep(.02)
        stage = next(t for t in json.loads(ready.read_text()) if t["id"] == "image/stage")
        assert stage["label"] == chips and stage["pixels"] == image["pixels"]
        with Client(cmd, home=home, mode="attach") as a, Client(cmd, home=home, mode="attach") as b:
            s = next(t["space"] for t in a.call("env.list")["spaces"] if t["environment"] == env_name)
            records = a.call("view.list", space=s)["views"]
            record = next(t for t in records if t["id"] == i and t["viewId"] == "stage")
            shared = dict(space=s, observer=record["observer"], viewId=record["viewId"])
            a.call("view.attach", **shared)
            before = b.call("view.attach", **shared)
            assert before["connections"] == 3 and before["position"] == {}
            separate = dict(shared, viewId="other")
            b.call("view.create", **separate, id=i)

            def observe(c, editor, scope=shared):
                return c.call("observe", **scope, id=i, editor=editor,
                              request=dict(width=400, height=250), delivery={"encoding":"none"})

            def rgb(c, scope=shared, preview=False):
                return c.call("observe", **scope, id=i, preview=preview)["value"]["rgb"]

            def revision():
                return b.call("env.status", space=s)["revision"]

            def stroke(c, editor, start, end, *, apply=False, cancel=False):
                peer = b if c is a else a
                shot = observe(c, editor)
                assert not shot["preview"] and shot["pointer"] and shot["observation"]
                pen = dict(shared, observation=shot["observation"])
                down = c.call("pointer", **pen, phase="down", x=start[0], y=start[1])
                assert down["preview"] and "values" not in down
                drag = c.call("pointer", **pen, phase="drag", x=end[0], y=end[1])
                assert drag["preview"] and "values" not in drag
                assert peer.call("view.attach", **shared)["busy"] == "gesture"
                if apply:
                    assert rgb(peer, preview=True) == picked and rgb(peer) == initial
                else:
                    draft = observe(peer, editor)
                    assert draft["preview"] and draft["view"] != shot["view"]
                    assert peer.call("view.attach", **shared)["states"] == before["states"]
                if cancel:
                    assert c.call("pointer", **pen, phase="cancel")["cancelled"]
                else:
                    c.call("pointer", **pen, phase="up", x=end[0], y=end[1])

            initial = rgb(a)
            expected_gui = b.call("state", **shared)["view"]
            assert expected_gui["editor"] == chips
            gui_settings = expected_gui["settings"]
            assert abs(gui_settings["pin"]["x"] - .8) < .005
            assert abs(gui_settings["pin"]["y"] - .625) < .005
            x, y = gui_settings["pin"]["x"], gui_settings["pin"]["y"]
            r, g, blue = (math.floor(v + .5) for v in (32 + 208*x, 213 - 170*y, 225 - 160*x + 20*y))
            assert gui_settings["paint"]["rgb"] == (r << 16 | g << 8 | blue)
            assert observe(a, wash)["view"] == observe(b, chips)["view"] == gui_settings
            defaults = {"pin":{"x":.5,"y":.5}, "paint":{"rgb":16777215}}
            assert observe(b, chips, separate)["view"] == defaults
            assert revision() == baseline

            stroke(a, chips, (25, 25), (100, 60), cancel=True)
            cancelled = b.call("view.attach", **shared)
            assert cancelled["states"] == before["states"]
            assert cancelled["generation"] == before["generation"]
            assert observe(b, wash)["view"] == gui_settings and revision() == baseline
            a.call("frame.watch", space=s, enabled=True)
            stroke(a, chips, (25, 25), (100, 60))
            changed = b.call("view.attach", **shared)
            assert changed["generation"] > before["generation"]
            assert changed["states"]["needle"] == dict(type="pair.ink/probe", value=dict(x=.3125, y=.375))
            picked = (97 << 16) | (149 << 8) | 183
            assert changed["states"]["trial"] == dict(type="pair.ink/sample", value=dict(rgb=picked))
            try:
                b.call("view.update", **shared, generation=before["generation"],
                       states={"trial": before["states"]["trial"]})
            except ToolError as e:
                assert e.payload["err"] == "StaleView", e
            else:
                raise AssertionError("旧视图写入应被拒绝")
            confirmed = dict(pin=dict(x=.3125, y=.375), paint=dict(rgb=picked))
            assert observe(b, wash)["view"] == observe(a, chips)["view"] == confirmed
            assert observe(b, wash, separate)["view"] == defaults
            assert rgb(b) == initial and revision() == baseline

            deadline = time.monotonic() + 2
            while True:
                frames = a.call("frame.list", space=s)["frames"]
                rendered = [f for f in frames if f["desktop"] and f.get("editor") == chips and
                            f.get("surface") == "image/stage" and f["revision"] == baseline]
                if rendered:
                    snap = a.call("frame.get", space=s, frame=rendered[-1]["frame"], delivery={"encoding":"none"})
                    if any(t["key"] == "trial" and t["value"] == picked for t in snap["targets"]):
                        break
                assert time.monotonic() < deadline, frames
                time.sleep(.04)
            a.call("frame.watch", space=s, enabled=False)

            stroke(b, wash, (85, 225), (90, 225), apply=True, cancel=True)
            assert rgb(a) == initial and revision() == baseline
            stroke(b, wash, (85, 225), (90, 225), apply=True)
            assert rgb(a) == rgb(b, separate) == picked and revision() == baseline + 1
            a.call("undo", space=s)
            assert rgb(b) == initial and revision() == baseline + 2
            b.call("redo", space=s)
            assert rgb(a) == picked and revision() == baseline + 3
            assert observe(b, chips, separate)["view"] == defaults
            assert observe(a, chips)["view"] == confirmed
            saved = b.call("env.flush", space=s)
            assert saved["savedRevision"] == baseline + 3
    finally:
        process.wait(timeout=30)
    assert process.returncode == 0
    with Client(cmd, home=home, mode="isolated") as c:
        s = c.call("open", environment=env_name)["space"]
        assert c.call("observe", space=s, id=i)["value"] == dict(rgb=picked)
        assert c.call("env.status", space=s)["revision"] == baseline + 3
        fresh = dict(space=s, observer="reopen", viewId="clean")
        c.call("view.create", **fresh, id=i)
        assert observe(c, chips, fresh)["view"] == defaults
    report = dict(release=root.name, shared=shared, connections=before["connections"],
                  guiWashToChips=gui_settings, mcpChipsToWash=confirmed, otherView=defaults,
                  guiGeneration=before["generation"], mcpGeneration=changed["generation"],
                  desktopFrame=rendered[-1]["frame"], staleWrite="StaleView",
                  initialRGB=initial, finalRGB=picked,
                  selectionRevision=baseline, appliedRevision=baseline+1, undoRevision=baseline+2,
                  reopenedRevision=saved["savedRevision"])
    (proof / "pair.json").write_text(json.dumps(report, ensure_ascii=False, indent=2)+"\n")
    print(report)


with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as work:
    test(Path(work))
