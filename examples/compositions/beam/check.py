"""从同一发行目录取 SDK、Runtime 和桌面程序，在空用户目录中运行。"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(sys.argv[1]).resolve()
SRC = Path(__file__).resolve().parent
SDK = ROOT / "SDK"
EXE = ROOT / "Cutrans 0.49.app/Contents/MacOS/cutrans"
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"])
sys.path.insert(0, str(SDK))
from client import install_services, Client, ToolError

ENV = "灯光排练"
PLUGIN = "gallery.beam"
EDITOR = PLUGIN + "/meter"


def run(*args):
    p = subprocess.run(args, capture_output=True, text=True, timeout=120)
    if p.returncode:
        raise RuntimeError((p.returncode, p.stdout[-700:], p.stderr[-1500:]))
    return p.stdout


def loc(zone, stand="front", lamp="key"):
    return dict(zone=zone, stand=stand, lamp=lamp)


def replace(path, value):
    return dict(op="replace", path=path, value=value)


def reject(expected, operation):
    try:
        operation()
    except ToolError as exc:
        print("拒绝", exc.payload)
        assert exc.payload["err"] == expected
        if expected == "PluginFailed":
            assert "请先选定灯位" in exc.payload["message"]
        return
    raise AssertionError(f"未拦截 {expected}")


def mcp(c, s, i):
    item = dict(space=s, id=i)
    left = dict(space=s, observer="design", viewId="desk")
    right = dict(space=s, observer="stage", viewId="desk")
    north = dict(**loc("north"), ticks=False, locked=True)
    south = dict(**loc("south"), ticks=True, locked=True)
    n = "/zones/@north/stands/@front/lamps/@key"
    b = "/zones/@south/stands/@front/lamps/@key"

    def read(path=""):
        return c.call("read", **item, path=path)

    def value(path=""):
        return read(path)["value"]

    def view(who, settings):
        return c.call("view", **who, id=i, editor=EDITOR, settings=settings)["settings"]

    def current(who):
        return c.call("state", **who)["view"]["settings"]

    def patch(*edits):
        return c.call("patch", **item, revision=read()["revision"], patches=edits)

    def projection(who=left, preview=False):
        return c.call("observe", **who, id=i, preview=preview)["value"]

    def down(who):
        frame = c.call("observe", **who, id=i, editor=EDITOR, request=dict(width=200, height=40))
        assert frame["pointer"] and frame["observation"]
        stroke = dict(**who, observation=frame["observation"])
        c.call("pointer", **stroke, phase="down", x=12, y=12)
        return stroke

    original = read()
    assert view(left, north) == north
    assert view(right, south) == south
    assert current(left) == north and current(right) == south
    assert projection() == dict(**loc("north"), level=20)
    reject("RebindRequired", lambda: view(left, south))
    reject("RebindRequired", lambda: view(left, loc("south", "back")))
    reject("DanglingLocal", lambda: view(left, loc("north", "front", "missing")))
    assert current(left) == north
    view(left, loc("south", "", ""))
    assert view(left, south) == south
    view(left, loc("north", "", ""))
    assert view(left, north) == north
    assert read() == original

    zone = replace("/cue/zone", "south")
    stand = replace("/cue/stand", "front")
    lamp = replace("/cue/lamp", "key")
    reject("RebindRequired", lambda: patch(zone))
    reject("RebindRequired", lambda: patch(zone, stand))
    reject("RebindRequired", lambda: patch(replace("/cue", loc("south"))))
    reject("RebindRequired", lambda: c.call("write", **item, revision=original["revision"],
                                           values=dict(original["value"], cue=loc("south"))))
    reject("DanglingLocal", lambda: patch(dict(op="remove", path=n)))
    assert read() == original
    patch(zone, stand, lamp)
    assert projection() == dict(**loc("south"), level=80)
    c.call("undo", space=s)
    assert projection() == dict(**loc("north"), level=20)
    print("同键改指、显式重选、悬挂引用、双观察者视图通过")

    snap = read()
    draft = down(left)
    c.call("pointer", **draft, phase="drag", x=108, y=12)
    assert projection(left, True)["level"] == 54 and projection(right, True)["level"] == 20
    c.call("pointer", **draft, phase="cancel")
    assert read() == snap

    stroke = down(left)
    # 按住北厅的主灯时，另一位作者将三层都换序。
    before = read("/zones/0/stands/0/lamps/0/lit")
    assert before["stablePath"] == n + "/lit"
    zones = value("/zones")
    for z in zones:
        for r in z["stands"]:
            r["lamps"].reverse()
        z["stands"].reverse()
    zones.reverse()
    patch(replace("/zones", zones))
    c.call("pointer", **stroke, phase="drag", x=138, y=12)
    c.call("pointer", **stroke, phase="up", x=210, y=12)
    assert value(n + "/level") == 69 and value(b + "/level") == 80
    assert current(left) == north and current(right) == south
    assert projection(right)["level"] == 69
    c.call("undo", space=s)
    assert projection()["level"] == 20
    c.call("redo", space=s)
    assert projection()["level"] == 69
    c.call("patch", **item, revision=before["revision"], patches=[replace(before["path"], False)])
    assert not value(n + "/lit") and value(b + "/lit") and projection()["level"] == 0
    c.call("undo", space=s)
    assert projection()["level"] == 69
    print("手势预览隔离、取消、三层重排、旧数字路径、撤销重做通过")

    # 未锁定监看灯位时跟随输出。另一观察者切到南厅，原手势不能再提交。
    follow = dict(space=s, observer="design", viewId="program")
    view(follow, {})
    stroke = down(follow)
    patch(zone, stand, lamp)
    reject("StaleInput", lambda: c.call("pointer", **stroke, phase="up", x=182, y=12))
    assert value(n + "/level") == 69 and value(b + "/level") == 80
    c.call("undo", space=s)
    assert current(left) == north
    assert projection()["level"] == 69

    # 删除南厅监看的灯、灯架、展厅，保留其他观察者的同键选择。
    for path, expected in [(b, loc("south", "front", "")),
                           ("/zones/@south/stands/@front", loc("south", "", "")),
                           ("/zones/@south", loc("", "", ""))]:
        patch(dict(op="remove", path=path))
        assert current(left) == north
        assert current(right) == dict(**expected, ticks=True, locked=True), current(right)
        assert projection() == dict(**loc("north"), level=69)
        reject("PluginFailed", lambda: down(right))
        c.call("undo", space=s)
        view(right, south)
    print("删除三级选择后仅清空对应视图的失效部分")
    result = c.call("env.flush", space=s)
    assert result["savedRevision"] == result["revision"] and not result["pending"]
    return read()


def gui(tmp, i, initial):
    # 使用实际桌面控件，离屏窗口为 1280 × 800 点，截图是 2 倍像素。
    def edit(script, name, *flags):
        output = tmp / "controls.json"
        shot = PROOF / (name + ".png") if name else tmp / "preview.png"
        steps = [f"id:composition/{i}", "click:完整编辑器", *script, "targets:" + str(output)]
        reply = json.loads(run(EXE, "--studio", "--environment", ENV, "--id", str(i), "--silent",
                               "--nanoui-snapshot=" + str(shot),
                               "--nanoui-script=" + ";".join(steps), *flags))
        targets = json.loads(output.read_text())
        assert any(t["id"] == f"composition/{i}" and t["selected"] for t in targets)
        assert reply["id"] == i and not reply["message"], reply
        with Client(EXE, mode="isolated") as c:
            s = c.call("open", environment=ENV)["space"]
            data = c.call("read", space=s, id=i)
            value = c.call("observe", space=s, id=i)["value"]
            expected_level = {3: 20, 4: 20, 5: 0, 7: 80, 9: 60, 10: 60}[data["revision"]]
            assert value == dict(initial["cue"], level=expected_level)
            print(name or "GUI", data["revision"], value)
            assert data["revision"] == reply["revision"]
            assert data["value"] == initial, data["value"]
            return data["revision"]

    # 移动所选补灯后立刻关灯，检查是否仍指向原对象，其他七盏灯不变。
    lamps = initial["zones"][1]["stands"][1]["lamps"]
    lamps.reverse()
    lamps[0]["lit"] = False
    south = ["click:南厅", "click:远景", "click:补灯"]
    assert edit([*south, "at:1140,488", "click:点亮"], "dark", "--nanoui-dark") == 3
    lamps.pop(0)
    assert edit([*south, "at:1236,488"], "") == 4

    # 菜单切换展厅自动清空两级子选择，在下一次会话中明确重选同键。
    initial["cue"] = loc("south", "", "")
    assert edit(["click:输出展厅", "click:南厅"], "") == 5
    initial["cue"] = loc("south")
    assert edit(["click:输出灯架", "click:近景", "click:输出灯具", "click:主灯"], "") == 7

    # 局部画布跟随输出灯，下面的列表可独立编辑另一厅。抬起时才提交。
    initial["zones"][1]["stands"][0]["lamps"][0]["level"] = 60
    initial["zones"][0]["stands"][1]["lamps"][1]["lit"] = False
    north = ["click:北厅", "click:远景", "click:补灯"]
    assert edit(["down:454,344", "up:854,344", *north, "click:点亮"], "light",
                "--nanoui-light") == 9
    initial["zones"][0]["stands"][1]["lamps"][1]["lit"] = True
    assert edit(["resize:900x750", *north, "click:监看调光 · 沿用输出或在视图中指定灯位", "click:点亮"], "narrow") == 10
    assert edit([*north, "click:预览与编辑"], "desktop") == 10
    print("桌面列表换序、开关、删除、输出改指、画布调光与 MCP 逐次重开核对通过")


def check(tmp):
    result = json.loads(run(sys.executable, "-B", SDK / "pack.py", SRC, "--check"))
    assert result["status"] == "checked" and not result["missing"]
    mock = (sys.executable, "-B", SDK / "mock.py", SRC, "--request", '{"width":200,"height":40}')
    assert json.loads(run(*mock))["result"] == dict(**loc("north"), level=20)
    assert json.loads(run(*mock, "--draw"))["result"]["bytes"] == 200 * 40 * 4
    stroke = [dict(phase="down", x=60, y=10), dict(phase="up", x=110, y=10)]
    values = json.loads(run(*mock, "--interact", json.dumps(stroke)))["result"]["values"]
    assert values["zones"][0]["stands"][0]["lamps"][0]["level"] == 55
    print("SDK 清单、渲染、绘制与手势模拟通过")
    cti = tmp / (PLUGIN + ".cti")
    run(sys.executable, "-B", SDK / "pack.py", SRC, cti)
    with Client(EXE, mode="isolated") as c:
        assert c.call("install", path=str(cti))["name"] == PLUGIN
        print("MCP 是否列出 candidates", any(t["name"] == "candidates" for t in c.tools()))
        c.call("env.create", environment="联调")
        s = c.call("open", environment="联调")["space"]
        i = c.call("create", space=s, plugin=PLUGIN)["id"]
        saved = mcp(c, s, i)
    with Client(EXE, mode="isolated") as c:
        s = c.call("open", environment="联调")["space"]
        assert c.call("read", space=s, id=i) == saved
        c.call("env.create", environment=ENV)
        s = c.call("open", environment=ENV)["space"]
        i = c.call("create", space=s, plugin=PLUGIN)["id"]
        initial = c.call("read", space=s, id=i)["value"]
        assert c.call("env.flush", space=s)["savedRevision"] == 1
    gui(tmp, i, initial)


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("验收需要启用 Python 断言")
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as work:
        path = Path(work).resolve()
        os.chdir(path)
        os.environ.update(TMPDIR=work, CUTRANS_HOME=str(path / "home"),
                          CUTRANS_RUNTIME=str(ROOT / "Runtime/libcutrans-llvm.dylib"))
        install_services(EXE, os.environ['CUTRANS_HOME'], SDK.parent / "Plugins")
        check(path)
