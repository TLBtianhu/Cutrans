"""Exercise the same work through NanoUI in light, dark and compact layouts.

Run under tools/dev_task.py. By default use the current signed release.
Pass --desktop for a local build and --reference for the previous GUI.
"""
import argparse
import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import disk
from desktop.geometry import surface
from delivery.signal_av import assets, pcm
from freeze import app, binary, compiler, digest, headless, release, save, sha

LABEL = "镜头与声音"


def stage_pixels(png, rect):
    """Compare the actual image pixels inside the visible NanoUI target."""
    x, y, w, h = (rect[k] for k in ("x", "y", "w", "h"))
    raw = subprocess.check_output(["ffmpeg", "-nostdin", "-v", "error", "-i", png,
                                   "-vf", f"crop={w}:{h}:{x}:{y}", "-frames:v", "1",
                                   "-pix_fmt", "rgba", "-f", "rawvideo", "pipe:1"], timeout=12)
    assert len(raw) == 4 * w * h and len(set(raw)) > 8
    return digest(raw)


def exercise(base, gui, reference, work, proof):
    sys.path.insert(0, str(base / "SDK"))
    from client import Client, install_services

    home = work / "profile"
    env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/",
               CUTRANS_HOME=str(home), CUTRANS_PROVIDERS="{}")
    env.pop("CUTRANS_RUNTIME", None)
    cli = gui.with_name(headless.name)
    if gui != base / app / binary:
        env["CUTRANS_RUNTIME"] = str(base / "Runtime" / compiler)
    packages = base / "Plugins"
    install_services(cli, home, packages, env=env)

    def client():
        c = Client(cli, home=home, mode="isolated")
        c.env = env
        return c

    with client() as c:
        for name in ("ct.timeline", "ct.media", "ct.curve", "ct.decode", "ct.edit", "ct.edit.editor",
                     "ct.processor", "ct.sound", "ct.fx.equalizer", "ct.fx.equalizer.editor"):
            assert c.call("install", path=str(packages / (name + ".cti")))["name"] == name
        c.call("env.create", environment=LABEL)
        space = c.call("open", environment=LABEL)["space"]

        def create(plugin, title, **values):
            return c.call("create", plugin=plugin, space=space, title=title, values=values)["id"]

        picture, sound = [create("ct.decode", title, asset=c.call("asset.import", space=space, path=str(file))["id"])
                          for file, title in zip(assets(work), ("片头色板", "现场声"))]
        eq = create("ct.fx.equalizer", "旁白均衡", hp=54, db1=3.5, db2=-3.2, db4=2, db5=-2)
        timeline = create("ct.edit", "镜头剪辑", duration=10, tracks=[
            dict(name="主画面", clips=[dict(name="片头", source=picture, duration=3),
                                     dict(name="转场", source=picture, start=3, duration=5, opacity=.5)]),
            dict(name="同期声", clips=[dict(name="现场声", source=sound, duration=.5)])])
        c.call("env.flush", space=space)

    def observe():
        with client() as c:
            space = c.call("open", environment=LABEL)["space"]
            r = c.call("observe", id=timeline, space=space,
                       request=dict(t=.125, rate=48000, frames=1024, width=128, height=64, signal="both"))
            samples = pcm(r)
            image = base64.b64decode(r["image"], validate=True)
            assert any(samples) and image.startswith(b"\x89PNG")
            return dict(pcm=digest(samples), png=digest(image), revision=r["revision"])

    folder = home / "Environments" / LABEL
    stamp = disk.stamp(folder)
    result = dict(media=observe(), mcp=sha(cli), windows={}, stage={})
    count = 0
    common = {}
    for label, program in (("reference", reference), ("current", gui)):
        if program is None:
            continue
        profile = env.copy()
        if label == "reference":
            profile.pop("CUTRANS_RUNTIME", None)
        proof_dir = proof / label
        proof_dir.mkdir(exist_ok=True)
        results = result["windows"][label] = dict(sha256=sha(program))
        for theme in ("dark", "light"):
            script = []
            captures = {}

            def shot(scene, actions):
                name = f"{theme}-{scene}"
                png = proof_dir / f"{name}.png"
                targets = work / f"{label}-{name}.json"
                script.extend([actions, "move:-5,-5", "live:0.38", f"targets:{targets}", f"snap:{png}"])
                captures[scene] = (png, targets)

            shot("home-compact", "resize:720x570")
            shot("home", "resize:1280x800")
            shot("workspace", f"id:environment/{LABEL};id:composition/{eq};id:transport/seek;type:2.5;key:enter")
            shot("inspector", "id:tab/inspector")
            shot("timeline", f"id:tab/stage;id:composition/{timeline}")
            shot("minimum", f"id:composition/{eq};resize:840x600")
            shot("compact", "resize:720x570;id:transport/seek;type:3.125;key:enter")
            shot("focus", "id:field/hp")
            script.extend(["key:escape", "wait:0.1"])
            cmd = [program, "--silent", f"--nanoui-{theme}", f"--nanoui-snapshot={work / 'final.png'}",
                   "--nanoui-script=" + ";".join(script)]
            state = json.loads(subprocess.check_output(cmd, cwd=work, env=profile, timeout=75))
            assert not state["message"] and not state["layoutIssue"], state
            assert (state["route"], state["id"], state["time"]) == ("stage", eq, 3.125), state
            assert state["revision"] == result["media"]["revision"]
            for scene, (png, targets) in captures.items():
                assert png.stat().st_size > 1000
                rows = json.loads(targets.read_bytes())
                ui = {row["id"]: row for row in rows}
                assert len(ui) == len(rows)
                if scene.startswith("home"):
                    assert ui["studio/home"]["selected"] and ui[f"environment/{LABEL}"]["available"]
                elif scene == "inspector":
                    assert ui["tab/inspector"]["selected"] and ui["field/hp"]["available"]
                elif scene != "focus":
                    assert ui["tab/stage"]["selected"] and ui["transport/ruler"]["available"]
                    image = surface(ui, "image/stage")
                    assert image["pixels"] == image["visiblePixels"]
                    # The EQ editor takes on the window appearance. The actual
                    # timeline picture must be identical across both themes.
                    key = scene if scene == "timeline" else f"{theme}-{scene}"
                    pixels = stage_pixels(png, image["visiblePixels"])
                    assert result["stage"].setdefault(key, pixels) == pixels, (key, label, theme)
                    if scene != "timeline":
                        assert ui["field/hp"]["available"] and ui[f"composition/{eq}"]["selected"]
                boxes = {k: v["visiblePixels"] for k, v in ui.items()
                         if k in ("transport/ruler", "transport/seek", "image/stage", "field/hp", "tab/stage")}
                assert common.setdefault(scene, boxes) == boxes, (scene, boxes, common[scene])
                results[png.stem] = sha(png)
                count += 1
            assert disk.stamp(folder) == stamp
            assert observe() == result["media"]
    result.update(geometry=common, unchanged=True)
    assert result["stage"]["dark-workspace"] != result["stage"]["light-workspace"]
    save(proof / "appearance.json", result)
    print(f"PASS NanoUI {count} 张窗口截图，修订、磁盘文件、几何、舞台像素、PCM 和 PNG 均通过核对")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", type=Path, default=release)
    parser.add_argument("--desktop", type=Path)
    parser.add_argument("--reference", type=Path)
    args = parser.parse_args()
    if not __debug__ or not os.getenv("CUTRANS_SCRATCH_DIR") or not os.getenv("CUTRANS_PROOF_DIR"):
        parser.error("请在托管任务内运行并开启 Python 断言")
    out = Path(os.environ["CUTRANS_PROOF_DIR"]) / "appearance92"
    out.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        exercise(args.dir.resolve(), (args.desktop or args.dir / app / binary).resolve(),
                 args.reference.resolve() if args.reference else None, Path(tmp).resolve(), out)
