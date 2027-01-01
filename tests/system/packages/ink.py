"""Verify the signed 0.46 application with the published factory plug-ins."""
import argparse
from base64 import b64decode
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services
from packages.factory_matrix import observation, packages, sample_values


ROOT = Path(__file__).resolve().parents[3]
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"])
THEMES = ("light", "dark")


def rgba(png):
    return subprocess.check_output(["ffmpeg", "-nostdin", "-v", "error", "-i", "pipe:0",
        "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgba", "pipe:1"], input=png)


def region(image, width, x, y, w, h):
    raw = rgba(image)
    return b"".join(raw[4*(r*width+x):4*(r*width+x+w)] for r in range(y, y+h))


def verify(folder, work):
    sdk = folder/"SDK"
    sys.path.insert(0, str(sdk))
    from client import Client
    studio = folder/"Cutrans 0.46.app/Contents/MacOS/cutrans"
    host = studio.with_name("cutrans-headless")
    seal = json.loads((folder/"frozen.json").read_bytes())
    assert sha256(host.read_bytes()).hexdigest() == seal["headless"]
    assert sha256((sdk/"api/Canvas.h").read_bytes()).hexdigest() == seal["sdk"]["api/Canvas.h"]
    specs, _ = packages(folder/"Plugins")
    home = work/"home"
    prepare_services(host, home)
    client = Client(host, home=home, mode="isolated")
    client.env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work),
                      TMPDIR=str(work)+"/", CUTRANS_HOME=str(home))
    client.env.pop("CUTRANS_RUNTIME", None)
    results, ids, gestures = {}, {}, []
    with client as c:
        for name in specs:
            c.call("install", path=str(folder/"Plugins"/(name+".cti")))
        space = c.call("blank")["space"]

        def call(op, **kw):
            return c.call(op, space=space, **kw)

        targets = {"ct.mixer", "ct.score.sheet", "ct.tracks", "ct.wavefx", "ct.edit", "ct.subtitle"}
        targets.update(editor["target"] for spec in specs.values() for editor in spec.get("editors", {}).values()
                       if editor["target"].startswith("ct.fx."))
        for name in ["ct.tts", "ct.tracks", "ct.canvas", "ct.canvas.image", "ct.score.sheet", "ct.score", *sorted(targets)]:
            if name not in ids:
                values = sample_values(name, ids)
                if name == "ct.fx.equalizer":
                    values.update(hz4=1000, db4=6)
                ids[name] = call("create", plugin=name, values=values)["id"]
        state = call("state")
        for name in sorted(targets):
            identifier = ids[name]

            def display():
                shot = call("observe", id=identifier)
                return observation(shot, name, identifier, state["revision"], specs[name]["projection"])

            original = display()
            for editor in call("editors", id=identifier)["editors"]:
                images, audio = {}, []
                for theme in (*THEMES, "light"):
                    shot = call("observe", id=identifier, editor=editor, appearance=theme,
                                request=dict(width=960, height=540, scale=1.5, t=.1))
                    image = b64decode(shot["image"], validate=True)
                    assert images.setdefault(theme, image) == image, (name, editor, theme)
                    audio.append(shot.get("audio"))
                assert len(set(audio)) == 1 and images["light"] != images["dark"], editor
                for key, image in images.items():
                    (PROOF/(editor.replace("/", "-")+"-"+key+".png")).write_bytes(image)
                item = results[editor] = dict(projection=original,
                    themes={k:sha256(image).hexdigest() for k,image in images.items()},
                    monitor=sha256(b64decode(audio[0])).hexdigest() if audio[0] else None)
                if editor == "ct.fx.equalizer.editor/main":
                    # Check the actual numeric glyphs under the three log-axis ticks.
                    # The plot itself may move, but these captions must remain readable.
                    item["frequencyLabels"] = labels = {}
                    for theme, image in images.items():
                        strip = region(image, 960, 0, 514, 960, 26)
                        text = bytes.fromhex(("192231" if theme == "light" else "dce6f2")+"ff")
                        counts = {}
                        for hz in (100, 1000, 10000):
                            center = round(960*math.log(hz/20)/math.log(1000))
                            count = sum(strip[(i*960+center-35)*4:(i*960+center+35)*4].count(text)
                                        for i in range(26))
                            assert count >= 100, (editor, theme, hz, count)
                            counts[hz] = count
                        labels[theme] = counts
                # Center of the inset program picture and caption text, away from all UI.
                if editor in ("ct.edit.editor/main", "ct.subtitle.editor/main"):
                    box = (350,48,260,174) if name == "ct.edit" else (140,95,680,170)
                    a, b = (region(image,960,*box) for image in images.values())
                    assert a == b, (editor, "theme tinted content")
                    assert len(set(a[i:i+4] for i in range(0,len(a),4))) >= 3, (editor, "empty reference")
                    item["untinted"] = dict(box=box, sha256=sha256(a).hexdigest())
                assert original == display(), (editor, "changed projection")
        assert len(results) == 23 and state["comps"] == call("state")["comps"]
        eq = ids["ct.fx.equalizer"]
        initial = call("read", id=eq)["value"]
        for theme in THEMES:
            for k in (.5, 1, 2):
                w, h = int(720*k), int(432*k)
                image = call("observe", id=eq, editor="ct.fx.equalizer.editor/main", appearance=theme,
                             request=dict(width=w, height=h, scale=k))
                for phase, hz, db in [("down",1000,6), ("drag",2000,9), ("up",2000,9)]:
                    x = w*math.log(hz/20)/math.log(1000)
                    y = h*(.5-db/54)
                    call("pointer", observation=image["observation"], phase=phase, x=x, y=y)
                updated = call("read", id=eq)["value"]
                assert updated == dict(initial, hz4=2000, db4=9), (theme,k,updated)
                call("undo")
                assert initial == call("read", id=eq)["value"]
                gestures.append(dict(theme=theme, scale=k, hz=updated["hz4"], db=updated["db4"]))
    return dict(host=seal["headless"], canvas=seal["sdk"]["api/Canvas.h"], editors=results, eqDrag=gestures)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    sys.path.insert(0, str(ROOT / "tools"))
    from freeze import release as current_release
    parser.add_argument("--release", type=Path, default=current_release)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as temp:
        result = verify(args.release.resolve(), Path(temp))
    out = PROOF/"ink36.json"
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2)+"\n")
    print(out)
