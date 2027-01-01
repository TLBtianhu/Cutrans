"""Build only with a released SDK. Exercise its signed desktop through public APIs."""
import base64
import hashlib
import json
import math
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
BUNDLE = Path(sys.argv[1]).resolve()
SDK = BUNDLE / "SDK"
BIN = BUNDLE / "Cutrans 0.49.app/Contents/MacOS"
GUI = BIN / "cutrans"
MCP = BIN / "cutrans-headless"
sys.path.insert(0, str(SDK))
from client import Client, install_services

PACKAGE = "prism.workbench"
EDITOR = "demo.dial/main"
SCENE = "雾港 · 双灯校准"
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"])


def build(work):
    packages = []
    for src in (SDK / "example/demo.scale", SDK / "example/demo.dial", HERE / PACKAGE):
        path = work / f"{src.name}.cti"
        args = [sys.executable, "-B", SDK / "pack.py", src, path]
        if src.name == "demo.dial":
            args.extend(["--lib", SDK / "example/demo.scale"])
        subprocess.run(args, cwd=work, check=True, timeout=120)
        packages.append(path)
    return packages


def install(work):
    home = work / "home"
    os.environ["CUTRANS_HOME"] = str(home)
    packages = build(work)
    installed = install_services(MCP, home, BUNDLE / "Plugins", services=["mcp"])
    with Client(MCP, mode="isolated") as c:
        for path in packages:
            c.call("install", path=str(path))
        found = c.call("service.list")["services"]
        for service in ("gui", "schema", "canvas"):
            assert [row["name"] for row in found if row["service"] == service] == [PACKAGE], found
        print("Services", installed, found, flush=True)
        c.call("env.create", environment=SCENE)
        space = c.call("open", environment=SCENE)["space"]
        lamps = [c.call("create", space=space, plugin="demo.dial", title=title,
                        values={"amount": amount})["id"]
                 for title, amount in [("前景 · 引航灯", .37), ("远景 · 防波堤", .72)]]
        saved = c.call("env.flush", space=space)
        assert saved["revision"] == saved["savedRevision"]
    return lamps


def command(size, dark, lamp, tab, script, end):
    steps = [f"resize:{size}", f"id:composition/{lamp}", f"id:tab/{tab}", "live:0.30"]
    steps.extend(script)
    return [GUI, "--studio", "--silent", "--environment", SCENE,
            *(["--nanoui-dark"] if dark else []),
            f"--nanoui-snapshot={end}", "--nanoui-script=" + ";".join(steps)]


def read_targets(path):
    rows = json.loads(path.read_text())
    return {row["id"]: row for row in rows}


def rect(row):
    r = row["rect"]
    return r["x"], r["y"], r["w"], r["h"]


def measure(work, size, lamp, tab, dark):
    path = work / "targets.json"
    snapshot = work / "probe.png"
    steps = [f"targets:{path}"]
    if tab == "inspector":
        centered = work / "centered.json"
        steps.extend(["id:action/set", "live:0.1", f"targets:{centered}", "id:inspector/undo"])
    args = command(size, dark, lamp, tab, steps, snapshot)
    result = subprocess.run(args, capture_output=True, text=True, timeout=30)
    if result.returncode:
        raise RuntimeError(result.stdout[-1500:] + result.stderr[-1500:])
    targets = read_targets(path)

    key = "image/stage" if tab == "stage" else next(k for k in targets if k.startswith("surface/"))

    box = rect(targets[key])
    parent = rect(targets["bounds/" + key])
    assert targets[key]["label"] == EDITOR and targets[key]["available"]
    assert targets["tab/inspector"]["label"] == "校准"
    assert ("tab/tasks" in targets) == (int(size.split("x")[0]) >= 900)
    if tab == "inspector":
        control = read_targets(centered)["field/amount"]
        assert float(control["value"]) == .5, control
        button = rect(targets["canvas/" + EDITOR])
        assert box[0] + box[2] <= button[0], (box, button)

    with snapshot.open("rb") as f:
        f.seek(16)
        image_size = struct.unpack(">II", f.read(8))
    width, height = (int(v) for v in size.split("x"))
    scale = image_size[0] / width
    assert image_size[1] == height * scale and scale in (1, 2), (image_size, size)
    return key, box, parent, scale


def wait_for(path, proc):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if path.exists() and path.stat().st_size > 0:
            return
        if proc.poll() is not None:
            out, err = proc.communicate()
            raise RuntimeError(out[-1500:] + err[-1500:])
        time.sleep(.025)
    raise TimeoutError(path)


def open_lamp(c, lamp):
    space = next(s["space"] for s in c.call("env.list")["spaces"] if s["environment"] == SCENE)
    return dict(space=space, id=lamp)


def observation(c, item, width, height):
    result = c.call("observe", **item, editor=EDITOR, request={"width": width, "height": height},
                    delivery={"encoding": "rgba"})
    assert result["pointer"] and (result["width"], result["height"]) == (width, height)
    return result["observation"], base64.b64decode(result["rgba"])


def compare(path, px, rgba):
    x, y, w, h = px
    # Decode the macOS window PNG to an uncompressed bitmap; signed height sets row order.
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        bmp = Path(tmp) / "screen.bmp"
        subprocess.run(["/usr/bin/sips", "-s", "format", "bmp", path, "--out", bmp],
                       stdout=subprocess.DEVNULL, check=True, timeout=15)
        data = bmp.read_bytes()
    offset, = struct.unpack_from("<I", data, 10)
    width, height, planes, bits, fmt = struct.unpack_from("<iiHHI", data, 18)
    assert bits in (24, 32) and fmt in (0, 3) and abs(height) >= y+h, (width, height, bits, fmt)
    step = bits // 8
    stride = (width * step + 3) & ~3
    actual = bytearray(w * h * 3)
    expected = bytearray(w * h * 3)
    for channel in range(3):
        expected[channel::3] = rgba[channel::4]
    for row in range(h):
        pos = offset + (height - 1 - y - row if height > 0 else y + row) * stride + x * step
        for channel in range(3):
            actual[row*w*3+channel:(row+1)*w*3:3] = data[pos+2-channel:pos+w*step:step]
    # Check the immediately adjacent margin as well as the entire image.
    assert x > 0 and y > 0 and x+w < width and y+h < abs(height)
    for col, row in [(x-1, y+h//2), (x+w, y+h//2), (x+w//2, y-1), (x+w//2, y+h)]:
        pos = offset + (height - 1 - row if height > 0 else row) * stride + col * step
        assert data[pos:pos+3][::-1] not in (bytes((22,188,153)), bytes((255,216,99)), bytes((33,42,58)))
    if actual != expected:
        from collections import Counter
        mismatch = [i for i in range(w*h) if actual[i*3:i*3+3] != expected[i*3:i*3+3]]
        columns = Counter(i % w for i in mismatch)
        rows = Counter(i // w for i in mismatch)
        samples = Counter((actual[i*3:i*3+3].hex(), expected[i*3:i*3+3].hex()) for i in mismatch)
        (PROOF / "mismatch.png").write_bytes(path.read_bytes())
        raise AssertionError((px, len(mismatch), columns.most_common(5), rows.most_common(5), samples.most_common(5)))
    return dict(guiRGB=hashlib.sha256(actual).hexdigest(),
                mcpRGB=hashlib.sha256(expected).hexdigest(), pixels=w*h)


def check(work, lamps, size, dark, tab, target):
    lamp = lamps[1] if tab == "inspector" else lamps[0]
    key, box, parent, scale = measure(work, size, lamp, tab, dark)
    x, y, w, h = box
    bx, by, bw, bh = parent
    # Only geometry is in points. Gesture coordinates use the snapped device pixels.
    assert abs((x - bx) - (bw - w) * .24) * scale < 1, (box, parent)
    assert abs((y - by) - (bh - h) * .22) * scale < 1, (box, parent)
    assert min(abs(w - .9 * bw), abs(h - .84 * bh)) * scale <= .51
    px = [round(p * scale) for p in box]
    start, finish, mid = round(x + w * .45), round(x + w * target), round(y + h / 2)
    left, top = round((bx + x) / 2), round((by + y) / 2)
    expected = (finish * scale - px[0]) / px[2]
    name = f"{tab}-{size}-{'dark' if dark else 'light'}"
    before, after = work / "before.png", PROOF / f"{name}.png"
    gate, done = work / "start.json", work / "done.json"
    for path in (gate, done):
        path.unlink(missing_ok=True)
    script = [f"snap:{before}", f"targets:{gate}", "live:1.25",
              f"at:{left},{mid}", f"at:{finish},{top}",
              f"down:{start},{mid}", f"move:{finish},{mid}", "key:escape", "up",
              f"down:{start},{mid}", f"move:{finish},{mid}", f"move:{left},{mid}", "up",
              "live:0.3", f"snap:{after}", f"targets:{done}", "live:1.5"]
    args = command(size, dark, lamp, tab, script, work / "final.png")
    proc = subprocess.Popen(args, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        wait_for(gate, proc)
        with Client(MCP, mode="attach") as c:
            item = open_lamp(c, lamp)
            peer = dict(space=item["space"], id=next(i for i in lamps if i != lamp))
            frame = c.call("service.call", service="canvas",
                           input=dict(width=bw, height=bh, aspect=bw/bh))["value"]
            declared = [bx+frame["x"], by+frame["y"], frame["width"], frame["height"]]
            snapped = [math.floor(point * scale + .5) / scale for point in declared]
            assert tuple(snapped) == box, (declared, snapped, box)
            initial = c.call("read", **item, path="/amount")
            peer_value = c.call("read", **peer, path="/amount")["value"]
            assert rect(read_targets(gate)[key]) == box
            _, image = observation(c, item, *px[2:])
            before_image = compare(before, px, image)
            wait_for(done, proc)
            assert rect(read_targets(done)[key]) == box
            changed = c.call("read", **item, path="/amount")
            print("Edit", initial, changed, "expected", expected, flush=True)
            assert changed["revision"] == initial["revision"] + 1
            assert changed["value"] == expected
            _, image = observation(c, item, *px[2:])
            after_image = compare(after, px, image)
            assert before_image["mcpRGB"] != after_image["mcpRGB"]
            # Undo GUI's action, replay the same stroke using MCP image pixels,
            # then verify that the same single edit has been saved.
            c.call("undo", space=item["space"])
            assert c.call("read", **item, path="/amount")["value"] == initial["value"]
            token, _ = observation(c, item, *px[2:])
            for phase, point in [("down", start), ("drag", finish), ("up", left)]:
                c.call("pointer", space=item["space"], observation=token, phase=phase,
                       x=point * scale - px[0], y=mid * scale - px[1])
            mcp_value = c.call("read", **item, path="/amount")["value"]
            assert mcp_value == changed["value"]
            assert c.call("read", **peer, path="/amount")["value"] == peer_value
            saved = c.call("env.flush", space=item["space"])
            assert saved["revision"] == saved["savedRevision"]
        out, err = proc.communicate(timeout=10)
        if proc.returncode:
            raise RuntimeError(out[-1500:] + err[-1500:])
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=10)
    with Client(MCP, mode="isolated") as c:
        space = c.call("open", environment=SCENE)["space"]
        reopened = c.call("observe", space=space, id=lamp)["value"]["fraction"]
        assert reopened == mcp_value
    return dict(test=name, target=key, scale=scale, bounds=parent, declared=declared, rect=box, pixels=px,
                guiPoint=[finish, mid], mcpPoint=[finish*scale-px[0], mid*scale-px[1]],
                before=initial, after=changed, expected=expected, gui=changed["value"], mcp=mcp_value,
                reopened=reopened, beforeRGB=before_image, afterRGB=after_image,
                screenshot=after.name)


def main():
    if not __debug__:
        raise RuntimeError("Do not run this test with Python optimization enabled")
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        work = Path(tmp)
        lamps = install(work)
        reports = []
        for size, dark, tab, target in [
            ("1103x761", False, "inspector", .64),
            ("1103x761", False, "stage", .79),
            ("787x589", True, "inspector", .22),
            ("787x589", True, "stage", .16),
        ]:
            reports.append(check(work, lamps, size, dark, tab, target))
        (PROOF / "prism.json").write_text(json.dumps(reports, ensure_ascii=False, indent=2) + "\n")
        print("Passed", PROOF / "prism.json")


if __name__ == "__main__":
    main()
