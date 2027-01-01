"""Run under dev_task.py run. Pass --host, --runtime and --sdk to test a particular delivery."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import socket
import statistics
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services
from sdk_fixture import dependency

HERE = Path(__file__).resolve().parents[1]
ROOT = HERE.parents[1]


def ms(before):
    return round((time.perf_counter() - before) * 1000, 3)


def sha(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def jobs(c, commands):
    s = c.call("blank")["space"]

    def call(op, **args):
        return c.call(op, space=s, **args)

    left, right = [call("create", plugin="demo.jobs", values={"seed": n})["id"] for n in (5, 9)]

    def enqueue(target, steps):
        return call("job.start", id=target, name="bake", args={"steps": steps, "mode": "ignore"})["job"]

    def logical_state(key):
        return call("job.status", job=key)["status"]

    def wait(keys, expected):
        start = time.perf_counter()
        while True:
            states = [logical_state(k) for k in keys]
            if states == expected:
                return ms(start)
            assert all(v in ("queued", "running", "ready") for v in states) and ms(start) < 8000, states
            time.sleep(.005)

    first = enqueue(left, 50)
    serial = enqueue(left, 10)
    second = enqueue(right, 50)
    both = wait([first, serial, second], ["running", "queued", "running"])
    call("job.cancel", job=serial)
    finished = wait([first, second], ["ready", "ready"])
    assert not call("state")["assets"]
    staged = [call("job.observe", job=k)["value"]["sample"] for k in (first, second)]
    assert staged[0] == staged[1], staged
    assigned = [call("job.commit", job=k)["createdAssets"] for k in (second, first)]
    assert len(set(assigned[0] + assigned[1])) == 4, assigned
    for target, ids, n in [(left, assigned[1], 5), (right, assigned[0], 9)]:
        values = call("read", id=target)["value"]
        assert values["result"] == n and [values["caption"], values["sample"]] == ids
    pending = [enqueue(left, 30), enqueue(right, 30)]
    wait(pending, ["running", "running"])
    started = time.perf_counter()
    call("close")
    commands["jobs"] = dict(time_to_overlap_ms=both, both_finished_ms=finished, same_target_serial=True,
                            temporary_ids=staged, adopted=assigned, close_two_active_ms=ms(started))


def cold(home, client, commands, root):
    from client import ToolError
    env = home / "Environments/cold"
    folder = env / "Assets"
    folder.mkdir()
    asset = folder / "2.bin"
    with asset.open("wb") as f:
        block = bytes(range(256)) * 4096
        for _ in range(128):
            f.write(block)
    table = env / "environment.json"
    fields = json.loads(table.read_bytes())
    size = asset.stat().st_size
    fields["assets"]["2"] = dict(title="voice.bin", file="Assets/2.bin", size=size, sha256=sha(asset))
    table.write_text(json.dumps(fields))
    (env / 'next').write_text('3\n')
    def rss(c):
        return int(subprocess.check_output(["ps", "-o", "rss=", "-p", str(c.process.pid)]))
    opens, memory = [], []
    for _ in range(4):
        with client() as c:
            start_rss = rss(c)
            before = time.perf_counter()
            key = c.call("open", environment="cold")["space"]
            opens.append(ms(before))
            memory.append(rss(c) - start_rss)
            assert c.call("state", space=key)["assets"]["2"]["size"] == size
            if len(opens) == 4:
                before = time.perf_counter()
                dest = root / 'checked.bin'
                c.call("asset.export", space=key, id=2, path=str(dest))
                export_ms = ms(before)
                assert sha(dest) == fields["assets"]["2"]["sha256"]
            c.call("close", space=key)
    with asset.open("r+b") as f:
        f.seek(size-16)
        f.write(b"changed")
    with client() as c:
        key = c.call("open", environment="cold")["space"]
        for op, args in (("asset.export", {"id":2}), ("env.export", {})):
            dest = root / (op + "-rejected")
            try:
                c.call(op, space=key, path=str(dest), **args)
            except ToolError as error:
                assert "AssetDigestMismatch" in str(error), error
            else:
                raise AssertionError("allowed damaged asset")
            assert not dest.exists()
    # Reading metadata must not open even a single media file.
    asset.unlink()
    commands["cold"] = dict(bytes=size, fresh_process_opens_ms=opens, median_ms=statistics.median(opens),
                            rss_growth_KiB=memory, verify_plus_export_ms=export_ms, corrupt_rejected=True)


def scheduling(exe, env, packages, commands):
    parent, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
    with parent, child:
        parent.settimeout(15)
        proc = subprocess.Popen([exe, *packages], stdin=subprocess.PIPE, stderr=subprocess.PIPE,
                                env={**env, "CUTRANS_PROBE_FD":str(child.fileno())}, pass_fds=(child.fileno(),))
        try:
            def marker(edge):
                line = parent.recv(512).decode().split()
                assert line[:2] == ["ct_render", edge], line
                return int(line[2])
            begins = [marker("begin") for _ in range(4)]
            proc.stdin.write(b"4")
            proc.stdin.flush()
            ends = [marker("end") for _ in range(4)]
            stdout, err = proc.communicate(timeout=10)
            assert proc.returncode == 0, err
            lines = [line for line in err.decode().splitlines() if line.startswith("timing ")]
            lookup, sent, done = map(int, lines[-1].split()[1:])
            assert max(begins) <= sent <= done < min(ends), (begins, sent, done, ends)
            parent.setblocking(False)
            try:
                extra = parent.recv(512)
            except BlockingIOError:
                pass
            else:
                raise AssertionError(extra)
            commands["observations"] = dict(fast_ms=(done-sent)/1e6, four_overlap_ms=(min(ends)-max(begins))/1e6,
                                            subscriptions=6, callbacks=len(begins), one_cancelled=True,
                                            metadata_without_asset_ms=lookup/1e6)
        except Exception:
            proc.kill()
            print(proc.communicate()[-1].decode(), file=sys.stderr)
            raise


def compare(baseline, host, commands, root, runtime):
    """No plugins. Different processes, identical payloads, ordinary OS page cache."""
    from client import Client
    import shutil
    payload = root / "checked.bin"
    summary = {"bytes": payload.stat().st_size, "file_cache": "uncontrolled"}
    for tag, executable in (("baseline", baseline), ("current", host)):
        home = root / tag

        prepare_services(executable.resolve(), home, runtime=runtime)
        def client():
            c = Client(executable.resolve(), home=home, mode="isolated")
            c.env.update(HOME=str(root), TMPDIR=str(root)+"/", CUTRANS_RUNTIME=str(runtime))
            return c

        with client() as c:
            c.call("env.create", environment="empty")
        env = home/"Environments/empty"
        table = env/"environment.json"
        (env/"Assets").mkdir()
        shutil.copyfile(payload, env/"Assets/1.bin")
        manifest = json.loads(table.read_bytes())
        manifest["assets"]["1"] = dict(title="test.bin", file="Assets/1.bin", size=summary["bytes"], sha256=sha(payload))
        table.write_text(json.dumps(manifest))
        (env/"next").write_text("2\n")
        timings, memory = [], []
        for _ in range(5):
            with client() as c:
                def rss():
                    return int(subprocess.check_output(["ps", "-o", "rss=", "-p", str(c.process.pid)]))
                before = rss()
                t0 = time.perf_counter()
                key = c.call("open", environment="empty")["space"]
                timings.append(ms(t0))
                memory.append(rss()-before)
                assert c.call("state", space=key)["assets"]["1"]["size"] == summary["bytes"]
                c.call("close", space=key)
        summary[tag] = dict(binary=sha(executable), opens_ms=timings, median_ms=statistics.median(timings),
                            rss_added_KiB=memory)
    commands["comparison"] = summary


def main():
    task = Path(os.environ["CUTRANS_TASK_DIR"])
    bins = task / "build/bin"
    parser = argparse.ArgumentParser()
    parser.add_argument("--sdk", type=Path, default=ROOT/"sdk")
    parser.add_argument("--host", type=Path, default=bins/"cutrans-headless")
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument("--baseline", type=Path, help="Optional earlier signed headless app for a cold-open A/B")
    args = parser.parse_args()
    sdk = args.sdk.resolve()
    sys.path.insert(0, str(sdk))
    from client import Client
    result = dict(mcp_host=sha(args.host))
    subprocess.run(["zig", "build", "--build-file", HERE / "desktop/build.zig", "--prefix", bins.parent,
                    "-Doptimize=ReleaseFast", "scheduling"], cwd=ROOT, check=True)
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        root = Path(tmp)
        home = root / "profile"
        env = dict(os.environ, CUTRANS_HOME=str(home), HOME=tmp, TMPDIR=tmp+"/", CUTRANS_RUNTIME=str(args.runtime.resolve()))
        prepare_services(args.host, home, env=env)
        def client():
            c = Client(args.host, home=home, mode="isolated")
            c.env.update(env)
            return c
        def pack(folder, *extra):
            out = root / (folder.name+".cti")
            subprocess.run([sys.executable, "-B", sdk/"pack.py", folder, out, *extra],
                           check=True, cwd=root, env=env, stdout=subprocess.DEVNULL)
            return out
        jobs_cti = pack(HERE/"fixtures/jobs.demo")
        with client() as c:
            c.call("install", path=str(jobs_cti))
            jobs(c, result)
            c.call("env.create", environment="cold")
            space = c.call("open", environment="cold")["space"]
            c.call("create", space=space, plugin="demo.jobs", title="Sample")
            c.call("close", space=space)
        cold(home, client, result, root)
        if args.baseline:
            compare(args.baseline, args.host, result, root, args.runtime.resolve())
        packages = [pack(dependency(sdk, "ct.media")), pack(HERE/"parallel", "--lib",dependency(sdk, "ct.media"))]
        scheduling(bins/"cutrans-scheduling", env, packages, result)
    print(json.dumps(result))
    (Path(os.environ["CUTRANS_PROOF_DIR"])/"scheduling.json").write_text(json.dumps(result, indent=2)+"\n")

if __name__ == "__main__":
    main()
