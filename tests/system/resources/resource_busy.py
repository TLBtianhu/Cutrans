"""Check temporary spaces and file leases using two real desktop clients."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services
from resources.resource_choices import Client, ToolError, packages
from resources import leases


def check(desktop, host, runtime, tmp):
    profile = tmp / "profile"
    env = dict(os.environ, CUTRANS_RUNTIME=str(runtime), HOME=str(tmp), TMPDIR=str(tmp) + "/",
               CUTRANS_HOME=str(profile))
    result = {}

    prepare_services(host, profile, env=env)
    def connect(mode="attach"):
        c = Client(host, home=profile, mode=mode)
        c.env.update(env)
        return c

    def occupied(c, key):
        try:
            c.call("uninstall", plugin="test.ground")
        except ToolError as exc:
            assert exc.payload["err"] == "PackageInUse", exc.payload
            result[key] = exc.payload["message"]
        else:
            raise AssertionError("removed a busy package")

    owner, _, ground = packages(tmp)
    hold, changed = leases.fixtures(tmp)
    with connect("isolated") as c:
        for path in (owner, ground, hold):
            c.call("install", path=path)
        c.call("env.create", environment="launch")
        space = c.call("open", environment="launch")["space"]
        c.call("create", space=space, plugin="test.material")
        scratch = c.call("blank")["space"]
        c.call("create", space=scratch, plugin="test.material", values=dict(face="test.ground/clay"))
        occupied(c, "temporary")
        assert f"临时空间 {scratch}" in result["temporary"], result
    # Coordinate two connections to the same desktop while a reader is in flight.
    channel, child = socket.socketpair()
    with channel, child:
        channel.settimeout(5)
        app = subprocess.Popen(
            [desktop, "--studio", "--silent", "--environment", "launch", "--id", "1",
             "--nanoui-wait=6", f"--nanoui-snapshot={tmp / 'window.png'}"],
            cwd=tmp, env=dict(env, CT_LEASE_TEST=str(child.fileno())), pass_fds=(child.fileno(),),
            stdout=subprocess.PIPE)
        try:
            child.close()
            deadline = time.monotonic() + 10
            ping = b'{"jsonrpc":"2.0","id":1,"method":"ping"}\n'
            while subprocess.run([host, "mcp", "--attach"], capture_output=True, input=ping,
                                 env=env, timeout=3).returncode:
                assert time.monotonic() < deadline and app.poll() is None
                time.sleep(.04)
            with connect() as a, connect() as b, ThreadPoolExecutor(1) as worker:
                leases.exercise(a, b, worker, channel, ground, changed, occupied, result)
            app.communicate(timeout=10)
            assert app.returncode == 0
        finally:
            if app.poll() is None:
                app.kill()
                app.wait()
            app.stdout.close()
    with connect("isolated") as c:
        assert "test.ground" not in {row["name"] for row in c.call("library")["packages"]}
    result["released"] = True
    (Path(os.environ["CUTRANS_PROOF_DIR"]) / "resource-busy.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(result)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as scratch:
        check(*(Path(p).resolve() for p in sys.argv[1:]), Path(scratch))
