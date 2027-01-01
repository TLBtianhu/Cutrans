"""Check desktop playback startup, cancellation and close during slow plugin calls.

First exercise five clients attached to the same hidden NanoUI process.
Repeat cancellation in isolated MCP and with the desktop transport. Only
the test plugin sleeps. Entry/exit marks use the same clock as CoreAudio.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services
from sdk_fixture import copy_sdk
from playback.audio_meter import check_device, now_ns, wait_frames
from playback.playback import ROOT

sys.path.insert(0, str(ROOT / "tools"))
from freeze import app, binary, compiler, headless, release, save, sha, verify

PROBE = r"""
#include "Cutrans.h"
#include <time.h>
extern int usleep(unsigned int);
extern int dprintf(int, const char *, ...);
CTV ct_render(CT *c, CTV values) {
    int kind = c->number(c->get(values, "kind"));
    int frames = c->number(c->get(c->request, "frames"));
    double t = c->number(c->get(c->request, "t"));
    if (kind == 6 && !((t == 0 && frames == 3072) || (t == .064 && frames == 1)))
        return c->fail(c, "fixed playback read outside the requested range");
    if (((kind == 1 || kind == 3 || (kind == 4 && frames == 3072)) && t == 0) ||
        (kind == 2 && t > 0 && t < .09)) {
        uint64_t start = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
        dprintf(2, "p79-%d-enter-%llu\n", kind, (unsigned long long)start);
        while (clock_gettime_nsec_np(CLOCK_UPTIME_RAW) - start < 5000000000ull)
            usleep(10000);
        dprintf(2, "p79-%d-leave-%llu\n", kind, (unsigned long long)clock_gettime_nsec_np(CLOCK_UPTIME_RAW));
    }
    void *out;
    CTV pcm = c->buffer(c, frames * 4, &out);
    if (!pcm) return c->fail(c, "probe allocation failed");
    for (int i = 0; i < frames; ++i)
        ((float *)out)[i] = kind == 5 ? 0.0f : (float)(kind + 1) / 1024.0f;
    CTV result = c->object(c);
    c->put(c, result, "channels", c->num(c, 1));
    c->put(c, result, "pcm", pcm);
    c->put(c, result, "latency", c->num(c, 0));
    return result;
}
"""


def packages(sdk, work, env):
    src = work / "probe"
    src.mkdir()
    (src / "plugin.c").write_text(PROBE)
    save(src / "plugin.json", dict(name="test.warmup", abi=49, title="试听预热",
         requires=["ct.media"], projection="ct.audio",
         schema=dict(type="object", fields=dict(
             kind=dict(type="integer", title="测试位置", default=0, min=0, max=6),
             note=dict(type="number", title="备注", default=0)))))
    for directory in (sdk / "deps/ct.media", src):
        dest = work / (directory.name + ".cti")
        deps = ["--lib", sdk / "deps/ct.media"] if directory == src else []
        subprocess.run([sys.executable, "-B", sdk / "pack.py", directory, dest, *deps],
                       cwd=work, env=env, check=True, stdout=subprocess.DEVNULL)
        yield dest


def exercise(clients, log):
    from client import ToolError
    writer, reader, cold, closing, changed = clients

    def clip(kind):
        space = writer.call("blank")["space"]
        item = writer.call("create", space=space, plugin="test.warmup", values={"kind": kind})["id"]
        return dict(space=space, id=item)

    def start(client, target, name):
        return client.call("playback.start", **target, silent=True, session=name)

    def event(index, name):
        until = time.monotonic() + 8
        while True:
            data = log.read_text(errors="replace")
            match = re.search(rf"p79-{index}-{name}-(\d+)\n", data)
            if match:
                return int(match.group(1))
            assert time.monotonic() < until, data
            time.sleep(.005)

    def stopped(future):
        try:
            future.result(timeout=1)
        except ToolError as err:
            assert err.payload["err"] == "PlaybackStopped", err
        else:
            raise AssertionError("warmup attached to a replacement stream")

    fast, warming, midstream, fresh, deferred, zero = map(clip, range(6))
    start(writer, fast, "reference")
    check_device(wait_frames(reader, "reference", 4096))
    with ThreadPoolExecutor(3) as pool:
        one = pool.submit(start, cold, warming, "reuse")
        two = pool.submit(start, closing, midstream, "close")
        three = pool.submit(start, changed, fresh, "rebase")
        submitted = now_ns()
        pending = writer.call("playback.start", **deferred, silent=True, waitReady=False)
        accepted = now_ns()
        assert pending["phase"] == "preparing" and pending["preparing"] and pending["playing"]
        session = pending["session"]
        entered = [event(i, "enter") for i in (1, 2, 3, 4)]
        waiting = writer.call("playback.status", session=session)
        assert waiting["phase"] == "preparing" and waiting["t"] == 0
        cancelled = writer.call("playback.stop", session=session)
        ended = now_ns()
        assert cancelled["phase"] == "stopped" and not cancelled["preparing"] and not cancelled["playing"]
        assert cancelled["callbacks"] == 0 and cancelled["outputFrames"] == 0 and cancelled["t"] == 0
        assert two.result(timeout=1)["playing"]
        status = reader.call("playback.status", session="reuse")
        assert status["phase"] == "preparing" and status["preparing"] and status["outputFrames"] == 0, status

        sent = now_ns()
        patch = writer.call("patch", **warming, revision=1,
                            patches=[dict(op="replace", path="/note", value=12)])
        read = reader.call("read", **warming, path="/note")
        received = now_ns()
        assert patch["revision"] == read["revision"] == 2 and read["value"] == 12, read
        assert not writer.call("playback.stop", session="reuse")["playing"]
        replacement = start(reader, fast, "reuse")
        stopped(one)
        writer.call("close", space=midstream["space"])
        assert {item["session"] for item in reader.call("playback.list")["sessions"]} == {
            "reference", "reuse", "rebase"}
        updated = writer.call("patch", **fresh, revision=1,
                              patches=[dict(op="replace", path="/kind", value=0)])
        assert updated["revision"] == 2
        completed = now_ns()
        assert completed - sent < 2_000_000_000
        assert three.result(timeout=7)["revision"] == 2
        check_device(wait_frames(reader, "rebase", 4096))
        # The first nonzero sample is not a readiness event. Actually consumed
        # content can be silent, even with an already running output device.
        null_start = writer.call("playback.start", **zero, silent=True, waitReady=True)
        silence = wait_frames(writer, null_start["session"], 2048)
        assert silence["phase"] == "playing" and silence["playing"] and not silence["preparing"]
        assert silence["firstSignalNs"] is None and silence["peak"] == 0 and silence["t"] > 0
        writer.call("playback.stop", session=null_start["session"])
        left = [event(i, "leave") for i in (1, 2, 3, 4)]

    assert submitted < accepted < ended < sent and max(entered) < ended
    assert sent < received < completed < min(left)
    assert all(end - start >= 5_000_000_000 for start, end in zip(entered, left))
    streams = {name: reader.call("playback.stop", session=name) for name in ("reuse", "rebase", "reference")}
    for state in streams.values():
        check_device(state)
        assert state["phase"] == "stopped"
        # A stale first block for kind 3 would have raised this peak to 4/1024.
        assert state["peak"] == 1 / 1024, state
    assert streams["reuse"]["startedNs"] == replacement["startedNs"]
    assert streams["reference"]["outputFrames"] > 5 * 48000
    return dict(start_ns=entered, end_ns=left, write_ns=sent, read_ns=received, done_ns=completed,
                patch_read_ns=received-sent, stop_close_reuse_and_patch_ns=completed-sent,
                first_warmup_cancelled=True, stopped_during_render=True, streams=streams,
                zeroContent=silence, waitReadyFalse=dict(acceptedNs=accepted-submitted,
                    stoppedAtNs=ended, cancelled=cancelled))


def isolated_and_window(args, env, work):
    """One client can stop before the renderer returns, even with no shared IPC gate."""
    from client import Client
    c = Client(args.host, mode="isolated")
    c.env.update(env)
    name = "首块准备"
    with c:
        process = c.process
        c.call("env.create", environment=name)
        space = c.call("open", environment=name)["space"]
        ident = c.call("create", space=space, plugin="test.warmup", values={"kind": 4})["id"]
        assert not c.call("env.flush", space=space)["pending"]
        start = now_ns()
        reply = c.call("playback.start", space=space, id=ident, waitReady=False, silent=True)
        assert reply["phase"] == "preparing" and reply["playing"]
        fixed = c.call("playback.start", space=space, id=ident, waitReady=False, silent=True, lengthFrames=14400)
        assert fixed["waitingFor"] == "firstBlock" and fixed["consumedFrames"] == 0, fixed
        key = reply["session"]
        while True:
            state = c.call("playback.status", session=key)
            assert state["phase"] == "preparing" and state["t"] == 0
            fixed = c.call("playback.status", session=fixed["session"])
            if state["firstRenderNs"] is not None and fixed["firstRenderNs"] is not None:
                break
            assert now_ns() - start < 1_000_000_000
            time.sleep(.005)
        # Allow the probe to enter its deliberately long render.
        time.sleep(.05)
        stop = c.call("playback.stop", session=key)
        cancelled = c.call("playback.stop", session=fixed["session"])
        assert cancelled["phase"] == "stopped" and cancelled["waitingFor"] is None, cancelled
        assert cancelled["lengthFrames"] == 14400 and cancelled["consumedFrames"] == cancelled["callbacks"] == 0
        assert cancelled["firstBlockNs"] is None and cancelled["completedNs"] is None, cancelled
        elapsed = now_ns() - start
        assert elapsed < 2_000_000_000 and stop["phase"] == "stopped" and not stop["outputFrames"], stop
        assert not c.call("playback.list")["sessions"]
        # The final call must ask for just one sample. Trimming a full
        # window only at the device would fail inside this provider.
        probe = c.call("blank")["space"]
        bounded = c.call("create", space=probe, plugin="test.warmup", values={"kind": 6})["id"]
        tiny = c.call("playback.start", space=probe, id=bounded, lengthFrames=3073, silent=True)
        wait_frames(c, tiny["session"], 3073)
        tail = c.call("playback.stop", session=tiny["session"])
        assert tail["phase"] == "completed" and tail["blocks"] == 2 and tail["consumedFrames"] == 3073, tail
        assert tail["firstSignalNs"] == tail["firstCallbackNs"] and tail["peak"] == 7/1024
        # The default synchronous start has already returned. A different
        # producer call now stalls for 5 s and must not block cancellation.
        blocked = c.call("create", space=probe, plugin="test.warmup", values={"kind": 2})["id"]
        active = c.call("playback.start", space=probe, id=blocked, lengthFrames=14400, silent=True)
        wait_frames(c, active["session"], 3072)
        sent = now_ns()
        partial = c.call("playback.stop", session=active["session"])
        partial_ns = now_ns() - sent
        assert partial["phase"] == "stopped" and partial_ns < 2_000_000_000, partial
        assert partial["consumedFrames"] == 3072 and partial["position"] == 3072 / 48000, partial
        assert partial["completedNs"] is None and not c.call("playback.list")["sessions"]
    assert process.returncode == 0
    screenshot = Path(os.environ["CUTRANS_PROOF_DIR"]) / "preparing.png"
    targets = work / "targets.json"
    command = [args.desktop, "--studio", "--silent", "--environment", name, "--id", str(ident),
               f"--nanoui-snapshot={work / 'cancelled.png'}",
               f"--nanoui-script=chord:space;live:0.3;targets:{targets};snap:{screenshot};id:transport/pause;live:0.05"]
    gui = json.loads(subprocess.check_output(command, env=env, cwd=work, timeout=30))
    cancel = next(t for t in json.loads(targets.read_bytes()) if t["id"] == "transport/pause")
    assert cancel["available"] and cancel["label"] == "取消", cancel
    assert gui["id"] == ident and not gui["playbackSession"] and not gui["message"], gui
    assert gui["time"] == 0 and gui["audio"]["first_render_ns"] is not None
    assert not gui["audio"]["callbacks"] and not gui["audio"]["output_frames"]
    assert gui["audio"]["stopped_ns"] < 2_000_000_000 and gui["audio"]["first_block_ns"] is None
    return (dict(stopped=stop, cancelledRange=cancelled, elapsedNs=elapsed, returncode=process.returncode,
                 tail=tail, partial=partial, cancelDuringRenderNs=partial_ns),
            dict(time=gui["time"], audio=gui["audio"], cancel=cancel, path=screenshot.name, sha256=sha(screenshot)))


def run(args, sdk, work, frozen):
    sdk = copy_sdk(sdk, work / "SDK")
    sys.path.insert(0, str(sdk))
    from client import Client
    env = dict(os.environ, HOME=str(work), TMPDIR=str(work) + "/", CFFIXED_USER_HOME=str(work),
               CUTRANS_HOME=str(work / "home"), CUTRANS_RUNTIME=str(args.runtime))
    prepare_services(args.host, env["CUTRANS_HOME"], env=env)
    archives = list(packages(sdk, work, env))
    cmd = [args.desktop, "--studio", "--silent", "--nanoui-script=live:9",
           f"--nanoui-snapshot={work / 'desktop.png'}"]
    for archive in archives:
        cmd.extend(("--install", archive))
    log = work / "events.log"
    with log.open("wb") as output:
        proc = subprocess.Popen(cmd, cwd=work, env=env, stdout=subprocess.PIPE, stderr=output)
        try:
            until = time.monotonic() + 10
            while True:
                probe = subprocess.run([args.host, "mcp", "--attach"], capture_output=True, timeout=2,
                                       input=b'{"jsonrpc":"2.0","method":"ping","id":1}\n', cwd=work, env=env)
                if probe.returncode == 0:
                    break
                assert time.monotonic() < until and proc.poll() is None, log.read_text()
                time.sleep(.03)
            with ExitStack() as stack:
                clients = []
                for _ in range(5):
                    c = Client(args.host, mode="attach")
                    c.env.update(env)
                    clients.append(stack.enter_context(c))
                result = exercise(clients, log)
            result["gui"] = json.loads(proc.communicate(timeout=20)[0])
            assert proc.returncode == 0
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            proc.stdout.close()
            print(log.read_text(errors="replace"), file=sys.stderr)
    result["isolated"], result["preparingUI"] = isolated_and_window(args, env, work)
    result.update(frozen=frozen, desktop=sha(args.desktop), host=sha(args.host), runtime=sha(args.runtime),
                  packages={p.name: sha(p) for p in archives})
    path = "playback-concurrency.json" if frozen else "dev-playback-concurrency.json"
    save(Path(os.environ["CUTRANS_PROOF_DIR"]) / path, result)
    print(result["patch_read_ns"], result["stop_close_reuse_and_patch_ns"], result["streams"]["reference"])


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for key in ("desktop", "host", "runtime"):
        p.add_argument("--" + key, type=Path)
    args = p.parse_args()
    frozen = not any(vars(args).values())
    if frozen:
        verify()
        args.desktop = release / app / binary
        args.host = release / app / headless
        args.runtime = release / "Runtime" / compiler
    elif not all(vars(args).values()):
        p.error("pass all of --desktop, --host, --runtime")
    for key, value in vars(args).items():
        setattr(args, key, value.resolve(strict=True))
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        run(args, release / "SDK" if frozen else ROOT / "sdk", Path(tmp), frozen)
