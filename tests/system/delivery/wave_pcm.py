"""Check PCM16 against source integers, alternate encodings and split reads.

Run with --release DIR in a managed task. The host uses the signed release's
own SDK, packages and an empty temporary user. No device is requested.
"""
import argparse
import base64
from hashlib import sha256
import json
import os
from pathlib import Path
import struct
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import install_packages


def chunk(tag, payload):
    return tag + struct.pack("<I", len(payload)) + payload + bytes(len(payload) % 2)


def fixture(rate, channels, samples, layout):
    ext = layout == "extensible"
    fmt = struct.pack("<HHIIHH", 65534 if ext else 1, channels, rate, rate * channels * 2, channels * 2, 16)
    if ext:
        fmt += struct.pack("<HHI", 22, 16, 4 if channels == 1 else 3)
        fmt += bytes.fromhex("01000000 0000 1000 8000 00aa00389b71")
    # The odd-sized chunk has a padding byte. Audio starts at 54, not a
    # multiple of four, and its size excludes both the chunk and padding.
    extra = chunk(b"JUNK", b"x") if layout == "padded" else b""
    pcm = struct.pack(f"<{len(samples)}h", *samples)
    return chunk(b"RIFF", b"WAVE" + chunk(b"fmt ", fmt) + extra + chunk(b"data", pcm))


def check(c, work, budget, differences):
    space = c.call("blank")["space"]
    cases = []
    for rate, channels in ((44100, 1), (48000, 2)):
        frames = 12503
        values = [((i * 137) % 65536) - 32768 for i in range(frames * channels)]
        values[1] = 32767
        direct = struct.pack(f"<{len(values)}f", *(v / 32768 for v in values))
        sources = {}
        for layout in ("plain", "padded", "extensible"):
            file = work / f"{rate}-{layout}.wav"
            file.write_bytes(fixture(rate, channels, values, layout))
            sources[layout] = c.call("asset.import", space=space, path=str(file))["id"]
        for offset in (0, -0.5 / rate, 13.25 / rate):
            expected = None
            for layout, asset in sources.items():
                target = c.call("create", space=space, plugin="ct.decode.audio",
                                values=dict(asset=asset, offset=offset))["id"]

                def read(first, count, hz):
                    row = c.call("observe", space=space, id=target,
                                 request=dict(t=first / hz, rate=hz, frames=count))
                    wav = base64.b64decode(row["audio"], validate=True)
                    assert row["channels"] == channels
                    pos = wav.index(b"data", 12) + 8
                    assert struct.unpack_from("<I", wav, pos - 4)[0] == count * channels * 4
                    return wav[pos:pos + count * channels * 4]

                if not offset:
                    assert read(-3, frames + 8, rate) == bytes(3 * channels * 4) + direct + bytes(5 * channels * 4)
                hz = 48000 if rate == 44100 else 44100
                size = frames * hz // rate + 80
                whole = read(-32, size, hz)
                if expected is None:
                    expected = whole
                c.call("runtime.trim", level="critical")
                split = read(-32, 3072, hz) + read(3040, size - 3072, hz)
                for kind, reference, actual in (("layout", expected, whole), ("split", whole, split)):
                    if reference == actual:
                        continue
                    assert len(reference) == len(actual) == size * channels * 4
                    bad = [i for i in range(0, len(actual), 4) if reference[i:i+4] != actual[i:i+4]]
                    first = bad[0]
                    differences.append(dict(rate=rate, offset=offset, outputRate=hz, layout=layout, budget=budget,
                                            kind=kind, count=len(bad), firstFrame=first // (4 * channels) - 32,
                                            channel=first // 4 % channels,
                                            reference=struct.unpack_from("<f", reference, first)[0],
                                            actual=struct.unpack_from("<f", actual, first)[0]))
            cases.append(dict(rate=rate, channels=channels, offset=offset, outputRate=hz,
                              frames=size, sha256=sha256(expected).hexdigest()))
    resources = c.call("runtime.resources")
    assert resources["device"]["generation"] == resources["leases"] == 0
    assert resources["requests"] > 0
    c.call("close", space=space)
    return cases


def run(base, work):
    sys.path.insert(0, str(base / "SDK"))
    from client import Client, install_services
    host, = base.glob("*.app/Contents/MacOS/cutrans-headless")
    manifest = json.loads((base / "frozen.json").read_bytes())
    assert sha256(host.read_bytes()).hexdigest() == manifest["headless"]
    home, plugins = work / "user", base / "Plugins"
    env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/",
               CUTRANS_HOME=str(home), CUTRANS_PROVIDERS="{}")
    install_services(host, home, plugins, env=env, services=["mcp", "encode.wav"])
    results, differences = [], []
    for budget in (64 << 20, 0):
        client = Client(host, mode="isolated")
        client.env = dict(env, CUTRANS_INSTANCE_BYTES=str(budget))
        with client as c:
            if budget:
                install_packages(c, plugins, "ct.decode.audio")
            row = check(c, work, budget, differences)
            assert not results or row == results[0]
            results.append(row)
    report = dict(version=manifest["version"], host=manifest["headless"],
                  decoder=sha256((plugins / "ct.decode.cti").read_bytes()).hexdigest(),
                  layouts=["plain", "padded", "extensible"], budgets=[64 << 20, 0], cases=results[0],
                  differences=differences)
    proof = Path(os.environ["CUTRANS_PROOF_DIR"]) / f"wave-{manifest['headless'][:12]}.json"
    proof.write_text(json.dumps(report, indent=2) + "\n")
    assert not differences, (proof, differences[0])
    print(manifest["version"], "matched 3 layouts, both budgets and all split reads", proof)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        run(args.release.resolve(), Path(tmp))
