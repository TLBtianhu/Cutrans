"""Every sound effect answers the same samples however it is asked."""
import base64
import json
import os
from pathlib import Path
import random
import struct
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import install_packages, prepare_services

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "sdk"))
from client import Client

RATE = 48000


def pcm(reply):
    data = base64.b64decode(reply["audio"], validate=True)
    at = 12
    while at + 8 <= len(data):
        name, size = struct.unpack_from("<4sI", data, at)
        if name == b"data":
            return data[at + 8:at + 8 + size]
        at += 8 + size + size % 2
    raise AssertionError("missing samples")


def check(work, host, runtime, plugins, only):
    names = sorted(p.stem for p in plugins.glob("ct.fx.*.cti") if not p.stem.endswith(".editor"))
    if only:
        assert set(only) <= {name[6:] for name in names}, only
        names = [name for name in names if name[6:] in only]
    assert names, "缺少效果器计算包"
    prepare_services(host, work / 'home', runtime=runtime, services=("mcp", "encode.wav"))
    client = Client(host, home=work / "home", mode="isolated")
    client.env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/",
                      CUTRANS_HOME=str(work / "home"), CUTRANS_RUNTIME=str(runtime))
    report = {}
    with client as c:
        install_packages(c, plugins, "ct.score", "ct.rack", *names)
        space = c.call("blank")["space"]
        make = lambda plugin, **values: c.call("create", space=space, plugin=plugin, values=values)["id"]
        notes = [dict(beat=i * .5, duration=.45, pitch=48 + i * 5 % 24, velocity=60 + i * 7 % 60) for i in range(24)]
        sheet = make("ct.score.sheet", bpm=110, notes=notes)
        voice = make("ct.score", source=sheet, instrument="synth")
        drums = make("ct.score", source=make("ct.score.sheet", bpm=110, notes=[
            dict(beat=i, duration=.2, pitch=36, velocity=120) for i in range(12)]), instrument="pluck")

        def listen(item, first, frames):
            return pcm(c.call("observe", space=space, id=item, request=dict(t=first / RATE, rate=RATE, frames=frames)))

        dry = listen(voice, 0, RATE)
        assert any(dry)
        for name in names:
            clock = time.perf_counter()
            effect = make(name)
            row = dict(effect="processor", processor=effect)
            spec = c.call("discover", plugin=name)["plugins"][0]
            rack = make("ct.rack", source=voice, chain=[row])
            first = RATE * 9 // 10
            length = RATE * 3 // 2
            whole = listen(rack, first, length)
            started = time.perf_counter() - clock
            size = 8
            pieces, at = [], 0
            clock = time.perf_counter()
            steps = 0
            while at < length:
                n = min(2048, length - at)
                pieces.append(listen(rack, first + at, n))
                at += n
                steps += 1
            each = (time.perf_counter() - clock) / steps * 1000
            joined = b"".join(pieces)
            worst = 0.0
            if joined != whole:
                a = struct.unpack(f"<{len(whole) // 4}f", whole)
                b = struct.unpack(f"<{len(joined) // 4}f", joined)
                worst = max(abs(x - y) for x, y in zip(a, b))
            assert joined == whole, (name, "blocks differ", worst)
            dice = random.Random(name)
            for _ in range(4):
                offset, n = dice.randrange(length - 4000), dice.randrange(1, 4000)
                assert listen(rack, first + offset, n) == whole[offset * size:(offset + n) * size], (name, offset, n)
            source = listen(voice, first, length)
            changed = whole != source
            if spec.get("aux", True):
                sided = make("ct.rack", source=voice, chain=[dict(row, side=drums)])
                try:
                    keyed = listen(sided, first, length) != whole
                except Exception as error:
                    assert "侧链" in str(error), error
                    keyed = None
            report[name] = dict(changed=changed, sidechain=keyed, first_ms=round(started * 1000), block_ms=round(each, 2))
            print(name, report[name], flush=True)
    return report


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        result = check(Path(tmp).resolve(), *(Path(p).resolve() for p in sys.argv[1:4]), sys.argv[4:])
        Path(os.environ["CUTRANS_PROOF_DIR"], "effects.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
        print("PASS", len(result), "effects")
