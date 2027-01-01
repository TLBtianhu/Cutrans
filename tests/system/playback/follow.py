"""Check the actual desktop against two playback sources and a repeated clip.

Run with dev_task.py. Pass --desktop and --release to exercise an unfrozen
desktop and its adjacent headless program with the specified ABI 49 fixtures.
"""
import argparse
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import install_packages, prepare_services
from playback.playback import ROOT
sys.path.insert(0, str(ROOT / "tools"))
import disk
from freeze import app, binary, compiler, headless, release, save, sha, verify


def exercise(work, proof, desktop, base, packages):
    host = desktop.with_name(headless.name)
    sdk = base / "SDK"
    sys.path.insert(0, str(sdk))
    from client import Client

    home = work / "home"
    env = dict(os.environ, HOME=str(work), TMPDIR=str(work) + "/", CFFIXED_USER_HOME=str(work),
               CUTRANS_HOME=str(home), CUTRANS_RUNTIME=str(base / "Runtime" / compiler))
    os.environ["CUTRANS_SERVICES"] = str(packages)
    prepare_services(host, home, env=env)

    def connect(mode):
        c = Client(host, home=home, mode=mode)
        c.env.update(env)
        return c

    tone = work / "tone.cti"
    subprocess.run([sys.executable, "-B", sdk / "pack.py", ROOT / "tests/system/playback_tone", tone,
                    "--lib", sdk / "deps/ct.media"], env=env, cwd=work, check=True)
    with connect("isolated") as c:
        install_packages(c, packages, "ct.edit")
        c.call("install", path=str(tone))
        c.call("env.create", environment="cuts")
        space = c.call("open", environment="cuts")["space"]
        wave, other = [c.call("create", space=space, plugin="test.tone")["id"] for _ in range(2)]
        clips = [{"$id": "first", "source": wave, "start": 0, "speed": .5, "duration": 10},
                 {"$id": "second", "source": wave, "start": 10, "in": 2, "speed": 2, "duration": 90}]
        cut = c.call("create", space=space, plugin="ct.edit", values=dict(
            duration=100, tracks=[{"$id": "line", "name": "take", "clips": clips}]))["id"]
        c.call("env.flush", space=space)
    path = home / "Environments/cuts"
    before = disk.stamp(path)
    root = "/tracks/@line/clips/@second/source"
    steps = ["live:0.3", f"targets:{work}/ready", "live:4", "id:transport/follow", "live:0.3",
             f"targets:{work}/choices", f"snap:{proof}/candidates.png", "id:menu/follow/3", "live:0.7",
             f"targets:{work}/watch", f"snap:{proof}/read-only.png", "live:1.2", "id:transport/share",
             "resize:840x650", "id:transport/seek", "type:74.5", "key:enter", "live:0.7",
             f"snap:{proof}/shared.png", f"targets:{work}/shared", "live:2"]
    cmd = [desktop, "--studio", "--environment", "cuts", "--id", str(cut), "--silent",
           "--nanoui-light", f"--nanoui-snapshot={proof / 'follow.png'}", "--nanoui-script=" + ";".join(steps)]
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, cwd=work, env=env) as gui:
        def wait(name):
            deadline = time.monotonic() + 20
            target = work / name
            while not target.exists() or not target.stat().st_size:
                assert gui.poll() is None and time.monotonic() < deadline, name
                time.sleep(.01)
            return {item["id"]: item for item in json.loads(target.read_bytes())}

        try:
            wait("ready")
            with connect("attach") as c:
                space = c.call("open", environment="cuts")["space"]
                scope = dict(space=space, observer="stage-1", viewId="stage")
                c.call("view.attach", **scope)
                hit = c.call("nav.enter", **scope, id=cut, path=root, revision=3,
                             request=dict(position=dict(t=12.125, signal="audio")))
                assert hit["id"] == wave and hit["position"]["t"] == 6.25, hit
                for label, ident, t in (("unrelated", other, 0), ("local", wave, 130), ("cut", cut, 12.125)):
                    c.call("playback.start", space=space, id=ident, t=t, silent=True, session=label)
                choices = wait("choices")
                names = {key: row["label"] for key, row in choices.items() if key.startswith("menu/follow/")}
                assert names == {"menu/follow/2": "local", "menu/follow/3": "cut"}, names
                controls = wait("watch")
                assert "transport/share" in controls and "transport/pause" not in controls, controls.keys()
                source = c.call("playback.status", session="cut")
                position = c.call("view.attach", **scope)["position"]["t"]
                assert source["followers"] == source["viewers"] == 1, source
                assert abs(position - (2 + 2*(source["t"]-10))) < 1, (position, source)
                controls = wait("shared")
                for label in ("readOnly", "pause", "detach", "reset", "seek"):
                    button = controls["transport/" + label]
                    assert button["available"] and button["rect"]["w"] >= 40, button
                # An 840-point window must still leave room for the running
                # time between the reset button and the range controls.
                reset = controls["transport/reset"]["rect"]
                zoom = controls["transport/wider"]
                assert zoom["available"] and controls["transport/closer"]["available"]
                assert zoom["rect"]["x"] - (reset["x"] + reset["w"]) >= 94
                end = c.call("playback.stop", session="cut")
                assert end["followers"] == 0 and end["viewers"] == 1, end
                # Reusing a name must never give the previous subscriber
                # control over a different stream.
                c.call("playback.start", session="cut", space=space, id=cut, silent=True, t=18)
                # 74.5 s in the source is 46.25 s in the chosen occurrence.
                assert end["firstUpdateFrame"] is not None and math.isclose(
                    end["t"], 46.25 + (end["outputFrames"]-end["firstUpdateFrame"])/48000, abs_tol=1e-8), end
                for label in ("local", "unrelated", "cut"):
                    unused = c.call("playback.stop", session=label)
                    assert unused["viewers"] == 0 and unused["firstUpdateFrame"] is None, unused
            window = json.loads(gui.communicate(timeout=20)[0])
            assert gui.returncode == 0
        finally:
            if gui.poll() is None:
                gui.terminate()
                gui.wait(timeout=10)
    assert not window["message"] and window["depth"] == 1 and window["id"] == wave, window
    assert window["playbackRole"] == "local" and not window["playbackSession"], window
    assert math.isclose(window["time"], 2 + 2*(end["t"]-10), abs_tol=1e-8), (window, end)
    assert window["callbacks"] == end["callbacks"] and str(window["audio"]["checksum"]) == end["checksum"]
    # The initiating window pauses the entire preview. Its follower must
    # have the final device cursor and the old stream must disappear.
    steps2 = ["live:0.3", "id:transport/play", "live:0.7", "id:studio/newWindow", "live:0.6",
              "id:transport/pause", "live:0.5", f"targets:{work}/paused"]
    pause = [desktop, "--studio", "--environment", "cuts", "--id", str(wave), "--silent",
             "--nanoui-dark", f"--nanoui-snapshot={proof / 'owner-pause.png'}", "--nanoui-script=" + ";".join(steps2)]
    owner = json.loads(subprocess.check_output(pause, cwd=work, env=env, timeout=30))
    assert owner["playbackRole"] == "local" and owner["callbacks"] > 0 and not owner["message"], owner
    assert owner["time"] == owner["windowViews"][1]["time"] == owner["audio"]["output_frames"]/48000, owner
    stopped = {item["id"] for item in json.loads((work / "paused").read_bytes())}
    assert "transport/play" in stopped and "transport/follow" not in stopped
    assert window["revision"] == owner["revision"] == 3 and before == disk.stamp(path)
    report = dict(desktop=sha(desktop), sdk=base.name, gui=sha(packages / "ct.gui.cti"), choices=names, source=source["t"],
                  local=position, stopped=end["t"], final=window["time"], steps=steps, window=window,
                  device=end, ownerPaused=owner)
    save(proof / "follow.json", report)
    print("PASS chosen source, read-only following, mapped shared seek and stop", report["stopped"], report["final"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--desktop", type=Path)
    parser.add_argument("--release", type=Path, default=release)
    parser.add_argument("--plugins", type=Path, help="Temporary factory archive, including the GUI services")
    args = parser.parse_args()
    base = args.release.resolve()
    if base == release:
        verify()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        exercise(Path(tmp), Path(os.environ["CUTRANS_PROOF_DIR"]),
                 (args.desktop or base / app / binary).resolve(), base, (args.plugins or base / "Plugins").resolve())
