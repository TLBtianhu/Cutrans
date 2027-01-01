"""Test CUT writes, concurrent MCP edits and draft ownership in NanoUI.

Inside an existing managed task, use the signed release and its public SDK:
    python3 -B tools/dev_task.py run "$TASK" -- python3 -B tests/system/editing/cut_slow.py
For a development build append:
    --desktop "$D" --host "$H" --runtime "$L" --sdk "$R/SDK"

The fixture emits callback markers via an inherited datagram socket. Compare
those timestamps with MCP reads on the same clock. GUI time includes scripted
navigation and typing. It is not a single edit's latency.
"""
import argparse
import json
import os
from pathlib import Path
import signal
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
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from freeze import app, binary, compiler, embedded, headless, release, save, sha, verify


def options():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for name in ("host", "desktop", "runtime", "sdk"):
        p.add_argument("--" + name, type=lambda path: Path(path).resolve(strict=True))
    args = p.parse_args()
    if not any((args.host, args.desktop, args.runtime)):
        verify()
        args.desktop = release / app / binary
        args.host = release / app / headless
        args.runtime = release / embedded / compiler
        args.sdk = args.sdk or release / "SDK"
    elif not all((args.host, args.desktop, args.runtime, args.sdk)):
        p.error("For a development build use --desktop, --host, --runtime and --sdk together")
    return args


def marker(sock, phase):
    name, edge, when, worker, main = sock.recv(512).decode().split()
    assert (name, edge, main) == ("ct_validate", phase, "0"), (name, edge, main)
    return int(when), int(worker)


def during_validation(sock, connect):
    start, worker = marker(sock, "begin")
    with connect("attach") as writer, connect("attach") as reader:
        space = writer.call("open", environment="CUT-ui")["space"]
        assert reader.call("open", environment="CUT-ui")["space"] == space
        sent = now_ns()
        # The submitted proposal has other=validate=79. This disjoint edit
        # makes revalidation of the merged values fast and easy to recognize.
        rev = writer.call("patch", space=space, id=1, patches=[
            dict(op="replace", path="/other", value=80)])["revision"]
        ack = reader.call("read", space=space, id=1)
        received = now_ns()
        assert ack["revision"] == rev and ack["value"]["other"] == 80, ack
        assert ack["value"]["note"] == "" and ack["value"]["validate"] == 0, ack
        while True:
            second = reader.call("read", space=space, id=2)
            seen = now_ns()
            if second["value"]["note"] == "throughGUI":
                break
            assert seen - start < 6_000_000_000, "GUI edit did not reach the other operator"
            time.sleep(.03)
        end, finished_by = marker(sock, "end")
        assert worker == finished_by and end - start >= 5_000_000_000
        assert start <= sent <= received <= seen < end, (start, sent, received, seen, end)
    return dict(callback="ct_validate", thread=worker, on_main_thread=False,
                start_ns=start, end_ns=end, elapsed_ns=end-start,
                sent_ns=sent, received_ns=received, write_and_read_ns=received-sent,
                mcp_ms=(received-start)/1e6, gui_ms=(seen-start)/1e6,
                gui_read_ns=seen, second=second)


def run(args, work, proof):
    sys.path.insert(0, str(args.sdk))
    from client import Client
    env = dict(os.environ, CUTRANS_HOME=str(work / "profile"),
               CUTRANS_RUNTIME=str(args.runtime), HOME=str(work),
               CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/")
    env.pop("CUTRANS_PROBE_FD", None)

    prepare_services(args.host, env['CUTRANS_HOME'], env=env)
    def connect(mode="isolated"):
        client = Client(args.host, home=env["CUTRANS_HOME"], mode=mode)
        client.env.update(env)
        return client

    identity = dict(binary=sha(args.desktop), host=sha(args.host), runtime=sha(args.runtime),
                    sdk_client=sha(args.sdk / "client.py"), sdk_pack=sha(args.sdk / "pack.py"))
    packages = {}
    with connect() as c:
        scale = args.sdk / "example/demo.scale"
        media = dependency(args.sdk, "ct.media")
        for source, library in ((media, None), (HERE / "parallel", media),
                                (scale, None), (args.sdk / "example/demo.dial", scale)):
            path = work / (source.name + ".cti")
            cmd = [sys.executable, "-B", args.sdk / "pack.py", source, path]
            if library:
                cmd.extend(["--lib", library])
            subprocess.run(cmd, cwd=work, env=env, check=True, stdout=subprocess.DEVNULL)
            c.call("install", path=str(path))
            packages[source.name] = sha(path)
        for name in ("Quick", "CUT-ui"):
            c.call("env.create", environment=name)
            space = c.call("open", environment=name)["space"]
            if name == "Quick":
                c.call("create", space=space, plugin="demo.dial")
            else:
                for n in (1, 2):
                    item = c.call("create", space=space, plugin="test.parallel",
                                  values=dict(other=79 if n == 1 else 0))
                    assert item["id"] == n
            c.call("env.flush", space=space)

    def window(name, shot, script):
        return [args.desktop, "--studio", "--silent", "--environment", name, "--id", "1",
                "--nanoui-dark", f"--nanoui-snapshot={proof / shot}", f"--nanoui-script={script}"]

    quick = 'id:tab/cut;id:cut/text;chord:cmd+a;type:{"amount":0.57};id:cut/commit;'
    state = json.loads(subprocess.check_output(window("Quick", "cut-quick.png", quick),
                                               cwd=work, env=env, timeout=20))
    with connect() as c:
        space = c.call("open", environment="Quick")["space"]
        value = c.call("read", space=space, id=1)
        assert value["value"]["amount"] == .57 and state["revision"] == value["revision"] == 2
    save(proof / "cut-quick.json", dict(**identity, state=state, reopened=value))

    targets = work / "targets.json"
    first = '{"note":"committed","other":79,"validate":79}'
    draft = '{"note":"keepThisDraft","other":79,"validate":79}'
    replace = "id:cut/text;chord:cmd+a;type:"
    script = (f"live:0.45;id:tab/cut;{replace}{first};id:cut/commit;live:0.25;"
              f"{replace}{draft};live:0.2;id:composition/2;id:tab/inspector;"
              "id:field/note;type:throughGUI;key:enter;live:0.4;"
              f"id:composition/1;id:tab/cut;live:5.0;targets:{targets}")
    sock, child = socket.socketpair(type=socket.SOCK_DGRAM)
    with sock, child:
        sock.settimeout(12)
        proc = subprocess.Popen(window("CUT-ui", "cut-slow.png", script), cwd=work,
                                env=dict(env, CUTRANS_PROBE_FD=str(child.fileno())),
                                pass_fds=(child.fileno(),), stdout=subprocess.PIPE)
        child.close()
        try:
            timing = during_validation(sock, connect)
            out = proc.communicate(timeout=20)[0]
            assert proc.returncode == 0, proc.returncode
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            proc.stdout.close()
    report = json.loads(out)
    assert (report["id"], report["route"], report["revision"]) == (1, "cut", 5), report
    controls = {item["id"]: item for item in json.loads(targets.read_bytes())}
    assert controls["cut/text"]["value"] == draft and controls["cut/commit"]["enabled"]
    with connect() as c:
        space = c.call("open", environment="CUT-ui")["space"]
        saved = c.call("read", space=space, id=1)
        assert saved["revision"] == 5 and saved["value"]["note"] == "committed", saved
        assert saved["value"]["other"] == 80 and saved["value"]["validate"] == 79, saved
        assert c.call("read", space=space, id=2)["value"]["note"] == "throughGUI"
    save(proof / "cut-slow.json", dict(**identity, **timing, packages=packages, window=report,
                                      unsent_draft_kept=True, reopened=saved))
    print("CUT slow and quick passed", timing, flush=True)


def main():
    args = options()

    def timeout(*_):
        raise TimeoutError("CUT validation and draft switch test timed out")

    signal.signal(signal.SIGALRM, timeout)
    signal.alarm(90)
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        run(args, Path(tmp), Path(os.environ["CUTRANS_PROOF_DIR"]))


if __name__ == "__main__":
    main()
