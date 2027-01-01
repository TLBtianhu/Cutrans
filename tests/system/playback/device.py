"""Real CoreAudio, GUI and MCP revision checks in a frozen bundle.

The only synthetic source is the local generated tone. No separate editor,
kernel or model checkout is needed. Run under tools/dev_task.py run.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services
from playback.audio_meter import check_device, check_pcm, live_revision, now_ns, wait_frames, wait_update
from playback.playback import HERE, ROOT, fixture
from playback.stall import FS, render
from freeze import app, compiler, headless, release, save, verify


def run(name):
    subprocess.run([sys.executable, "-B", HERE / "playback" / f"{name}.py"], check=True, cwd=ROOT, timeout=180)


def read(name):
    return json.loads((Path(os.environ["CUTRANS_PROOF_DIR"]) / f"{name}.json").read_bytes())


def parallel_audio(work):
    sdk = release / "SDK"
    sys.path.insert(0, str(sdk))
    from client import Client
    env = dict(os.environ, HOME=str(work), TMPDIR=str(work)+"/", CFFIXED_USER_HOME=str(work),
               CUTRANS_HOME=str(work / "profile"), CUTRANS_RUNTIME=str(release / "Runtime" / compiler))
    packages = fixture(work, env, sdk)
    prepare_services(release / app / headless, env['CUTRANS_HOME'], env=env)
    client = Client(release / app / headless, home=env["CUTRANS_HOME"], mode="isolated")
    client.env.update(env)
    with client as c:
        for archive in packages:
            c.call("install", path=str(archive))
        space = c.call("blank")["space"]
        target, reference = [c.call("create", plugin="test.tone", space=space)["id"] for _ in range(2)]
        streams = {c.call("playback.start", space=space, id=target, silent=True, t=t)["session"]: round(t*FS)
                   for t in (0.0, 1.375)}
        for name in streams:
            check_device(wait_frames(c, name, FS//5))
        run("stall")
        # Independent clock. Both streams must have covered the complete GUI
        # stalls before receiving a revision on their own isolated connection.
        sent = now_ns()
        c.call("patch", space=space, id=target, revision=2,
               patches=[dict(op="replace", path="/gain", value=.04)])
        for name in streams:
            wait_update(c, name, sent)
        time.sleep(.1)
        stopped = {name: c.call("playback.stop", session=name) for name in streams}
        pauses = read("stall-all")["gui"]["stalls"]
        begin = min(p["start_ns"] for p in pauses)
        end = max(p["start_ns"] + p["elapsed_ns"] for p in pauses)
        # Render in smaller windows than the long recording to check that
        # read-ahead and transition playback never changed output timing.
        def raw(item, first, n):
            step = 4*FS
            return b"".join(render(c, space, item, first+i, min(n-i, step)) for i in range(0, n, step))
        for name, offset in streams.items():
            state = stopped[name]
            check_device(state)
            assert state["switches"] == 1 and state["skippedUpdates"] == 0, state
            assert state["startedNs"] + state["firstSignalNs"] < begin < end < sent, state
            n, cut = state["outputFrames"], state["firstUpdateFrame"]
            assert 0 < cut < n and cut/FS > (end-begin)/1e9
            mix = live_revision(raw(reference, offset, cut+256), raw(target, offset+cut, n-cut), state)
            state["reference_checksum"] = check_pcm(state["checksum"], n, mix)
            state["edit_to_callback_ns"] = state["startedNs"] + state["firstUpdateNs"] - sent
            assert state["edit_to_callback_ns"] > 0
        return stopped


def main():
    record = verify()
    for test in ("playback_slow", "players", "playback_gui"):
        run(test)
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        extra = parallel_audio(Path(tmp))
    tone, stalls = read("playback-gui"), read("stall-all")
    slow, players = read("playback-slow"), read("players")
    assert record["binary"] == players["desktop"] == stalls["desktop"] == tone["desktop"]
    assert record["headless"] == players["host"] == stalls["host"] == slow["host"]
    assert record["compiler"] == players["runtime"] == stalls["runtime"] == slow["runtime"]
    assert slow["packages"]["ct.media.cti"] == stalls["packages"]["ct.media.cti"]
    assert tone["edit"]["audio"]["first_blend_frames"] == 256
    gui, mcp = stalls["gui"], stalls["mcp"]
    states = [*extra.values(), gui["stage"], gui["attached"], mcp["edit"], mcp["seek"]]
    for state in states:
        check_device(state)
        assert state["checksum"] == state["reference_checksum"]
        assert state["firstBlendFrames"] == (0 if state is mcp["seek"] else 256)
    summary = dict(version=record["version"], desktop=record["binary"], headless=record["headless"],
                   runtime=record["compiler"], sdk=record["archive"], frozen=True, checked_device_streams=len(states),
                   slow_edit_to_callback_ns=slow["edit_to_callback_ns"], cache_events=slow["events"],
                   simultaneous_streams_during_stalls=2+len(extra), extra=extra, device="silent",
                   consumed_frames=sum(s["outputFrames"] for s in states),
                   callbacks=sum(s["callbacks"] for s in states), missing_frames=sum(s["missingFrames"] for s in states))
    save(Path(os.environ["CUTRANS_PROOF_DIR"]) / "audio34.json", summary)
    print(summary, flush=True)


if __name__ == "__main__":
    main()
