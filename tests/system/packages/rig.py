#!/usr/bin/env python3
"""A small puppet: joints, parents, automatic controls and pointer work."""
import argparse, base64, math, os, tempfile
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import install_packages, prepare_services

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "sdk"))
from client import Client, ToolError
from packages import picture as pictures

W, H, RATE = 160, 90, 48000


def shape(color, *boxes):
    """Boxes are left, top, right, bottom in pixels."""
    out = bytearray(4 * W * H)
    for l, t, r, b in boxes:
        for y in range(t, b):
            out[4 * (y * W + l):4 * (y * W + r)] = bytes(color) * (r - l)
    return bytes(out)


LAYERS = dict(body=shape((60, 90, 200, 255), (60, 50, 100, 90)), head=shape((250, 210, 180, 255), (65, 20, 95, 50)),
              hair=shape((90, 50, 30, 255), (65, 12, 95, 24)), shut=shape((150, 40, 40, 255), (76, 42, 84, 43)), open=shape((150, 40, 40, 255), (76, 39, 84, 46)))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("host", type=Path)
    p.add_argument("runtime", type=Path)
    p.add_argument("plugins", type=Path)
    o = p.parse_args()
    checks = 0

    def check(ok, what):
        nonlocal checks
        if not ok:
            raise AssertionError(what)
        checks += 1

    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"], prefix="cutrans-rig-") as tmp:
        prepare_services(o.host.resolve(), Path(tmp) / 'home', runtime=o.runtime)
        c = Client(o.host.resolve(), home=Path(tmp) / "home", mode="isolated")
        c.env = dict(os.environ, CUTRANS_HOME=tmp + "/home", HOME=tmp, CFFIXED_USER_HOME=tmp, TMPDIR=tmp + "/", CUTRANS_RUNTIME=str(o.runtime.resolve()))
        for name, data in LAYERS.items():
            (Path(tmp) / f"{name}.png").write_bytes(pictures.png(data))
        with c:
            install_packages(c, o.plugins, "ct.canvas", "ct.canvas.image", "ct.decode.image", "ct.rig.editor",
                             "ct.score", "ct.puppet", "ct.puppet.video")
            space = c.call("blank")["space"]
            call = lambda tool, /, **k: c.call(tool, space=space, **k)
            make = lambda plugin, **v: call("create", plugin=plugin, values=v)["id"]
            put = lambda i, path, value: call("patch", id=i, patches=[dict(op="replace", path=path, value=value)])
            value = lambda i: call("read", id=i)["value"]

            def frame(i, t=0.0):
                # A rig is time-dependent. Observe it with the layer player.
                # The static flattening composition only represents its origin.
                req = dict(width=W, height=H)
                extra = {}
                if i in (canvas, rig):
                    req["t"] = t
                    extra["player"] = "ct.canvas"
                else:
                    assert t == 0
                return pictures.unpng(base64.b64decode(call("observe", id=i, request=req, **extra)["image"]))

            canvas = make("ct.canvas", layers=[dict(name=n, image=make("ct.decode.image", asset=call("asset.import", path=f"{tmp}/{n}.png")["id"])) for n in LAYERS])
            rig = make("ct.rig", source=canvas)
            call("action", id=rig, name="parts", args={})
            call("action", id=rig, name="controls", args={})
            parts = value(rig)["parts"]
            check([x["name"] for x in parts] == list(LAYERS), "部件没有按图层建立")
            key = {x["name"]: x["$id"] for x in parts}
            control = {x["name"]: x["$id"] for x in value(rig)["controls"]}
            check(len(control) == 5, "常用控制量不全")
            plain, still = canvas, rig
            flat = make("ct.canvas.image", source=rig)
            check(frame(flat) == frame(still, 0), "静帧应当取分层来源的默认姿势")
            check(frame(still, 1.0) == frame(plain, 1.0), "没有姿势时应当与原图一致")

            for name, up in dict(head="body", hair="head", shut="head", open="head").items():
                put(rig, f"/parts/@{key[name]}/parent", key[up])
                put(rig, f"/parts/@{key[name]}/px", .5)
                put(rig, f"/parts/@{key[name]}/py", 50 / 90)
            try:
                put(rig, f"/parts/@{key['body']}/parent", key["hair"])
                check(False, "上级绕成一圈应当拒绝")
            except ToolError as e:
                check("绕成了一圈" in str(e), f"错误说明不清楚：{e}")
            turn = control["转头"]
            put(rig, "/poses", [dict(control=turn, part=key["head"], angle=90)])
            put(rig, f"/controls/@{turn}/keys", [dict(t=0, value=0, ease="linear"), dict(t=1, value=1)])
            check(frame(still, 0) == frame(plain, 0), "起始关键帧应当不动")
            side = frame(still, 1.0)
            check(frame(flat) == frame(still, 0) and frame(flat) != side, "静帧受到播放器位置的影响")
            at = lambda f, x, y: tuple(f[4 * (y * W + x):4 * (y * W + x) + 4])
            # A quarter turn about (80, 50) takes (x, y) to (130 - y, x - 30).
            check(at(side, 130 - 30, 80 - 30) == (250, 210, 180, 255), "头没有绕关节转过去")
            check(at(side, 130 - 16, 70 - 30) == (90, 50, 30, 255), "头发没有跟着头转")
            check(at(side, 80, 30)[3] == 0, "头原来的位置还留着画面")

            put(rig, f"/parts/@{key['hair']}/lag", .25)
            put(rig, "/poses", [dict(control=turn, part=key["hair"], x=.2)])
            late = frame(still, .75)
            put(rig, f"/parts/@{key['hair']}/lag", 0)
            check(late == frame(still, .5) and late != frame(still, .75), "跟随延迟不等于更早时刻的姿势")

            # The mouth: one picture closed, one open, chosen by the voice.
            tone = make("ct.score.sheet", bpm=60, notes=[dict(beat=1, duration=1, pitch=60, velocity=120)])
            organ = make("ct.score", source=tone, instrument="organ", release=.02)
            say = control["张嘴"]
            put(rig, "/poses", [])
            put(rig, f"/controls/@{say}/source", organ)
            put(rig, "/swaps", [dict(control=say, part=key["shut"], **{"from": -2, "to": .3}), dict(control=say, part=key["open"], **{"from": .3, "to": 2})])
            check(at(frame(still, .5), 80, 40) == (250, 210, 180, 255) and at(frame(still, .5), 80, 42) == (150, 40, 40, 255), "安静时应当闭嘴")
            check(at(frame(still, 1.5), 80, 40) == (150, 40, 40, 255), "有声音时应当张嘴")

            blink = control["眨眼"]
            put(rig, "/swaps", [])
            put(rig, "/poses", [dict(control=blink, part=key["open"], opacity=0)])
            put(rig, f"/controls/@{blink}/every", 1)
            shown = [at(frame(still, k / 50), 80, 40)[0] for k in range(150)]
            low = [k for k, v in enumerate(shown) if v > 230]
            check(3 <= len(low) <= 24 and {k // 50 for k in low} == {0, 1, 2}, f"每个间隔应当眨一次：{low}")
            check([at(frame(still, k / 50), 80, 40)[0] for k in (low[0], 3, low[-1])] == [shown[low[0]], shown[3], shown[low[-1]]], "跳播后的眨眼不同")

            # Only one layer, only one corner: the same pixels as in the whole.
            put(rig, "/poses", [dict(control=turn, part=key["head"], angle=30)])
            put(rig, f"/controls/@{turn}/keys", [])
            put(rig, f"/controls/@{turn}/value", 1)
            one = make("ct.canvas.image", source=rig, layer=key["head"])
            check(at(frame(one), 80, 48) == (250, 210, 180, 255) and at(frame(one), 80, 80)[3] == 0, "单独取一个部件不对")
            pins = make("ct.puppet", source=rig, pins=[dict(layer=key["body"], x=.5, y=.9)])
            check(frame(make("ct.puppet.video", source=pins)) == frame(still), "钉点木偶接在后面时画面变了")

            def stroke(settings, *points, t=0.0):
                call("view", id=rig, editor="ct.rig.editor/main", settings=settings)
                shot = call("observe", id=rig, editor="ct.rig.editor/main", request=dict(width=W, height=H, t=t))
                for k, (x, y) in enumerate(points + points[-1:]):
                    call("pointer", observation=shot["observation"], phase="down" if k == 0 else "up" if k == len(points) else "drag", x=x, y=y)
                return value(rig)

            put(rig, "/poses", [])
            nod = control["点头"]
            v = stroke(dict(tool="joint", part=key["body"]), (80, 85))
            check(abs(v["parts"][0]["px"] - .5) < .01 and abs(v["parts"][0]["py"] - 85 / 90) < .01, "关节没有放到点下的位置")
            # Turn the head: from straight above the joint to 45 degrees.
            v = stroke(dict(tool="pose", control=nod, trial=True, value=1), (80, 30), (80 + 14.1421, 50 - 14.1421))
            row, = v["poses"]
            check(row["part"] == key["head"] and row["control"] == nod and abs(row["angle"] - 45) < .5, f"拖出来的角度不对：{row}")
            v = stroke(dict(tool="pose", control=nod, part=key["body"], trial=True, value=-1), (80, 85), (96, 85))
            row = v["poses"][1]
            check(row["part"] == key["body"] and abs(row["x"] + .1) < .001, f"反向试值时横移不对：{row}")
            v = stroke(dict(tool="key", control=nod), (80, 60), (136, 60), t=1.5)
            keys = next(x for x in v["controls"] if x["$id"] == nod)["keys"]
            check(len(keys) == 1 and keys[0]["t"] == 1.5 and keys[0]["value"] == 1, f"关键帧不对：{keys}")
            call("action", id=rig, name="key", args=dict(control=nod, value=-.5))
            check(len(next(x for x in value(rig)["controls"] if x["$id"] == nod)["keys"]) == 2, "动作没有加上关键帧")
    print(f"控制木偶通过，共 {checks} 项")


if __name__ == "__main__":
    main()
