"""Build two independent packages and check them against the signed Cutrans 0.46 release."""
import base64
import ctypes
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

HERE = Path(__file__).resolve().parent
RELEASE = Path(sys.argv[1] if len(sys.argv) > 1 else "out/releases/Cutrans 0.46 · 构建 109").resolve()
SDK = RELEASE / "SDK"
BIN = RELEASE / "Cutrans 0.46.app/Contents/MacOS"
HOST, DESKTOP = BIN / "cutrans-headless", BIN / "cutrans"
SCRATCH = Path(os.environ["CUTRANS_SCRATCH_DIR"]).resolve()
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"]).resolve()
MARGIN, PIN, ORIGINAL = "tideline.margin", "tideline.pin", "ct.ui.canvas"
EDITOR, NAME = PIN + "/mark", "落点测试"
RED = bytes.fromhex("ff632dff")
sys.path.insert(0, str(SDK))
from client import Client, install_services, ToolError


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build(tmp):
    packages = {}
    for plugin in [PIN, MARGIN]:
        dest = tmp / (plugin + ".cti")
        subprocess.run([sys.executable, "-B", SDK / "pack.py", HERE / plugin, dest],
                       cwd=tmp, check=True, timeout=180)
        packages[plugin] = digest(dest)
    return packages


def expect_services(c, selected):
    canvas = c.call("service.list", service="canvas")["providers"]
    gui = c.call("service.list", service="gui")["providers"]
    assert [p["name"] for p in canvas if p["selected"]] == [selected], canvas
    assert [p["name"] for p in gui if p["selected"] and p["available"]] == ["ct.gui"], gui
    return {"canvas": canvas, "gui": gui}


def geometry(c):
    trials = []
    for w, h, a in [(1000, 500, 1), (230.5, 89, 16 / 9), (73, 169, 9 / 16), (1, 1, 1)]:
        args = dict(width=w, height=h, aspect=a)
        box = c.call("service.call", service="canvas", input=args)["value"]
        scale = 0.84 * min(w / a, h)
        expected = dict(x=(w-a*scale)/4, y=(h-scale)/5, width=a*scale, height=scale)
        assert all(math.isclose(box[k], v, abs_tol=1e-8) for k, v in expected.items()), box
        assert 0 < box["x"] < w-box["width"] and 0 < box["y"] < h-box["height"]
        trials.append(dict(input=args, output=box))
    for bad in [0, -1, "1", True]:
        try:
            c.call("service.call", service="canvas", input=dict(width=10, height=5, aspect=bad))
        except ToolError:
            continue
        raise AssertionError(bad)
    return trials


def check_saved(c, space):
    c.call("env.flush", space=space)
    state = c.call("env.status", space=space)
    assert not state["pending"] and not state["error"] and state["revision"] == state["savedRevision"], state
    return state["revision"]


def baseline(c, tmp, tag, space, number):
    dest = tmp / tag
    revision = check_saved(c, space)
    c.call("env.export", space=space, path=str(dest), includePackages=True)
    packages = sorted(p.name for p in (dest / "Packages").iterdir())
    assert packages == [PIN], packages
    env = next((dest / "Environments").iterdir())
    manifest = env / "environment.json"
    assert list(json.loads(manifest.read_bytes())["plugins"]) == [PIN]
    pixels = c.call("observe", space=space, id=number, request=dict(width=389, height=251),
                    delivery=dict(encoding="rgba"))["rgba"]
    return dict(packages=packages, revision=revision, manifest=digest(manifest),
                cut=digest(env / "Compositions" / f"{number}.cut"),
                rgba=hashlib.sha256(base64.b64decode(pixels)).hexdigest())


def switch(tmp, home, report):
    installed = install_services(HOST, home, RELEASE / "Plugins", services=["gui", "mcp"])
    report["initialPackages"] = installed
    with Client(HOST, home=home, mode="isolated") as c:
        report["default"] = expect_services(c, ORIGINAL)
        c.call("install", path=str(tmp / (PIN + ".cti")))
        c.call("env.create", environment=NAME)
        space = c.call("open", environment=NAME)["space"]
        number = c.call("create", space=space, plugin=PIN)["id"]
        report["before"] = baseline(c, tmp, "before", space, number)
        c.call("install", path=str(tmp / (MARGIN + ".cti")))
        report["both"] = expect_services(c, ORIGINAL)
        c.call("plugin.set", plugin=ORIGINAL, enabled=False)
        report["replacement"] = expect_services(c, MARGIN)
        report["uninstalled"] = c.call("uninstall", plugin=ORIGINAL)
        assert ORIGINAL not in {p["name"] for p in c.call("library")["packages"]}
    with Client(HOST, home=home, mode="isolated") as c:
        report["reopened"] = expect_services(c, MARGIN)
        assert len(report["reopened"]["canvas"]) == 1
        assert ORIGINAL not in {p["name"] for p in c.call("library")["packages"]}
        report["serviceCalls"] = geometry(c)
        space = c.call("open", environment=NAME)["space"]
        report["after"] = baseline(c, tmp, "after", space, number)
        assert report["before"] == report["after"], report
        return number


def window_command(size, dark, actions, image):
    command = [DESKTOP, "--studio", "--silent", "--environment", NAME,
               f"--nanoui-snapshot={image}", f"--nanoui-script=resize:{size};{actions}"]
    if dark:
        command.append("--nanoui-dark")
    return command


def window(tmp, size, dark, actions, image):
    command = window_command(size, dark, actions, image)
    result = subprocess.run(command, cwd=tmp, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0 and image.is_file(), (actions, result.stdout[-900:], result.stderr[-1200:])


def contains(rect, x, y):
    return rect["x"] <= x < rect["x"] + rect["w"] and rect["y"] <= y < rect["y"] + rect["h"]


def pixel(target, fx, fy):
    p, s = target["pixels"], target["deviceScale"]
    x = round((p["x"] + fx * p["w"]) / s)
    y = round((p["y"] + fy * p["h"]) / s)
    assert contains(target["visiblePixels"], x*s, y*s)
    assert not any(contains(r, x*s, y*s) for r in target["occludedPixels"])
    return (x, y)


def locate(path, target_id):
    targets = json.loads(path.read_bytes())
    table = {r["id"]: r for r in targets}
    assert target_id in table and "bounds/" + target_id in table, list(table)
    t, b = table[target_id], table["bounds/" + target_id]
    assert t["role"] == "image" and t["action"] == "editSurface", t
    p, box = t["pixels"], b["pixels"]
    assert 0 < p["w"] < box["w"] and 0 < p["h"] < box["h"], (p, box)
    assert abs(p["x"]-box["x"]-(box["w"]-p["w"])/4) <= 1, (p, box)
    assert abs(p["y"]-box["y"]-(box["h"]-p["h"])/5) <= 1, (p, box)
    assert abs(max(p["w"]/box["w"], p["h"]/box["h"])-0.84) <= 2/min(box["w"], box["h"])
    return t, b


def marker(c, address, w, h, values, editor):
    response = c.call("observe", **address, request=dict(width=w, height=h),
                      delivery=dict(encoding="rgba"), **({"editor": EDITOR} if editor else {}))
    image = base64.b64decode(response["rgba"])
    assert len(image) == w*h*4
    offset = image.find(RED)
    assert offset >= 0 and offset % 4 == 0 and image.rfind(RED) == offset
    xy = [offset // 4 % w, offset // 4 // w]
    assert xy == [int(values["x"]*w), int(values["y"]*h)], (values, xy)
    i = ((xy[1]+8) * w + xy[0]) * 4
    assert (image[i:i+4] == bytes.fromhex("65ddc5ff")) == editor
    return dict(mark=xy, digest=hashlib.sha256(image).hexdigest())


def read_screenshot(image, clicked, scale):
    # Ask macOS to read the PNG. NSBitmapImageRep returns unscaled pixel coordinates.
    ctypes.CDLL("/System/Library/Frameworks/AppKit.framework/AppKit")
    objc = ctypes.CDLL("/usr/lib/libobjc.A.dylib")
    ptr, integer = ctypes.c_void_p, ctypes.c_long
    objc.objc_getClass.restype = objc.sel_registerName.restype = ptr

    def send(receiver, selector, result=ptr, *args):
        signature = ctypes.CFUNCTYPE(result, ptr, ptr, *(type(a) for a in args))
        fn = signature(("objc_msgSend", objc))
        return fn(receiver, objc.sel_registerName(selector.encode()), *args)

    pool = send(objc.objc_getClass(b"NSAutoreleasePool"), "new")
    x, y = [round(p * scale) for p in clicked]
    samples = []
    try:
        name = send(objc.objc_getClass(b"NSString"), "stringWithUTF8String:", ptr,
                    ctypes.c_char_p(os.fsencode(image)))
        data = send(objc.objc_getClass(b"NSData"), "dataWithContentsOfFile:", ptr, ptr(name))
        bitmap = send(objc.objc_getClass(b"NSBitmapImageRep"), "imageRepWithData:", ptr, ptr(data))
        assert bitmap and send(bitmap, "bitsPerSample", integer) == 8
        size = (send(bitmap, "pixelsWide", integer), send(bitmap, "pixelsHigh", integer))
        rgba = (ctypes.c_ulong * 8)()
        for i in range(x-2, x+3):
            for j in range(y-2, y+3):
                assert 0 <= i < size[0] and 0 <= j < size[1]
                send(bitmap, "getPixel:atX:y:", None, ctypes.cast(rgba, ptr), integer(i), integer(j))
                samples.append((i, j, rgba[:3]))
    finally:
        send(pool, "drain", None)
    red = min(samples, key=lambda p: sum((p[2][i]-RED[i])**2 for i in range(3)))
    assert max(abs(red[2][i]-RED[i]) for i in range(3)) < 12, samples
    return dict(size=size, marker=red[:2], rgb=red[2], sha256=digest(image), name=image.name)


def test_window(tmp, home, number, size, dark, stage, fraction):
    name = ("stage" if stage else "inline") + "-" + size
    image = tmp / (name + ".png")
    probe, final = tmp / "probe.json", tmp / "final.json"
    target_id = "image/stage" if stage else f"surface/{number}/{number}/{EDITOR}/root.0"
    route = f"id:composition/{number};id:tab/inspector;"
    if stage:
        route += f"id:canvas/{EDITOR};"
    route += "live:0.24;"
    window(tmp, size, dark, route + f"targets:{probe}", tmp / "probe.png")
    t, b = locate(probe, target_id)
    p, scale = t["pixels"], t["deviceScale"]
    w, h = p["w"], p["h"]
    x, y = pixel(t, *fraction)
    off_x, off_y = pixel(b, 0.958, 0.53)
    assert not contains(p, off_x*scale, off_y*scale)
    expected = [x*scale-p["x"], y*scale-p["y"]]
    print(name, "target", p, "click", x, y, "expected", expected, flush=True)
    actions = route + f"targets:{final};at:{off_x},{off_y};at:{x},{y};live:0.20;"
    undo = tmp / ("undo.png" if dark else "undo-light.png")
    if stage:
        actions += f"id:studio/undo;live:0.16;snap:{undo};id:studio/redo;live:0.18;"
    actions += f"at:{off_x},{off_y};live:0.12"
    with Client(HOST, home=home, mode="isolated") as c:
        space = c.call("open", environment=NAME)["space"]
        start = c.call("read", space=space, id=number)
    window(tmp, size, dark, actions, image)
    current, bounds = locate(final, target_id)
    assert current["pixels"] == p and current["deviceScale"] == scale and bounds["pixels"] == b["pixels"]
    with Client(HOST, home=home, mode="isolated") as c:
        expect_services(c, MARGIN)
        space = c.call("open", environment=NAME)["space"]
        address = dict(space=space, id=number)
        read = c.call("read", **address)
        revision = check_saved(c, space)
        assert read["revision"] == revision == start["revision"] + (3 if stage else 1), (start, read)
        values = read["value"]
        errors = [values["x"]*w-expected[0], values["y"]*h-expected[1]]
        assert max(abs(v) for v in errors) <= 0.01, (values, errors)
        shot = read_screenshot(image, (x, y), scale)
        projection = marker(c, address, w, h, values, False)
        editor = marker(c, address, w, h, values, True)
        assert projection["mark"] == editor["mark"]
        assert max(abs(shot["marker"][i] - p[k] - editor["mark"][i])
                   for i, k in enumerate("xy")) <= 1, (editor, shot)
        record = dict(surface=target_id, theme="dark" if dark else "light", size=size,
                      container=b["pixels"], visible=t["visiblePixels"], occluded=t["occludedPixels"],
                      pixels=p, scale=scale, windowPoint=[x, y], marginPoint=[off_x, off_y],
                      expectedImagePixel=expected, values=values, errorPixels=errors,
                      revisionBefore=start["revision"], revisionAfter=revision,
                      screenshot=shot, projection=projection, editor=editor)
        if stage:
            old = start["value"]
            prior = ((p["x"]+old["x"]*w)/scale, (p["y"]+old["y"]*h)/scale)
            record["undo"] = read_screenshot(undo, prior, scale)
        return record


def test_pointer(home, number):
    with Client(HOST, home=home, mode="isolated") as c:
        s = c.call("open", environment=NAME)["space"]
        address = dict(space=s, id=number)
        original = c.call("read", **address)
        frame = c.call("observe", **address, editor=EDITOR, request=dict(width=712, height=384),
                       delivery=dict(crop=dict(x=43, y=31, width=444, height=254), maxWidth=222,
                                     encoding="rgba"))
        point = c.call("frame.point", space=s, frame=frame["frame"], x=110, y=44)
        assert [point["x"], point["y"]] == [264, 120], point
        source = c.call("frame.get", space=s, frame=frame["frame"], delivery=dict(encoding="rgba"))
        rgba = base64.b64decode(source["rgba"])
        thumb = base64.b64decode(frame["rgba"])
        assert len(thumb) == 222*127*4 and len(rgba) == 712*384*4
        for row in range(127):
            offset = ((32+2*row)*712 + 44)*4
            pixels = rgba[offset:offset+444*4]
            for channel in range(4):
                assert pixels[channel::8] == thumb[row*222*4+channel:(row+1)*222*4:4]
        stroke = dict(space=s, observation=frame["observation"], x=point["x"], y=point["y"])
        c.call("pointer", **stroke, phase="down")
        assert c.call("read", **address)["value"] == original["value"]
        c.call("pointer", **stroke, phase="up")
        values = c.call("read", **address)["value"]
        assert values == dict(x=264/712, y=120/384)
        result = marker(c, address, 712, 384, values, False)
        c.call("undo", space=s)
        assert c.call("read", **address)["value"] == original["value"]
        return dict(point=point, checkedPixels=222*127, original=original["value"], clicked=values, projection=result,
                    revisionAfterUndo=check_saved(c, s))


def watch_stage(tmp, home, number):
    ready, shot = tmp / "ready.json", tmp / "attached.png"
    actions = (f"id:composition/{number};id:tab/inspector;id:canvas/{EDITOR};"
               f"live:0.20;targets:{ready};live:3.0")
    cmd = window_command("960x760", False, actions, shot)
    with subprocess.Popen(cmd, cwd=tmp, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        try:
            deadline = time.monotonic() + 30
            while not ready.exists() and proc.poll() is None and time.monotonic() < deadline:
                time.sleep(0.02)
            assert ready.exists(), "桌面没有写出画面目标"
            with Client(HOST, home=home, mode="attach") as c:
                expect_services(c, MARGIN)
                s, = [e["space"] for e in c.call("env.list")["spaces"] if e["environment"] == NAME]
                stage, = [v for v in c.call("view.list", space=s)["views"]
                          if v["viewId"] == "stage" and v["id"] == number]
                key = dict(space=s, observer=stage["observer"], viewId=stage["viewId"])
                c.call("view.attach", **key)
                c.call("frame.watch", space=s, enabled=True)
                try:
                    c.call("view.update", **key, position={"t":0.125})
                    deadline = time.monotonic() + 2
                    while time.monotonic() < deadline:
                        hits = [f for f in c.call("frame.list", space=s)["frames"]
                                if f["desktop"] and f["id"] == number and f["observer"] == key["observer"]
                                and f["viewId"] == key["viewId"] and f.get("editor") == EDITOR
                                and f["request"].get("position") == {"t":0.125} and "t" not in f["request"]]
                        if hits:
                            break
                        time.sleep(0.025)
                    assert hits, (key, c.call("frame.list", space=s))
                    desktop = c.call("frame.get", space=s, frame=hits[0]["frame"],
                                     delivery=dict(encoding="rgba"))
                    request = dict(width=desktop["sourceWidth"], height=desktop["sourceHeight"])
                    observed = c.call("observe", **key, id=number, editor=EDITOR,
                                      request=request, delivery=dict(encoding="rgba"))
                    assert desktop["rgba"] == observed["rgba"]
                    return dict(frame=hits[0], sha256=hashlib.sha256(base64.b64decode(desktop["rgba"])).hexdigest(),
                                request=request, matchedEditor=EDITOR, revision=check_saved(c, s))
                finally:
                    c.call("frame.watch", space=s, enabled=False)
                    c.call("view.detach", **key)
        finally:
            try:
                out, err = proc.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.communicate()
                raise
            assert proc.returncode == 0 and shot.is_file(), (out[-500:], err[-700:])


def verify(tmp):
    home = tmp / "profile"
    os.environ.update(HOME=str(tmp), TMPDIR=str(tmp), CUTRANS_HOME=str(home),
                      CUTRANS_SCRATCH_DIR=str(tmp), ZIG_LOCAL_CACHE_DIR=str(tmp / "zc"),
                      ZIG_GLOBAL_CACHE_DIR=str(tmp / "zg"))
    for key in ["CUTRANS_PROVIDERS", "CUTRANS_RUNTIME"]:
        os.environ.pop(key, None)
    report = dict(scenarios=[5], sdk=digest(RELEASE / "Cutrans-SDK-0.46.zip"),
                  desktop=digest(DESKTOP), host=digest(HOST), packages=build(tmp))
    number = switch(tmp, home, report)
    report["windows"] = [
        test_window(tmp, home, number, "1150x810", False, False, (0.712, 0.263)),
        test_window(tmp, home, number, "680x680", True, True, (0.228, 0.748)),
        test_window(tmp, home, number, "680x680", True, False, (0.869, 0.418)),
        test_window(tmp, home, number, "1150x810", False, True, (0.098, 0.825))]
    report["pointer"] = test_pointer(home, number)
    report["attached"] = watch_stage(tmp, home, number)
    for row in report["windows"]:
        for key in ["screenshot", "undo"]:
            if key in row:
                shutil.copyfile(tmp / row[key]["name"], PROOF / row[key]["name"])
    report["ok"] = True
    (PROOF / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    print("验证完成", PROOF / "report.json")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("需启用 Python 断言")
    with TemporaryDirectory(prefix="c", dir=SCRATCH) as work:
        verify(Path(work))
