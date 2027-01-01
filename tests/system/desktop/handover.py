"""Hand off one registered view between a real NanoUI window and an attached MCP client.

Use dev_task.py run TASK -- python3 -B tests/system/desktop/handover.py --desktop ... --host ...
--runtime ... --services ... [--sdk ...]. Everything runs under a disposable profile.
"""
import argparse
import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sdk_fixture import timed_dial

NAME = "交接视图"
EDITOR = "demo.dial/main"


def prepare(sdk, connect, work, env, *, bindings=False):
    dial = timed_dial(sdk, work)
    manifest = dial / "plugin.json"
    obj = json.loads(manifest.read_bytes())
    obj["viewTypes"] = {"detail": dict(type="object", fields=dict(zoom=dict(type="integer", min=1, default=1)))}
    if bindings:
        obj["editors"]["main"]["bindings"] = {
            "zoomPanel": dict(type="demo.dial/detail", instance="detail"),
            "thumbnail": dict(type="demo.dial/detail", instance="overview"),
        }
    obj["schema"]["fields"]["rows"] = dict(
        type="array", identity=True, title="记录", label="name",
        items=dict(type="object", fields=dict(name=dict(type="string", title="名称"))))
    manifest.write_text(json.dumps(obj, ensure_ascii=False))
    scale = sdk / "example/demo.scale"
    with connect("isolated") as client:
        for source in (scale, dial):
            archive = work / (source.name + ".cti")
            libs = ["--lib", scale] if source == dial else []
            subprocess.run([sys.executable, "-B", sdk / "pack.py", source, archive, *libs],
                           cwd=work, env=env, check=True, stdout=subprocess.DEVNULL)
            client.call("install", path=str(archive))
        client.call("env.create", environment=NAME)
        space = client.call("open", environment=NAME)["space"]
        rows = [{"$id": row, "name": row} for row in ("first", "second")]
        ids = [client.call("create", space=space, plugin="demo.dial",
                           values=dict(amount=n, rows=rows))["id"] for n in (.25, .75)]
        client.call("env.flush", space=space)
        return ids, client.call("state", space=space)["revision"]


def detail(zoom):
    return dict(type="demo.dial/detail", value=dict(zoom=zoom))


def desk_states(aspect, first, span, zoom):
    return dict(desktop=dict(type="ct.gui/desk", value=dict(source=EDITOR, aspect=aspect)),
                timeline=dict(type="ct.timeline/range", value=dict(first=first, span=span)),
                custom=detail(zoom))


def exercise(paths, work, proof):
    sys.path.insert(0, str(paths.sdk))
    from client import Client, ToolError, install_services

    home = work / "profile"
    env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/",
               CUTRANS_HOME=str(home), CUTRANS_RUNTIME=str(paths.runtime))
    install_services(paths.host, home, paths.services, env=env)

    def connect(mode):
        client = Client(paths.host, home=home, mode=mode)
        client.env.update(env)
        return client

    (a, b), revision = prepare(paths.sdk, connect, work, env)
    script = ["resize:1280x800", "live:0.4", f"targets:{work}/ready", "live:2.2",
              "id:transport/seek", "type:3.5", "key:enter", "id:transport/wider",
              f"targets:{work}/gui", "live:1.2",
              "id:studio/views", f"targets:{work}/choices", f"snap:{proof}/mount.png",
              "id:menu/mount/5-alice-mix", "live:0.3", f"targets:{work}/mount", "live:4",
              "id:transport/wider", f"targets:{work}/wider", "live:1.6",
              "down:569,400", "move:736.5,400", "move:1100,400", "up", "live:0.45",
              "resize:840x600", f"targets:{work}/narrow", "live:0.3"]
    app = subprocess.Popen([paths.desktop, "--studio", "--silent", "--environment", NAME,
                            "--id", str(a), "--nanoui-dark", "--nanoui-script=" + ";".join(script),
                            "--nanoui-snapshot=" + str(proof / "end.png")],
                           env=env, cwd=work, stdout=subprocess.PIPE)
    report = {}

    def wait(action, label, timeout=12):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            assert app.poll() is None, (label, app.returncode)
            result = action()
            if result:
                return result
            time.sleep(.015)
        raise AssertionError("timeout: " + label)

    def marker(name):
        path = work / name
        wait(lambda: path.exists() and path.stat().st_size, name, 30)
        return path.read_text()

    try:
        assert "studio/views" in marker("ready")
        with connect("attach") as client:
            s = client.call("open", environment=NAME)["space"]
            original = dict(space=s, observer="stage-1", viewId="stage")
            shared = dict(space=s, observer="alice", viewId="mix")
            sibling = dict(shared, viewId="sibling")

            def record(key):
                return client.call("view.attach", **key)

            def down(key, target):
                token = client.call("observe", **key, id=target, editor=EDITOR,
                                    request={"width": 100, "height": 20},
                                    delivery={"encoding": "none"})["observation"]
                client.call("pointer", **key, observation=token, phase="down", x=48, y=5)
                return token

            def frame(target, t, rgb):
                def current():
                    for f in client.call("frame.list", space=s)["frames"]:
                        if not f["desktop"] or f.get("editor") != EDITOR:
                            continue
                        if (f["observer"], f["viewId"], f["id"], f["request"]["t"]) != ("alice", "mix", target, t):
                            continue
                        try:
                            r = client.call("frame.get", space=s, frame=f["frame"], delivery=dict(
                                crop=dict(x=f["width"] // 2, y=0, width=1, height=1), encoding="rgba"))
                        except ToolError as exc:
                            if exc.payload["err"] == "InvalidFrame":
                                continue
                            raise
                        if r["frame"] is not None:
                            client.call("frame.release", space=s, frame=r["frame"])
                        pixel = list(base64.b64decode(r["rgba"]))
                        if pixel == rgb:
                            return dict(f, centerPixel=pixel)
                return wait(current, str((target, t, rgb)), 2.2)

            assert record(original)["connections"] == 2
            client.call("view.update", **original, focus=dict(path="/rows", keys=["first"]))
            other = client.call("view.create", **sibling, id=b, position={"t": 91})
            client.call("view.create", **shared, id=b, position={"t": 4.5}, focus=dict(path="/rows", keys=["second"]),
                        states=desk_states(3, 0, 30, 4))
            client.call("view", **shared, id=b, editor=EDITOR, settings={"guides": False})
            client.call("frame.watch", space=s, enabled=True)
            marker("gui")
            gui = report["local"] = record(original)
            assert gui["id"] == a and gui["position"]["t"] == 3.5 and gui["focus"]["keys"] == ["first"], gui
            assert gui["states"]["timeline"]["value"]["span"] == 30, gui
            # Switching the GUI away from one view and onto another cannot
            # cancel an attached peer's pending stroke in either view.
            first = down(original, a)
            second = down(shared, b)
            assert "menu/mount/5-alice-mix" in marker("choices")
            marker("mount")
            assert record(original)["connections"] == 1
            attached = report["attached"] = record(shared)
            assert attached["connections"] == 2 and attached["focus"]["keys"] == ["second"], attached
            report["preview"] = frame(b, 4.5, [33, 42, 58, 255])
            for key, token in ((original, first), (shared, second)):
                assert client.call("pointer", **key, observation=token, phase="cancel")["cancelled"]
            report["pendingStrokesSurvived"] = 2
            report["before"] = frame(b, 4.5, [22, 188, 153, 255])
            client.call("view", **shared, id=b, editor=EDITOR, settings={"guides": True})
            report["after"] = frame(b, 4.5, [255, 216, 99, 255])
            # This update replaces the target. Earlier settings and selections
            # should stay with their own composition and the other view.
            client.call("view.update", **shared, id=a, position={"t": 12.75}, focus=dict(path="/rows", keys=["second"]),
                        states=desk_states(1, 10, 5, 8))
            report["remote"] = frame(a, 12.75, [255, 216, 99, 255])
            marker("wider")
            final = report["final"] = record(shared)
            assert final["states"]["custom"] == detail(8) and final["states"]["timeline"]["value"]["span"] == 10, final
            assert final["focus"]["keys"] == ["second"] and final["id"] == a, final
            assert record(sibling) == other
            assert record(original)["generation"] == gui["generation"]
            assert client.call("state", space=s)["revision"] == revision
            # Disconnect without sending up/cancel. The GUI must retain
            # its view, the confirmed value and its own usable input.
            down(shared, a)
        out, _ = app.communicate(timeout=10)
        assert app.returncode == 0, app.returncode
        result = report["window"] = json.loads(out)
        assert result["observer"] == "alice" and result["viewId"] == "mix", result
        assert result["time"] == 12.75 and result["framing"] == 1 and result["id"] == a, result
        assert result["selection"] == ["second"] and result["selectionPath"] == "/rows", result
        assert result["revision"] == revision + 1 and not result["message"], result
        assert result["viewGeneration"] == final["generation"], result
        # The scripted waits draw hundreds of frames. No idle republication.
        assert result["viewReads"] == 2 and result["viewWrites"] == 1, result
        targets = json.loads((work / "narrow").read_bytes())
        menu = next(item for item in targets if item["id"] == "studio/views")
        rect = report["narrow"] = menu["rect"]
        assert menu["available"] and rect["w"] >= 40 and rect["x"] + rect["w"] <= 840, menu
        with connect("isolated") as check:
            space = check.call("open", environment=NAME)["space"]
            raw = check.call("read", space=space, id=a)
            assert raw["revision"] == revision + 1 and abs(raw["value"]["amount"] - .75) < 1e-6, raw
            report["confirmedAfterDisconnect"] = raw["value"]["amount"]
    finally:
        if app.poll() is None:
            app.terminate()
            app.wait(timeout=10)
        (proof / "views.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    print("NanoUI + MCP 视图交接、独立选择、时间尺、编辑器设置及帧像素核对通过", proof)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for arg in ("host", "desktop", "runtime", "services"):
        parser.add_argument("--" + arg, type=lambda p: Path(p).resolve(), required=True)
    parser.add_argument("--sdk", type=lambda p: Path(p).resolve(),
                        default=Path(__file__).resolve().parents[3] / "sdk")
    proof = Path(os.environ["CUTRANS_PROOF_DIR"]) / "desk37"
    proof.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        exercise(parser.parse_args(), Path(tmp), proof)
