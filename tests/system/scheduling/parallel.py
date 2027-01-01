"""Measure actual plugin callback windows in a shared desktop.

Run inside tools/dev_task.py run. A test CTI sends datagrams at callback entry
and exit. Four independent MCP clients attach to a single silent NanoUI app.
The first two waits come from real GUI actions. In "render" two independent
operators stall simultaneously while a third commits and a fourth reads back.
Use --case setup to check the desktop control path without injecting stalls.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services
from playback.audio_meter import check_device, check_pcm, live_revision, now_ns, status, wait_frames, wait_update
from playback.playback import HERE, ROOT, fixture
from playback.stall import FS, render
from freeze import app, binary, compiler, headless, release, save, sha, verify

CASES = ("gui", "gui-action", "render", "validate", "action", "conflict", "pointer", "locate", "stale", "close")
SLOW = "test.parallel"
EDITOR = SLOW + "/screen"
MARK = 79


def patch(c, space, target, name, value):
    return c.call("patch", space=space, id=target, patches=[
        dict(op="replace", path="/" + name, value=value)])["revision"]


def read(c, space, target, name):
    return c.call("read", space=space, id=target, path="/" + name)["value"]


def ready(proc, host, env):
    deadline = time.monotonic() + 15
    while True:
        p = subprocess.run([host, "mcp", "--attach"], env=env, timeout=5, capture_output=True,
                           input=b'{"jsonrpc":"2.0","id":1,"method":"ping"}\n')
        if p.returncode == 0:
            return
        assert proc.poll() is None and time.monotonic() < deadline, p.stderr
        time.sleep(.05)


def receive(sock):
    name, edge, when, worker, main = sock.recv(512).decode().split()
    return name, edge, (int(when), int(worker), bool(int(main)))


def marker(sock, phase):
    name, edge, stamp = receive(sock)
    assert edge == phase, (name, edge, phase)
    return name, stamp


def finish_draws(sock, worker, start):
    # Changing the visible composition can dispatch its replacement before
    # the synchronous draw returns. Pair every callback by worker, while the
    # edit timing below is still checked against the original invocation.
    running = {worker: start}
    events = []
    while running:
        name, edge, (stamp, thread, main) = receive(sock)
        assert name == "ct_draw" and not main, (name, edge, thread, main)
        if edge == "begin":
            assert thread not in running and stamp >= start
            running[thread] = stamp
        else:
            assert edge == "end" and thread in running
            begin = running.pop(thread)
            assert stamp - begin >= 5_000_000_000
            events.append(dict(thread=thread, start_ns=begin, end_ns=stamp))
    return sorted(events, key=lambda item: item["start_ns"])


def command(case, slow, space):
    q = dict(space=space, id=2)
    query = dict(width=66, height=48, t=MARK)
    if case == "gui":
        # No request from the slow connection. All draws come from the
        # NanoUI script opening composition #3 and moving away again.
        return "ct_draw", None
    if case == "gui-action":
        return "ct_action", None
    if case in ("render", "close"):
        if case == "close":
            q = dict(space=slow.call("blank")["space"])
            q["id"] = slow.call("create", **q, plugin=SLOW)["id"]
        return "ct_render", ("observe", dict(q, request=query))
    if case == "stale":
        return "ct_draw", ("observe", dict(q, editor=EDITOR, request=query))
    if case == "validate":
        patch(slow, space, 2, "other", MARK)
        return "ct_validate", ("patch", dict(q, patches=[
            dict(op="replace", path="/validate", value=MARK)]))
    if case == "conflict":
        # Make the stale proposal observably different from the previous one.
        patch(slow, space, 2, "output", -9)
    if case == "pointer":
        focus = dict(observer="operator-a", viewId="cursor", space=space)
        image = slow.call("observe", **focus, id=2, editor=EDITOR, request=dict(width=66, height=48))
        point = dict(focus, observation=image["observation"], x=4, y=5)
        slow.call("pointer", **point, phase="down")
        return "ct_interact", ("pointer", dict(point, phase="up"))
    if case == "locate":
        return "ct_locate", ("locate", dict(q, path="/source", request=dict(position=dict(t=12, signal="audio"))))
    return "ct_action", ("action", dict(q, name="double", args={}))


def exercise(case, index, space, signals, pool, slow, companion, writer, reader, milestone):
    from client import ToolError
    name = "callback-" + case
    previous = read(reader, space, 1, "gain")
    patch(writer, space, 5, "gain", previous)
    gain = round(previous + .003, 5)
    callback, cmd = command(case, slow, space)
    before = read(reader, space, 2, "input")
    old_output = read(reader, space, 2, "output")
    writer.call("playback.start", space=space, id=1, t=0, silent=True, session=name)
    check_device(wait_frames(reader, name, FS // 8))
    pending = None if cmd is None else pool.submit(slow.call, cmd[0], **cmd[1])
    first, (start, thread, main_thread) = marker(signals, "begin")
    assert first == callback
    if case == "render":
        # Start a second slow call *after* the first has entered. Require
        # independent workers, a real time overlap and edits during both.
        peer = pool.submit(companion.call, "locate", space=space, id=3,
                           path="/source", request=dict(position=dict(t=27, signal="audio")))
        second, (peer_start, peer_thread, peer_main) = marker(signals, "begin")
        assert second == "ct_locate" and peer_thread != thread and not peer_main
    print("entry", case, callback, start, "thread", thread, "main", main_thread, flush=True)
    sent = now_ns()
    target = {"gui": 3, "gui-action": 4, "locate": 4}.get(case, 2)
    field = "input" if case == "conflict" else "other"
    change = before + 1 if case == "conflict" else 100 + index
    revision = patch(writer, space, target, field, change)
    actual = reader.call("read", space=space, id=target, path="/" + field)
    received = now_ns()
    assert actual["revision"] == revision and actual["value"] == change
    if case == "close":
        writer.call("close", space=cmd[1]["space"])
    if case == "validate":
        # Creating in the same space must not re-run the in-flight validator.
        created = reader.call("create", space=space, plugin=SLOW)["id"]
        assert created == 6
        base = reader.call("read", space=space, id=created)
        reader.call("write", space=space, id=created, revision=base["revision"],
                    values=dict(base["value"], note="third"))
        assert read(writer, space, created, "note") == "third"
        third_read = now_ns()
    switched_at = now_ns()
    patch(writer, space, 1, "gain", gain)
    assert read(reader, space, 1, "gain") == gain
    wait_update(reader, name, switched_at)
    accepted = status(reader, name)
    switched = accepted["startedNs"] + accepted["firstUpdateNs"]
    elapsed = now_ns()
    print("concurrent", case, "mcp ns", received-sent, "device ns", switched-switched_at, flush=True)
    if case == "gui":
        # A window edit must commit to the same space while the previous view
        # is still rendering. Do not accept a post-stall screenshot as proof.
        while read(reader, space, 4, "note") != "throughGUI":
            assert now_ns() < start + 5_000_000_000, "no GUI edit during draw"
            time.sleep(.02)
        gui_read = now_ns()
    if case == "gui-action":
        while not milestone.exists() and now_ns() < start + 5_000_000_000:
            time.sleep(.02)
        window_seen = now_ns() if milestone.exists() else None
    if case == "gui":
        draws = finish_draws(signals, thread, start)
        end, end_thread = draws[0]["end_ns"], draws[0]["thread"]
    else:
        exits = dict(marker(signals, "end") for _ in range(2 if case == "render" else 1))
        end, end_thread, _ = exits[callback]
    if case == "render":
        peer_end, peer_end_thread, _ = exits[second]
        assert peer_end_thread == peer_thread and peer_end-peer_start >= 5_000_000_000
        overlap = min(peer_end, end)-peer_start
        assert overlap > 4_000_000_000 and start <= peer_start < sent < elapsed < peer_end
        response = peer.result(timeout=8)
        assert response["source"] == 1 and response["positions"] == [dict(position=dict(t=27, signal="audio"))], response
    print("exit", case, end, flush=True)
    assert thread == end_thread and not main_thread, (case, thread, end_thread, main_thread)
    assert end - start >= 5_000_000_000
    assert start <= sent <= received <= switched_at < switched <= elapsed < end
    outcome = "completed"
    expected_errors = {"conflict": {"StaleInput", "Conflict"},
                       "stale": {"StaleInput", "StaleRevision", "InvalidObservation"},
                       "close": {"MissingSpace", "Cancelled", "StaleInput"}}
    if pending is not None:
        try:
            result = pending.result(timeout=8)
        except ToolError as e:
            outcome = e.payload["err"]
            assert outcome in expected_errors.get(case, set()), (case, e.payload)
        else:
            assert case not in expected_errors, (case, tuple(result))
            if case == "render":
                assert result["value"]["result"] == before
            if case == "locate":
                assert result["source"] == 1 and result["positions"] == [dict(position=dict(t=12, signal="audio"))], result
    state = writer.call("playback.stop", session=name)
    check_device(state)
    assert state["switches"] == 1, state
    cut, frames = state["firstUpdateFrame"], state["outputFrames"]
    assert 0 < cut < frames and frames >= int(4.94 * FS), state
    pcm = live_revision(render(reader, space, 5, 0, cut+256), render(reader, space, 1, cut, frames-cut), state)
    checksum = check_pcm(state["checksum"], frames, pcm)
    assert read(reader, space, target, field) == change
    if case == "gui-action":
        assert read(reader, space, 4, "output") == 8
    elif case == "action":
        assert read(reader, space, 2, "output") == 2 * before
    elif case == "pointer":
        assert read(reader, space, 2, "output") == 3 * before
    elif case == "validate":
        assert read(reader, space, 2, "validate") == MARK
    elif case == "conflict":
        assert read(reader, space, 2, "output") == old_output
    report = dict(case=case, callback=callback, thread=thread, on_main_thread=main_thread,
                  start_ns=start, end_ns=end, elapsed_ns=end-start, sent_ns=sent,
                  received_ns=received, write_and_read_ns=received-sent, revision=revision,
                  target=target, field=field, value=change, outcome=outcome,
                  edit_ns=switched_at, first_new_sample_ns=switched,
                  edit_to_callback_ns=switched-switched_at, frames=frames,
                  callbacks=state["callbacks"], missing_frames=state["missingFrames"],
                  underruns=state["underruns"], changed_at_frame=cut, pcm_checksum=checksum)
    if case == "render":
        report["overlap"] = dict(callback=second, thread=peer_thread, start_ns=peer_start,
                                 end_ns=peer_end, overlap_ns=overlap)
    if case == "gui":
        assert gui_read < end
        report.update(gui_edit_read_ns=gui_read, gui_field="/note", gui_value="throughGUI", draws=draws)
    if case == "gui-action":
        assert window_seen is not None and start < window_seen < end, "no GUI response during action"
        report.update(gui_second_window_ns=window_seen, gui_edit_field="/output", gui_result=8)
    if case == "validate":
        assert start < third_read < end
        report.update(created=created, third_read_ns=third_read)
    print("parallel", json.dumps(report), flush=True)
    return report


def run(args, work, proof):
    sys.path.insert(0, str(args.sdk))
    from client import Client
    if not args.desktop.is_relative_to(release):
        for key in ("host", "desktop"):
            path = getattr(args, key)
            setattr(args, key, shutil.copy2(path, work / path.name))
    env = dict(os.environ, HOME=str(work), TMPDIR=str(work) + "/", CFFIXED_USER_HOME=str(work),
               CUTRANS_HOME=str(work / "user"), CUTRANS_RUNTIME=str(args.runtime))

    prepare_services(args.host, env['CUTRANS_HOME'], env=env)
    def connect(mode="attach"):
        c = Client(args.host, home=env["CUTRANS_HOME"], mode=mode)
        c.env.update(env)
        return c

    packages = fixture(work, env, args.sdk)
    probe = work / "probe.cti"
    subprocess.run([sys.executable, "-B", work / "SDK/pack.py", HERE / "parallel",
                    probe, "--lib", work / "SDK/deps/ct.media"], env=env, cwd=work, check=True)
    cases = list(CASES) if args.case == "all" else ([] if args.case == "setup" else [args.case])
    report = dict(desktop=sha(args.desktop), host=sha(args.host), runtime=sha(args.runtime),
                  packages={p.name:sha(p) for p in packages + [probe]}, sample_rate=FS,
                  records=[], connections=4)
    with connect("isolated") as c:
        for p in packages + [probe]:
            c.call("install", path=str(p))
        c.call("env.create", environment="parallel")
        s = c.call("open", environment="parallel")["space"]
        # 1 plays, 5 preserves the old gain for offline verification.
        # 2 belongs to the slow MCP caller, 3 and 4 to the GUI.
        for n in range(1, 6):
            values = {"source":1, "drawing":n == 3 and "gui" in cases}
            r = c.call("create", space=s, plugin="test.tone" if n in (1,5) else SLOW,
                       values={} if n in (1,5) else values)
            assert r["id"] == n
        assert c.call("observe", space=s, id=2)["value"]["result"] == 4
        c.call("env.flush", space=s)
    duration = len(cases) * 5.6 + 3
    milestone = work / "new-window.json"
    button = "live:6;id:action/double;live:0.6;" if "gui-action" in cases else ""
    script = ("live:2;id:composition/3;live:0.65;id:composition/4;id:tab/inspector;"
              "id:field/note;type:throughGUI;key:enter;live:0.2;"
              f"{button}id:studio/newWindow;targets:{milestone};"
              f"live:{duration}")
    shot = proof / f"parallel-{args.case}.png"
    cmd = [args.desktop, "--studio", "--silent", "--environment", "parallel", "--id", "4",
           "--nanoui-dark", f"--nanoui-snapshot={shot}", f"--nanoui-script={script}"]
    signals, child = socket.socketpair(type=socket.SOCK_DGRAM)
    with signals, child:
        signals.settimeout(12)
        proc = subprocess.Popen(cmd, cwd=work, stdout=subprocess.PIPE,
                                env=dict(env, CUTRANS_PROBE_FD=str(child.fileno())),
                                pass_fds=(child.fileno(),))
        child.close()
        try:
            ready(proc, args.host, env)
            with connect() as slow, connect() as companion, connect() as writer, \
                    connect() as reader, ThreadPoolExecutor(2) as pool:
                space = slow.call("open", environment="parallel")["space"]
                for client in companion, writer, reader:
                    assert client.call("open", environment="parallel")["space"] == space
                for i, case in enumerate(cases):
                    item = exercise(case, i, space, signals, pool, slow, companion, writer, reader, milestone)
                    report["records"].append(item)
            raw = proc.communicate(timeout=30)[0]
            assert proc.returncode == 0, proc.returncode
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            proc.stdout.close()
    window = json.loads(raw)
    assert window["id"] == 4 and window["windows"] == 2 and not window["message"], window
    assert shot.stat().st_size > 10_000
    with connect("isolated") as c:
        s = c.call("open", environment="parallel")["space"]
        assert read(c, s, 4, "note") == "throughGUI"
        final = c.call("state", space=s)
        assert final["revision"] == window["revision"]
        assert final["comps"]["4"]["values"]["note"] == "throughGUI"
        if "validate" in cases:
            assert final["comps"]["6"]["values"]["note"] == "third"
        if "gui-action" in cases:
            assert final["comps"]["4"]["values"]["output"] == 8
        if args.case == "all":
            assert final["comps"]["2"]["values"]["output"] == 15
            assert final["revision"] == 43, "unexpected duplicate or missing commit"
    report.update(window=window, disk_revision=final["revision"], reopened=True)
    save(proof / f"parallel-{args.case}.json", report)
    print("parallel", args.case, "passed", window, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("desktop", "host", "runtime", "sdk"):
        parser.add_argument("--" + key, type=lambda s:Path(s).resolve(strict=True))
    parser.add_argument("--case", choices=("all", "setup") + CASES, default="all")
    args = parser.parse_args()
    if not any((args.desktop, args.host, args.runtime, args.sdk)):
        args.desktop, args.host = release / app / binary, release / app / headless
        args.runtime, args.sdk = release / "Runtime" / compiler, release / "SDK"
        verify()
    if not (args.desktop and args.host and args.runtime):
        parser.error("pass --desktop, --host and --runtime together")
    args.sdk = args.sdk or ROOT / "sdk"
    def timeout(*_):
        raise TimeoutError("parallel desktop test timed out")
    signal.signal(signal.SIGALRM, timeout)
    signal.alarm(125)
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        run(args, Path(tmp), Path(os.environ["CUTRANS_PROOF_DIR"]))


if __name__ == "__main__":
    main()
