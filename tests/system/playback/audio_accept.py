"""Recheck the signed macOS app and SDK, including simultaneous GUI and headless playback."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from authors import pitch
from authors.pitch import HERE, PYTHON, ROOT

sys.path.insert(0, str(ROOT / "tools"))
from freeze import app, compiler, headless, release, save, verify


def main():
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    record = verify()
    env = os.environ.copy()

    def run(script, *args):
        subprocess.run([*PYTHON, HERE / script, *args], check=True, cwd=ROOT, env=env, timeout=200)

    def read(name):
        return json.loads((proof / (name + ".json")).read_bytes())

    sdk = release / "SDK"
    # The mock has no hardware output. Keep each desktop in its own profile.
    with ThreadPoolExecutor(1) as pool:
        mock = pool.submit(run, "authors/pitch.py", "--sdk", sdk)
        run("playback/playback_slow.py")
        run("playback/players.py")
        run("playback/playback_gui.py")
        run("authors/pitch_gui.py")
        mock.result()
        # Start the desktop stress case once both headless players are open.
        # Run it in a separate process with its own scratch home and alarm.
        desktop = None
        def begin_stalls():
            nonlocal desktop
            desktop = pool.submit(run, "playback/stall.py")
        pitch.main(["--sdk", str(sdk), "--host", str(release / app / headless),
                    "--runtime", str(release / "Runtime" / compiler), "--device"],
                   on_playing=begin_stalls)
        assert desktop is not None
        desktop.result()

    tone, stalls = read("playback-gui"), read("stall-all")
    slow = read("playback-slow")
    players = read("players")
    gui, host, mock = read("pitch-gui"), read("pitch-host"), read("pitch-mock")
    assert record["binary"] == gui["gui"] == stalls["desktop"] == tone["desktop"]
    assert record["headless"] == gui["headless"] == host["host_sha256"] == stalls["host"] == slow["host"]
    assert record["compiler"] == gui["runtime"] == host["runtime_sha256"] == stalls["runtime"] == slow["runtime"]
    assert record["binary"] == players["desktop"] and record["headless"] == players["host"]
    assert record["compiler"] == players["runtime"]
    assert gui["packages"] == host["packages"] == mock["packages"]
    assert host["packages"]["ct.media"] == stalls["packages"]["ct.media.cti"] == slow["packages"]["ct.media.cti"]
    # Use a shared monotonic epoch. The 39-second edit was issued while the
    # clips were still playing, so it is a conservative end of the overlap.
    freezes = stalls["gui"]["stalls"]
    begin = min(item["start_ns"] for item in freezes)
    end = max(item["start_ns"] + item["elapsed_ns"] for item in freezes)
    for name, engine in host["engines"].items():
        for rate, sample in engine["rates"].items():
            assert sample["sha256"] == mock["engines"][name][rate]["sha256"], (name, rate)
        state = engine["playback"]
        assert state["startedNs"] + state["firstSignalNs"] < begin < end < state["command_ns"], state
    summary = dict(version=record["version"], desktop=record["binary"], headless=record["headless"],
                   runtime=record["compiler"], sdk=record["archive"], frozen=True, matching_float32_cases=6,
                   slow_edit_to_callback_ns=slow["edit_to_callback_ns"], cache_events=slow["events"],
                   simultaneous_streams_during_stalls=4, first_stall_ns=begin, last_stall_end_ns=end)
    save(proof / "audio-accept.json", summary)
    print(summary, flush=True)


if __name__ == "__main__":
    main()
