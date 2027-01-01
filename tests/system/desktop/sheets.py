"""A native rename sheet should neither block MCP nor overwrite a newer title."""
import argparse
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
from playback.playback import ROOT, HERE
import disk
sys.path.insert(0, str(ROOT / "tools"))
from freeze import app, binary, compiler, headless, release, save, sha, verify


def test(args, work, proof):
    sys.path.insert(0, str(args.sdk))
    from client import Client
    home = work / "profile"
    env = dict(os.environ, CUTRANS_HOME=str(home), CUTRANS_RUNTIME=str(args.runtime),
               TMPDIR=str(work) + "/", HOME=str(work), CFFIXED_USER_HOME=str(work))

    prepare_services(args.host, home, env=env)
    def connect(mode):
        c = Client(args.host, home=home, mode=mode)
        c.env.update(env)
        return c

    helper = work / "sheets.dylib"
    subprocess.run(["/usr/bin/clang", "-dynamiclib", "-Wall", "-Wextra", "-Werror",
                    HERE / "desktop/sheets.m", "-framework", "AppKit", "-o", helper], check=True, cwd=work)
    with connect("isolated") as c:
        for name in ("demo.scale", "demo.dial"):
            package = work / (name + ".cti")
            deps = ["--lib", args.sdk / "example/demo.scale"] if name == "demo.dial" else []
            subprocess.run([sys.executable, "-B", args.sdk / "pack.py",
                            args.sdk / "example" / name, package, *deps],
                           cwd=work, env=env, check=True, stdout=subprocess.DEVNULL)
            c.call("install", path=str(package))
        c.call("env.create", environment="test")
        space = c.call("open", environment="test")["space"]
        c.call("create", space=space, plugin="demo.dial", title="初始")

    report = dict(desktop=sha(args.desktop), host=sha(args.host), probe=sha(helper))
    for scenario in ("normal", "conflict", "closed"):
        command = [args.desktop, "--studio", "--silent", "--environment", "test", "--id", "1",
                   f"--nanoui-snapshot={work}/{scenario}.png",
                   "--nanoui-script=wait:0.2;id:composition/rename;live:2.4"]
        sock, child = socket.socketpair()
        with sock, child, sock.makefile("rb") as events:
            sock.settimeout(10)
            params = dict(env, DYLD_INSERT_LIBRARIES=str(helper), CUTRANS_TEST_SHEET_FD=str(child.fileno()))
            proc = subprocess.Popen(command, cwd=work, env=params, pass_fds=(child.fileno(),), stdout=subprocess.PIPE)
            child.close()
            try:
                assert events.readline() == b"open\n", (scenario, proc.poll())
                with connect("attach") as c:
                    started = time.monotonic_ns()
                    space = c.call("open", environment="test")["space"]
                    state = c.call("state", space=space)
                    rev = state["revision"]
                    if scenario == "conflict":
                        rev = c.call("rename", space=space, id=1, title="来自另一连接", revision=rev)["revision"]
                        assert c.call("state", space=space)["comps"]["1"]["title"] == "来自另一连接"
                    if scenario == "closed":
                        c.call("close", space=space)
                        assert c.call("open", environment="test")["space"] != space
                    ns = time.monotonic_ns() - started
                    assert ns < 1_000_000_000, ns
                    sock.sendall(b"a")
                raw = proc.communicate(timeout=15)[0]
                assert proc.returncode == 0
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
                proc.stdout.close()
        window = json.loads(raw)
        saved = disk.read(home / "Environments/test")
        title = saved["comps"]["1"]["title"]
        assert title == ("来自窗口" if scenario == "normal" else "来自另一连接"), (scenario, title, window)
        assert saved["revision"] == rev + int(scenario == "normal"), (saved, window)
        if scenario == "normal":
            assert not window["message"], window
        else:
            assert window["message"], window
        if scenario == "closed":
            assert not window["space"] and window["zone"] == "home", window
        report[scenario] = dict(title=title, revision=saved["revision"], mcp_ns=ns,
                                gui_message=window["message"], zone=window["zone"])
        print(scenario, report[scenario], flush=True)
    save(proof / "sheets.json", report)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("desktop", "host", "runtime", "sdk"):
        parser.add_argument("--" + flag, type=Path)
    args = parser.parse_args()
    if not any(vars(args).values()):
        verify()
        args.desktop, args.host = release / app / binary, release / app / headless
        args.runtime, args.sdk = release / "Runtime" / compiler, release / "SDK"
    if not all((args.desktop, args.host, args.runtime)):
        parser.error("pass --desktop, --host and --runtime together")
    args.sdk = args.sdk or ROOT / "sdk"
    for name, path in vars(args).items():
        setattr(args, name, path.resolve(strict=True))
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as temp:
        test(args, Path(temp), Path(os.environ["CUTRANS_PROOF_DIR"]))


if __name__ == "__main__":
    main()
