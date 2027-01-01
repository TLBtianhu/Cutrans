"""Resize a populated stage and exercise its controls through stable IDs."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools"))
from freeze import app, binary, compiler, headless, kit, release, save, sha, verify


def check(work, desktop, sdk, runtime):
    sys.path.insert(0, str(sdk))
    from client import Client

    proof = Path(os.environ["CUTRANS_PROOF_DIR"]) / "narrow"
    proof.mkdir(exist_ok=True)
    home = work / "home"
    env = dict(os.environ, HOME=str(work), TMPDIR=str(work) + "/", CFFIXED_USER_HOME=str(work),
               CUTRANS_HOME=str(home), CUTRANS_RUNTIME=str(runtime))
    plugin = "cove.sunset"
    package = work / (plugin + ".cti")
    subprocess.run([sys.executable, "-B", sdk / "pack.py", ROOT / "examples/compositions/sunset", package],
                   cwd=work, env=env, check=True, stdout=subprocess.DEVNULL)
    sys.path.insert(0, str(ROOT / "tests/system"))
    from service_fixture import prepare_services
    prepare_services(desktop.with_name(headless.name), home, env=env)
    client = Client(desktop.with_name(headless.name), home=home, mode="isolated")
    client.env.update(env)
    with client as c:
        c.call("install", path=str(package))
        c.call("env.create", environment="海岸")
        space = c.call("open", environment="海岸")["space"]
        for _ in range(2):
            c.call("create", space=space, plugin=plugin, title="暮湾")

    report = dict(desktop=sha(desktop), cases={})
    minimums = {"transport/play": (40, 30), "transport/reset": (40, 30), "transport/seek": (40, 18),
                "composition/rename": (65, 30), "composition/delete": (75, 30)}

    def stage(w, h, script, revision, *, dark=False, keep=False):
        size = f"{w}x{h}"
        out = (proof if keep else work) / (size + ".png")
        targets = work / "targets.json"
        # The previous frame must already have a full-size texture.
        steps = f"resize:{size};id:composition/2;{script};targets:{targets}"
        cmd = [desktop, "--studio", "--silent", "--environment", "海岸", "--id", "1",
               "--nanoui-dark" if dark else "--nanoui-light", f"--nanoui-snapshot={out}",
               f"--nanoui-script={steps}"]
        result = json.loads(subprocess.check_output(cmd, cwd=work, env=env, timeout=60))
        assert result["id"] == 2 and result["revision"] == revision and not result["message"], result
        entries = json.loads(targets.read_bytes())
        items = {e["id"]: e for e in entries}
        assert len(items) == len(entries), entries
        for op in ("undo", "redo"):
            assert items["studio/" + op]["label"] == items["inspector/" + op]["label"]
        rects = {}
        for key, (min_w, min_h) in minimums.items():
            r = items[key]["rect"]
            assert items[key]["available"] and r["w"] >= min_w and r["h"] >= min_h, items[key]
            assert 0 <= r["x"] and r["x"] + r["w"] <= w, r
            assert h - 55 <= r["y"] and r["y"] + r["h"] <= h, r
            rects[key] = r
        report["cases"][size] = dict(steps=script, revision=revision, time=result["time"], rects=rects)
        return result["time"]

    stage(840, 800, "click:暮紫", 3, dark=True, keep=True)
    stage(940, 680, "click:珊瑚", 4, keep=True)
    # History is session-local. Make an edit before targeting the two toolbars.
    stage(840, 600, "click:暮紫;id:studio/undo;id:inspector/redo;id:inspector/undo;id:studio/redo",
          9, keep=True)
    assert stage(841, 600, "id:transport/seek;type:2.5;key:enter", 9) == 2.5
    assert stage(1000, 600, "id:transport/play;live:0.2;id:transport/pause", 9) > 0
    assert stage(1280, 800, "id:stage/next;id:stage/previous;id:stage/aspect;"
                 "id:transport/seek;type:3;key:enter;id:transport/reset", 9) == 0
    save(proof / "narrow.json", report)
    print("PASS narrow stage, transport, undo and redo", list(report["cases"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("desktop", type=Path, nargs="?", default=release / app / binary)
    desktop = parser.parse_args().desktop.resolve()
    frozen = desktop.is_relative_to(release)
    if frozen:
        verify()
    sdk = release / "SDK" if frozen else kit
    runtime = release / "Runtime" / compiler if frozen else Path(os.environ["CUTRANS_RUNTIME"]).resolve()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        check(Path(tmp), desktop, sdk, runtime)
    if frozen:
        verify()


if __name__ == "__main__":
    main()
