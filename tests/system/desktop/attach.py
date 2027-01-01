"""Exercise two MCP stdio proxies against one real, hidden NanoUI event loop.

Run in a managed task with --desktop, --host, and --runtime (LLVM library).
The desktop and all agents use a temporary home. No running user window is used.
"""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "sdk"))
from client import Client, ToolError


def exercise(desktop, host, runtime, work):
    home = work / ("profile-" + "long" * 22)
    env = dict(os.environ, CUTRANS_HOME=str(home), CUTRANS_RUNTIME=str(runtime),
               HOME=str(work), TMPDIR=str(work) + "/")
    environment = "附加连接"
    editor = "demo.dial/main"
    proxy = [host, "mcp", "--attach"]
    ping = b'{"jsonrpc":"2.0","id":1,"method":"ping"}\n'

    def probe():
        return subprocess.run(proxy, input=ping, capture_output=True, env=env, timeout=4)

    prepare_services(host, home, env=env)
    def client(mode="attach"):
        c = Client(host, home=home, mode=mode)
        c.env.update(env)
        return c

    def stale(c, **pointer):
        try:
            c.call("pointer", **pointer)
        except ToolError as err:
            assert err.payload["err"] == "InvalidObservation", err
        else:
            raise AssertionError("a different transport connection accepted the gesture")

    def checksum(path):
        return hashlib.sha256(path.read_bytes()).hexdigest()

    assert probe().returncode != 0
    with client("isolated") as c:
        for package in ("demo.scale", "demo.dial"):
            archive = work / (package + ".cti")
            dependencies = ["--lib", ROOT / "sdk/example/demo.scale"] if package == "demo.dial" else []
            subprocess.run([sys.executable, "-B", ROOT / "sdk/pack.py",
                            ROOT / "sdk/example" / package, archive, *dependencies],
                           cwd=work, env=env, check=True, stdout=subprocess.DEVNULL)
            c.call("install", path=str(archive))
        c.call("env.create", environment=environment)
        s = c.call("open", environment=environment)["space"]
        target = c.call("create", space=s, plugin="demo.dial")["id"]

    snapshot = work / "attached.png"
    app = subprocess.Popen([desktop, "--studio", "--silent", "--environment", environment,
                            "--id", str(target), "--nanoui-wait=6", f"--nanoui-snapshot={snapshot}"],
                           cwd=work, env=env, stdout=subprocess.PIPE)
    stalled = []
    try:
        deadline = time.monotonic() + 12
        while True:
            attempt = probe()
            if attempt.returncode == 0:
                assert json.loads(attempt.stdout)["id"] == 1
                break
            assert app.poll() is None and time.monotonic() < deadline, attempt.stderr
            time.sleep(.06)

        # Neither a partial line nor a blocked output pipe may stall the GUI.
        for payload in (b'{"jsonrpc":', ping.replace(b'"ping"', b'"tools/list"') * 120):
            p = subprocess.Popen(proxy, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL, env=env)
            stalled.append(p)
            p.stdin.write(payload)
            p.stdin.flush()

        # Frames larger than the stdio limit are drained through the newline.
        # A valid second packet in the same write still receives its reply.
        oversized = b"x" * ((32 << 20) + 1) + b"\n" + ping
        recovered = subprocess.run(proxy, input=oversized, capture_output=True, env=env,
                                   timeout=5, check=True)
        bad, good = map(json.loads, recovered.stdout.splitlines())
        assert bad["error"]["code"] == -32700 and good["id"] == 1

        with client() as a, client("auto") as b:
            space = a.call("open", environment=environment)["space"]
            assert b.call("open", environment=environment)["space"] == space
            assert {"space": space, "environment": environment} in a.call("env.list")["spaces"]
            assert a.call("state", space=space)["revision"] == 1
            # Deliberately identical public view names on different transports.
            scope = dict(space=space, observer="shared", viewId="same")
            item = dict(scope, id=target)
            draw = dict(item, editor=editor, request={"width": 100, "height": 20})
            a.call("view", **item, editor=editor, settings={"guides": False})
            assert not b.call("state", **scope)["view"]
            frame = a.call("observe", **draw)
            assert base64.b64decode(frame["image"], validate=True).startswith(b"\x89PNG\r\n\x1a\n")
            first = frame["observation"]
            a.call("pointer", **scope, observation=first, x=55, y=3, phase="down")
            assert a.call("observe", **item, preview=True)["value"]["reading"] == .55
            assert b.call("observe", **item, preview=True)["value"]["reading"] == .25
            assert a.call("observe", **item)["value"]["reading"] == .25
            stale(b, **scope, observation=first, x=60, y=3, phase="up", _client="mcp-1")
            second = b.call("observe", **draw)["observation"]
            b.call("pointer", **scope, observation=second, x=40, y=3, phase="down")
            a.close()
            with client() as fresh:
                stale(fresh, **scope, observation=first, x=60, y=3, phase="up")
                assert fresh.call("state", **scope)["revision"] == 1
                assert not fresh.call("observe", **item, preview=True)["preview"]
                b.call("pointer", **scope, observation=second, x=75, y=3, phase="up")
                assert fresh.call("observe", **item)["value"]["reading"] == .75
                assert fresh.call("undo", space=space)["revision"] == 3
                assert b.call("observe", **item)["value"]["reading"] == .25
                assert b.call("redo", space=space)["revision"] == 4
                assert fresh.call("observe", **item)["value"]["reading"] == .75
            for p in stalled:
                p.kill()
                p.communicate(timeout=3)
            assert b.request("ping") == {}
        # A live proxy must not silently reconnect or replay a write as
        # an isolated session when its owning desktop has exited.
        with subprocess.Popen(proxy, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, env=env) as orphan:
            orphan.stdin.write(ping)
            orphan.stdin.flush()
            assert json.loads(orphan.stdout.readline())["id"] == 1
            assert app.wait(timeout=15) == 0 and snapshot.is_file()
            window = json.load(app.stdout)
            assert window["space"] == space and window["id"] == target, window
            assert window["revision"] == 4 and not window["message"], window
            assert orphan.wait(timeout=3) != 0
            assert b"DesktopDisconnected" in orphan.stderr.read()

        assert probe().returncode != 0
        with client("isolated") as reopened:
            space = reopened.call("open", environment=environment)["space"]
            result = reopened.call("observe", space=space, id=target)
            assert result["revision"] == 4 and result["value"]["reading"] == .75
        return dict(desktop=checksum(desktop), host=checksum(host), runtime=checksum(runtime),
                    window=window, revision=4, reading=.75, shared_undo=True, old_token_rejected=True,
                    oversized_line_recovered=True,
                    blocked_input_and_output=True, disconnect_cancelled=True,
                    other_gesture_committed=True, proxy_exited_with_desktop=True)
    finally:
        for p in stalled:
            if p.poll() is None:
                p.kill()
                p.communicate(timeout=3)
        if app.poll() is None:
            try:
                app.wait(timeout=10)
            except subprocess.TimeoutExpired:
                app.kill()
                app.wait()
        app.stdout.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--desktop", type=Path, required=True)
    parser.add_argument("--host", type=Path, required=True)
    parser.add_argument("--runtime", type=Path, required=True)
    args = parser.parse_args()

    def timeout(*_):
        raise TimeoutError("attached MCP test timed out")

    signal.signal(signal.SIGALRM, timeout)
    signal.alarm(70)
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as temp:
        report = exercise(args.desktop.resolve(), args.host.resolve(), args.runtime.resolve(), Path(temp))
        proof = Path(os.environ["CUTRANS_PROOF_DIR"])
        (proof / "attach.json").write_text(json.dumps(report, indent=2) + "\n")
        print(report)


if __name__ == "__main__":
    main()
