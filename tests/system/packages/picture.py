#!/usr/bin/env python3
"""Picture effects, and clips that move, arrive and leave."""
import argparse, base64, math, os, struct, tempfile, zlib
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import install_packages, prepare_services

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "sdk"))
from client import Client, ToolError

W, H, RATE = 160, 90, 48000


def png(pixels):
    row = lambda y: b"\0" + pixels[4 * W * y:4 * W * (y + 1)]
    part = lambda name, data: struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))
    return b"\x89PNG\r\n\x1a\n" + part(b"IHDR", struct.pack(">2I5B", W, H, 8, 6, 0, 0, 0)) + part(b"IDAT", zlib.compress(b"".join(map(row, range(H))))) + part(b"IEND", b"")


def unpng(data):
    at, body = 8, b""
    while at < len(data):
        size, name = struct.unpack_from(">I4s", data, at)
        if name == b"IDAT":
            body += data[at + 8:at + 8 + size]
        at += size + 12
    raw, out, last = zlib.decompress(body), bytearray(), bytes(4 * W)
    for y in range(H):
        kind, line = raw[y * (4 * W + 1)], bytearray(raw[y * (4 * W + 1) + 1:(y + 1) * (4 * W + 1)])
        for x in range(4 * W):
            a, b, c = line[x - 4] if x > 3 else 0, last[x], last[x - 4] if x > 3 else 0
            p = a + b - c
            paeth = a if abs(p - a) <= abs(p - b) and abs(p - a) <= abs(p - c) else b if abs(p - b) <= abs(p - c) else c
            line[x] = line[x] + (0, a, b, (a + b) // 2, paeth)[kind] & 255
        out += line
        last = line
    return bytes(out)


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

    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"], prefix="cutrans-picture-") as tmp:
        prepare_services(o.host.resolve(), Path(tmp) / 'home', runtime=o.runtime)
        c = Client(o.host.resolve(), home=Path(tmp) / "home", mode="isolated")
        c.env = dict(os.environ, CUTRANS_HOME=tmp + "/home", HOME=tmp, CFFIXED_USER_HOME=tmp, TMPDIR=tmp + "/", CUTRANS_RUNTIME=str(o.runtime.resolve()))
        scene = bytearray()
        for y in range(H):
            for x in range(W):
                scene += bytes((x, 2 * y, 255 - x, 255)) if x < 100 or y < 40 else bytes((20, 200, 60, 255))
        flat = bytes((200, 100, 50, 255)) * (W * H)
        for name, data in dict(scene=bytes(scene), flat=flat).items():
            (Path(tmp) / f"{name}.png").write_bytes(png(data))
        with c:
            install_packages(c, o.plugins, "ct.decode.image", "ct.picture.editor", "ct.score", "ct.edit")
            space = c.call("blank")["space"]
            call = lambda tool, /, **k: c.call(tool, space=space, **k)
            make = lambda plugin, **v: call("create", plugin=plugin, values=v)["id"]

            def picture(i, t=0.0, **k):
                part = {} if i in image.values() else dict(signal="image", t=t)
                r = call("observe", id=i, request=dict(width=W, height=H, **part), **k)
                return unpng(base64.b64decode(r["image"]))

            def sound(i, t, frames):
                r = call("observe", id=i, request=dict(t=t, rate=RATE, frames=frames, signal="audio"))
                data = base64.b64decode(r["audio"])
                data = data[data.index(b"data") + 8:]
                return struct.unpack(f"<{len(data) // 4}f", data)

            image = {n: make("ct.decode.image", asset=call("asset.import", path=f"{tmp}/{n}.png")["id"]) for n in ("scene", "flat")}
            before = picture(image["scene"])
            check(before == bytes(scene), "测试图片读入后变了")
            fx = make("ct.picture", source=image["scene"])
            put = lambda i, path, value: call("patch", id=i, patches=[dict(op="replace", path=path, value=value)])
            check(picture(fx) == before, "没有效果时应当原样输出")
            kinds = c.call("discover", plugin="ct.picture")["plugins"][0]["schema"]["fields"]["chain"]["items"]["fields"]["effect"]["enum"]
            near = lambda a, b, d: all(abs(x - y) <= d for x, y in zip(a, b))
            strong = dict(grade=dict(exposure=1), lens=dict(bulge=.4), key=dict(color="#14c83c"), sharpen=dict(strength=3, size=2), shadow={}, lut={}, matte=dict(source=make("ct.picture", source=image["scene"], chain=[dict(effect="key", key=dict(color="#14c83c"))])))
            for kind in kinds:
                row = {"effect": kind, kind: strong.get(kind, {})}
                put(fx, "/chain", [dict(row, amount=0)])
                check(picture(fx) == before, f"{kind} 强度为零时应当原样输出")
                put(fx, "/chain", [row])
                after = picture(fx, 1.0)
                # These need transparency or a file to do anything.
                still = kind in ("lut", "outline", "shadow", "fill")
                check(near(after, before, 1) == still, f"{kind} 的结果不对")
                check(picture(fx, 1.0) == after, f"{kind} 两次结果不同")
            put(fx, "/chain", [dict(effect="grade")])
            check(near(picture(fx), before, 1), "调色全部为默认值时应当不变")
            put(fx, "/chain", [dict(effect="key", key=dict(color="#14c83c"))])
            cut = picture(fx)
            check(cut[4 * (80 * W + 140) + 3] == 0 and cut[4 * (20 * W + 30) + 3] == 255, "抠像去错了地方")
            put(fx, "/chain", [dict(effect="grade", grade=dict(exposure=2), keys=[dict(t=0, amount=0), dict(t=2, amount=1)])])
            dim, half, full = (picture(fx, t)[4 * (20 * W + 40)] for t in (0, 1, 2))
            check(dim == before[4 * (20 * W + 40)] and dim < half < full, f"强度关键帧不起作用：{dim} {half} {full}")
            table = "LUT_3D_SIZE 2\n" + "\n".join(f"{1 - r} {1 - g} {1 - b}" for b in (0, 1) for g in (0, 1) for r in (0, 1))
            (Path(tmp) / "invert.cube").write_text(table)
            put(fx, "/chain", [dict(effect="lut", lut=dict(table=call("asset.import", path=tmp + "/invert.cube")["id"]))])
            check(near(picture(fx)[::4], bytes(255 - v for v in before[::4]), 1), "颜色表没有反转红色")
            put(fx, "/chain", [dict(effect="lut", lut=dict(table=call("asset.import", path=tmp + "/scene.png")["id"]))])
            try:
                picture(fx)
                check(False, "错误的颜色表应当报错")
            except ToolError as e:
                check(".cube" in str(e), f"错误说明不清楚：{e}")
            # Take the green of the backdrop with the pointer.
            put(fx, "/chain", [dict(effect="key")])
            call("view", id=fx, editor="ct.picture.editor/main", settings=dict(tool="pick"))
            shot = call("observe", id=fx, editor="ct.picture.editor/main", request=dict(width=W, height=H, t=0))
            for phase in ("down", "up"):
                call("pointer", observation=shot["observation"], phase=phase, x=130.5, y=70.5)
            check(call("read", id=fx)["value"]["chain"][0]["key"]["color"] == "#14c83c", "吸取的颜色不对")

            # A clip over another one. The top is flat, so each pixel tells
            # how much of it shows.
            tone = make("ct.score.sheet", bpm=60, notes=[dict(beat=0, duration=8, pitch=69)])
            organ = make("ct.score", source=tone, instrument="organ")
            clip = dict(source=image["flat"], start=1, duration=3)
            film = make("ct.edit", duration=5, tracks=[dict(clips=[dict(source=image["scene"], duration=5)]), dict(clips=[clip]), dict(clips=[dict(source=organ, duration=5)])])
            path = "/tracks/@{}/clips"
            rows = [t["$id"] for t in call("read", id=film)["value"]["tracks"]]
            top = lambda **v: put(film, path.format(rows[1]), [dict(clip, **v)])
            check(picture(film, 2) == flat and picture(film, .5) == before, "普通片段变了")
            for kind in ("fade", "wipe", "slide", "zoom", "spin", "iris", "blinds", "flash"):
                top(enter=kind, enterTime=1, leave=kind, leaveTime=1)
                start, mid, done, going = (picture(film, t) for t in (1.0, 1.5, 2.2, 3.5))
                same = lambda a, b: sum(a[i:i + 3] == b[i:i + 3] for i in range(0, len(a), 4)) / (W * H)
                check(same(start, before) > .99, f"{kind} 入场开始时应当看不见")
                check(same(mid, flat) < .9 and same(mid, before) < .9, f"{kind} 入场中途不对")
                check(done == flat, f"{kind} 入场结束后应当完整")
                check(same(going, flat) < .9, f"{kind} 出场中途不对")
            top(scale=.25, keys=[dict(t=0, x=-.25, ease="linear"), dict(t=2, x=.25)])
            for t, x in ((1, 40), (2, 80), (3, 120)):
                row = picture(film, t)[4 * W * 45:4 * W * 46]
                seen = [i for i in range(W) if row[4 * i:4 * i + 3] == flat[:3]]
                check(abs(sum(seen) / len(seen) + .5 - x) < 1 and abs(len(seen) - 40) <= 2, f"{t} 秒时片段在 {sum(seen) / len(seen)}")
            # Splitting keeps every frame as it was.
            top(enter="wipe", leave="zoom", angle=10, keys=[dict(t=0, x=-.2), dict(t=2.5, x=.2, angle=30)])
            times = (1.2, 1.9, 2.1, 2.8, 3.8)
            whole = [picture(film, t) for t in times]
            key = call("read", id=film)["value"]["tracks"][1]["clips"][0]["$id"]
            call("action", id=film, name="split", args=dict(track=rows[1], clip=key, at=2))
            check([picture(film, t) for t in times] == whole, "分割后画面变了")
            put(film, path.format(rows[2]), [dict(source=organ, duration=5, soundIn=1, soundOut=2)])
            level = lambda t: max(map(abs, sound(film, t, 4800)))
            full = level(2)
            check(level(0) < .2 * full and abs(level(.45) / full - math.sin(math.pi / 4)) < .1 and level(4.9) < .15 * full, "声音淡入淡出不对")
    print(f"画面效果与片段运动通过，共 {checks} 项")


if __name__ == "__main__":
    main()
