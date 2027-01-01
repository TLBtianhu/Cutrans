"""在发行版的独立测试环境中验证海上落日。参数是完整发行目录。"""
import base64
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from urllib.parse import quote

SOURCE = Path(__file__).resolve().parent
DIST = Path(sys.argv[1]).resolve()
SDK = DIST / "SDK"
BIN = next(DIST.glob("*.app/Contents/MacOS"))
sys.path.insert(0, str(SDK))
from client import install_services, Client

PROOF = Path(os.environ["CUTRANS_PROOF_DIR"])
ENV = "试绘海景"
PLUGIN = "z.tide"
WIDE = PLUGIN + "/wide"
DETAIL = PLUGIN + "/detail"


def session():
    return Client(BIN / "cutrans-headless", home=os.environ["CUTRANS_HOME"], mode="isolated")


def digest(frame):
    return hashlib.sha256(base64.b64decode(frame["image"])).hexdigest()


def install(tmp):
    package = tmp / "tide.cti"
    cmd = [sys.executable, "-B", SDK / "pack.py", SOURCE]
    check = json.loads(subprocess.check_output([*cmd, "--check"], cwd=tmp))
    assert check["status"] == "checked"
    subprocess.run([*cmd, package], check=True, cwd=tmp)
    with session() as c:
        c.call("install", path=str(package))
        c.call("env.create", environment=ENV)
        space = c.call("open", environment=ENV)["space"]
        i = c.call("create", space=space, plugin=PLUGIN)["id"]
        saved = c.call("env.flush", space=space)
        assert saved["revision"] == saved["savedRevision"] == 1
    return i, check


def check_mcp(i):
    with session() as c:
        s = c.call("open", environment=ENV)["space"]
        left = dict(space=s, observer="lin", viewId="a")
        right = dict(space=s, observer="lin", viewId="b")
        peer = dict(space=s, observer="ren", viewId="a")
        assert c.call("editors", space=s, id=i)["editors"] == [WIDE, DETAIL]

        def view(context, editor=WIDE, **kwargs):
            return c.call("view", **context, id=i, editor=editor, **kwargs)["settings"]

        def frame(context, **kwargs):
            return c.call("observe", **context, id=i, request=dict(width=400, height=200), **kwargs)

        def stroke(context, editor=WIDE):
            seen = frame(context, editor=editor)
            assert seen["pointer"] and not seen["preview"]
            return dict(context, observation=seen["observation"])

        def send(st, phase, **kwargs):
            return c.call("pointer", **st, phase=phase, **kwargs)

        def logic():
            return c.call("read", space=s, id=i)["value"]

        def saved(revision):
            status = c.call("env.flush", space=s)
            assert not status["pending"] and not status["error"]
            assert status["revision"] == status["savedRevision"] == revision

        original = logic()
        baseline = digest(frame(left))
        view(left)
        assert view(right)["pan"] == view(peer)["pan"] == 0
        # 从海面开始的手势越过海平线仍只平移取景。
        pan = stroke(left)
        send(pan, "down", x=220, y=168)
        send(pan, "drag", x=180, y=62)
        send(pan, "up", x=440, y=62)
        assert view(left)["pan"] == 10
        assert view(right)["pan"] == view(peer)["pan"] == 0
        assert digest(frame(left, editor=WIDE)) != digest(frame(right, editor=WIDE))
        assert view(left, DETAIL)["zoom"] == 1.6
        pan = stroke(left, DETAIL)
        send(pan, "down", x=260, y=180)
        send(pan, "up", x=228, y=180)
        detail = view(left, DETAIL)
        assert detail["pan"] == -5 and detail["guides"]
        wide = view(left)
        assert wide["pan"] == 10 and view(left, DETAIL) == detail
        assert view(left) == wide and logic() == original and digest(frame(left)) == baseline
        saved(1)
        # 候选预览仅属于这一笔。按下时的取景参与像素到合成坐标的反变换。
        cancel = stroke(left)
        send(cancel, "down", x=120, y=66)
        send(cancel, "drag", x=240, y=80)
        draft = digest(frame(left, preview=True))
        assert draft != baseline and digest(frame(right, preview=True)) == baseline
        assert digest(frame(peer)) == digest(frame(left)) == baseline
        assert send(cancel, "cancel")["cancelled"]
        assert digest(frame(left, preview=True)) == baseline and logic() == original
        saved(1)
        move = stroke(left)
        send(move, "down", x=120, y=66)
        trial = send(move, "drag", x=240, y=80, pressure=.6)
        assert trial["preview"] and trial["values"]["east"] == 70
        send(move, "drag", x=460, y=180)
        outcome = send(move, "up", x=480, y=50)
        assert outcome["revision"] == 2 and logic() == dict(original, east=70, down=40)
        assert digest(frame(right)) == digest(frame(peer)) == draft
        assert view(left) == wide and view(left, DETAIL) == detail
        c.call("undo", space=s)
        assert logic() == original and digest(frame(right)) == baseline
        saved(3)
        return dict(wide=wide, detail=detail, observerAndViewIdIsolation=True,
                    projectionBeforeAndAfterUndo=baseline, previewAndCommittedProjection=draft,
                    cancelRevision=1, commitRevision=2, afterUndoRevision=3)


def read_back(i):
    with session() as c:
        s = c.call("open", environment=ENV)["space"]
        record = c.call("read", space=s, id=i)
        status = c.call("env.status", space=s)
        assert record["revision"] == status["savedRevision"] and not status["pending"]
        return record


def studio(tmp, i, theme, steps, name, revision):
    png = PROOF / (name + ".png")
    script = ";".join(["resize:840x600", f"id:composition/{i}", "id:tab/inspector", *steps])
    run = subprocess.run([BIN / "cutrans", "--studio", "--silent", "--environment", ENV,
                          "--nanoui-" + theme, "--nanoui-snapshot=" + str(png),
                          "--nanoui-script=" + script], cwd=tmp, text=True, stdout=subprocess.PIPE,
                         timeout=35, check=True)
    state = json.loads(run.stdout)
    assert state["id"] == i and state["revision"] == revision, state
    record = read_back(i)
    assert record["revision"] == revision
    return record["value"]


def check_gui(tmp, i):
    def menu(editor):
        return ["id:inspector/editor", "id:menu/inspectors/" + editor]

    def settings(name):
        return ["id:inspector/settings", f"targets:{tmp/name}", "id:inspector/settings"]

    def fields(name):
        rows = json.loads((tmp/name).read_text())
        return {r["id"]: r for r in rows}

    start = read_back(i)
    assert start["revision"] == 3 and start["value"]["east"] == 38
    steps = [f"targets:{tmp/'local'}", "down:452,262", "move:640,252", "key:escape", "up"]
    assert studio(tmp, i, "light", steps, "light", 3) == start["value"]
    controls = fields("local")
    assert controls["field/size"]["available"] and controls["option/light/" + quote("破晓")]["available"]

    # 在独立编辑器内分别修改取景，切换后从实际界面的视图参数读回。
    steps = ["id:inspector/editor", f"snap:{PROOF/'menu.png'}", "id:menu/inspectors/" + WIDE]
    steps += ["down:524,494", "move:470,494", "up"] + settings("wide1")
    steps += menu(DETAIL) + settings("detail0") + ["down:490,494", "move:442,494", "up"]
    steps += settings("detail1") + menu(WIDE) + settings("wide2") + menu(DETAIL) + settings("detail2")
    assert studio(tmp, i, "dark", steps, "dark", 3) == start["value"]
    pans = {name: fields(name)["view/field/pan"]["value"]
            for name in ("wide1", "detail0", "detail1", "wide2", "detail2")}
    # 本版完整画布宽 604 点，拖动 54 点是 8.94%，近景拖动 48 点再乘自身倍率。
    assert pans["wide1"] == pans["wide2"] == "8.94 %"
    assert pans["detail0"] == "-10.00 %" and pans["detail1"] == pans["detail2"] == "-5.03 %"
    assert not fields("wide2")["view/field/guides"]["selected"]
    assert fields("detail2")["view/field/guides"]["selected"]

    steps = menu(DETAIL) + ["id:inspector/settings", f"snap:{PROOF/'settings.png'}",
                            "id:view/field/zoom", "type:1.25", "key:enter", f"targets:{tmp/'changed'}"]
    assert studio(tmp, i, "dark", steps, "detail", 3) == start["value"]
    changed = fields("changed")["view/field/zoom"]
    assert changed["value"] == "1.25 ×" and changed["available"]
    # 840 × 600 点的本版窗口，截图量得局部画布 (239,212)，大小 572 × 132 点。
    steps = ["down:452,262", "move:640,252", "move:830,252", "up", "live:0.12"]
    moved = studio(tmp, i, "light", steps, "released", 4)
    assert math.isclose(moved["east"], (640-239)*100/572)
    assert math.isclose(moved["down"], (252-212)*100/132)
    color = studio(tmp, i, "dark", ["id:option/light/" + quote("破晓"), "live:0.12"], "dawn", 5)
    assert color == dict(moved, light="破晓")
    return dict(windowPoints=[840, 600], themes=["light", "dark"], cancelRevision=3, pan=pans,
                panRevision=3, outsideRelease=dict(lastInside=[640,252], outside=[830,252],
                value=moved, revision=4), segmentsRevision=5, reopened=color,
                zoomChanged=changed["value"], zoomRevision=3,
                zoomVisibleHeight=fields("detail2")["view/field/zoom"]["rect"]["h"])


def verify(tmp):
    i, check = install(tmp)
    mcp = check_mcp(i)
    gui = check_gui(tmp, i)
    result = dict(package=PLUGIN, distribution=DIST.name, check=check, mcp=mcp, gui=gui,
                  notes=["公开 C 接口和包清单足够完成绘制、交互和公共组件。无需单独实现 MCP。",
                         "局部画布没有出现在 targets 返回的控件中，位置从截图量取。窗口布局改变后需要重新定位。",
                         "840×600 点下视图参数默认只露出放大栏上部。按标识仍可激活并从 1.60 倍改成 1.25 倍，确认后读数依然被裁切。",
                         "两个编辑器在同一窗口内切换，另用 MCP 独立检验观察者和视图编号。未模拟同时拖动两扇桌面窗口。"])
    summary = json.dumps(result, indent=2, ensure_ascii=False)
    (PROOF / "result.json").write_text(summary + "\n")
    print(summary)


if __name__ == "__main__":
    with TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as folder:
        tmp = Path(folder)
        os.environ.update(CUTRANS_HOME=str(tmp / "studio"), HOME=str(tmp), TMPDIR=str(tmp))
        os.environ.pop("CUTRANS_RUNTIME", None)
        install_services(BIN / 'cutrans-headless', os.environ['CUTRANS_HOME'], SDK.parent / "Plugins")
        verify(tmp)
