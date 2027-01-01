"""Run against an unmodified Cutrans 0.49 release using only its SDK and stdlib."""
import base64
import hashlib
import json
import os
from pathlib import Path
import statistics
import struct
import subprocess
import sys
import tempfile
import time
import zlib

HERE = Path(__file__).resolve().parent
RELEASE = Path(sys.argv[1]).resolve()
SDK = RELEASE / "SDK"
BIN = RELEASE / "Cutrans 0.49.app/Contents/MacOS"
PLUGINS = RELEASE / "Plugins"
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"])
sys.path.insert(0, str(SDK))
from client import Client, install_services, ToolError

W, H = 321, 181
ENVIRONMENT = "月出"
ENCODER, SOURCE = "packets.png", "packets.qoi"
BASELINE = "ct.png"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def qoi(w, h, payload, channels=4):
    return struct.pack(">4sIIBB", b"qoif", w, h, channels, 0) + payload + bytes(7) + b"\1"


def moon(x, y):
    # Flat color planes distinguish scaling, color loss and inverted axes.
    a = (0, 88, 180, 255)[min(x // 6, y // 6, (W-1-x) // 6, (H-1-y) // 6, 3)]
    color = (23 + y, 23 + y // 2, 74 + y // 2)
    if (x - 213)**2 + (y - 74)**2 < 39**2:
        color = (253, 219, 144)
    elif (x * 19 + y * 313) % 701 == 0:
        color = (240, 214, 184)
    if y > 109 - max(0, 49 - abs(x - 91) * 2 // 3, 27 - abs(x - 165) // 2):
        color = (92, 69, 136)
    if y > 119 - max(0, 39 - abs(x - 52) // 2, 48 - abs(x - 275) // 2):
        color = (39, 44, 99)
    if y > 114:
        color = (27, 75 - (y - 115)//2, 124 - (y - 115)//2)
        if y % 7 in (1, 2) and abs(x - 213 + ((y * 13) % 11 - 5)) < (180 - y) // 2:
            color = (241, 179, 119)
    if y > 135 + min(38, x * 2 // 5) or y > 166 - max(0, (x-260) // 3):
        color = (15, 25, 59)
    return bytes((*color, a))


def fixture():
    pixels = [moon(x, y) for y in range(H) for x in range(W)]
    return qoi(W, H, b"".join(b"\xff" + p for p in pixels)), b"".join(pixels)


def sample(rgba, w, h, rect=None):
    rect = rect or dict(x=0, y=0, width=w, height=h)
    xs = [4 * ((2 * i + 1) * W // (2 * w)) for i in range(rect["x"], rect["x"] + rect["width"])]
    rows = {}
    data = bytearray()
    for j in range(rect["y"], rect["y"] + rect["height"]):
        y = (2 * j + 1) * H // (2 * h)
        if y not in rows:
            r = rgba[y * W * 4:(y + 1) * W * 4]
            rows[y] = b"".join(r[x:x+4] for x in xs)
        data.extend(rows[y])
    return bytes(data)


def pixels(png):
    """Decode 8-bit direct RGB/RGBA PNG, checking chunks and zlib independently."""
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    pos, compressed = 8, bytearray()
    while pos < len(png):
        n, tag = struct.unpack_from(">I4s", png, pos)
        data = png[pos+8:pos+8+n]
        assert zlib.crc32(tag + data) == struct.unpack_from(">I", png, pos+8+n)[0]
        pos += 12 + n
        if tag == b"IHDR":
            w, h, depth, mode, compression, method, interlace = struct.unpack(">IIBBBBB", data)
            assert depth == 8 and mode in (2, 6) and (compression, method, interlace) == (0, 0, 0)
            bpp = 4 if mode == 6 else 3
        elif tag == b"IDAT":
            compressed.extend(data)
        elif tag == b"IEND":
            assert pos == len(png) and n == 0
            break
    assert tag == b"IEND"
    stream = zlib.decompress(bytes(compressed))
    width = w * bpp
    assert len(stream) == h * (width + 1)
    out, prev = bytearray(), bytes(width)
    for row in range(0, len(stream), width + 1):
        kind = stream[row]
        line = bytearray(stream[row + 1:row + 1 + width])
        if kind:
            assert kind in (1, 2, 3, 4)
            for x in range(width):
                a = line[x - bpp] if x >= bpp else 0
                b = prev[x]
                if kind == 4:
                    c = prev[x - bpp] if x >= bpp else 0
                    pa, pb, pc = abs(b-c), abs(a-c), abs(a+b-2*c)
                    prediction = a if pa <= pb and pa <= pc else b if pb <= pc else c
                else:
                    prediction = a if kind == 1 else b if kind == 2 else (a+b)//2
                line[x] = (line[x] + prediction) % 256
        out.extend(line)
        prev = line
    return w, h, bytes(out)


def media(c, op, **args):
    start = time.perf_counter_ns()
    result = c.request("tools/call", name=op, arguments=args)
    elapsed = (time.perf_counter_ns() - start) / 1e6
    blocks = [b for b in result["content"] if b["type"] == "image"]
    assert not result.get("isError") and len(blocks) == 1 and blocks[0]["mimeType"] == "image/png", str(result)[:400]
    return base64.b64decode(blocks[0]["data"], validate=True), elapsed


def fail(c, op, **args):
    try:
        c.call(op, **args)
    except ToolError as exc:
        return exc.payload
    raise AssertionError(f"{op} should have failed")


def install(c, directory, name):
    receipt = c.call("install", path=str(directory / (name + ".cti")))
    assert receipt["name"] == name


def providers(c):
    return sorted(p["name"] for p in c.call("service.list", service="encode.png")["services"])


def add(c, s, root, stem, blob):
    path = root / (stem + ".qoi")
    path.write_bytes(blob)
    ident = c.call("asset.import", space=s, path=str(path))["id"]
    return c.call("create", space=s, plugin=SOURCE, values={"source": ident}, title=stem)["id"]


def build(root):
    for name in [ENCODER, SOURCE]:
        args = ["--lib", SDK / "deps/ct.media"] if name == SOURCE else []
        subprocess.run([sys.executable, "-B", SDK / "pack.py", HERE / name,
                        root / (name + ".cti"), *args], check=True, cwd=root)


def inspect_packets(c, root):
    s = c.call("blank")["space"]
    # Black RUN, RGB, DIFF (+1,-1,0), LUMA (+6,+4,+1), RGBA then INDEX of RGB.
    content = bytes([0xc1, 254, 10, 20, 30, 0x76, 0xa4, 0xa5, 255, 66, 77, 88, 0, 9])
    expected = bytes([0, 0, 0, 255] * 2 + [10, 20, 30, 255, 11, 19, 30, 255,
                      17, 23, 31, 255, 66, 77, 88, 0, 10, 20, 30, 255])
    n = add(c, s, root, "packets", qoi(7, 1, content))
    r = c.call("observe", space=s, id=n, request=dict(width=7, height=1), delivery=dict(encoding="rgba"))
    assert base64.b64decode(r["rgba"]) == expected, base64.b64decode(r["rgba"])
    # A 62-pixel run plus a 2-pixel run crosses multiple rows. Request only
    # the last two rows to exercise a region whose first pixel is in the run.
    n = add(c, s, root, "rgb", qoi(13, 5, bytes([254, 32, 17, 28, 0xfd, 0xc1]), 3))
    q = dict(width=13, height=5, region=dict(x=3, y=3))
    r = c.call("observe", space=s, id=n, request=q, delivery=dict(encoding="rgba"))
    assert base64.b64decode(r["rgba"]) == bytes([32, 17, 28, 255]) * 20
    errors = {}
    for name, bad in [
        ("truncated", qoi(1, 1, b"\xff\x01")),
        ("overrun", qoi(1, 1, b"\xfd")),
        ("bad_end", qoi(1, 1, b"\xc0")[:-1] + b"\xff"),
        ("huge", qoi(2**32-1, 2**32-1, b"\xc0")),
    ]:
        ident = add(c, s, root, name, bad)
        errors[name] = fail(c, "observe", space=s, id=ident, request=dict(width=1, height=1),
                            delivery=dict(encoding="rgba"))
        assert errors[name]["err"] == "PluginFailed" and SOURCE in errors[name]["message"]
    return errors


def prepare(home, root, report, blob, rgba):
    report["bootstrap"] = install_services(BIN / "cutrans-headless", home, PLUGINS,
                                           services=["gui", "mcp"])
    with Client(BIN / "cutrans-headless", home=home, mode="isolated") as c:
        assert providers(c) == []
        install(c, PLUGINS, "ct.media")
        install(c, root, SOURCE)
        report["invalidQoi"] = inspect_packets(c, root)
        c.call("env.create", environment=ENVIRONMENT)
        s = c.call("open", environment=ENVIRONMENT)["space"]
        n = add(c, s, root, "月升时分", blob)
        report["id"] = n
        r = c.call("observe", space=s, id=n, request=dict(width=W, height=H),
                   delivery=dict(encoding="rgba"))
        assert base64.b64decode(r["rgba"]) == rgba
        report["withoutEncoder"] = fail(c, "frame.get", space=s, frame=r["frame"])
        assert report["withoutEncoder"]["err"] == "MissingService"
        status = c.call("env.flush", space=s)
        assert status["revision"] == status["savedRevision"]
        report["revision"] = status["revision"]


def cases(c, s, n, rgba):
    tested = []
    for w, h, x, y, rw, rh in [
        (W, H, 19, 10, 81, 63), (503, 411, 31, 99, 211, 73),
        (157, 113, 156, 112, 1, 1), (1, 1, 0, 0, 1, 1),
        (64, 255, 13, 0, 28, 227), (5461, 3, 5095, 1, 366, 2),
    ]:
        q = dict(width=w, height=h)
        rect = dict(x=x, y=y, width=rw, height=rh)
        full = c.call("observe", space=s, id=n, request=q, delivery=dict(encoding="rgba"))
        assert base64.b64decode(full["rgba"]) == sample(rgba, w, h)
        png, _ = media(c, "frame.get", space=s, frame=full["frame"])
        assert pixels(png) == (w, h, sample(rgba, w, h))
        partial = c.call("observe", space=s, id=n, request={**q, "region": rect}, stats=True,
                         delivery=dict(encoding="rgba"))
        expected = sample(rgba, w, h, rect)
        assert base64.b64decode(partial["rgba"]) == expected
        assert partial["stats"]["samples"][-1]["bytes"] == len(expected)
        encoded, _ = media(c, "observe", space=s, id=n, request={**q, "region": rect})
        crop, _ = media(c, "frame.get", space=s, frame=full["frame"], delivery=dict(crop=rect))
        assert pixels(encoded) == pixels(crop) == (rw, rh, expected)
        resized = c.call("frame.get", space=s, frame=full["frame"],
                         delivery=dict(crop=rect, maxWidth=19, encoding="rgba"))
        preview, _ = media(c, "frame.get", space=s, frame=full["frame"],
                           delivery=dict(crop=rect, maxWidth=19))
        assert pixels(preview) == (resized["width"], resized["height"], base64.b64decode(resized["rgba"]))
        tested.append(dict(width=w, height=h, region=rect, regionBytes=len(expected),
                           sha256=sha(expected), fullEncodedBytes=len(png)))
    return tested


def run(home, root, report, rgba):
    with Client(BIN / "cutrans-headless", home=home, mode="isolated") as c:
        s = c.call("open", environment=ENVIRONMENT)["space"]
        n = report["id"]
        r = c.call("observe", space=s, id=n, request=dict(width=W, height=H),
                   delivery=dict(encoding="rgba"))
        key = dict(space=s, frame=r["frame"])
        assert providers(c) == []
        install(c, root, ENCODER)
        assert providers(c) == [ENCODER]
        png, cold = media(c, "frame.get", **key)
        assert pixels(png) == (W, H, rgba)
        (PROOF / "moon.png").write_bytes(png)
        warm = [media(c, "frame.get", **key)[1] for _ in range(7)]
        report["custom"] = dict(bytes=len(png), sha256=sha(png), frame=r["frame"],
                                providers=providers(c), firstMcpMs=cold, median7McpMs=statistics.median(warm))
        report["cases"] = cases(c, s, n, rgba)
        report["badServiceInput"] = fail(c, "service.call", service="encode.png",
                                         input=dict(width=1, height=1, rgba="0123"))
        report["export"] = c.call("env.export", space=s, path=str(root / "export"),
                                  includePackages=True)["packages"]
        assert set(report["export"]) == {SOURCE, "ct.media"}
        assert report["revision"] == c.call("env.status", space=s)["revision"]

def screenshot(home, root, report, stage, rgba, encoders):
    path = PROOF / (stage + ".png")
    ready = root / (stage + ".json")
    script = f"resize:1180x680;id:composition/{report['id']};id:tab/stage;targets:{ready};live:2"
    args = [BIN / "cutrans", "--studio", "--silent", "--environment", ENVIRONMENT,
            "--nanoui-snapshot=" + str(path), "--nanoui-script=" + script]
    with subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          encoding="utf-8", cwd=root) as proc:
        deadline = time.monotonic() + 20
        while not ready.exists() and proc.poll() is None and time.monotonic() < deadline:
            time.sleep(0.02)
        if not ready.exists():
            raise RuntimeError(proc.communicate(timeout=5))
        with Client(BIN / "cutrans-headless", home=home, mode="attach") as c:
            assert providers(c) == encoders
            s = next(i["space"] for i in c.call("env.list")["spaces"] if i["environment"] == ENVIRONMENT)
            window = c.call("view.list", space=s)["views"][0]
            view = dict(space=s, observer=window["observer"], viewId=window["viewId"])
            c.call("view.attach", **view)
            current = window["states"].get("desktop", {}).get("value", {})
            c.call("view.update", **view, generation=window["generation"],
                   states={"desktop": dict(type="ct.gui/desk", value=dict(current, aspect=1))})
            c.call("frame.watch", space=s, enabled=True)
            frame = None
            for _ in range(90):
                frames = c.call("frame.list", space=s)["frames"]
                frame = next((f for f in frames if f["desktop"] and f["id"] == report["id"]
                              and abs(f["width"] * 9 - f["height"] * 16) <= 32), None)
                if frame:
                    break
                time.sleep(0.012)
            assert frame, (frames, window)
            key = dict(space=s, frame=frame["frame"])
            raw = c.call("frame.get", **key, delivery=dict(encoding="rgba"))
            desk = base64.b64decode(raw["rgba"])
            w, h = raw["width"], raw["height"]
            assert desk == sample(rgba, w, h)
            result = dict(width=w, height=h, sha256=sha(desk), providers=encoders)
            if encoders:
                png, _ = media(c, "frame.get", **key)
                assert pixels(png) == (w, h, desk)
                result["encodedBytes"] = len(png)
            else:
                assert fail(c, "frame.get", **key)["err"] == "MissingService"
            c.call("frame.watch", space=s, enabled=False)
        out, err = proc.communicate(timeout=20)
        assert not proc.returncode, (out, err)
        status = json.loads(out.splitlines()[-1])
        assert status["revision"] == report["revision"] and status["id"] == report["id"]
        report[stage] = dict(result, screenshotSha256=sha(path.read_bytes()))
        print(stage, report[stage], flush=True)


def swap(home, report, rgba):
    with Client(BIN / "cutrans-headless", home=home, mode="isolated") as c:
        s = c.call("open", environment=ENVIRONMENT)["space"]
        r = c.call("observe", space=s, id=report["id"], request=dict(width=W, height=H),
                   delivery=dict(encoding="rgba"))
        key = dict(space=s, frame=r["frame"])
        custom, _ = media(c, "frame.get", **key)
        assert pixels(custom) == (W, H, rgba)
        install(c, PLUGINS, BASELINE)
        assert providers(c) == sorted([ENCODER, BASELINE])
        chosen, _ = media(c, "frame.get", **key)
        assert pixels(chosen) == (W, H, rgba)
        c.call("plugin.set", plugin=BASELINE, enabled=False)
        assert providers(c) == [ENCODER]
        assert media(c, "frame.get", **key)[0] == custom
        c.call("plugin.set", plugin=BASELINE, enabled=True)
        # The SDK sets per-process environment before the handshake.
        client = Client(BIN / "cutrans-headless", home=home, mode="isolated")
        client.env["CUTRANS_PROVIDERS"] = json.dumps({"encode.png":ENCODER})
        with client as other:
            assert providers(other) == [BASELINE, ENCODER]
            s2 = other.call("blank")["space"]
            n2 = add(other, s2, home.parent, "manual", fixture()[0])
            override, _ = media(other, "observe", space=s2, id=n2, request=dict(width=W, height=H))
            assert override == custom
            report["explicitProvider"] = dict(name=ENCODER, sha256=sha(override))
        c.call("uninstall", plugin=ENCODER)
        assert providers(c) == [BASELINE]
        official, _ = media(c, "frame.get", **key)
        assert pixels(official) == (W, H, rgba)
        assert chosen == official
        assert report["revision"] == c.call("env.status", space=s)["revision"]
        report["sameFrameSwap"] = dict(frame=r["frame"], customBytes=len(custom),
                                        officialBytes=len(official), officialSha256=sha(official),
                                        decodedRgbaSha256=sha(rgba))


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("验证依赖 assert，请关闭 Python 的优化模式。")
    report = {"release": RELEASE.name}
    os.environ.pop("CUTRANS_PROVIDERS", None)
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as directory:
        root = Path(directory).resolve()
        home = root / "config"
        os.environ.update(CUTRANS_HOME=str(home), CUTRANS_SCRATCH_DIR=str(root), TMPDIR=str(root))
        build(root)
        report["ctiSha256"] = {p.stem: sha(p.read_bytes()) for p in root.glob("*.cti")}
        blob, rgba = fixture()
        report["input"] = dict(qoiSha256=sha(blob), bytes=len(blob), rgbaSha256=sha(rgba),
                               width=W, height=H)
        prepare(home, root, report, blob, rgba)
        screenshot(home, root, report, "no_encoder", rgba, [])
        run(home, root, report, rgba)
        screenshot(home, root, report, "custom_encoder", rgba, [ENCODER])
        swap(home, report, rgba)
        screenshot(home, root, report, "official_encoder", rgba, [BASELINE])
        for key in ["sha256", "screenshotSha256"]:
            assert len({report[name][key] for name in ("no_encoder", "custom_encoder", "official_encoder")}) == 1
        (PROOF / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
        print(report["sameFrameSwap"], PROOF)
