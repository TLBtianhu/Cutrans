"""Two attached readers exercise the same lifetime rules on both signed endpoints."""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from pending import APP, SRC, TILES, digest, elapsed, events, poll, sequence

NAME = "观察显示位置"
MAIN = dict(observer="studio", viewId="shared", demand="latest")
SLOT = dict(MAIN, demandTarget="primary")


def query(space, composition, lane, width=68):
    return dict(space=space, id=composition, request=dict(width=width, height=54),
                delivery=dict(encoding="rgba"), **lane)


def observe(client, args, hue):
    from client import ToolError
    try:
        value = client.call("observe", **args)
    except ToolError as exc:
        assert exc.payload["err"] == "Superseded" and "frame" not in exc.payload, exc
        return "Superseded"
    rgba = base64.b64decode(value["rgba"])
    assert len(rgba) == args["request"]["width"] * 54 * 4
    assert rgba[:4] == bytes((22 + hue // 3, 81, 67 + (255 - hue) // 4, 255))
    assert value["frame"] > 0
    return digest(rgba)


@contextmanager
def owner(host, desktop, env, gui, fast, png):
    command = ([desktop, "--studio", "--silent", "--environment", NAME, "--id", str(fast),
                "--nanoui-wait=8", "--nanoui-snapshot=" + str(png)] if gui else [host, "serve"])
    with subprocess.Popen(command, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
        try:
            def connected():
                assert proc.poll() is None, proc.returncode
                ping = subprocess.run([host, "mcp", "--attach"], capture_output=True, env=env,
                                      input=b'{"jsonrpc":"2.0","id":1,"method":"ping"}\n', timeout=4)
                return not ping.returncode and b'"result"' in ping.stdout
            poll(connected)
            yield proc
        finally:
            output, _ = proc.communicate(timeout=25)
            assert proc.returncode == 0, output[:500]
            if gui:
                result = json.loads(output)
                assert result["id"] == fast and not result["message"] and not result["layoutIssue"]
                assert png.stat().st_size > 10000


def exercise(host, env, home, connect, log, fast, base):
    from client import ToolError
    result = dict(timeline={})

    with connect() as first, connect() as second, ThreadPoolExecutor(2) as pool:
        space = first.call("open", environment=NAME)["space"]
        assert second.call("open", environment=NAME)["space"] == space

        def create(hue, delay):
            return first.call("create", space=space, plugin=TILES,
                              values=dict(mode="worker", delay=delay, hue=hue, volatile=True))["id"]

        def painted(hue):
            poll(lambda: any(e == "paint" for e, _, _ in events(log, hue)))

        def finished(hue, path="done"):
            poll(lambda: any(e == "release" for e, _, _ in events(log, hue)), timeout=2)
            return sequence(log, hue, path)

        def replaced_pair(hue):
            poll(lambda: sum(k == "release" for k, _, _ in events(log, hue)) >= 2, timeout=2)
            trace = [k for k, _, _ in events(log, hue)]
            assert trace.count("cancel") == trace.count("done") == 1, trace
            assert trace.count("join") == trace.count("release") == 2, trace
            return trace

        # Explicit position follows a source switch. Implicit positions
        # distinguish sources. No input parameter becomes a scheduler key.
        trials = [
            ("acrossTargets", MAIN, MAIN, False),
            ("sameTarget", SLOT, SLOT, True),
            ("explicitVsDefault", SLOT, MAIN, False),
            ("otherObserver", SLOT, dict(SLOT, observer="other"), False),
            ("otherView", SLOT, dict(SLOT, viewId="other"), False),
            ("exact", dict(observer="studio", viewId="shared", demand="exact"), SLOT, False),
        ]
        for index, (key, old, new, replace) in enumerate(trials):
            hue = base + index
            slow = create(hue, 3500 if replace else 160)
            before = first.call("state", space=space)["revision"]
            future = pool.submit(observe, first, query(space, slow, old), hue)
            painted(hue)
            begin = time.perf_counter()
            fresh = observe(second, query(space, fast, new), 60)
            replacement_ms = elapsed(begin)
            assert fresh != "Superseded"
            stale = future.result(timeout=2)
            assert (stale == "Superseded") == replace
            result["timeline"][key] = finished(hue, "cancel" if replace else "done")
            result[key] = dict(previous=stale, fresh=fresh, freshMs=replacement_ms, settledMs=elapsed(begin))
            assert first.call("state", space=space)["revision"] == before

        # Same source, two displayed positions, three subscriptions.
        # Replacing the main position must leave the magnifier running.
        with connect() as third:
            hue = base + 6
            slow = create(hue, 360)
            main = pool.submit(observe, first, query(space, slow, SLOT), hue)
            painted(hue)
            zoom = pool.submit(observe, second, query(space, slow, dict(SLOT, demandTarget="zoom"), 72), hue)
            poll(lambda: sum(k == "paint" for k, _, _ in events(log, hue)) == 2)
            assert not main.done() and not zoom.done()
            assert observe(third, query(space, fast, SLOT), 60) != "Superseded"
            assert main.result(timeout=2) == "Superseded" and zoom.result(timeout=2) != "Superseded"
            result["timeline"]["sameSourceSlots"] = replaced_pair(hue)

        # Replace a default position with a different size. Malformed
        # metadata is rejected before touching the active subscription.
        hue = base + 7
        slow = create(hue, 240)
        old = pool.submit(observe, first, query(space, slow, MAIN), hue)
        painted(hue)
        for lane in (dict(MAIN, demandTarget=""), dict(MAIN, demandTarget="视" * 43),
                     dict(SLOT, demand="exact"), dict(demandTarget="bad")):
            try:
                second.call("observe", **query(space, slow, lane, 70))
            except ToolError as exc:
                assert exc.payload["err"] == "InvalidDemand", exc
            else:
                raise AssertionError("Invalid target admitted")
        assert not old.done()
        assert observe(second, query(space, slow, MAIN, 73), hue) != "Superseded"
        assert old.result(timeout=2) == "Superseded"
        result["timeline"]["resize"] = replaced_pair(hue)

        # Same names in a different space must remain independent. Include
        # a valid multibyte target exactly on the published byte boundary.
        edge = dict(SLOT, demandTarget="视" * 42 + "xy")
        transient = second.call("blank")["space"]
        assert transient != space
        temp_id = second.call("create", space=transient, plugin=TILES,
                              values=dict(hue=60, mode="direct"))["id"]
        hue = base + 10
        slow = create(hue, 180)
        old = pool.submit(observe, first, query(space, slow, edge), hue)
        painted(hue)
        fresh = observe(second, query(transient, temp_id, edge), 60)
        stale = old.result(timeout=2)
        assert stale != "Superseded" and fresh != "Superseded"
        result["otherSpace"] = dict(previous=stale, fresh=fresh)
        result["timeline"]["otherSpace"] = finished(hue)
        second.call("close", space=transient)

        # Kill only our own attached MCP proxy while the plugin is parked.
        # No subsequent request is allowed to cause its cancellation.
        hue = base + 8
        slow = create(hue, 4000)
        with connect() as lost:
            pending = pool.submit(observe, lost, query(space, slow, SLOT), hue)
            painted(hue)
            start = time.perf_counter()
            lost.process.kill()
            try:
                pending.result(timeout=2)
            except ConnectionError:
                pass
            else:
                raise AssertionError("Closed reader received a frame")
            result["timeline"]["disconnect"] = finished(hue, "cancel")
            result["disconnect"] = dict(untilReleaseMs=elapsed(start))
            assert result["disconnect"]["untilReleaseMs"] < 1100

        # Sending EOF on stdin only ends the outbound half of the proxy.
        # A client waiting for the last response still owns its observation.
        hue = base + 9
        slow = create(hue, 180)
        packet = dict(op="observe", args=query(space, slow, MAIN))
        reply = json.loads(subprocess.check_output([host, "run", "--attach"], env=env,
                                                  input=(json.dumps(packet) + "\n").encode(), timeout=5))
        assert "frame" in reply and "err" not in reply, reply
        result["timeline"]["halfClose"] = finished(hue)
        result["savedRevision"] = first.call("env.flush", space=space)["savedRevision"]
    return result


def run(release, work, proof):
    sdk = release / "SDK"
    sys.path.insert(0, str(sdk))
    from client import Client, install_services
    desktop = release / APP / "Contents/MacOS/cutrans"
    host = desktop.with_name("cutrans-headless")
    home = work / "home"
    log = work / "events.log"
    env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work), CUTRANS_HOME=str(home),
               TMPDIR=str(work) + "/", CT_PENDING_TEST_LOG=str(log))
    env.pop("CUTRANS_RUNTIME", None)
    package = work / "tile.cti"
    subprocess.run([sys.executable, "-B", sdk / "pack.py", SRC / TILES, package],
                   cwd=work, check=True, env=env)
    install_services(host, home, release / "Plugins", env=env, services=["mcp", "gui"])
    result = dict(desktop=digest(desktop.read_bytes()), headless=digest(host.read_bytes()),
                  sdk=digest((release / "Cutrans-SDK-0.49.zip").read_bytes()), package=digest(package.read_bytes()))

    def connect(mode="attach"):
        c = Client(host, home=home, mode=mode)
        c.env = env.copy()
        return c

    with connect("isolated") as c:
        c.call("install", path=str(package))
        c.call("env.create", environment=NAME)
        space = c.call("open", environment=NAME)["space"]
        fast = c.call("create", space=space, plugin=TILES, values=dict(hue=60, mode="direct"))["id"]
        c.call("env.flush", space=space)
    png = proof / "targets.png"
    for gui, key in ((False, "serve"), (True, "gui")):
        with owner(host, desktop, env, gui, fast, png):
            result[key] = exercise(host, env, home, connect, log, fast, 110 if gui else 80)
        print(key, result[key]["sameTarget"], result[key]["disconnect"], flush=True)
    for key in ("sameTarget", "acrossTargets", "otherObserver", "otherView", "explicitVsDefault", "exact"):
        assert result["serve"][key]["fresh"] == result["gui"][key]["fresh"]
    result.update(screenshot=digest(png.read_bytes()), passed=True)
    (proof / "targets.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--release", type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        run(args.release.resolve(), Path(tmp), Path(os.environ["CUTRANS_PROOF_DIR"]))
