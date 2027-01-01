"""Drive the real NanoUI stage and compare sampled previews with unflattened MCP pixels."""
import base64
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services
import disk
ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools"))
from freeze import app, binary, headless, release, save, sha, verify


SOURCE = """
#include "Cutrans.h"
CTV ct_render(CT *c, CTV v) {
    if (c->appearance(c)) return c->fail(c, "appearance leaked into projection");
    int w = c->number(c->get(c->request, "width"));
    int h = c->number(c->get(c->request, "height"));
    int alpha = c->number(c->get(v, "opacity"));
    void *out = NULL;
    CTV image = c->buffer(c, (size_t)w*h*4, &out);
    if (!image) return NULL;
    uint8_t *p = out;
    for (int y=0; y<h; y++) for (int x=0; x<w; x++) {
        *p++ = 240; *p++ = 80; *p++ = 70;
        *p++ = x<w/3 ? 0 : x<2*w/3 ? alpha : 255;
    }
    return image;
}
"""


def sample(png, work, targets, width):
    bmp = work / "pixels.bmp"
    subprocess.run(["sips", "-s", "format", "bmp", png, "--out", bmp],
                   check=True, stdout=subprocess.DEVNULL)
    data = bmp.read_bytes()
    w, h = struct.unpack_from("<ii", data, 18)
    depth = struct.unpack_from("<H", data, 28)[0] // 8
    assert data[:2] == b"BM" and depth in (3, 4)
    stride = (w * depth + 3) & ~3
    offset = struct.unpack_from("<I", data, 10)[0]
    scale = w / width
    play = targets["transport/play"]["rect"]
    aspect = targets["stage/aspect"]["rect"]
    left, right = play["x"], aspect["x"] + aspect["w"]
    y = int((play["y"] + aspect["y"]) * .5 * scale)

    def at(x, row=y):
        i = offset + stride * (h - row - 1 if h > 0 else row) + depth * int(x * scale)
        return tuple(data[i:i+3][::-1])

    x = left + .15 * (right - left)
    return dict(clear=at(x), neighbor=at(x + 12), half=at((left + right) / 2),
                opaque=at(left + .85 * (right - left)), chrome=at(8),
                top=at(x, int((aspect["y"] + aspect["h"] + 36) * scale)))


def check(tmp, proof, cli, gui, sdk, runtime=None):
    sys.path.insert(0, str(sdk))
    from client import Client
    home = tmp / "profile"
    env = dict(os.environ, HOME=str(tmp), CFFIXED_USER_HOME=str(tmp), TMPDIR=str(tmp) + "/",
               CUTRANS_HOME=str(home))
    env.pop("CUTRANS_RUNTIME", None)
    if runtime:
        env["CUTRANS_RUNTIME"] = str(runtime)
    label = "透明度"
    fixture = tmp / "lab.alpha"
    fixture.mkdir()
    (fixture / "plugin.json").write_text(json.dumps(dict(
        abi=49, name=fixture.name, title="透明度测试", requires=["ct.media"], projection="ct.image",
        schema=dict(type="object", fields=dict(opacity=dict(
            type="integer", min=0, max=255, default=128, title="不透明度"))))))
    (fixture / "plugin.c").write_text(SOURCE)

    prepare_services(cli, home, env=env)
    def client():
        c = Client(cli, home=home, mode="isolated")
        c.env = env
        return c

    def raw(c, space, ident):
        obs = c.call("observe", space=space, id=ident, request=dict(width=96, height=64),
                     delivery=dict(encoding="rgba"))
        return base64.b64decode(obs["rgba"])

    with client() as c:
        for src, args in [(sdk / "deps/ct.media", []), (fixture, ["--lib", sdk / "deps/ct.media"])]:
            out = tmp / (src.name + ".cti")
            subprocess.run([sys.executable, "-B", sdk / "pack.py", src, out, *args], cwd=tmp,
                           check=True, stdout=subprocess.DEVNULL)
            c.call("install", path=str(out))
        c.call("env.create", environment=label)
        space = c.call("open", environment=label)["space"]
        ident = c.call("create", space=space, plugin=fixture.name, values={})["id"]
        c.call("env.flush", space=space)
        before = raw(c, space, ident)
        assert before == b"".join(bytes((240, 80, 70, alpha)) * 32 for alpha in (0, 128, 255)) * 64
    folder = home / "Environments" / label
    saved = disk.stamp(folder)
    steps = {}

    def view(name, script, dark=False, blank=False):
        targets = tmp / (name + ".json")
        cmd = [gui, "--silent", f"--nanoui-snapshot={proof / (name + '.png')}",
               f"--nanoui-script={script};targets:{targets}"]
        if not blank:
            cmd += ["--studio", "--environment", label, "--id", str(ident)]
        if dark:
            cmd.append("--nanoui-dark")
        state = json.loads(subprocess.check_output(cmd, cwd=tmp, env=env, timeout=60))
        assert not state["message"] and state["zone"] == "space", state
        assert state["revision"] == (0 if blank else 1), state
        steps[name] = state["windowBackdrops"]
        return {t["id"]: t for t in json.loads(targets.read_bytes())}

    pixels = {}
    for theme in ("light", "dark"):
        dark = theme == "dark"
        modal = f"click:＋  空白空间;id:composition/new;snap:{proof / (theme + '-picker.png')};key:escape"
        empty = view(theme + "-blank", modal, dark, True)
        assert "stage/backdrop" not in empty and "plugin/lab.alpha" not in empty
        modes = ("gray", "checks", "black", "white")
        script = "resize:1180x740;live:0.4;"
        for mode in modes[:-1]:
            script += f"snap:{proof / (theme + '-' + mode + '.png')};id:stage/backdrop;wait:0.1;"
        targets = view(theme + "-white", script, dark)
        assert steps[theme + "-white"] == ["white"]
        assert targets["stage/backdrop"]["available"]
        for mode in modes:
            name = theme + "-" + mode
            pixels[name] = sample(proof / (name + ".png"), tmp, targets, 1180)
        narrow = theme + "-narrow"
        compact = view(narrow, "resize:840x600;id:stage/aspect;live:0.4;id:stage/backdrop;wait:0.1", dark)
        assert compact["stage/backdrop"]["available"] and steps[narrow] == ["checks"]
        pixels[narrow] = sample(proof / (narrow + ".png"), tmp, compact, 840)
    view("dual", "live:0.4;id:stage/backdrop;id:studio/newWindow")
    assert steps["dual"] == ["checks", "gray"], steps
    assert disk.stamp(folder) == saved
    with client() as c:
        assert raw(c, c.call("open", environment=label)["space"], ident) == before
    assert pixels["light-gray"]["chrome"] != pixels["dark-gray"]["chrome"], pixels
    for mode in (*modes, "narrow"):
        p = pixels["light-" + mode]
        q = pixels["dark-" + mode]
        for key in ("clear", "neighbor", "half", "opaque"):
            assert p[key] == q[key], (mode, key, p, q)
        assert p["opaque"] == (240, 80, 70), p
        if mode == "narrow":
            assert p["top"] != q["top"], (p, q)  # Letterbox belongs to the window, outside the matte.
        if mode in ("checks", "narrow"):
            assert abs(p["clear"][0] - p["neighbor"][0]) >= 40, p
        else:
            expected = {"gray": 128, "black": 0, "white": 255}[mode]
            assert max(abs(x - expected) for x in p["clear"]) <= 2, p
    assert pixels["light-white"]["half"][1] > pixels["light-black"]["half"][1] + 90
    save(proof / "appearance35.json", dict(binary=sha(gui), mcpRGBA=hashlib.sha256(before).hexdigest(),
                                          windows=steps, samples=pixels, cutUnchanged=True))
    print("PASS GUI themes, narrow window, independent backdrops, MCP RGBA and unchanged CUT")


if __name__ == "__main__":
    verify()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        check(Path(tmp), Path(os.environ["CUTRANS_PROOF_DIR"]), release / app / headless,
              release / app / binary, release / "SDK")
