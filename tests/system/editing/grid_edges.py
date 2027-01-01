"""Check the shared ruler, then compare actual tick pixels, gestures and alignBeat."""
import argparse
import base64
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]
TIMING = ROOT / "plugins/shared/timing"
LABEL = "节拍中点"
# Origin, BPM, subdivisions, index of earlier tick, bar and beat of later tick.
# Each pair has an exactly representable midpoint in seconds.
CASES = ((.016, 120, 6, 1, 1, 1 + 2 / 6),
         (-.016, 138, 3, 1, 1, 1 + 2 / 3),
         (2, 140, 6, -25, -1, 3))


def units(sdk):
    subprocess.run(["zig", "test", TIMING / "Grid.zig"], check=True)
    subprocess.run(["zig", "test", "--dep", "clockgrid", "--dep", "tempo",
                    f"-Mroot={Path(__file__).with_suffix('.zig')}", f"-Mclockgrid={TIMING / 'Grid.zig'}",
                    "--dep", "cutrans", f"-Mtempo={TIMING / 'Tempo.zig'}",
                    f"-Mcutrans={sdk / 'api/Cutrans.zig'}"], check=True)


def build(sdk, work, packages):
    names = [name for name, file in packages.items() if file is None]
    if not names:
        return
    folder = work / "author"
    subprocess.run([sys.executable, "-B", ROOT / "tools/plugins/plugin.py", "export",
                    *names, "--sdk", sdk, "--out", folder], check=True)
    subprocess.run([sys.executable, "-B", "tools/plugins/plugin.py", "build", *names], cwd=folder, check=True)
    for name in names:
        packages[name], = (folder / "dist" / name).glob(f"*/{name}.cti")


def exercise(c, space, plugin, case):
    origin, bpm, divisions, index, bar, beat = case
    a = origin + index / divisions * (60 / bpm)
    b = origin + (index + 1) / divisions * (60 / bpm)
    mid = (a + b) / 2
    assert mid - a == b - mid
    # A 50 ms drag is an integer number of pixels on both one-second axes.
    start = mid - .05
    edit = plugin == "ct.edit"
    if edit:
        values = dict(duration=1, tracks=[{"$id": "r", "clips": [{"$id": "x", "start": start, "duration": .4}]}])
        keys, settings = dict(track="r", clip="x"), dict(tool="移动")
        editor, left, pixels, y = "ct.edit.editor/timeline", 140, 860, 200
    else:
        values = dict(cues=[{"$id": "x", "start": start, "end": start + .4}])
        keys, settings = dict(cue="x"), {}
        editor, left, pixels, y = "ct.subtitle.editor/main", 125, 840, 324
    item = dict(space=space, id=c.call("create", space=space, plugin=plugin, values=values)["id"])
    initial = c.call("read", **item)

    def position(data):
        return (data["tracks"][0]["clips"] if edit else data["cues"])[0]["start"]

    meter = dict(origin=origin, bpm=bpm, beatsPerBar=3)
    c.call("view", **item, editor=editor, settings=dict(
        **settings, **meter, range=dict(first=0, span=1), division=divisions, showBeats=True, snapBeats=True))
    shot = c.call("observe", **item, editor=editor, request=dict(t=0, width=1000, height=400),
                  delivery=dict(encoding="none"))
    # Sample just above the track, away from the labels, clip, waveform and cursor.
    row = int(next(r["y"] for r in shot["targets"] if r["key"] == "/tracks/@r" and r["action"] == "select")) - 2 if edit else 288
    line = c.call("frame.get", space=space, frame=shot["frame"], delivery=dict(
        encoding="rgba", crop=dict(x=0, y=row, width=1000, height=1)))
    rgba = base64.b64decode(line["rgba"], validate=True)
    colors = [rgba[i:i+4] for i in range(0, len(rgba), 4)]
    marks = []
    for t in (a, b):
        x = int(left + pixels * t)
        assert colors[x - 4] == colors[x + 4]
        ink = [i for i in range(x - 3, x + 4) if colors[i] != colors[x - 4]]
        assert ink and min(abs(i - x) for i in ink) <= 1, (editor, row, x, ink)
        marks.append(dict(t=t, expectedX=x, actualX=ink))
    assert c.call("read", **item) == initial

    press = round(left + pixels * (start + .2))
    dx = pixels // 20
    assert start + dx * (1 / pixels) == mid
    stroke = dict(space=space, observation=shot["observation"], y=y)
    c.call("pointer", **stroke, phase="down", x=press)
    reply = c.call("pointer", **stroke, phase="drag", x=press + dx, includeValues=True)
    preview = position(reply["values"])
    assert c.call("read", **item) == initial
    c.call("pointer", **stroke, phase="up", x=press + dx)
    dragged = position(c.call("read", **item)["value"])
    c.call("undo", space=space)
    assert c.call("read", **item)["value"] == initial["value"]
    c.call("action", **item, name="alignBeat", args=dict(**keys, **meter, bar=bar, beat=beat))
    value = c.call("read", **item)["value"]
    return item["id"], value, dict(editor=editor, **meter, division=divisions, bar=bar, beat=beat,
        pixelRow=row, marks=marks, mid=mid, expected=b, preview=preview, dragged=dragged, action=position(value))


def check(release, work, packages):
    sys.path.insert(0, str(release / "SDK"))
    from client import Client, install_services
    host = release / "Cutrans 0.49.app/Contents/MacOS/cutrans-headless"
    home = work / "user"
    env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/",
               CUTRANS_HOME=str(home), CUTRANS_PROVIDERS="{}")
    env.pop("CUTRANS_RUNTIME", None)
    install_services(host, home, release / "Plugins", env=env, services=["mcp"])
    client = Client(host, home=home, mode="isolated")
    client.env = env
    report = dict(host=sha256(host.read_bytes()).hexdigest(), unitGrid=sha256((TIMING / "Grid.zig").read_bytes()).hexdigest(),
                  packages={name: sha256(file.read_bytes()).hexdigest() for name, file in packages.items()}, cases=[])
    saved = {}
    with client as c:
        for name in ("ct.timeline", "ct.media", "ct.curve", "ct.mlx", "ct.speech.asr", *packages):
            file = packages.get(name, release / "Plugins" / (name + ".cti"))
            assert c.call("install", path=str(file.resolve()))["name"] == name
        c.call("env.create", environment=LABEL)
        space = c.call("open", environment=LABEL)["space"]
        for name in ("ct.edit", "ct.subtitle"):
            for case in CASES:
                key, value, result = exercise(c, space, name, case)
                report["cases"].append(result)
                saved[key] = value
        c.call("env.flush", space=space)
    with client as c:
        space = c.call("open", environment=LABEL)["space"]
        for key, value in saved.items():
            assert c.call("read", space=space, id=key)["value"] == value
    report["reopened"] = len(saved)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, required=True)
    parser.add_argument("--edit", type=Path, help="prebuilt ct.edit.cti, otherwise built in scratch")
    parser.add_argument("--subtitle", type=Path, help="prebuilt ct.subtitle.cti, otherwise built in scratch")
    parser.add_argument("--edit-editor", type=Path, help="prebuilt ct.edit.editor.cti")
    parser.add_argument("--subtitle-editor", type=Path, help="prebuilt ct.subtitle.editor.cti")
    args = parser.parse_args()
    release = args.release.resolve()
    packages = {"ct.edit": args.edit, "ct.subtitle": args.subtitle,
                "ct.edit.editor": args.edit_editor, "ct.subtitle.editor": args.subtitle_editor}
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        units(release / "SDK")
        build(release / "SDK", Path(tmp), packages)
        report = check(release, Path(tmp), packages)
    proof = Path(os.environ["CUTRANS_PROOF_DIR"]) / "grid-edges93.json"
    proof.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    for case in report["cases"]:
        assert case["expected"] == case["preview"] == case["dragged"] == case["action"], case
    print(proof)


if __name__ == "__main__":
    main()
