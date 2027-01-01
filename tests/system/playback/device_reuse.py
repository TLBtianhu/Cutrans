"""Measure signed desktop starts, shared output and controlled playback load.

Run inside tools/dev_task.py. Use --release with the frozen app's own SDK
and packages. --baseline labels a historical per-stream device build for
the same signal and timing trials. Every output is muted after metering.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import traceback

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from playback import monitoring as m
from playback.audio_meter import check_device, check_startup, desktop_audio, now_ns, wait_frames
from service_fixture import install_packages
from freeze import banner, save, sha

RATE = m.RATE
NS = 1_000_000_000


def samples(stream, first, keys="ab"):
    """Each active channel carries a known signal from the first callback."""
    n = stream["outputFrames"]
    assert n > RATE // 20 and stream["peak"] > 0 and stream["callbacks"] > 0, stream
    assert stream["firstBlockNs"] <= stream["firstCallbackNs"] == stream["firstSignalNs"] <= stream["stoppedNs"]
    assert stream["underruns"] == stream["missingFrames"] == stream["maxGapFrames"] == 0, stream
    checksum = m.stereo_checksum(m.expected(keys, first, n))
    assert checksum and int(stream["checksum"]) == checksum, (stream, checksum)
    return str(checksum)


def desktop(args, launch, report, save_report):
    """Keep short and long windows separate, including stops before any pull."""
    from performance.desktop_actions import background

    trials = report["desktopTrials"] = []
    for index, seconds in enumerate([.3, .9] * args.rounds + [.3]):
        # The first short and long trials each follow a measured idle gap.
        # The final short one reuses a process which has just played 0.9 s.
        replay = index == 2 * args.rounds
        if index < 2:
            print("Idle interval", time.time(), "UTC", time.strftime("%H:%M:%S", time.gmtime()), flush=True)
        start = now_ns()
        if index < 2:
            time.sleep(args.idle_seconds)
        row = dict(liveSeconds=seconds, sameProcess=replay, gapNs=now_ns() - start, background=background())
        if replay:
            # Reset retains keyboard focus, so use the actual play/pause controls.
            steps = ("chord:space;live:0.9;chord:space;id:transport/reset;"
                     f"id:transport/play;live:{seconds};id:transport/pause")
        else:
            steps = f"chord:space;live:{seconds};chord:space"
        command = [launch["exe"].with_name("cutrans"), "--studio", "--silent", "--environment", m.ENV,
                   "--id", str(report["ids"]["cut"]), "--nanoui-dark",
                   f"--nanoui-snapshot={launch['settings']['cwd'] / 'start.png'}", "--nanoui-script=" + steps]
        result = json.loads(subprocess.check_output(command, timeout=40, **launch["settings"]))
        row.update({k: result[k] for k in ("callbacks", "underruns", "time", "revision", "message", "audio")})
        trials.append(row)
        if not args.baseline:
            row["device"] = result["device"]
        stream = desktop_audio(row["audio"])
        print("Desktop", index, seconds, "callback ns", stream["firstCallbackNs"],
              "signal ns", stream["firstSignalNs"], "stopped ns", stream["stoppedNs"], flush=True)
        try:
            assert result["id"] == report["ids"]["cut"] and not row["message"]
            assert row["revision"] == report["revision"] and not row["underruns"]
            assert row["callbacks"] == stream["callbacks"] > 0 and .05 < row["time"] < 1.5
            assert round(row["time"] * RATE) == stream["contentFrame"] == stream["outputFrames"]
            row["referenceChecksum"] = samples(stream, 0)
            if not args.baseline:
                check_startup(row["device"], stream)
                assert row["device"]["starts"] == row["device"]["creates"] == 1
                assert not replay or stream["deviceReused"]
        except AssertionError:
            traceback.print_exc()
            report["failures"].append(f"desktop/{index}")
        save_report()


def stop(c, name, first, *, keys="ab", error=None):
    stream = c.call("playback.stop", session=name)
    assert not stream["playing"] and stream.get("error") == error, stream
    check_device(stream)
    assert stream["rate"] == RATE and stream["t"] == (first + stream["outputFrames"]) / RATE, stream
    stream["referenceChecksum"] = samples(stream, first, keys)
    return stream


def closed(c, generation):
    until = now_ns() + 3 * NS
    while True:
        state = c.call("playback.list")
        d = state["device"]
        assert not state["sessions"] and d["generation"] == generation and d["streams"] == 0, state
        if d["state"] == "closed":
            assert d["creates"] == d["starts"] == d["closes"] == generation, d
            assert d["closedNs"] >= d["startedNs"] and not d["error"], d
            time.sleep(.12)
            after = c.call("runtime.resources")["device"]
            assert after["callbacks"] == d["callbacks"] and after["state"] == "closed", after
            return d
        assert now_ns() < until, d
        time.sleep(.02)


def lifecycle(c, other, pid, space, report, baseline):
    from client import ToolError
    from performance.desktop_actions import memory

    session = report["lifecycle"] = {}
    target = dict(space=space, id=report["ids"]["mix"])
    initial = c.call("playback.list")
    assert not initial["sessions"]
    if not baseline:
        d = session["initial"] = initial["device"]
        assert d["state"] == "closed" and d["generation"] == d["streams"] == d["creates"] == 0

    def play(label):
        first = m.FIRST
        before = now_ns()
        start = c.call("playback.start", session="repeat", **target, t=first / RATE, silent=True)
        response = now_ns()
        assert before <= start["startedNs"] <= response
        wait_frames(other, "repeat", RATE * 3 // 10)
        stream = session[label] = stop(other, "repeat", first)
        stream["startRoundTripNs"] = response - before
        if not baseline:
            d = stream["device"] = c.call("playback.list")["device"]
            check_startup(d, stream)
            assert stream["deviceReused"] == label.startswith("replay"), stream
            assert d["streams"] == 0 and d["state"] == "running", d
        return stream

    play("cold")
    for i in range(3):
        play(f"replay-{i}")

    # Two private monitor mixes and an ordinary output. The first two are
    # on different connections and begin at different content positions.
    origins = dict(left=613, right=RATE, work=2 * RATE)
    for name, conn in (("left", c), ("right", other), ("work", other)):
        source = target
        if name != "work":
            source = m.named(space, report["ids"], "mix", name)
            conn.call("view.create", **m.scope(source), id=source["id"])
            conn.call("view", **source, settings={"monitor": m.listening(solo="a" if name == "left" else "b")})
        conn.call("playback.start", session=name, **source, t=origins[name] / RATE, silent=True)
    wait_frames(c, "work", RATE // 3)
    before = c.call("playback.list")
    streams = {s["session"]: s for s in before["sessions"]}
    assert streams.keys() == origins.keys()
    if not baseline:
        d = session["shared"] = before["device"]
        assert d["generation"] == d["creates"] == d["starts"] == 1 and d["streams"] == 3, d
        assert all(s["deviceReused"] and s["deviceGeneration"] == 1 for s in streams.values())
        result = other.call("runtime.trim")
        session["activeTrimRequested"] = result["deviceTrimRequested"]
        assert not result["deviceTrimRequested"] and result["device"]["streams"] == 3
    c.call("view.close", space=space, observer="left", viewId="mix")
    failed = other.call("playback.status", session="left")
    assert not failed["playing"] and failed["error"] == "MissingView", failed
    if not baseline:
        session["afterFailure"] = other.call("runtime.resources")["device"]
        assert session["afterFailure"]["streams"] == 2
    wait_frames(c, "work", streams["work"]["outputFrames"] + RATE // 4)
    left = session["left"] = stop(other, "left", origins["left"], keys="a", error="MissingView")
    assert all(failed[k] == left[k] for k in ("checksum", "outputFrames", "callbacks", "stoppedNs"))
    try:
        c.call("playback.stop", session="left")
    except ToolError as err:
        assert err.payload["err"] == "MissingPlayback", err
    else:
        raise AssertionError("stopped stream still available")
    right = session["right"] = stop(c, "right", origins["right"], keys="b")
    assert right["outputFrames"] > streams["right"]["outputFrames"]
    remaining = c.call("playback.list")
    if not baseline:
        session["remaining"] = remaining["device"]
        assert remaining["device"]["streams"] == 1
    last, = remaining["sessions"]
    assert last["session"] == "work"
    wait_frames(other, "work", last["outputFrames"] + RATE // 4)
    work = session["work"] = stop(c, "work", origins["work"])
    assert work["outputFrames"] > last["outputFrames"]

    # No requests in the measured interval. Compare the process while it
    # retains the device and after it has released the device on its own.
    idle = 5 * NS
    if not baseline:
        d = session["holding"] = c.call("playback.list")["device"]
        for stream in (left, right, work):
            check_startup(d, stream)
        idle = d["idleNs"]
        assert idle == 5 * NS and d["streams"] == d["closes"] == 0 and d["state"] == "running", d
    for label in ("retained", "released"):
        start, usage = now_ns(), memory(pid)
        time.sleep(.3)
        end = memory(pid)
        session[label] = dict(durationNs=now_ns() - start, cpuNs=end["cpuNs"] - usage["cpuNs"],
                              rss=end["rss"], charge=end["charge"])
        if label == "retained":
            if not baseline:
                session[label]["idleCallbacks"] = c.call("playback.list")["device"]["callbacks"] - d["callbacks"]
                assert session[label]["idleCallbacks"] > 0
            time.sleep(idle / NS)
            if not baseline:
                shut = session["automatic"] = closed(c, 1)
                elapsed = shut["requestedNs"] + shut["closedNs"] - work["startedNs"] - work["stoppedNs"]
                session["releaseDelayNs"] = elapsed
                assert elapsed >= idle, (shut, work)
    wake = play("wake")
    if not baseline:
        assert wake["device"]["generation"] == 2
        assert other.call("runtime.trim")["deviceTrimRequested"]
        session["trim"] = closed(c, 2)
        assert not c.call("runtime.trim")["deviceTrimRequested"]
        assert play("afterTrim")["device"]["generation"] == 3
        assert other.call("runtime.trim")["deviceTrimRequested"]
        session["last"] = closed(c, 3)
    assert not c.call("playback.list")["sessions"]
    print("Same process, signal ns", [s["firstSignalNs"] for s in session.values()
                                      if isinstance(s, dict) and "firstSignalNs" in s], flush=True)


def draw(c, view, frame):
    request = dict(m.REQUEST, signal="image", width=1280, height=720, t=frame / RATE)
    result = c.call("observe", **view, request=request, delivery=dict(encoding="none"))
    assert result.get("frame") and result["width"] == 1280 and result["height"] == 720, result.keys()
    c.call("frame.release", space=view["space"], frame=result["frame"])


def loads(args, clients, space, work, report, save_report):
    c, *renderers = clients
    view = dict(space=space, id=report["ids"]["video"])
    for conn in renderers:
        draw(conn, view, 0)
    if args.case == "setup":
        return
    rows = report["loads"] = []
    source = Path(__file__).with_name("stall.c")
    report["loadSettings"] = dict(frameSize=[1280, 720], compiler="clang -O2 -c", sourceHash=sha(source),
                                  durationNs=NS, rate=RATE)

    def worker(index, end, compile_source):
        start = now_ns()
        n = 0
        while now_ns() < end:
            if compile_source:
                path = work / f"probe-{index}.o"
                subprocess.run(["/usr/bin/clang", "-O2", "-c", source, "-o", path], check=True,
                               timeout=15, cwd=work, env=clients[0].env)
                assert path.stat().st_size
            else:
                # Each connection requests distinct times, also across rounds.
                draw(renderers[index], view, (2 * n + index + 1) * args.rounds + i)
            n += 1
        return dict(startedNs=start, finishedNs=now_ns(), count=n)

    # Vary only one source of pressure at a time, reversing the order on
    # alternate passes. Each window begins after all outputs have started.
    cases = [(1, 0, 0), (3, 0, 0), (1, 2, 0), (1, 0, 4)]
    for i in range(args.rounds):
        for count, renders, compilers in (cases if i % 2 == 0 else reversed(cases)):
            row = dict(round=i, audio=count, renderers=renders, compilers=compilers, streams=[])
            rows.append(row)
            for n in range(count):
                c.call("playback.start", space=space, id=report["ids"]["mix"], t=n, session=f"load-{n}", silent=True)
            wait_frames(c, f"load-{count-1}", RATE // 4)
            before = c.call("playback.list")
            keys = ("blocks", "maxPumpNs", "maxRenderNs", "maxCallbackNs", "missingFrames", "underruns")
            row["prior"] = {s["session"]: {k: s[k] for k in keys} for s in before["sessions"]}
            row["startNs"] = now_ns()
            end = row["startNs"] + NS
            with ThreadPoolExecutor(4) as pool:
                jobs = [pool.submit(worker, n, end, compilers > 0) for n in range(renders + compilers)]
                time.sleep(max(0, end - now_ns()) / NS)
                row["workers"] = [job.result() for job in jobs]
            row["endNs"] = now_ns()
            assert all(job["count"] and job["finishedNs"] >= end for job in row["workers"])
            after = c.call("playback.list")
            for n in range(count):
                row["streams"].append(c.call("playback.stop", session=f"load-{n}"))
            prior = {s["session"]: s["outputFrames"] for s in before["sessions"]}
            row["advancedFrames"] = [s["outputFrames"] - prior[s["session"]] for s in after["sessions"]]
            if not args.baseline:
                row["device"] = after["device"]
                stopped_device = c.call("playback.list")["device"]
                assert row["device"]["streams"] == count and row["device"]["starts"] == before["device"]["starts"]
            try:
                assert len(row["advancedFrames"]) == count and min(row["advancedFrames"]) >= .94 * RATE
                for n, stream in enumerate(row["streams"]):
                    check_device(stream)
                    stream["referenceChecksum"] = samples(stream, n * RATE)
                    if not args.baseline:
                        check_startup(stopped_device, stream)
            except AssertionError:
                traceback.print_exc()
                report["failures"].append(f"load/{len(rows)-1}")
            print("Load", i, count, renders, compilers, "missing", [s["missingFrames"] for s in row["streams"]],
                  "work", [j["count"] for j in row["workers"]], flush=True)
            save_report()


def run(args, work, report, save_report):
    base = args.release.resolve(strict=True)
    sys.path.insert(0, str(base / "SDK"))
    from client import Client, install_services
    from performance.desktop_actions import background

    record = json.loads((base / "frozen.json").read_bytes())
    assert args.baseline == (record["version"] != banner), record["version"]
    app, = base.glob("*.app")
    gui, host, runtime = app / m.binary, app / m.headless, base / "Runtime" / m.compiler
    assert sha(gui) == record["binary"] and sha(host) == record["headless"]
    assert sha(runtime) == record["compiler"] and sha(base / "SDK/client.py") == record["sdk"]["client.py"]
    subprocess.run(["/usr/bin/codesign", "--verify", "--strict", "--deep", app], check=True)
    report.update(version=record["version"], desktop=sha(gui), host=sha(host), runtime=sha(runtime),
                  sdk=record["archive"], baseline=args.baseline, background=background())
    plugins, home = base / "Plugins", work / "home"
    env = dict(os.environ, HOME=str(work), TMPDIR=str(work) + "/", CFFIXED_USER_HOME=str(work),
               CUTRANS_HOME=str(home), CUTRANS_RUNTIME=str(runtime), CUTRANS_PROVIDERS="{}")
    launch = dict(exe=host, settings=dict(cwd=work, env=env))
    services = install_services(host, home, plugins, env=env, services=["mcp", "gui", "encode.wav"])
    with m.Peer(launch, "serve") as owner:
        installed = install_packages(owner, plugins, "ct.decode.audio", "ct.rack", "ct.tracks", "ct.mixer.faders",
                                     "ct.canvas", "ct.canvas.image", "ct.edit")
        report["packages"] = {name: sha(plugins / (name + ".cti")) for name in sorted(installed | set(services))}
        space, ids = m.fixture(owner, work)
        audio = [dict(clips=[dict(source=ids["mix"], duration=12)])]
        ids["cut"] = owner.call("create", space=space, plugin="ct.edit", values=dict(duration=12, tracks=audio))["id"]
        layers = [{"$id": key, "strokes": [dict(color=color, size=.4, points=[dict(x=x, y=.5)])]}
                  for key, color, x in (("a", "#A147CB", .3), ("b", "#95CF26", .7))]
        canvas = owner.call("create", space=space, plugin="ct.canvas", values=dict(layers=layers))["id"]
        tracks = []
        for key in "ab":
            image = owner.call("create", space=space, plugin="ct.canvas.image", values=dict(source=canvas, layer=key))
            tracks.append(dict(clips=[dict(source=image["id"], duration=60)]))
        ids["video"] = owner.call("create", space=space, plugin="ct.edit", values=dict(duration=60, tracks=tracks))["id"]
        assert not owner.call("env.flush", space=space)["pending"]
        report.update(ids=ids, revision=owner.call("state", space=space)["revision"],
                      inputs=[sha(work / name) for name in ("a.wav", "b.wav")])
    folder = home / "Environments" / m.ENV
    stamp = m.disk.stamp(folder)
    if args.case in ("all", "desktop"):
        desktop(args, launch, report, save_report)
    if args.case != "desktop":
        with m.Peer(launch, "serve") as owner, ExitStack() as stack:
            space = owner.call("open", environment=m.ENV)["space"]
            clients = []
            for _ in range(3):
                client = Client(host, mode="attach")
                client.env.update(env)
                clients.append(stack.enter_context(client))
            if args.case in ("all", "lifecycle"):
                lifecycle(*clients[:2], owner.p.pid, space, report, args.baseline)
                save_report()
            if args.case in ("all", "load", "setup"):
                loads(args, clients, space, work, report, save_report)
            assert owner.call("state", space=space)["revision"] == report["revision"]
    assert m.disk.stamp(folder) == stamp
    assert not report["failures"], report["failures"]
    report["passed"] = True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, default=m.release)
    parser.add_argument("--baseline", action="store_true", help="measure a historical per-stream device build")
    parser.add_argument("--case", choices=("all", "desktop", "lifecycle", "load", "setup"), default="all")
    parser.add_argument("--idle-seconds", type=int, default=40)
    parser.add_argument("--rounds", type=int, default=2)
    args = parser.parse_args()
    if args.rounds < 1 or args.idle_seconds < 0:
        parser.error("rounds must be positive, idle-seconds must be non-negative")
    label = "baseline" if args.baseline else "current"
    path = Path(os.environ["CUTRANS_PROOF_DIR"]) / f"device-{args.case}-{label}-{time.time_ns()}.json"
    report = dict(case=args.case, script=sha(Path(__file__)), passed=False, failures=[],
                  rounds=args.rounds, idleSeconds=args.idle_seconds, silent=True, rate=RATE)
    print(path, flush=True)
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        try:
            run(args, Path(tmp).resolve(), report, lambda: save(path, report))
        finally:
            save(path, report)


if __name__ == "__main__":
    main()
