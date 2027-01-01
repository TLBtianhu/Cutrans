"""Prove that the SDK example, Apple and GSV5 all work with one signed TTS CTI.

Run without --models to cover a resource-free provider, real system voices
and validation. With --models also compare the native and diagnostic ASR
implementations using the same subtitle CTI.
"""
import argparse
import base64
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile

import voice_instances as v


PULSE = "demo.pulse"
APPLE = "ct.speech.apple"


def run(release, models, root):
    host, = release.glob("*.app/Contents/MacOS/cutrans-headless")
    digest = sha256(host.read_bytes()).hexdigest()
    assert digest == json.loads((release / "frozen.json").read_bytes())["headless"]
    subprocess.run(["/usr/bin/codesign", "--verify", host], check=True)
    result = exercise_providers(host, release / "SDK", release / "Plugins", release / "Packages", root, models)
    result["host"] = digest
    print(json.dumps(result, ensure_ascii=False, indent=2))
    (Path(os.environ["CUTRANS_PROOF_DIR"]) / "voice-provider.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n")


def exercise_providers(host, sdk, plugins, packages, root, models=None, runtime=None):
    sys.path.insert(0, str(sdk))
    import pack
    from client import Client, ToolError, install_services

    # Only the frozen SDK and the two code blocks in its public guide are
    # available to this author. A traditional voice library is never loaded.
    pulse = root / "pulse"
    pulse.mkdir()
    guide = (sdk / "docs/Speech.md").read_text()
    for ext in ("json", "zig"):
        block = re.search(r"```" + ext + r"\n(.*?)```", guide, re.S).group(1)
        (pulse / ("plugin." + ext)).write_text(block)
    example = root / (PULSE + ".cti")
    example.write_bytes(pack.build(pulse, libraries=[sdk / "deps/ct.speech"]))

    broken = root / "broken"
    broken.mkdir()
    spec = json.loads((pulse / "plugin.json").read_bytes())
    spec.update(name="demo.broken", title="无效交付试验")
    failures = {"type": "对象", "rate": "采样率", "pcm": "PCM16", "recipe": "生成记录"}
    spec["implements"]["ct.speech.synthesis"]["args"]["fields"] = {
        "failure": dict(type="string", title="失败方式", enum=list(failures), default="type")}
    (broken / "plugin.json").write_bytes(pack.encode(spec))
    shutil.copyfile(Path(__file__).with_name("invalid_take.zig"), broken / "plugin.zig")
    invalid = root / (spec["name"] + ".cti")
    invalid.write_bytes(pack.build(broken, libraries=[sdk / "deps/ct.speech"]))

    def package(name):
        receipt, = (packages / name).glob("*/package.json")
        return receipt.parent

    def client(profile):
        c = Client(host, home=profile, mode="isolated")
        for key in ("CUTRANS_RUNTIME", "CUTRANS_INSTANCE_BYTES"):
            c.env.pop(key, None)
        if runtime:
            c.env["CUTRANS_RUNTIME"] = str(runtime)
        c.env.update(HOME=str(root), CFFIXED_USER_HOME=str(root), TMPDIR=str(root) + "/")
        return c

    def install(profile):
        install_services(host, profile, plugins, env=client(profile).env, services=["mcp", "encode.wav"])

    def installed(profile, name):
        path, = (profile / "Packages" / name).glob(f"*/{name}.cti")
        result = sha256(path.read_bytes()).hexdigest()
        assert result == sha256((plugins / f"{name}.cti").read_bytes()).hexdigest()
        return result

    def dependencies(profile):
        return sorted(json.loads((profile / "Environments/probe/environment.json").read_bytes())["plugins"])

    def lightweight():
        profile = root / "light"
        install(profile)
        proof = {}
        with client(profile) as c:
            for name in ("ct.media", "ct.speech", "ct.tts"):
                c.call("install", path=str(package(name)))
            c.call("env.create", environment="probe")
            space = c.call("open", environment="probe")["space"]
            target = c.call("create", space=space, plugin="ct.tts", values=dict(
                segments=[{"$id": "one", "text": v.LINE}, {"$id": "two", "text": "再见。", "start": 3}]))["id"]

            def read():
                return c.call("read", space=space, id=target)

            def candidates(provider=None):
                args = dict(args={"provider": provider}, path="") if provider else dict(path="/provider")
                return c.call("candidates", space=space, id=target, action="synthesize", **args)

            def choices():
                return sorted(r["value"] for r in candidates()["items"] if r["value"])

            def reject(args):
                before = read()
                try:
                    c.call("job.start", space=space, id=target, name="synthesize", args=args)
                except ToolError as e:
                    assert read() == before
                    return e.payload["err"]
                raise AssertionError(f"accepted invalid provider arguments {args}")

            initial = read()
            assert choices() == []
            proof["missing"] = reject(dict(provider=PULSE, options={}))
            assert proof["missing"] == "UnavailableProvider"
            c.call("install", path=str(example))
            assert read() == initial and choices() == [PULSE]
            assert not candidates(PULSE)["schema"]["fields"]["options"]["fields"]
            proof["unselected"] = reject(dict())
            proof["wrongOptions"] = reject(dict(provider=PULSE, options=dict(seed=12)))
            assert proof["unselected"] == "MissingProvider"
            assert proof["wrongOptions"] == "UnknownField"
            v.job(c, space, target, "synthesize", dict(provider=PULSE, options={}))
            both = read()
            assert both["revision"] == initial["revision"] + 1
            first, second = both["value"]["segments"]
            assert first["asset"] and second["asset"] and first["asset"] != second["asset"]
            for row in (first, second):
                assert row["provider"] == PULSE and row["recipe"] == "demo.pulse 400 Hz"
            # Inspect every original sample directly, with a silent tail.
            result = c.call("observe", space=space, id=target, request=dict(t=0, frames=1601, rate=16000))
            wav = base64.b64decode(result["audio"], validate=True)
            raw = wav[wav.index(b"data") + 8:]
            expected = [1200 / 32768 if i % 40 < 20 else -1200 / 32768 for i in range(1600)] + [0]
            assert raw == struct.pack("<1601f", *expected)
            proof["pulse"] = dict(pcm=sha256(raw).hexdigest(), frames=1600, rate=16000,
                                  revision=both["revision"], recipe=first["recipe"])
            assert not c.call("runtime.resources", instances="all")["entries"]
            for name in (v.GSV, v.ASR, v.ASSETS, "ct.mlx", v.MODELS, "ct.speech.samples", APPLE):
                assert not (profile / "Packages" / name).exists()
            proof["installedWithoutVoices"] = sorted(f.name for f in (profile / "Packages").iterdir())

            c.call("install", path=str(package(APPLE)))
            assert read() == both and choices() == sorted([APPLE, PULSE])
            schema = candidates(APPLE)["schema"]["fields"]["options"]["fields"]
            assert set(schema) == {"voice", "pitch", "speed"}
            proof["wrongPitch"] = reject(dict(provider=APPLE, options={"pitch": -1}))
            assert proof["wrongPitch"] == "BelowMinimum"
            v.job(c, space, target, "synthesize", dict(segment="two", provider=APPLE, options={"speed": 1.1}))
            adopted = read()
            assert adopted["revision"] == both["revision"] + 1
            one, two = adopted["value"]["segments"]
            assert one == first and two["asset"] != second["asset"] and two["provider"] == APPLE
            recipe = json.loads(two["recipe"])
            assert recipe["provider"] == APPLE and recipe["speed"] == 1.1 and recipe["voice"]
            assert recipe["text"] == two["text"] and recipe["language"] == two["language"]
            full = v.audio(c, space, target, frames=6 * v.RATE)
            assert any(full[3 * v.RATE * 4:])
            c.call("install", path=str(invalid))
            for kind, expected in failures.items():
                v.job(c, space, target, "synthesize", dict(provider=spec["name"], options=dict(failure=kind)),
                      failure=expected)
                assert read() == adopted
            proof["rejectedSecondTake"] = list(failures)
            assert v.audio(c, space, target, frames=6 * v.RATE) == full
            proof["apple"] = dict(voice=recipe["voice"], revision=adopted["revision"])
            c.call("env.flush", space=space)
        proof["dependencies"] = dependencies(profile)
        assert set(proof["dependencies"]) == {"ct.media", "ct.tts", "ct.speech"}
        with client(profile) as c:
            for provider in (PULSE, APPLE, spec["name"]):
                c.call("uninstall", plugin=provider)
            space = c.call("open", environment="probe")["space"]
            assert choices() == []
            assert read()["value"] == adopted["value"]
            assert v.audio(c, space, target, frames=6 * v.RATE) == full
            proof["reopenedPcm"] = sha256(full).hexdigest()
            proof["removed"] = reject(dict(provider=APPLE, options={}))
            assert proof["removed"] == "UnavailableProvider"
        proof["tts"] = installed(profile, "ct.tts")
        return proof

    def exercise(mode):
        profile = root / mode
        runs = dict(takes={}, events=[], samples=["ct.speech.samples/aishell3_0011"])
        install(profile)
        with client(profile) as c:
            if mode == "cpu":
                sources = [package("ct.speech"), package("ct.tts"), example, alternate]
            else:
                sources = [*(package(name) for name in v.GSV_PACKAGES), resources]
            for source in [package("ct.media"), *sources, package("ct.subtitle")]:
                c.call("install", path=str(source))
            c.call("env.create", environment="probe")
            space = c.call("open", environment="probe")["space"]
            target = c.call("create", space=space, plugin="ct.tts",
                            values=dict(segments=[{"$id": "one", "text": v.LINE}]))["id"]
            sub = c.call("create", space=space, plugin="ct.subtitle", values=dict(audio=target))["id"]
            if mode == "cpu":
                v.job(c, space, target, "synthesize", dict(provider=PULSE, options={}))
                pcm = sha256(v.audio(c, space, target, frames=6*v.RATE)).hexdigest()
            else:
                pcm, _ = v.synthesize(c, space, target, runs, "speech")
            v.job(c, space, sub, "recognize", dict(language="zh", end=6))
            rows = c.call("read", space=space, id=sub)["value"]["cues"]
            owners = sorted({e["provider"] for e in c.call("runtime.resources", instances="all")["entries"]})
            c.call("env.flush", space=space)
        with client(profile) as c:
            space = c.call("open", environment="probe")["space"]
            assert c.call("read", space=space, id=sub)["value"]["cues"] == rows
            assert sha256(v.audio(c, space, target, frames=6*v.RATE)).hexdigest() == pcm
        deps = dependencies(profile)
        assert not set(deps).intersection({PULSE, v.GSV, v.ASSETS, v.MODELS, "ct.speech.samples"})
        ctis = {name: installed(profile, name) for name in ("ct.tts", "ct.subtitle", "ct.speech")}
        path, = (profile / "Packages" / v.ASR).glob(f"*/{v.ASR}.cti")
        ctis[v.ASR] = sha256(path.read_bytes()).hexdigest()
        text = "".join(row["text"] for row in rows)
        if mode == "cpu":
            assert text == "CPU probe" and 0 <= rows[0]["start"] < rows[0]["end"] <= .101
            assert not owners and not (profile / "Packages/ct.mlx").exists()
            assert "ct.mlx" not in deps
        else:
            assert "欢迎来到海边" in text and owners == ["ct.mlx", v.ASR, v.GSV], (text, owners)
            assert "ct.mlx" in deps
        return dict(installed=ctis, dependencies=deps, pcm=pcm, text=text, owners=owners)

    result = dict(light=lightweight())
    if models:
        probe = root / "probe"
        probe.mkdir()
        (probe / "plugin.json").write_bytes(pack.encode(dict(abi=49, name=v.ASR, title="识别探针")))
        shutil.copyfile(Path(__file__).with_name("speech_probe.zig"), probe / "plugin.zig")
        alternate = root / (v.ASR + ".cti")
        alternate.write_bytes(pack.build(probe))
        resources = v.package(root, plugins, v.MODELS, v.ASSETS, {
            "turbo": dict(format="ct.speech.gsv5", title="GSV5", path="speech"),
        }, models)
        cpu = result["cpu"] = exercise("cpu")
        mlx = result["mlx"] = exercise("mlx")
        assert result["light"]["tts"] == cpu["installed"]["ct.tts"] == mlx["installed"]["ct.tts"]
        assert cpu["installed"][v.ASR] != mlx["installed"][v.ASR] and cpu["pcm"] != mlx["pcm"]
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, required=True)
    parser.add_argument("--models", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as work:
        run(args.release.resolve(), args.models.resolve() if args.models else None, Path(work))
