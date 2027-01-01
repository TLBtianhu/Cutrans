"""Exercise the NanoUI source chooser and copy with real five-second callbacks.

    python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/environment/organize_slow.py

For an earlier frozen build use --release PATH --baseline. This records the
same checks without requiring a responsive UI. For a development build use
--desktop PATH --host PATH --sdk PATH --runtime PATH together.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import select
import socket
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services
from sdk_fixture import dependency
from playback.audio_meter import now_ns

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE.parents[1] / "tools"))
from freeze import app, binary, compiler, embedded, headless, release, save, sha, verify


def options():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for name in ("release", "desktop", "host", "runtime", "sdk"):
        p.add_argument("--" + name, type=lambda path: Path(path).resolve(strict=True))
    p.add_argument("--baseline", action="store_true")
    args = p.parse_args()
    paths = args.desktop, args.host, args.runtime, args.sdk
    if any(paths):
        if not all(paths) or args.release:
            p.error("Specify --release or all four development paths")
    else:
        if not args.release:
            verify()
        root = args.release or release
        args.desktop, args.host = root / app / binary, root / app / headless
        args.sdk, args.runtime = root / "SDK", root / embedded / compiler
    return args


def seed(c, sdk, env, work):
    for source in (dependency(sdk, "ct.media"), HERE / "parallel"):
        package = work / (source.name + ".cti")
        cmd = [sys.executable, "-B", sdk / "pack.py", source, package]
        if source.name == "parallel":
            cmd.extend(["--lib", dependency(sdk, "ct.media")])
        subprocess.run(cmd, env=env, cwd=work, check=True, stdout=subprocess.DEVNULL)
        c.call("install", path=str(package))
    for name in ("edit", "other", "slow"):
        c.call("env.create", environment=name)
        key = c.call("open", environment=name)["space"]
        delay = 79 if name == "slow" else 0
        item = c.call("create", space=key, plugin="test.parallel", title="Root-" + name,
                      values=dict(other=delay, validate=delay, note=name))
        assert item["id"] == 1
        c.call("env.flush", space=key)
        c.call("close", space=key)


def monitor(proc, sock, connect, targets):
    # NanoUI target files are observations of frames, not time estimates based
    # on the requested script delays. The C probe and now_ns share a clock.
    frames, callbacks = {}, []

    def change():
        sent = now_ns()
        with connect("attach") as writer, connect("attach") as reader:
            key = writer.call("open", environment="other")["space"]
            rev = writer.call("patch", space=key, id=1, patches=[
                dict(op="replace", path="/other", value=101)])["revision"]
            read = reader.call("read", space=key, id=1)
            assert read["value"]["other"] == 101 and read["revision"] == rev, read
            return dict(sent=sent, received=now_ns(), read=read)

    def join():
        with connect("attach") as operator:
            sent = now_ns()
            key = operator.call("open", environment="slow")["space"]
            return dict(sent=sent, received=now_ns(), space=key)

    deadline = time.monotonic() + 45
    editing = joining = None
    with ThreadPoolExecutor(2) as pool:
        while "finish" not in frames:
            for name, path in targets.items():
                if name not in frames and path.exists() and path.stat().st_size:
                    frames[name] = now_ns()
            if proc.poll() is not None or time.monotonic() > deadline:
                raise AssertionError((proc.returncode, frames, callbacks))
            if not select.select([sock], [], [], .005)[0]:
                continue
            entry, edge, stamp, thread, main = sock.recv(512).decode().split()
            assert entry == "ct_validate", entry
            if edge == "begin":
                phase = "copy" if "selected" in frames else "inspect"
                callbacks.append(dict(phase=phase, start=int(stamp), thread=thread, main=main == "1"))
                if phase == "copy" and editing is None:
                    editing = pool.submit(change)
                    joining = pool.submit(join)
            else:
                active = next(c for c in callbacks if c["thread"] == thread and "end" not in c)
                active["end"] = int(stamp)
                assert active["end"] - active["start"] >= 5_000_000_000
        assert editing and joining, (frames, callbacks)
        edit = editing.result(timeout=2)
        opened = joining.result(timeout=2)
    # Do not call open here. It could create a new space, masking a mistaken
    # close of the other operator's space when the chooser finishes.
    with connect("attach") as reader:
        live = reader.call("env.list")["spaces"]
        kept = any(s["space"] == opened["space"] and s["environment"] == "slow" for s in live)
        if kept:
            source = reader.call("read", space=opened["space"], id=1)
            assert source["value"]["note"] == "slow"
    return dict(frames=frames, callbacks=callbacks, edit=edit, opened=opened, spaces=live, kept=kept)


def run(args, work, proof):
    sys.path.insert(0, str(args.sdk))
    from client import Client
    env = dict(os.environ, HOME=str(work), TMPDIR=str(work) + "/", CFFIXED_USER_HOME=str(work),
               CUTRANS_HOME=str(work / "profile"), CUTRANS_RUNTIME=str(args.runtime))
    env.pop("CUTRANS_PROBE_FD", None)

    prepare_services(args.host, env['CUTRANS_HOME'], env=env)
    def connect(mode="isolated"):
        client = Client(args.host, home=env["CUTRANS_HOME"], mode=mode)
        client.env.update(env)
        return client

    with connect() as c:
        seed(c, args.sdk, env, work)
    stem = "organize-slow-baseline" if args.baseline else "organize-slow"
    targets = {key: work / (key + ".json")
               for key in ("start", "inspect", "selected", "copy", "published", "finish")}
    script = ("live:0.4;id:tab/organize;click:跨环境复制;live:0.3;"
              f"targets:{targets['start']};live:0.1;click:slow;live:0.35;targets:{targets['inspect']};"
              f"live:0.6;click:Root-slow;targets:{targets['selected']};live:0.15;"
              f"click:复制所选合成;live:0.3;targets:{targets['copy']};live:5.9;targets:{targets['published']};"
              f"live:5.1;targets:{targets['finish']};live:1.5")
    cmd = [args.desktop, "--studio", "--silent", "--environment", "edit", "--id", "1",
           "--nanoui-dark", f"--nanoui-snapshot={proof / (stem + '.png')}", f"--nanoui-script={script}"]
    sock, child = socket.socketpair(type=socket.SOCK_DGRAM)
    with sock, child:
        proc = subprocess.Popen(cmd, cwd=work, env=dict(env, CUTRANS_PROBE_FD=str(child.fileno())),
                                pass_fds=(child.fileno(),), stdout=subprocess.PIPE)
        child.close()
        try:
            report = monitor(proc, sock, connect, targets)
            out = proc.communicate(timeout=8)[0]
            assert proc.returncode == 0, proc.returncode
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            proc.stdout.close()
    window = json.loads(out)
    with connect() as c:
        reopened = {}
        for name in ("edit", "slow", "other"):
            key = c.call("open", environment=name)["space"]
            reopened[name] = c.call("state", space=key)["comps"]
    frames = report["frames"]
    copy = next(c for c in report["callbacks"] if c["phase"] == "copy")
    start, end = copy["start"], copy["end"]
    # An independent open must not spend five seconds queued behind GUI
    # verification before starting its own five-second callback.
    overlap = max([0] + [min(end, c["end"]) - c["start"] for c in report["callbacks"]
                         if c["thread"] != copy["thread"] and c["start"] >= report["opened"]["sent"]])
    controls = {name: json.loads(path.read_bytes()) for name, path in targets.items()}
    checks = dict(
        inspectNoValidation=all(c["phase"] != "inspect" for c in report["callbacks"]),
        worker=not copy["main"],
        guiDuringValidation=start < frames["copy"] < end and
        any(item["id"] == "tab/organize" and item["selected"] for item in controls["copy"]),
        mcpDuringValidation=start < report["edit"]["sent"] <= report["edit"]["received"] < end,
        simultaneousOpen=start < report["opened"]["sent"] < end,
        validatorsOverlap=overlap > 0,
        sourceRetained=report["kept"],
        destinationPublished=any(item["id"] == "composition/2" and item["selected"]
                                 for item in controls["published"]),
        copied=window["id"] == 2 and set(reopened["edit"]) == {"1", "2"} and
        reopened["edit"]["2"]["values"] == reopened["slow"]["1"]["values"],
        originalKept=set(reopened["slow"]) == {"1"} and reopened["edit"]["1"]["values"]["note"] == "edit",
        otherSaved=reopened["other"]["1"]["values"]["other"] == 101)
    elapsed = dict(inspect=(frames["inspect"]-frames["start"])/1e6,
                   gui=(frames["copy"]-start)/1e6, mcp=(report["edit"]["received"]-start)/1e6,
                   open=(report["opened"]["received"]-report["opened"]["sent"])/1e6,
                   overlap=overlap/1e6)
    report.update(checks=checks, elapsed_ms=elapsed, window=window, reopened=reopened,
                  sha256={p.name: sha(p) for p in (args.desktop, args.host, args.runtime, args.sdk / "pack.py")})
    save(proof / (stem + ".json"), report)
    print(stem, checks, elapsed, flush=True)
    assert all(checks.values()) or args.baseline, report


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        run(options(), Path(tmp), Path(os.environ["CUTRANS_PROOF_DIR"]))
