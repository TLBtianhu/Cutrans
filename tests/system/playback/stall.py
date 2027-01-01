"""Test the real macOS app, its main thread, MCP sessions and CoreAudio output.

Run under tools/dev_task.py. Defaults to the verified frozen release.
Pass --desktop, --host and --runtime together to test a pre-freeze build.
The small test library is loaded only in the temporary hidden GUI process.
"""
import argparse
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
from authors.pitch import FS, decode, request
from playback.playback import HERE, ROOT, fixture

sys.path.insert(0, str(ROOT / "tools"))
from freeze import app, binary, compiler, headless, release, save, sha, verify
import disk


def render(client, space, item, first, count):
    q = request(first, count)
    return decode(client.call("observe", space=space, id=item, request=q), q)


def sessions(client):
    return {item["session"]: item for item in client.call("playback.list")["sessions"]}


def isolated(client, space):
    from client import ToolError
    assert not sessions(client)
    started = now_ns()
    first = client.call("playback.start", space=space, id=1, t=0, session="edit", silent=True)
    assert started <= first["startedNs"] <= now_ns(), first
    second = client.call("playback.start", space=space, id=2, t=3.25, silent=True, player="test.tone")
    assert first["session"] == "edit" and set(sessions(client)) == {"edit", second["session"]}
    try:
        client.call("playback.start", space=space, id=2, session="edit", silent=True)
    except ToolError as error:
        assert error.payload["err"] == "PlaybackExists", error
    else:
        raise AssertionError("a second start replaced an existing session")
    # No client requests while both streams run past the initial read-ahead.
    time.sleep(.6)
    state = sessions(client)
    for item in state.values():
        check_device(item)
        assert item["outputFrames"] > FS // 2, item

    def patch(item, gain, revision):
        result = client.call("patch", space=space, id=item, revision=revision,
                             patches=[dict(op="replace", path="/gain", value=gain)])
        assert result["revision"] == revision+1, result

    patch(3, .04, 3)
    time.sleep(.25)
    unrelated = sessions(client)
    for item in unrelated.values():
        assert item["observedRevision"] == 4 and item["switches"] == 0 and item["skippedUpdates"] == 1, item
    sent = now_ns()
    patch(1, .03, 4)
    patch_ns = now_ns() - sent
    edit_ns = wait_update(client, "edit", sent)
    time.sleep(.25)
    assert status(client, second["session"])["switches"] == 0
    client.call("playback.seek", session=second["session"], t=17.125)
    wait_update(client, second["session"], now_ns())
    time.sleep(.25)
    edited = client.call("playback.stop", session="edit")
    check_device(edited)
    assert edited["switches"] == 1 and edited["peak"] > first["peak"] and edited["peak"] > .02, edited
    callback_ns = edited["startedNs"] + edited["firstUpdateNs"] - sent
    assert 0 < callback_ns <= edit_ns, (edited, callback_ns, edit_ns)
    still = sessions(client)
    assert set(still) == {second["session"]}
    time.sleep(.25)
    sought = client.call("playback.stop", session=second["session"])
    check_device(sought)
    assert sought["outputFrames"] > still[second["session"]]["outputFrames"] and not sessions(client)
    assert client.call("state", space=space)["revision"] == 5
    # Clip 2 retains the original gain of clip 1. Reconstruct the expected
    # output across the actual device boundaries of the edit and the seek.
    for state, pre, post in ((edited, (2, 0), (1, None)), (sought, (2, 3.25), (2, 17.125))):
        n, cut = state["outputFrames"], state["firstUpdateFrame"]
        assert 0 < cut < n, state
        before = render(client, space, pre[0], round(pre[1]*FS), cut + state["firstBlendFrames"])
        start = cut if post[1] is None else round(post[1]*FS)
        after = render(client, space, post[0], start, n - cut)
        pcm = live_revision(before, after, state) if state is edited else bytearray(before + after)
        if state is sought:
            assert state["firstBlendFrames"] == 0
            assert state["player"] == "test.tone"
            # Independent reference for the optional polarity-inverting player.
            for index in range(3, len(pcm), 4):
                pcm[index] ^= 0x80
        state["reference_checksum"] = check_pcm(state["checksum"], n, pcm)
    # Reusing a name after stop is legal. Closing a second space must only
    # stop that space's stream, even when both composition IDs are 1.
    blank = client.call("blank")["space"]
    target = client.call("create", space=blank, plugin="test.tone")["id"]
    assert target == 1
    client.call("playback.start", space=space, id=1, session="edit", silent=True)
    client.call("playback.start", space=blank, id=target, session="scratch", silent=True)
    wait_frames(client, "scratch", FS // 4)
    client.call("close", space=blank)
    assert set(sessions(client)) == {"edit"}
    client.call("close", space=space)
    assert not sessions(client)
    return dict(edit=edited, seek=sought, unrelated=unrelated, duplicate_rejected=True,
                close_scoped_to_space=True,
                patch_round_trip_ns=patch_ns, edit_to_observed_update_ns=edit_ns, edit_to_callback_ns=callback_ns)


def freeze(client, reader, names, sock, events, code, ms):
    before = sessions(client)
    space = before[names[0]]["space"]
    # First two edits are unrelated to either player. During the long pause,
    # change their common source to force two live, audible transitions.
    target, gain = {500: (3, .012), 2000: (3, .014), 5000: (1, .025)}[ms]
    original = reader.call("read", space=space, id=target, path="/gain")
    assert original["value"] != gain
    started = now_ns()
    sock.sendall(code)
    item = json.loads(events.readline())
    assert item["requested_ms"] == ms and item["main_thread"] > 0, item
    # The probe timestamps its sleep immediately after writing the ack.
    time.sleep(.02)
    sent = now_ns()
    changed = client.call("patch", space=space, id=target, revision=original["revision"],
                          patches=[dict(op="replace", path="/gain", value=gain)])
    written = now_ns()
    read = reader.call("read", space=space, id=target, path="/gain")
    received = now_ns()
    assert read["value"] == gain and read["revision"] == changed["revision"] == original["revision"]+1, read
    if target == 1:
        for name in names:
            wait_update(reader, name, sent)
    item.update(json.loads(events.readline()), sent_ns=sent, received_ns=received,
                patch_ns=written-sent, read_ns=received-written, mcp_wait_ns=received-sent,
                target=target, gain=gain, revision=read["revision"])
    end = item["start_ns"] + item["elapsed_ns"]
    assert item["elapsed_ns"] >= ms * 1_000_000, item
    assert item["start_ns"] <= sent <= written <= received < end, item
    assert item["mcp_wait_ns"] < 500_000_000, item
    after = sessions(client)
    finished = now_ns()
    item["streams"] = {}
    for name in names:
        a, b = before[name], after[name]
        check_device(a)
        check_device(b)
        frames = b["outputFrames"] - a["outputFrames"]
        callbacks = b["callbacks"] - a["callbacks"]
        blocks = b["blocks"] - a["blocks"]
        # Require the hardware and the PCM producer to keep moving together.
        # The two reads can fall on opposite sides of an in-flight callback.
        assert callbacks > 0 and blocks > 0, (a, b)
        assert item["elapsed_ns"]/1e9 - .06 <= frames / FS <= (finished-started)/1e9 + .06, (item, a, b)
        assert b["observedRevision"] == read["revision"] and b["switches"] == int(target == 1), b
        item["streams"][name] = dict(callbacks=callbacks, blocks=blocks, first=a["outputFrames"],
                                     end=b["outputFrames"], frames=frames,
                                     missing_frames=b["missingFrames"] - a["missingFrames"])
        if target == 1:
            switched = b["startedNs"] + b["firstUpdateNs"]
            assert sent < switched < end, (item, b)
            item["streams"][name]["edit_to_callback_ns"] = switched - sent
    print("GUI stall", item, flush=True)
    return item


def desktop_test(args, work, proof, env, connect):
    dylib = work / "stall.dylib"
    subprocess.run(["/usr/bin/clang", "-dynamiclib", "-Wall", "-Wextra", "-Werror",
                    HERE / "playback/stall.c", "-o", dylib], env=env, cwd=work, check=True)
    stamp_path = Path(env["CUTRANS_HOME"]) / "Environments/test"
    def stamp():
        return disk.stamp(stamp_path)
    initial = stamp()
    shot = proof / "stall.png"
    # The scripted live steps run real event-loop slices. During a stall the
    # slice is held inside the probe, so budget additional live time as well.
    cmd = [args.desktop, "--studio", "--environment", "test", "--id", "1", "--silent",
           "--nanoui-dark", f"--nanoui-snapshot={shot}",
           "--nanoui-script=wait:0.5;click:播放;live:1.2;click:新窗口;live:8;id:transport/detach;"
           "live:2;id:transport/follow;live:1;id:transport/reset;live:1;id:transport/follow;"
           "live:1;id:transport/share;live:1;id:transport/readOnly;live:25"]
    sock, child = socket.socketpair()
    with sock, child, sock.makefile("rb") as events:
        sock.settimeout(10)
        child_env = dict(env, DYLD_INSERT_LIBRARIES=str(dylib), CUTRANS_TEST_STALL_FD=str(child.fileno()))
        proc = subprocess.Popen(cmd, cwd=work, env=child_env, pass_fds=(child.fileno(),), stdout=subprocess.PIPE)
        child.close()
        try:
            deadline = time.monotonic() + 15
            while True:
                ping = subprocess.run([args.host, "mcp", "--attach"], env=env, cwd=work,
                                      input=b'{"jsonrpc":"2.0","id":1,"method":"ping"}\n',
                                      capture_output=True, timeout=5)
                if ping.returncode == 0:
                    break
                assert proc.poll() is None and time.monotonic() < deadline, ping.stderr
                time.sleep(.05)
            with connect("attach") as c, connect("attach") as reader:
                while not (streams := sessions(c)):
                    assert time.monotonic() < deadline
                    time.sleep(.03)
                (stage,) = streams.keys()
                views = []
                def viewers(count, followers):
                    until = time.monotonic() + 15
                    while True:
                        item = status(c, stage)
                        if item["viewers"] == count and item["followers"] == followers:
                            views.append(dict(viewers=count, followers=followers, frames=item["outputFrames"]))
                            return item
                        assert time.monotonic() < until, item
                        time.sleep(.05)
                assert viewers(1, 0)["id"] == 1
                space = viewers(2, 1)["space"]
                other = c.call("playback.start", space=space, id=1, t=9.125, silent=True)["session"]
                freezes = []
                for code, ms in [(b"a", 500), (b"b", 2000), (b"c", 5000)]:
                    time.sleep(.35)
                    freezes.append(freeze(c, reader, (stage, other), sock, events, code, ms))
                assert len({f["main_thread"] for f in freezes}) == 1
                second = c.call("playback.stop", session=other)
                check_device(second)
                assert set(sessions(c)) == {stage}
                detached = viewers(1, 1)
                followed = viewers(2, 2)
                assert followed["outputFrames"] - detached["outputFrames"] > FS
                # Reset from a read-only window detaches it. The source
                # must remain sample-continuous, including through the two
                # changes of control mode. Check the full PCM below.
                reset = viewers(1, 1)
                assert reset["outputFrames"] > followed["outputFrames"]
                viewers(2, 2)
                viewers(2, 1)
                viewers(2, 2)
                wait_frames(c, stage, FS * 40)
                main = c.call("playback.stop", session=stage)
                check_device(main)
                assert not sessions(c)
            raw = proc.communicate(timeout=70)[0]
            assert proc.returncode == 0, proc.returncode
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            proc.stdout.close()
    window = json.loads(raw)
    print("GUI", window, flush=True)
    assert window["id"] == 1 and window["windows"] == 2 and not window["message"], window
    assert window["playbackRole"] == "local" and not window["playbackSession"], window
    assert shot.stat().st_size > 10_000
    final = stamp()
    assert initial.keys() == final.keys()
    assert {path for path in initial if initial[path] != final[path]} == {
        "environment.json", "Compositions/1.cut", "Compositions/3.cut"}
    saved = disk.read(stamp_path)
    assert saved["revision"] == window["revision"] == freezes[-1]["revision"]
    for edit in freezes[-2:]:
        assert saved["comps"][str(edit["target"])]["values"]["gain"] == edit["gain"]
    frames = main["outputFrames"]
    assert frames >= 40*FS and window["time"] == frames/FS, (window, main)
    assert window["audio"]["output_frames"] == frames and window["callbacks"] == main["callbacks"], window
    assert str(window["audio"]["checksum"]) == main["checksum"], window
    with connect("isolated") as c:
        space = c.call("open", environment="test")["space"]
        assert not sessions(c)
        # Each stream can transition on a different callback. Reconstruct the
        # expected PCM from the old and new tone at its own sample boundary.
        for state, offset in ((main, 0), (second, round(9.125 * FS))):
            n, cut = state["outputFrames"], state["firstUpdateFrame"]
            assert 0 < cut < n, state
            pcm = live_revision(render(c, space, 2, offset, cut+256), render(c, space, 1, offset+cut, n-cut), state)
            state["reference_checksum"] = check_pcm(state["checksum"], n, pcm)
    return dict(stalls=freezes, viewers=views, window=window, stage=main, attached=second,
                live_edits_confirmed=True, probe=sha(dylib))


def run(args, work, proof):
    sys.path.insert(0, str(args.sdk))
    from client import Client
    # A parallel debug build can replace its bin/ entries before the desktop
    # reopens the same environment. Pin both pre-freeze executables for the
    # entire run. Exercise a frozen app in its verified bundle directly.
    if not args.desktop.is_relative_to(release):
        for name in ("desktop", "host"):
            source = getattr(args, name)
            setattr(args, name, shutil.copy2(source, work / source.name))
    env = dict(os.environ, HOME=str(work), TMPDIR=str(work) + "/", CFFIXED_USER_HOME=str(work),
               CUTRANS_HOME=str(work / "profile"), CUTRANS_RUNTIME=str(args.runtime))
    prepare_services(args.host, env['CUTRANS_HOME'], env=env)
    def connect(mode):
        c = Client(args.host, home=env["CUTRANS_HOME"], mode=mode)
        c.env.update(env)
        return c
    packages = fixture(work, env, args.sdk)
    report = dict(desktop=sha(args.desktop), host=sha(args.host), runtime=sha(args.runtime),
                  packages={p.name: sha(p) for p in packages}, sample_rate=FS)
    with connect("isolated") as c:
        for package in packages:
            c.call("install", path=str(package))
        c.call("env.create", environment="test")
        space = c.call("open", environment="test")["space"]
        for idx in range(1, 4):
            assert c.call("create", space=space, plugin="test.tone")["id"] == idx
        if args.case != "gui":
            report["mcp"] = isolated(c, space)
            print("MCP", report["mcp"], flush=True)
            if args.case == "all":
                # Prepare the same source and untouched reference as --case gui.
                space = c.call("open", environment="test")["space"]
                c.call("patch", space=space, id=1, revision=5,
                       patches=[dict(op="replace", path="/gain", value=.01)])
    if args.case != "mcp":
        report["gui"] = desktop_test(args, work, proof, env, connect)
    save(proof / f"stall-{args.case}.json", report)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("desktop", "host", "runtime", "sdk"):
        parser.add_argument("--" + flag, type=Path)
    parser.add_argument("--case", choices=["all", "gui", "mcp"], default="all")
    args = parser.parse_args()
    if not any((args.desktop, args.host, args.runtime, args.sdk)):
        args.desktop, args.host = release / app / binary, release / app / headless
        args.runtime, args.sdk = release / "Runtime" / compiler, release / "SDK"
    if not all((args.desktop, args.host, args.runtime)):
        parser.error("pass --desktop, --host and --runtime together")
    args.sdk = args.sdk or ROOT / "sdk"
    for key in ("desktop", "host", "runtime", "sdk"):
        setattr(args, key, getattr(args, key).resolve(strict=True))
    if any(p.is_relative_to(release) for p in (args.sdk, args.desktop, args.host, args.runtime)):
        verify()
    def timeout(*_):
        raise TimeoutError("audio test timed out")
    signal.signal(signal.SIGALRM, timeout)
    signal.alarm(150)
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        run(args, Path(tmp), Path(os.environ["CUTRANS_PROOF_DIR"]))


if __name__ == "__main__":
    main()
