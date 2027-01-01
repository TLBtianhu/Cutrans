"""Build with a standalone SDK, then exercise the signed desktop and its MCP endpoint."""
from base64 import b64decode
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

SOURCE = Path(__file__).resolve().parent
RELEASE = Path(sys.argv[1]).resolve()
SERVICES = Path(sys.argv[2]).resolve()
SDK = RELEASE / "SDK"
APP = RELEASE / "Cutrans 0.46.app"
DESKTOP = APP / "Contents/MacOS/cutrans"
HOST = DESKTOP.with_name("cutrans-headless")
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"])
NAME = "petal.nocturne"
EDITOR = NAME + "/arrange"
ENV = "庭院"
sys.path.insert(0, str(SDK))
from client import Client, ToolError, install_services


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def setup(root):
    subprocess.run(["codesign", "--verify", "--deep", "--strict", APP], check=True)
    report = dict(host=digest(HOST), desktop=digest(DESKTOP), sdk=digest(RELEASE / "Cutrans-SDK-0.46.zip"))
    for src, name in [(SDK / "deps/ct.media", "ct.media"), (SOURCE, NAME)]:
        args = [sys.executable, "-B", SDK / "pack.py", src, root / (name + ".cti")]
        if name == NAME:
            args.extend(["--lib", SDK / "deps/ct.media"])
        subprocess.run(args, check=True)
    report["cti"] = digest(root / (NAME + ".cti"))
    report["services"] = install_services(HOST, root / "home", SERVICES, services=["mcp", "gui"])
    with Client(HOST, mode="isolated") as c:
        for name in ["ct.media", NAME]:
            assert c.call("install", path=str(root / (name + ".cti")))["name"] == name
        c.call("env.create", environment=ENV)
        s = c.call("open", environment=ENV)["space"]
        report["id"] = c.call("create", space=s, plugin=NAME)["id"]
        report["initial"] = c.call("read", space=s, id=report["id"])["value"]

        assert c.call("env.flush", space=s)["savedRevision"] == 1
    return report


@contextmanager
def window(root, cid, size, label, gestures="", duration=1.5):
    targets, shot = root / (label + ".json"), root / (label + ".png")
    script = f"resize:{size};id:composition/{cid};id:stage/next;live:0.20;{gestures}targets:{targets};live:{duration}"
    cmd = [DESKTOP, "--studio", "--silent", "--environment", ENV,
           "--nanoui-snapshot=" + str(shot), "--nanoui-script=" + script]
    if size.startswith("840"):
        cmd.append("--nanoui-dark")
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) as gui:
        try:
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline and gui.poll() is None:
                try:
                    controls = json.loads(targets.read_bytes())
                    break
                except (FileNotFoundError, json.JSONDecodeError):
                    time.sleep(0.02)
            else:
                raise TimeoutError("桌面没有生成目标列表")
            with Client(HOST, mode="attach") as c:
                spaces = c.call("env.list")["spaces"]
                s, = [row["space"] for row in spaces if row["environment"] == ENV]
                views = c.call("view.list", space=s)["views"]
                view, = [v for v in views if v["id"] == cid]
                scope = {k: view[k] for k in ("space", "observer", "viewId")}
                assert c.call("view.attach", **scope)["connections"] >= 2
                c.call("frame.watch", space=s, enabled=True)
                stage, = [row for row in controls if row["id"] == "image/stage"]
                assert stage["action"] == "editSurface" and stage["label"] == EDITOR
                assert view["states"]["desktop"]["value"]["source"] == EDITOR
                yield c, scope, stage
                c.call("frame.watch", space=s, enabled=False)
        finally:
            try:
                output = gui.communicate(timeout=15)[0]
            except subprocess.TimeoutExpired:
                gui.kill()
                gui.communicate()
                raise
            assert gui.returncode == 0 and shot.is_file(), output[-2000:]
            state = json.loads(output.strip().splitlines()[-1])
            assert state["id"] == cid and not state["layoutIssue"], state
    (PROOF / (label + ".png")).write_bytes(shot.read_bytes())


def shown(c, scope, cid, revision):
    deadline = time.monotonic() + 1.2
    while time.monotonic() < deadline:
        frames = c.call("frame.list", space=scope["space"])["frames"]
        for item in frames:
            if (item["desktop"] and item["id"] == cid and item["revision"] == revision
                    and item["observer"] == scope["observer"] and item["viewId"] == scope["viewId"]
                    and item.get("surface") == "image/stage" and item.get("editor") == EDITOR):
                return c.call("frame.get", space=scope["space"], frame=item["frame"], delivery={"encoding": "none"})
        time.sleep(0.03)
    raise AssertionError((scope, revision, frames))


def grip(frame, key):
    g, = [t for t in frame["targets"] if t["key"] == "/flowers/@" + key and t["action"] == "drag"]
    return g["x"] + g["w"] / 2, g["y"] + g["h"] / 2


def coord(stage, frame, key):
    # NanoUI scripts take window points. Frame targets always use uncropped source pixels.
    x, y = grip(frame, key)
    r, k = stage["pixels"], stage["deviceScale"]
    return (round((r["x"] + r["w"] * x / frame["sourceWidth"]) / k),
            round((r["y"] + r["h"] * y / frame["sourceHeight"]) / k))


def visible(stage, x, y):
    def inside(r):
        return (r["x"] <= x * stage["deviceScale"] < r["x"] + r["w"]
                and r["y"] <= y * stage["deviceScale"] < r["y"] + r["h"])
    return inside(stage["visiblePixels"]) and not any(map(inside, stage["occludedPixels"]))


def projection(c, scope, cid, preview=False):
    image = c.call("observe", **scope, id=cid, request={"width": 640, "height": 480},
                   preview=preview, delivery={"encoding": "rgba"})
    pixels = b64decode(image["rgba"])
    assert len(pixels) == 640 * 480 * 4
    return sha256(pixels).hexdigest()


def flower(record, key):
    row, = [f for f in record["value"]["flowers"] if f["$id"] == key]
    return [row["x"], row["y"]]


def settings(c, scope):
    return c.call("state", **scope)["view"]["settings"]


def observe(c, scope, cid, w, h, scale=1):
    frame = c.call("observe", **scope, id=cid, editor=EDITOR, request=dict(width=w, height=h, scale=scale),
                   delivery={"encoding": "none", "maxWidth": 100})
    assert frame["pointer"] and frame["observation"] > 0 and not frame["preview"]
    assert frame["sourceWidth"] == w and frame["width"] == 100
    return frame


def compare(root, cid, size, key, delta):
    with window(root, cid, size, size + "-before") as (c, scope, stage):
        before = c.call("read", space=scope["space"], id=cid)
        art0 = projection(c, scope, cid)
        assert settings(c, scope) == dict(pick="", guides=False)
        frame = shown(c, scope, cid, before["revision"])
        x, y = coord(stage, frame, key)
        dx, dy = delta
        assert visible(stage, x, y) and visible(stage, x+dx, y+dy)
        print(size, frame["appearance"], stage["pixels"], (x, y), delta)
    script = (f"down:{x},{y};move:{x+dx},{y+dy};key:escape;live:0.14;"
              f"down:{x},{y};move:{x+dx},{y+dy};up;live:0.14;")
    with window(root, cid, size, size + "-after", script, duration=3) as (c, scope, stage2):
        assert stage["pixels"] == stage2["pixels"] and stage["deviceScale"] == stage2["deviceScale"]
        s = scope["space"]
        after = c.call("read", space=s, id=cid)
        print("GUI", before["revision"], after["revision"], settings(c, scope), flower(after, key))
        assert after["revision"] == before["revision"] + 1 and settings(c, scope)["pick"] == key
        current = shown(c, scope, cid, after["revision"])
        assert coord(stage2, current, key) == (x+dx, y+dy)
        art1 = projection(c, scope, cid)
        assert art0 != art1
        c.call("undo", space=s, revision=after["revision"])
        assert c.call("read", space=s, id=cid)["value"] == before["value"] and projection(c, scope, cid) == art0
        w, h = frame["sourceWidth"], frame["sourceHeight"]
        m = observe(c, scope, cid, w, h, stage["deviceScale"])
        assert m["targets"] == frame["targets"]
        # Apply the same displacement through an independent observation. The operator
        # derives the start point from the returned target, never from the window script.
        sx = dx * stage["deviceScale"] * w / stage["pixels"]["w"]
        sy = dy * stage["deviceScale"] * h / stage["pixels"]["h"]
        with Client(HOST, mode="attach") as peer:
            assert peer.call("view.attach", **scope)["connections"] >= 3
            assert settings(peer, scope)["pick"] == key
            own = dict(scope, viewId="draft")
            peer.call("view.create", **own, id=cid)
            peer.call("view", **own, id=cid, editor=EDITOR, settings=dict(pick="dawn", guides=True))
            assert settings(c, scope) == dict(pick=key, guides=False)
            assert projection(peer, own, cid) == art0
            # A click may change the local selection only. Cancel must discard the entire draft.
            small = observe(peer, own, cid, 480, 300)
            start = grip(small, key)
            op = dict(own, observation=small["observation"])
            peer.call("pointer", **op, phase="down", x=start[0], y=start[1])
            peer.call("pointer", **op, phase="drag", x=start[0]+33, y=start[1]+12)
            assert projection(peer, own, cid, True) != art0 and projection(c, scope, cid, True) == art0
            assert peer.call("pointer", **op, phase="cancel")["cancelled"]
            assert settings(peer, own) == dict(pick="dawn", guides=True)
            assert projection(peer, own, cid, True) == art0
            small = observe(peer, own, cid, 480, 300)
            op["observation"] = small["observation"]
            peer.call("pointer", **op, phase="down", x=start[0], y=start[1])
            peer.call("pointer", **op, phase="up", x=start[0], y=start[1])
            assert settings(peer, own) == dict(pick=key, guides=True)
            assert c.call("read", space=s, id=cid)["revision"] == after["revision"] + 1
            peer.call("view", **scope, id=cid, editor=EDITOR, settings=dict(pick="", guides=False))
            assert settings(c, scope) == dict(pick="", guides=False)
            assert settings(peer, own) == dict(pick=key, guides=True)
            assert projection(peer, own, cid) == art0
            # Re-observe after the settings change. Only the new observation owns the gesture.
            m = observe(peer, scope, cid, w, h)
            px, py = grip(m, key)
            press = dict(x=px+3, y=py-2)
            end = dict(x=press["x"]+sx, y=press["y"]+sy)
            op = dict(scope, observation=m["observation"])
            peer.call("pointer", **op, phase="down", **press)
            peer.call("pointer", **op, phase="drag", **end)
            preview = projection(c, scope, cid, True)
            assert preview == art1 and projection(c, scope, cid) == art0 and projection(peer, own, cid, True) == art0
            assert c.call("view.attach", **scope)["busy"] == "gesture"
            assert peer.call("pointer", **op, phase="up", **end)["revision"] == after["revision"] + 2
            assert settings(c, scope) == dict(pick=key, guides=False)
            assert settings(peer, own) == dict(pick=key, guides=True)
            assert projection(peer, own, cid) == art1
        confirmed = c.call("read", space=s, id=cid)
        assert confirmed["value"] == after["value"], (confirmed, after)
        saved = c.call("env.flush", space=s)
        assert saved["revision"] == saved["savedRevision"] == confirmed["revision"] and not saved["pending"] and not saved["error"]
        replay = shown(c, scope, cid, confirmed["revision"])
        assert replay["targets"] == current["targets"]
        print("MCP", confirmed["revision"], key, flower(confirmed, key), art1)
    with Client(HOST, mode="isolated") as c:
        s = c.call("open", environment=ENV)["space"]
        assert c.call("read", space=s, id=cid)["value"] == confirmed["value"]
        reopened = projection(c, dict(space=s), cid)
        assert reopened == art1
    return dict(window=size, appearance=frame["appearance"], pixels=stage["pixels"], scale=stage["deviceScale"],
                source=[w, h], key=key, guiDown=[x, y], guiDelta=[dx, dy], mcpDown=press, mcpUp=end,
                before=flower(before, key), gui=flower(after, key), mcp=flower(confirmed, key),
                revisions=[before["revision"], after["revision"], confirmed["revision"]],
                initialRGBA=art0, guiRGBA=art1, mcpPreviewRGBA=preview, reopenedRGBA=reopened,
                shared=True, isolated=True,
                undo=True, cancel=True, reopened=True, savedRevision=saved["savedRevision"])


@contextmanager
def runtime():
    with subprocess.Popen([HOST, "serve"], text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as process:
        try:
            process.stdin.write('{"op":"service.list","args":{}}\n')
            process.stdin.flush()
            assert json.loads(process.stdout.readline())["services"]
            yield
        finally:
            process.stdin.close()
            assert process.wait(timeout=15) == 0


def edge_cases():
    with runtime(), Client(HOST, mode="attach") as c, Client(HOST, mode="attach") as peer:
        s = c.call("blank")["space"]
        cid = c.call("create", space=s, plugin=NAME)["id"]
        shared = dict(space=s, id=cid)
        args = dict(shared, request=dict(width=440, height=330), delivery=dict(encoding="rgba"))
        full = b64decode(c.call("observe", **args)["rgba"])
        box = dict(x=95, y=138, width=152, height=181)
        args["request"]["region"] = box
        area = b64decode(c.call("observe", **args)["rgba"])
        expected = b"".join(full[(y*440+95)*4:(y*440+247)*4] for y in range(138, 319))
        assert area == expected, (len(area), len(expected))
        complete = c.call("observe", **args, editor=EDITOR)
        assert (complete["width"], complete["height"]) == (440, 330)
        # Give all four flowers the same label and reverse their order.
        scope = dict(space=s, observer="bot", viewId="layout")
        c.call("view.create", **scope, id=cid)
        c.call("view", **scope, id=cid, editor=EDITOR, settings={"pick": "dawn"})
        previous = c.call("read", **shared)
        moved = [dict(f, name="同名") for f in reversed(previous["value"]["flowers"])]
        c.call("write", **shared, revision=previous["revision"], values=dict(flowers=moved))
        assert settings(c, scope)["pick"] == "dawn"
        m = observe(c, scope, cid, 640, 480)
        assert [t["label"] for t in m["targets"]] == ["同名"] * 4
        px, py = grip(m, "dawn")
        op = dict(scope, observation=m["observation"])
        c.call("pointer", **op, phase="down", x=px, y=py)
        c.call("pointer", **op, phase="drag", x=px-32, y=py+24)
        c.call("pointer", **op, phase="up", x=800, y=750)
        after = c.call("read", **shared)
        assert after["value"]["flowers"] == moved[: -1] + [dict(moved[-1], x=21, y=54)]
        # Another operator moves the row between pointer down and up.
        m = observe(c, scope, cid, 640, 480)
        px, py = grip(m, "dawn")
        op = dict(scope, observation=m["observation"])
        c.call("pointer", **op, phase="down", x=px, y=py)
        c.call("pointer", **op, phase="drag", x=px+32, y=py-24)
        reordered = list(reversed(after["value"]["flowers"]))
        peer.call("write", **shared, revision=after["revision"], values=dict(flowers=reordered))
        c.call("pointer", **op, phase="up", x=px+32, y=py-24)
        after = peer.call("read", **shared)
        assert after["value"]["flowers"] == [dict(reordered[0], x=26, y=49)] + reordered[1:]

        # An actual change to the captured coordinate must never get overwritten.
        m = observe(c, scope, cid, 640, 480)
        px, py = grip(m, "dawn")
        op = dict(scope, observation=m["observation"])
        c.call("pointer", **op, phase="down", x=px, y=py)
        c.call("pointer", **op, phase="drag", x=px+32, y=py)
        peer.call("patch", **shared, revision=after["revision"],
                  patches=[dict(op="replace", path="/flowers/@dawn/x", value=17)])
        try:
            c.call("pointer", **op, phase="up", x=px+32, y=py)
            raise AssertionError("过期的拖动覆盖了另一位操作者的值")
        except ToolError as conflict:
            refused = conflict.payload["err"]
            assert refused == "StaleInput", conflict.payload
        after = c.call("read", **shared)
        assert flower(after, "dawn") == [17, 49]
        # Same-position handles: only the last one can be operated.
        overlap = [dict(f, x=4, y=96) for f in moved]
        c.call("write", **shared, revision=after["revision"], values=dict(flowers=overlap))
        m = observe(c, scope, cid, 144, 90, 2)
        g, = m["targets"]
        assert g["key"] == "/flowers/@dawn"
        px, py = grip(m, "dawn")
        op = dict(scope, observation=m["observation"])
        c.call("pointer", **op, phase="down", x=px, y=py)
        c.call("pointer", **op, phase="up", x=72, y=45)
        moved_back = c.call("read", **shared)
        assert moved_back["value"]["flowers"][:-1] == overlap[:-1]
        assert all(abs(v - 50) < 1e-9 for v in flower(moved_back, "dawn"))
        c.call("patch", **shared, revision=moved_back["revision"],
               patches=[dict(op="remove", path="/flowers/@dawn")])
        assert settings(c, scope)["pick"] == ""
        return dict(regionRGBA=sha256(area).hexdigest(), sameNameReorder=True, concurrentReorder="merged", concurrentEdit=refused, outsideRelease=True,
                    overlapKey=g["key"], clicked=flower(moved_back, "dawn"), clearedOnDelete=True)


def run(root):
    os.environ.update(CUTRANS_HOME=str(root / "home"), TMPDIR=str(root), CUTRANS_SCRATCH_DIR=str(root))
    os.environ.pop("CUTRANS_RUNTIME", None)
    os.environ.pop("CUTRANS_PROVIDERS", None)
    os.chdir(root)
    report = setup(root)
    report["boundary"] = edge_cases()
    print(report["boundary"])
    report["runs"] = [compare(root, report["id"], size, key, delta)
                      for size, key, delta in [("1080x740", "blush", (24, -20)), ("840x600", "iris", (14, 25))]]


    with window(root, report["id"], "1080x740", "reopened") as (c, scope, stage):
        last = report["runs"][-1]
        reopened = shown(c, scope, report["id"], last["savedRevision"])
        assert projection(c, scope, report["id"]) == last["guiRGBA"]
        assert settings(c, scope) == dict(pick="", guides=False)
        for case in report["runs"]:
            x, y = grip(reopened, case["key"])
            center = [x*100/reopened["sourceWidth"], y*100/reopened["sourceHeight"]]
            assert all(abs(a-b) < 1e-9 for a, b in zip(center, case["gui"]))
    report.update(plugin=NAME, editor=EDITOR, signatureVerified=True, desktopReopened=True,
                  desktopMode="签名桌面 NanoUI 离屏窗口和真实事件循环", projectionPixels=[640, 480],
                  sdkReading=["README", "Claude", "Contract", "Runtime", "Editor", "Canvas", "Gestures",
                              "Views", "Automation", "Objects", "Frames"],
                  references=["Video", "Spec", "Tools", "Environments", "Frontends", "api/Cutrans.zig",
                              "api/Canvas.zig", "api/media/Region.zig", "client.py", "example/demo.dial"],
                  findings=["打开合成后首先显示结果。用 stage/next 切到编辑器，再确认 view.states.desktop.value.source。",
                            "跨入口核对要把 Automation、Frames、Views 和 Gestures 中的步骤串起来。",
                            "按下时按位置遍历行会让无关换序导致 StaleInput。按 x 范围查询候选再按键取行后测试通过。"],
                  unverified=["实体鼠标与前台窗口", "其他系统和设备倍率", "两个候选处在同一横向命中区内时的并发换序", "性能及内存上限"])
    report["source"] = {name: digest(SOURCE / name) for name in ("plugin.zig", "plugin.json", "verify.py")}
    report["screenshots"] = [size + suffix + ".png" for size in ("1080x740", "840x600")
                             for suffix in ("-before", "-after")] + ["reopened.png"]
    (PROOF / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(PROOF / "report.json")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("请启用 Python 的 assert 检查")
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as scratch:
        run(Path(scratch))
