"""Verify exact content intervals on the signed desktop and two attached MCP peers.

Run in tools/dev_task.py. The first desktop starts immediately after the idle
gap. No playback or offline rendering is used to prime it. The ordinary 0.3 s
play/pause test remains separate in device_reuse.py.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from playback import monitoring as m
from playback.audio_meter import desktop_audio, now_ns, wait_frames
from service_fixture import install_packages
from freeze import save, sha

RATE = m.RATE


def progress(row):
    assert row["silent"] and row["rate"] == RATE and "error" not in row, row
    assert row["consumedFrames"] == row["outputFrames"] - row["missingFrames"], row
    phase = row["phase"]
    assert row["playing"] == (phase in ("preparing", "playing")), row
    assert row["preparing"] == (phase == "preparing"), row
    if phase == "preparing":
        wait = ("firstBlock" if row["firstBlockNs"] is None else
                "device" if row["deviceAttachedNs"] is None else "firstCallback")
        assert row["waitingFor"] == wait and row["consumedFrames"] == 0, row
    else:
        assert row["waitingFor"] is None, row
    assert (row["completedNs"] is not None) == (phase == "completed"), row


def samples(row, first, length, keys="ab", *, cancelled=False):
    """Reference comes from the original integer samples, including both lanes."""
    n = row["consumedFrames"]
    assert row["lengthFrames"] == length and n == row["outputFrames"] > 0, row
    assert row["missingFrames"] == row["maxGapFrames"] == row["underruns"] == 0, row
    assert row["callbacks"] > 0 and row["firstBlockNs"] <= row["deviceAttachedNs"] <= row["firstCallbackNs"], row
    if cancelled:
        assert (length is None or n < length) and row["completedNs"] is None, row
        assert row["stoppedNs"] >= row["firstCallbackNs"], row
    else:
        assert n == length and row["completedNs"] >= row["firstCallbackNs"], row
        assert row["queuedFrames"] == 0 and row["stoppedNs"] is None, row
    if keys:
        assert row["peak"] > 0 and row["firstSignalNs"] == row["firstCallbackNs"], row
    else:
        assert row["peak"] == 0 and row["firstSignalNs"] is None, row
    expected = m.stereo_checksum(m.expected(keys, first, n))
    assert int(row["checksum"]) == expected, (row, expected)
    if "phase" in row:
        progress(row)
        assert row["phase"] == ("stopped" if cancelled else "completed"), row
        assert row["t"] == row["position"] == (first + n) / RATE, row
    else:
        assert row["contentFrame"] == first + n, row
    return dict(row, referenceChecksum=str(expected))


def desktop(gui, settings, connect, report, proof, label, first, length, typed=None, cancel=None):
    from automation import Pause

    work = settings["cwd"]
    narrow = label == "frames"
    steps = ["resize:840x650"] if narrow else []
    if first:
        steps += ["id:transport/seek", f"type:{first / RATE}", "key:enter"]
    if typed:
        steps += ["id:transport/length", "chord:cmd+a", "type:" + typed]
    steps.append("id:transport/audition")
    if cancel:
        gate = Pause(work)
        steps.append(gate.step)
        if cancel == "gui":
            steps.append("id:transport/pause")
    steps += ["live:0.4" if cancel else "live:2", f"targets:{work / label}"]
    shot = (work if cancel else proof) / f"audition-{label}.png"
    cut = report["ids"]["cut"]
    args = [gui, "--studio", "--silent", "--environment", m.ENV, "--id", str(cut),
            "--nanoui-light" if narrow else "--nanoui-dark",
            "--nanoui-script=" + ";".join(steps), f"--nanoui-snapshot={shot}"]
    trial = report["desktop"][label] = dict(steps=[s for s in steps if not s.startswith(("sync:", "targets:"))])
    launch = now_ns()
    with subprocess.Popen(args, stdout=subprocess.PIPE, **settings) as proc:
        try:
            if cancel:
                gate.wait(proc)
                with connect() as c:
                    stream, = c.call("playback.list")["sessions"]
                    progress(stream)
                    assert stream["id"] == cut and stream["lengthFrames"] == length and stream["preview"], stream
                    active = wait_frames(c, stream["session"], 2048)
                    progress(active)
                    assert active["phase"] == "playing", active
                    trial["observed"] = active
                    if cancel == "mcp":
                        trial["stopped"] = samples(c.call("playback.stop", session=stream["session"]),
                                                   first, length, cancelled=True)
                gate.resume()
            result = json.loads(proc.communicate(timeout=30)[0])
            assert proc.returncode == 0
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
    audio = desktop_audio(result["audio"])
    device = result["device"]
    trial.update(device=device, audio=audio, time=result["time"], launchNs=launch)
    assert result["id"] == cut and not result["message"] and not result["playbackSession"], result
    assert result["revision"] == report["revision"] and device["streams"] == 0, result
    assert device["generation"] == audio["deviceGeneration"] and device["callbacks"] >= audio["callbacks"]
    assert device["requestedNs"] + device["startedNs"] <= audio["startedNs"] + audio["deviceAttachedNs"]
    assert device["requestedNs"] + device["firstCallbackNs"] <= audio["startedNs"] + audio["firstCallbackNs"]
    trial["audio"] = samples(audio, first, length, cancelled=bool(cancel))
    assert result["time"] == audio["contentFrame"] / RATE, result
    trial["launchToSignalNs"] = audio["startedNs"] + audio["firstSignalNs"] - launch
    targets = {t["id"]: t for t in json.loads((work / label).read_bytes())}
    for key in ("play", "seek", "length", "audition"):
        assert targets["transport/" + key]["available"], targets.keys()
    if not cancel:
        trial.update(screenshot=shot.name, sha256=sha(shot))
    else:
        assert trial["observed"]["startedNs"] == audio["startedNs"]
        assert trial["observed"]["consumedFrames"] <= audio["consumedFrames"]
        if cancel == "mcp":
            for key in ("startedNs", "stoppedNs", "outputFrames", "consumedFrames", "callbacks", "checksum"):
                assert str(audio[key]) == str(trial["stopped"][key]), trial


def mcp(a, b, space, ids, report):
    from client import ToolError

    target = dict(space=space, id=ids["mix"], silent=True)
    rejected = report["rejected"] = []
    for length in (0, -1, 1.5, True, "14400", None, 2147483648):
        try:
            a.call("playback.start", **target, lengthFrames=length)
        except ToolError as err:
            rejected.append(dict(length=length, error=err.payload["err"]))
        else:
            raise AssertionError(("invalid length accepted", length))
    empty = b.call("playback.list")
    assert not empty["sessions"] and empty["device"]["creates"] == 0, empty

    # No status queries or stop requests until the last subscriber has
    # detached and the entire device's idle timeout has elapsed.
    start = a.call("playback.start", **target, t=1.25, lengthFrames=14400)
    progress(start)
    time.sleep(empty["device"]["idleNs"] / 1e9 + 1)
    idle = b.call("playback.list")
    device = report["automatic"] = idle["device"]
    assert device["streams"] == 0 and device["state"] == "closed", idle
    assert device["creates"] == device["starts"] == device["closes"] == 1, device
    row, = idle["sessions"]
    samples(row, 60000, 14400)
    assert device["requestedNs"] + device["closedNs"] >= row["startedNs"] + row["completedNs"] + device["idleNs"]
    stopped = b.call("playback.stop", session=start["session"])
    for key in ("completedNs", "checksum", "consumedFrames", "callbacks"):
        assert stopped[key] == row[key]
    report["unpolled"] = samples(stopped, 60000, 14400)
    for label, first, length, keys in (("single", 613, 1, "ab"), ("tail", 1017, 3073, "ab"),
                                       ("silence", -13, 14400, "")):
        source = target if keys else dict(target, id=ids["empty"])
        start = a.call("playback.start", **source, t=first / RATE, lengthFrames=length, waitReady=False)
        progress(start)
        session = start["session"]
        samples(wait_frames(b, session, length), first, length, keys)
        report[label] = samples(a.call("playback.stop", session=session), first, length, keys)

    # A fixed-length solo can be cancelled without moving another observer
    # or the continuous work stream, all on the same output generation.
    a.call("playback.start", **target, session="work")
    for client, name, key, first, length in ((a, "left", "a", 613, RATE * 6), (b, "right", "b", RATE, RATE)):
        source = m.named(space, ids, "mix", name)
        client.call("view.create", **m.scope(source), id=source["id"])
        client.call("view", **source, settings=dict(monitor=m.listening(solo=key)))
        client.call("playback.start", **source, silent=True, t=first / RATE, lengthFrames=length, session=name)
    try:
        b.call("playback.seek", session="left", t=3)
    except ToolError as err:
        assert err.payload["err"] == "FixedPlaybackRange", err
    else:
        raise AssertionError("moved a fixed-length stream")
    wait_frames(a, "right", 2048)
    shared = a.call("playback.list")
    assert shared["device"]["streams"] == len(shared["sessions"]) == 3, shared
    before = {r["session"]: r["consumedFrames"] for r in shared["sessions"]}
    report["left"] = samples(b.call("playback.stop", session="left"), 613, RATE * 6, "a", cancelled=True)
    wait_frames(a, "right", RATE)
    report["right"] = samples(a.call("playback.stop", session="right"), RATE, RATE, "b")
    report["work"] = samples(b.call("playback.stop", session="work"), 0, None, cancelled=True)
    for key in ("left", "right", "work"):
        assert report[key]["deviceGeneration"] == shared["device"]["generation"]
        assert report[key]["revision"] == report["revision"]
    assert all(report[key]["consumedFrames"] > before[key] for key in ("right", "work"))
    final = a.call("playback.list")
    assert not final["sessions"] and not final["device"]["streams"], final
    assert a.call("state", space=space)["revision"] == report["revision"]


def run(base, work, idle):
    sys.path.insert(0, str(base / "SDK"))
    from client import Client, install_services

    app, = base.glob("*.app")
    gui, host, runtime = app / m.binary, app / m.headless, base / "Runtime" / m.compiler
    frozen = json.loads((base / "frozen.json").read_bytes())
    assert sha(gui) == frozen["binary"] and sha(host) == frozen["headless"]
    assert sha(runtime) == frozen["compiler"] and sha(base / "SDK/client.py") == frozen["sdk"]["client.py"]
    assert sha(base / "SDK/automation.py") == frozen["sdk"]["automation.py"]
    subprocess.run(["codesign", "--verify", "--deep", "--strict", app], check=True)
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    report = dict(version=frozen["version"], host=sha(host), gui=sha(gui), runtime=sha(runtime),
                  sdk=frozen["archive"], script=sha(Path(__file__)), desktop={}, idleSeconds=idle, passed=False)
    home, plugins = work / "home", base / "Plugins"
    env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/",
               CUTRANS_HOME=str(home), CUTRANS_RUNTIME=str(runtime), CUTRANS_PROVIDERS="{}")
    settings = dict(cwd=work, env=env)
    launch = dict(exe=host, settings=settings)
    services = install_services(host, home, plugins, env=env, services=["mcp", "gui", "encode.wav"])

    def connect():
        client = Client(host, mode="attach")
        client.env.update(env)
        return client

    with m.Peer(launch, "serve") as owner:
        packages = install_packages(owner, plugins, "ct.decode.audio", "ct.rack", "ct.tracks", "ct.mixer.faders", "ct.edit")
        report["packages"] = {name: sha(plugins / (name + ".cti")) for name in sorted(packages | set(services))}
        space, ids = m.fixture(owner, work)
        tracks = [dict(clips=[dict(source=ids["mix"], duration=12)])]
        ids["cut"] = owner.call("create", space=space, plugin="ct.edit", values=dict(duration=12, tracks=tracks))["id"]
        ids["empty"] = owner.call("create", space=space, plugin="ct.decode.audio")["id"]
        assert not owner.call("env.flush", space=space)["pending"]
        assert owner.call("playback.list")["device"]["creates"] == 0
        report.update(ids=ids, revision=owner.call("state", space=space)["revision"],
                      inputs=[sha(work / name) for name in ("a.wav", "b.wav")])
    folder = home / "Environments" / m.ENV
    before = m.disk.stamp(folder)
    try:
        print(f"Idle for {idle} s before first desktop audition", flush=True)
        start = now_ns()
        time.sleep(idle)
        report["gapNs"] = now_ns() - start
        desktop(gui, settings, connect, report, proof, "default", 0, 14400)
        desktop(gui, settings, connect, report, proof, "frames", 60000, 3073, "3073f")
        for mode in ("gui", "mcp"):
            desktop(gui, settings, connect, report, proof, "cancel-" + mode, RATE, 294000, "6.125", mode)
        with m.Peer(launch, "serve") as owner:
            space = owner.call("open", environment=m.ENV)["space"]
            with connect() as a, connect() as b:
                mcp(a, b, space, ids, report)
        assert m.disk.stamp(folder) == before
        report["passed"] = True
    finally:
        save(proof / "audition.json", report)
    print("PASS", report["version"], "14,400 frames desktop and MCP", proof / "audition.json")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, default=m.release)
    parser.add_argument("--idle-seconds", type=int, default=0)
    args = parser.parse_args()
    if args.idle_seconds < 0 or not __debug__:
        parser.error("Use a nonnegative idle gap and enable assertions")
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        run(args.release.resolve(strict=True), Path(tmp), args.idle_seconds)
