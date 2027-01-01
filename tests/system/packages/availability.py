"""Manual entry visibility, required packages and durable preferences."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services

ROOT = Path(__file__).resolve().parents[3]
SDK = ROOT / "sdk"
sys.path.insert(0, str(SDK))
from client import Client, ToolError


def refused(c, code, op, **args):
    try:
        c.call(op, **args)
    except ToolError as err:
        assert err.payload["err"] == code, err.payload
        return
    raise AssertionError((op, args, code))


def check(exe, runtime, tmp):
    os.environ.update(CUTRANS_RUNTIME=str(runtime), HOME=str(tmp), TMPDIR=str(tmp) + "/")
    dial = SDK / "example/demo.dial"
    scale = SDK / "example/demo.scale"
    report = ROOT / "tests/system/fixtures/demo.readout"
    home = tmp / "data"

    def pack(path, *deps):
        dest = tmp / (path.name + ".cti")
        subprocess.run([sys.executable, "-B", SDK / "pack.py", path, dest,
                        *(arg for dep in deps for arg in ("--lib", dep))],
                       cwd=tmp, check=True, stdout=subprocess.DEVNULL)
        return str(dest)

    packages = [pack(scale), pack(dial, scale), pack(report, dial, scale)]
    title = tmp / "second"
    shutil.copytree(dial, title)
    spec = json.loads((title / "plugin.json").read_text())
    spec["title"] = "第二版"
    (title / "plugin.json").write_text(json.dumps(spec))
    newer = pack(title, scale)

    def enabled(c, name="demo.dial"):
        return [p["enabled"] for p in c.call("library")["packages"] if p["name"] == name]

    def switch(c, value, name="demo.dial"):
        assert c.call("plugin.set", plugin=name, enabled=value) == dict(plugin=name, enabled=value)

    prepare_services(exe, home, runtime=runtime, services=("mcp", "encode.png"))
    def start():
        return Client(exe, home=home, mode="isolated")

    with start() as c:
        for f in packages:
            c.call("install", path=f)
        c.call("env.create", environment="A")
        a = c.call("open", environment="A")["space"]
        b = c.call("blank")["space"]
        name = "demo.dial"
        key = name + "/main"
        assert c.call("create", plugin=name, space=a)["id"] == 1
        before = c.call("state", space=a)
        entries = {p["name"]: p["hasEntry"] for p in c.call("library")["packages"]}
        assert entries == {"ct.mcp": True, "ct.png": True, "demo.scale": False, "demo.dial": True, "demo.readout": True}
        assert enabled(c) == [True]
        assert c.call("editors", space=a, id=1)["editors"] == [key]
        ctx = dict(space=a, observer="writer", viewId="canvas")
        frame = c.call("observe", **ctx, id=1, editor=key, request=dict(width=40, height=10))
        token = frame["observation"]
        draft = c.call("pointer", **ctx, observation=token, phase="down", x=30, y=5, includeValues=True)
        assert draft["values"]["amount"] == .75
        switch(c, False)
        switch(c, False)  # repeated calls are idempotent
        refused(c, "InvalidObservation", "pointer", **ctx, observation=token, phase="up", x=25, y=5)
        assert c.call("observe", **ctx, id=1)["value"]["fraction"] == .25
        assert enabled(c) == [False] and enabled(c, "demo.scale") == [True]
        assert name in [m["name"] for m in c.call("plugins", space=a)["plugins"]]
        assert c.call("editors", space=a, id=1)["editors"] == []
        assert c.call("state", space=a)["revision"] == before["revision"]
        for s in (a, b):
            refused(c, "PluginDisabled", "create", plugin=name, space=s)
        refused(c, "PluginDisabled", "observe", player=name, space=a, id=1)
        refused(c, "PluginDisabled", "observe", editor=key, space=a, id=1)
        refused(c, "NoPluginEntry", "plugin.set", plugin="demo.scale", enabled=False)
        refused(c, "MissingPackage", "plugin.set", plugin="demo.missing", enabled=False)
        c.call("create", space=a, plugin="demo.readout", values={"source": 1})
        assert c.call("observe", space=a, id=2)["value"]["percent"] == 25
        c.call("undo", space=a)
        c.call("install", path=newer)
        assert enabled(c) == [False, False]
        c.call("redo", space=a)
        c.call("write", space=a, id=1, values={"amount": .75})
        assert c.call("observe", space=a, id=2)["value"]["percent"] == 75
        c.call("env.flush", space=a)
        pin = c.call("state", space=a)["packages"]
    assert json.loads((home / "Settings/disabled.json").read_text()) == [name]
    with start() as c:
        assert enabled(c) == [False, False]
        a = c.call("open", environment="A")["space"]
        assert c.call("state", space=a)["packages"] == pin
        assert c.call("observe", space=a, id=2)["value"]["percent"] == 75
        refused(c, "PluginDisabled", "create", space=a, plugin=name)
        c.call("env.export", space=a, path=str(tmp / "share"), includePackages=True)
        assert not (tmp / "share/Settings/disabled.json").exists()
        # A second isolated controller changes a different entry while c is open.
        with start() as other:
            switch(other, False, "demo.readout")
        switch(c, True)
        assert enabled(c) == [True, True] and enabled(c, "demo.readout") == [False]
        assert c.call("editors", space=a, id=1)["editors"] == [key]
        assert c.call("create", space=a, plugin=name)["id"] == 3
        assert c.call("state", space=a)["packages"] == pin
    with start() as c:
        assert enabled(c) == [True, True] and enabled(c, "demo.readout") == [False]
        switch(c, True, "demo.readout")
    assert json.loads((home / "Settings/disabled.json").read_text()) == []
    print("入口启停通过，跨空间、版本、重开、依赖、导出、撤销重做、独立进程验证成功")

    if "--playback" in sys.argv:
        media = ROOT / "plugins/src/ct.media"
        tone = ROOT / "tests/system/playback_tone"
        archives = (pack(media), pack(tone, media))
        with start() as c:
            for path in archives:
                c.call("install", path=path)
            space = c.call("blank")["space"]
            name = "test.tone"
            item = c.call("create", space=space, plugin=name)["id"]
            opts = dict(space=space, id=item, player=name, silent=True)
            first = c.call("playback.start", **opts)
            switch(c, False, name)
            refused(c, "PluginDisabled", "playback.start", **opts)
            rev = c.call("write", space=space, id=item, values={"gain": .06})["revision"]
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                state = c.call("playback.status", session=first["session"])
                if state["peak"] > .03:
                    break
                time.sleep(.05)
            stopped = c.call("playback.stop", session=first["session"])
            assert stopped["revision"] == rev and stopped["player"] == name, stopped
            assert stopped["peak"] > .03 and stopped["underruns"] == 0, stopped
            assert stopped["outputFrames"] > first["outputFrames"], stopped
            print(f"停用播放器入口后继续试听并修改增益，输出 {stopped['outputFrames']} 帧，欠载 0 次")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        check(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), Path(tmp).resolve())
