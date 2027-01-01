"""Multiple MCP proxies, one shared view, distinct pointer capture.

Run in a managed task with --desktop, --host, --runtime and --services.
The same public dial fixture is exercised by tests/system/desktop/handover.py on a desktop canvas.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from desktop.handover import EDITOR, NAME, detail, prepare


def exercise(paths, work):
    sys.path.insert(0, str(paths.sdk))
    from client import Client, ToolError, install_services

    home = work / "profile"
    env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/",
               CUTRANS_HOME=str(home), CUTRANS_RUNTIME=str(paths.runtime))
    install_services(paths.host, home, paths.services, env=env)

    def connect(mode="attach"):
        client = Client(paths.host, home=home, mode=mode)
        client.env.update(env)
        return client

    checks = []

    def rejected(client, op, error, **args):
        try:
            client.call(op, **args)
        except ToolError as exc:
            assert exc.payload["err"] == error, exc
            checks.append([op, error])
            return
        raise AssertionError(f"{op} should fail with {error}")

    (target, other), original_revision = prepare(paths.sdk, connect, work, env, bindings=True)
    ready = work / "ready"
    script = f"live:0.2;targets:{ready};live:4"
    app = subprocess.Popen([paths.desktop, "--studio", "--silent", "--environment", NAME,
                            "--id", str(other), "--nanoui-script=" + script,
                            "--nanoui-snapshot=" + str(work / "end.png")],
                           env=env, cwd=work, stdout=subprocess.PIPE)
    try:
        deadline = time.monotonic() + 30
        while not ready.exists():
            assert app.poll() is None and time.monotonic() < deadline, app.returncode
            time.sleep(.02)
        with connect() as a, connect() as b:
            s = a.call("open", environment=NAME)["space"]
            scope = dict(space=s, observer="assistant", viewId="main")
            item = dict(scope, id=target)
            draw = dict(item, editor=EDITOR)
            narrow = dict(draw, request=dict(width=100, height=24))
            wide = dict(draw, request=dict(width=200, height=24))
            initial = a.call("view.create", **item, position={"t": 3}, states={"detail": detail(3), "overview": detail(7)},
                             focus=dict(path="/rows", keys=["second"]))
            assert initial["connections"] == 1
            a.call("view", **draw, settings={"guides": False})
            assert not b.call("state", **scope)["view"]
            rejected(b, "view.update", "ViewNotAttached", **scope, position={"t": 6})
            assert b.call("view.attach", **scope)["connections"] == 2
            assert not b.call("state", **scope)["view"]["settings"]["guides"]
            changed = b.call("view.update", **scope, position={"t": 5}, generation=initial["generation"])
            assert a.call("view.attach", **scope) == changed
            # Reject all changes in a single write if any one instance fails validation.
            rejected(a, "view.update", "BelowMinimum", **scope, position={"t": 9},
                     states={"overview": detail(2), "detail": detail(0)})
            rejected(b, "view.update", "ViewTypeMismatch", **scope,
                     states={"detail": dict(type="ct.timeline/range", value={})})
            rejected(a, "view.update", "UnknownViewType", **scope,
                     states={"new": dict(type="demo.dial/missing", value={})})
            assert b.call("view.attach", **scope) == changed
            rejected(a, "view.update", "StaleView", **scope, generation=initial["generation"], position={"t": 9})
            rejected(a, "view.close", "ViewInUse", **scope)

            # Same type in three places. Only the explicitly bound instance changes.
            sibling = dict(scope, viewId="other")
            b.call("view.create", **sibling, id=target, states={"detail": detail(17)})
            peer = b.call("view", **sibling, id=target, editor=EDITOR)["settings"]
            assert peer["zoomPanel"] == {"zoom": 17} and peer["thumbnail"] == {"zoom": 1}
            current = b.call("view", **draw)["settings"]
            assert current["zoomPanel"] == {"zoom": 3} and current["thumbnail"] == {"zoom": 7}
            a.call("view", **draw, settings=dict(current, zoomPanel={"zoom": 11}))
            published = b.call("view.attach", **scope)
            assert published["states"] == {"detail": detail(11), "overview": detail(7)}
            assert b.call("observe", **wide)["view"]["zoomPanel"] == {"zoom": 11}
            b.call("view.update", **scope, generation=published["generation"], states={"overview": detail(5)})
            assert a.call("state", **scope)["view"]["settings"] == dict(current, zoomPanel={"zoom": 11}, thumbnail={"zoom": 5})
            assert b.call("state", **sibling)["view"]["settings"] == peer
            b.call("view.close", **sibling)
            assert a.call("state", **scope)["revision"] == original_revision

            # A's token still uses its 100 px request after B draws at 200 px.
            first = a.call("observe", **narrow)["observation"]
            second = b.call("observe", **wide)["observation"]
            assert first > 0 and second > 0 and first != second
            hit = dict(scope, observation=first, y=3)
            rejected(b, "pointer", "InvalidObservation", **hit, x=45, phase="down")
            a.call("pointer", **hit, x=45, phase="down")
            assert b.call("observe", **item, preview=True)["value"]["reading"] == .45
            assert b.call("observe", **item)["value"]["reading"] == .25
            preview = b.call("observe", **wide)
            assert preview["preview"] and not preview["pointer"] and not preview["observation"]
            rejected(b, "pointer", "InvalidObservation", **hit, x=60, phase="up")
            rejected(b, "view.update", "GestureInProgress", **scope, id=other)
            b.call("view.detach", **scope)
            a.call("pointer", **hit, x=65, phase="up")
            assert a.call("observe", **item)["value"]["reading"] == .65

            # Reverse the roles. Disconnect the pointer owner during a drag.
            b.call("view.attach", **scope)
            third = b.call("observe", **wide)["observation"]
            hit = dict(scope, observation=third, y=3)
            b.call("pointer", **hit, x=160, phase="down")
            assert a.call("observe", **item, preview=True)["value"]["reading"] == .8
            b.close()
            limit = time.monotonic() + 1.5
            while a.call("view.attach", **scope)["connections"] != 1:
                assert time.monotonic() < limit, "disconnect did not unbind"
                time.sleep(.01)
            assert not a.call("observe", **item, preview=True)["preview"]
            assert a.call("observe", **item)["value"]["reading"] == .65
            assert a.call("view.detach", **scope)["connections"] == 0
            assert a.call("view.list", **scope)["views"][0]["connections"] == 0

            with connect() as c:
                restored = c.call("view.attach", **scope)
                assert restored["focus"] == dict(path="/rows", keys=["second"]) and restored["position"] == {"t": 5}
                assert restored["states"] == {"detail": detail(11), "overview": detail(5)}
                state = c.call("state", **scope)
                assert not state["view"]["settings"]["guides"]
                assert state["revision"] == original_revision + 1
                rejected(c, "pointer", "InvalidObservation", **hit, x=180, phase="up")
                c.call("view.close", **scope)
                assert not c.call("view.list", **scope)["views"]
                fresh = c.call("view.create", **item)
                assert fresh["position"] == fresh["states"] == {}
                assert fresh["focus"] == {"path": "", "keys": []}
                station = {"station": "B2", "offset": [0.25, 8]}
                c.call("view.update", **scope, position=station)
                sample = c.call("observe", **item, request={"t": 19})
                assert sample["request"]["t"] == 19 and c.call("view.attach", **scope)["position"] == station
                assert not c.call("state", **scope)["view"]
                c.call("view.close", **scope)
        app.communicate(timeout=15)
        assert app.returncode == 0
        return dict(restored=restored, revisionBefore=original_revision, revisionAfter=state["revision"],
                    rejected=checks, observations=[first, second, third], readings=[.45, .65, .8, .65])
    finally:
        if app.poll() is None:
            app.terminate()
            app.wait(timeout=8)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for arg in ("host", "desktop", "runtime", "services"):
        parser.add_argument("--" + arg, type=lambda p: Path(p).resolve(), required=True)
    parser.add_argument("--sdk", type=lambda p: Path(p).resolve(),
                        default=Path(__file__).resolve().parents[3] / "sdk")
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        result = exercise(parser.parse_args(), Path(tmp))
    proof = Path(os.environ["CUTRANS_PROOF_DIR"]) / "shared-views.json"
    proof.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
    print("多入口视图、独立坐标与手势、断开取消和重新挂接通过", proof)
