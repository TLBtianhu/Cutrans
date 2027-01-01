"""Exercise imports and exports over two MCP clients attached to a hidden NanoUI desktop.

Run with dev_task.py run and --desktop, --host and --runtime from the same build.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services

HERE = Path(__file__).resolve().parents[1]


def sha(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def milliseconds(before):
    return round((time.perf_counter() - before) * 1e3, 3)


def exercise(args, home):
    sys.path.insert(0, str(args.sdk))
    from client import Client
    profile = home / "profile"
    env = dict(os.environ, CUTRANS_RUNTIME=str(args.runtime), HOME=str(home), TMPDIR=str(home) + "/",
               CUTRANS_HOME=str(profile), CFFIXED_USER_HOME=str(home))

    prepare_services(args.host, profile, env=env)
    def connect(mode="attach"):
        c = Client(args.host, home=profile, mode=mode)
        c.env.update(env)
        return c

    data = home / "data.bin"
    with data.open("wb") as f:
        block = bytes(range(256)) * 4096
        for _ in range(128):
            f.write(block)
    out = home / "export"
    out.mkdir()
    dest = out / "data.bin"
    with connect("isolated") as c:
        package = home / "jobs.cti"
        subprocess.run([sys.executable, "-B", args.sdk / "pack.py", HERE / "fixtures/jobs.demo", package],
                       cwd=home, env=env, check=True, stdout=subprocess.DEVNULL)
        c.call("install", path=str(package))
        c.call("env.create", environment="launch")
        space = c.call("open", environment="launch")["space"]
        c.call("create", space=space, plugin="demo.jobs")
    report = dict(host=sha(args.host), desktop=sha(args.desktop), bytes=data.stat().st_size)
    app = subprocess.Popen([args.desktop, "--studio", "--silent", "--environment", "launch", "--id", "1",
                            "--nanoui-wait=6", f"--nanoui-snapshot={home / 'schedule.png'}"],
                           cwd=home, env=env, stdout=subprocess.PIPE)
    try:
        deadline = time.monotonic() + 12
        while True:
            ping = subprocess.run([args.host, "mcp", "--attach"],
                                  input=b'{"jsonrpc":"2.0","id":1,"method":"ping"}\n',
                                  capture_output=True, env=env, timeout=3)
            if ping.returncode == 0:
                break
            assert time.monotonic() < deadline and app.poll() is None
            time.sleep(.04)
        with connect() as a, connect() as b, ThreadPoolExecutor(1) as worker:
            space = a.call("blank")["space"]
            t = time.perf_counter()
            future = worker.submit(a.call, "asset.import", space=space, path=str(data))
            time.sleep(.02)
            before = time.perf_counter()
            state = b.call("assets", space=space)
            report["parallel_read_ms"] = milliseconds(before)
            assert not state["items"] and not future.done()
            asset = future.result()
            report["import_ms"] = milliseconds(t)
            assert asset["id"] == 1 and asset["revision"] == 1
            t = time.perf_counter()
            future = worker.submit(a.call, "asset.export", space=space, path=str(dest), id=1)
            # Atomic writes use a temporary file in an otherwise empty
            # directory. Close only after we know export has really begun.
            while not list(out.iterdir()) and not future.done():
                time.sleep(.00025)
            assert not dest.exists()
            before = time.perf_counter()
            b.call("close", space=space)
            report["close_ms"] = milliseconds(before)
            report["closed_while_saving"] = not dest.exists()
            saved = future.result()
            report["export_ms"] = milliseconds(t)
            assert saved["sha"] == sha(data) == sha(dest)
            assert report["closed_while_saving"], report
        app.communicate(timeout=12)
        assert app.returncode == 0
        return report
    finally:
        if app.poll() is None:
            app.kill()
            app.wait()
        app.stdout.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for name in ("desktop", "host", "runtime", "sdk"):
        parser.add_argument("--" + name, type=lambda v: Path(v).resolve(strict=True), required=name != "sdk",
                            default=HERE.parents[1] / "sdk" if name == "sdk" else None)
    options = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as folder:
        result = exercise(options, Path(folder))
    print(result)
    (Path(os.environ["CUTRANS_PROOF_DIR"]) / "asset-concurrent.json").write_text(json.dumps(result, indent=2) + "\n")
