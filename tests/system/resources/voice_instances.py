"""Exercise real UTAU mappings, GSV5 synthesis and Qwen recognition offline.

Pass --banks with two local 声库.ctdata files and --models with the local
payload directory containing speech/. No old manifest or installation is used.
The signed release supplies the public SDK, native libraries and AISHELL samples.
Run in a managed task. Only checksums and accounting leave scratch.
"""
import argparse
import base64
import ctypes
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time

from voice_resources import probe_adapter

RATE = 48000
PROBE = dict(bpm=120, notes=[dict(beat=0.25, duration=1.5, pitch=63, lyric="な")])
LINE = "大家好，欢迎来到海边。"
MODELS = "ct.speech.models"
BANKS = "probe.banks"
TITLE = "复用与回收"
RECOGNITION = {"silero-vad/1", "qwen3-asr/2", "qwen3-forced-aligner/2",
               "qwen3-asr-vocabulary/1", "qwen3-align-bpe/1"}


def package(root, plugins, name, provider, exports, files):
    import pack
    source = root / ("source-" + name)
    source.mkdir()
    api = source / "api"
    api.mkdir()
    declaration = json.loads((plugins / (provider + ".cti")).read_bytes())["manifest"]
    (api / "plugin.json").write_text(declaration)
    manifest = dict(abi=46, name=name, title=name, requires=[provider], exports=exports)
    (source / "plugin.json").write_bytes(pack.encode(manifest))
    output = root / name
    pack.folder(pack.build(source, libraries=[api]), files, output)
    return output


def fixtures(root, plugins, banks, models):
    data = root / "banks"
    data.mkdir()
    exports = {}
    for key, source in zip(("a", "b"), banks):
        target = data / (key + ".ctdata")
        shutil.copyfile(source, target)
        exports[key] = dict(format="ct.singing.bank", title="同名声库", path=target.name)
    yield package(root, plugins, BANKS, "ct.singing.voice", exports, data)
    exports = {key: dict(format="ct.speech.gsv5", title="GSV5", path="speech")
               for key in ("turbo", "dev")}
    yield package(root, plugins, MODELS, "ct.speech", exports, models)
    adapters = root / "adapters"
    adapters.mkdir()
    sample = adapters / "test.safetensors"
    probe_adapter(sample)
    old = sample.read_bytes()
    bad = old.replace(b'"shape":[4,1024]', b'"shape":[8,1024]', 1)
    assert bad != old
    (adapters / "bad.safetensors").write_bytes(bad)
    exports = {key: dict(format="ct.speech.lora", title="试验微调", path=key + ".safetensors")
               for key in ("test", "bad")}
    yield package(root, plugins, "probe.adapter", "ct.speech", exports, adapters)


def snapshot(c, report, label, *, trim=False, level=None):
    if level is None:
        r = c.call("runtime.trim" if trim else "runtime.resources")
    else:
        r = c.call("runtime.trim", level=level)
    assert not r["leases"] and not r["active"] and not r["creating"], r
    for field in ("managedBytes", "knownBytes", "estimatedBytes", "unknownCount", "bytes"):
        assert r[field] == sum(row[field] for row in r["entries"]), r
    assert r["bytes"] == r["managedBytes"] + r["knownBytes"] + r["estimatedBytes"], r
    assert r["bytes"] == r["idleBytes"] <= r["budgetBytes"] and not r["estimatedBytes"], r
    for row in r["entries"]:
        assert row["status"] == "idle" and row["managedBytes"] > 0
        assert row["bytes"] == row["managedBytes"] + row["knownBytes"]
        if row["kind"] in {"qwen3-asr/2", "qwen3-forced-aligner/2", "gsv5/4"}:
            assert row["unknownCount"] == 1, row
            if row["kind"].startswith("qwen3-"):
                assert row["knownBytes"] > 1 << 30, row
        else:
            assert not row["unknownCount"], row
            if row["kind"] != "utau/2":
                assert not row["knownBytes"], row
    for owner in ("scratch", "detached"):
        assert not r[owner]["bytes"] and not r[owner]["unknownCount"], r
    if trim or level == "critical":
        assert not r["entries"] and r["bytes"] == r["unknownCount"] == 0, r
    # macOS rusage_info_v4, for the signed headless process alone.
    usage = (ctypes.c_uint64 * 37)()
    if ctypes.CDLL(None, use_errno=True).proc_pid_rusage(c.process.pid, 4, ctypes.byref(usage)):
        raise OSError(ctypes.get_errno(), "proc_pid_rusage")
    report["events"].append(dict(label=label, rssBytes=usage[8], footprintBytes=usage[9],
                                 peakFootprintBytes=usage[30], **r))
    print(label, r["creates"], r["hits"], r["destroys"], r["rejected"], flush=True)
    return r


def audio(c, space, target, *, first=0, frames=RATE):
    result = c.call("observe", space=space, id=target, stats=True,
                    request=dict(t=first / RATE, frames=frames, rate=RATE))
    wav = base64.b64decode(result["audio"], validate=True)
    raw = wav[wav.index(b"data") + 8:]
    assert len(raw) == frames * 4
    return raw


def banks(c, space, root, report):
    def choose(key):
        revision = c.call("read", space=space, id=song)["revision"]
        c.call("patch", space=space, id=song, revision=revision,
               patches=[dict(op="replace", path="/singer", value=BANKS + "/" + key)])

    song = c.call("create", space=space, plugin="ct.singing", values=PROBE)["id"]
    options = c.call("candidates", space=space, id=song, path="/singer")
    assert {r["value"] for r in options["items"]} == {"", BANKS + "/a", BANKS + "/b"}
    assert not any(audio(c, space, song))
    choose("a")
    assert not any(audio(c, space, song, first=2 * RATE))
    start = snapshot(c, report, "banks.unused")
    assert not start["entries"]
    raw = {}
    for key in ("a", "b"):
        source = root / "banks" / (key + ".ctdata")
        asset = c.call("asset.import", space=space, path=str(source))["id"]
        ref = c.call("create", space=space, plugin="ct.singing", values=dict(PROBE, bank=asset))["id"]
        raw[key] = audio(c, space, ref)
        assert any(raw[key])
    assert raw["a"] != raw["b"]
    assert not c.call("runtime.resources")["entries"]
    report["bankPcm"] = {key: sha256(samples).hexdigest() for key, samples in raw.items()}
    assert audio(c, space, song) == raw["a"]
    cold = snapshot(c, report, "banks.cold")
    assert [(row["provider"], row["kind"], row["mode"]) for row in cold["entries"]] == [
        ("ct.singing.voice", "utau/2", "shared")]
    assert cold["knownBytes"] == (root / "banks/a.ctdata").stat().st_size
    assert audio(c, space, song, first=12000, frames=512) == raw["a"][48000:50048]
    c.call("observe", space=space, id=song, editor="ct.singing.editor/main", stats=True,
           request=dict(width=800, height=480), delivery=dict(encoding="none"))
    warm = snapshot(c, report, "banks.editor")
    assert warm["hits"] >= cold["hits"] + 2 and warm["creates"] == cold["creates"]
    assert warm["bytes"] == cold["bytes"]
    choose("b")
    assert audio(c, space, song) == raw["b"]
    other = snapshot(c, report, "banks.switch")
    assert other["creates"] == cold["creates"] + 1
    assert other["knownBytes"] == cold["knownBytes"] + (root / "banks/b.ctdata").stat().st_size
    choose("a")
    assert audio(c, space, song) == raw["a"]
    back = snapshot(c, report, "banks.back")
    assert back["hits"] > other["hits"]
    saved = c.call("read", space=space, id=song)
    cleared = snapshot(c, report, "banks.trim", trim=True)
    assert cleared["trimmed"] == 2 and cleared["destroys"] == back["destroys"] + 2
    assert audio(c, space, song) == raw["a"]
    assert saved == c.call("read", space=space, id=song)
    rebuilt = snapshot(c, report, "banks.rebuilt")
    assert rebuilt["creates"] == back["creates"] + 1
    snapshot(c, report, "banks.done", trim=True)
    return song


def job(c, space, target, name, args, *, failure=None, trim_active=False):
    started = time.monotonic()
    key = c.call("job.start", space=space, id=target, name=name, args=args)["job"]
    while (status := c.call("job.status", space=space, job=key))["status"] in ("queued", "running"):
        if time.monotonic() - started > 300:
            c.call("job.cancel", space=space, job=key)
            raise TimeoutError(status)
        if trim_active and c.call("runtime.resources")["active"]:
            warning = c.call("runtime.trim", level="warning")
            assert warning["active"] == warning["leases"] == 1, warning
            during = c.call("runtime.trim")
            assert during["active"] == during["leases"] == 1 and during["trimmed"] == 0, during
            trim_active = False
        time.sleep(.025)
    assert not trim_active
    if failure:
        assert status["status"] == "failed" and failure in str(status), status
    else:
        assert status["status"] == "ready", status
        c.call("job.commit", space=space, job=key)
    return round((time.monotonic() - started) * 1000, 2)


def synthesize(c, space, target, report, label, *, variant="turbo", adapter="", sample=0,
               trim_active=False):
    params = dict(segment="one", model=MODELS + "/" + variant,
                  sample=report["samples"][sample], adapter=adapter)
    elapsed = job(c, space, target, "synthesize", params, trim_active=trim_active)
    row = c.call("read", space=space, id=target)["value"]["segments"][0]
    recipe = json.loads(row["recipe"])
    assert all(recipe[k] == params[k] for k in ("model", "sample", "adapter"))
    raw = audio(c, space, target, frames=RATE * 6)
    assert any(raw) and not any(raw[-RATE:])
    digest = sha256(raw).hexdigest()
    report["takes"][label] = dict(args=params, pcm=digest, jobMs=elapsed)
    return digest, snapshot(c, report, label)


def recognize(c, space, target, report, label):
    elapsed = job(c, space, target, "recognize", dict(language="zh", end=6))
    cues = c.call("read", space=space, id=target)["value"]["cues"]
    assert cues and all(row["words"] for row in cues)
    letters = lambda text: "".join(ch for ch in text if ch.isalnum())
    assert letters("".join(row["text"] for row in cues)) == letters(LINE), cues
    timing = [[row["text"], row["start"], row["end"],
               [[w["text"], w["start"], w["end"]] for w in row["words"]]] for row in cues]
    digest = sha256(json.dumps(timing).encode()).hexdigest()
    report["recognition"][label] = dict(jobMs=elapsed, wordsAndTiming=digest)
    return digest, snapshot(c, report, label)


def speech(c, space, report):
    row = {"$id": "one", "text": LINE}
    target = c.call("create", space=space, plugin="ct.tts", values=dict(segments=[row]))["id"]

    def choices(path):
        r = c.call("candidates", space=space, id=target, action="synthesize", path=path)
        return sorted(item["value"] for item in r["items"] if item["value"])

    report["samples"] = choices("/sample")
    assert len(report["samples"]) >= 2
    assert choices("/model") == [MODELS + "/dev", MODELS + "/turbo"]
    assert not any(audio(c, space, target))
    captions = c.call("create", space=space, plugin="ct.subtitle", values=dict(audio=target))["id"]
    job(c, space, captions, "recognize", dict(end=1), failure="没有听出")
    before = snapshot(c, report, "models.unused")
    assert not before["entries"] and before["requests"] == report["events"][-2]["requests"]
    first, cold = synthesize(c, space, target, report, "gsv.cold", trim_active=True)
    assert [(e["provider"], e["kind"], e["mode"]) for e in cold["entries"]] == [
        ("ct.speech", "gsv5/4", "exclusive")]
    same, warm = synthesize(c, space, target, report, "gsv.warm")
    assert same == first and warm["hits"] == cold["hits"] + 1
    assert warm["bytes"] == cold["bytes"]
    # Only the persistent HuBERT and BERT archives remain mapped.
    assert warm["knownBytes"] == 188811417 + 651225145
    assert warm["managedBytes"] > 1 << 30
    saved = c.call("read", space=space, id=target)
    shrunk = snapshot(c, report, "gsv.shrunk", level="warning")
    twice = snapshot(c, report, "gsv.shrunkAgain", level="warning")
    assert shrunk["idle"] == 1 and shrunk["unknownCount"] == 1
    assert shrunk["knownBytes"] == 0 and 0 < shrunk["managedBytes"] < warm["managedBytes"]
    assert shrunk["shrunk"] == 1 and not shrunk["trimmed"]
    assert shrunk["shrunkBytes"] == warm["bytes"] - shrunk["bytes"]
    assert twice["shrunkBytes"] == twice["trimmed"] == 0
    for key in ("bytes", "managedBytes", "knownBytes", "unknownCount", "creates", "destroys", "hits"):
        assert shrunk[key] == twice[key], (key, shrunk[key], twice[key])
    assert c.call("read", space=space, id=target) == saved
    resumed, restored = synthesize(c, space, target, report, "gsv.afterShrink")
    assert resumed == first and restored["hits"] == warm["hits"] + 1
    for key in ("creates", "destroys", "bytes", "knownBytes", "managedBytes"):
        assert restored[key] == warm[key], (key, restored[key], warm[key])
    other, switched = synthesize(c, space, target, report, "gsv.reference", sample=1)
    assert other != first and switched["hits"] == restored["hits"] + 1
    again, returned = synthesize(c, space, target, report, "gsv.referenceBack")
    assert again == first and returned["hits"] == switched["hits"] + 1
    dev, second = synthesize(c, space, target, report, "gsv.dev", variant="dev")
    assert dev != first and second["creates"] == returned["creates"] + 1
    tuned, adapted = synthesize(c, space, target, report, "gsv.adapter", adapter="probe.adapter/test")
    assert tuned not in (first, dev) and adapted["creates"] == second["creates"] + 1
    saved = c.call("read", space=space, id=target)
    job(c, space, target, "synthesize", dict(segment="one", model=MODELS + "/turbo",
        sample=report["samples"][0], adapter="probe.adapter/bad"), failure="微调")
    bad = snapshot(c, report, "gsv.invalid")
    assert bad["failures"] > adapted["failures"]
    assert bad["bytes"] <= adapted["bytes"] and bad["unknownCount"] <= adapted["unknownCount"]
    assert saved == c.call("read", space=space, id=target)
    clear = snapshot(c, report, "gsv.trim", level="critical")
    assert clear["trimmed"] > 0 and clear["destroys"] > bad["destroys"]
    rebuilt, after = synthesize(c, space, target, report, "gsv.rebuilt")
    assert rebuilt == first and after["creates"] == clear["creates"] + 1
    snapshot(c, report, "gsv.done", trim=True)

    timed, cold = recognize(c, space, captions, report, "asr.cold")
    assert {e["kind"] for e in cold["entries"]} == RECOGNITION
    assert all(e["provider"] == "ct.speech" and e["mode"] == "shared" for e in cold["entries"])
    again, warm = recognize(c, space, captions, report, "asr.warm")
    assert timed == again and warm["hits"] == cold["hits"] + len(RECOGNITION)
    assert warm["creates"] == cold["creates"]
    assert warm["bytes"] == cold["bytes"]
    cleared = snapshot(c, report, "asr.trim", trim=True)
    assert cleared["trimmed"] == len(RECOGNITION)
    rebuilt, after = recognize(c, space, captions, report, "asr.rebuilt")
    assert timed == rebuilt and after["creates"] == warm["creates"] + len(RECOGNITION)
    snapshot(c, report, "asr.done", trim=True)
    return target, captions


def run(args, root):
    sys.path.insert(0, str(args.release / "SDK"))
    from client import Client, install_services
    host = args.release / "Cutrans 0.46.app/Contents/MacOS/cutrans-headless"
    plugins = args.release / "Plugins"
    home = root / "profile"
    proof = Path(os.environ["CUTRANS_PROOF_DIR"]) / "voice-instances.json"
    report = dict(host=sha256(host.read_bytes()).hexdigest(), events=[],
                  takes={}, recognition={}, packages={})
    assert report["host"] == json.loads((args.release / "frozen.json").read_bytes())["headless"]

    def connect(budget=None):
        c = Client(host, home=home, mode="isolated")
        c.env.pop("CUTRANS_RUNTIME", None)
        c.env.update(HOME=str(root), CFFIXED_USER_HOME=str(root), TMPDIR=str(root) + "/",
                     CUTRANS_INSTANCE_IDLE_MS="600000")
        if budget is not None:
            c.env.update(CUTRANS_INSTANCE_BYTES=str(budget))
        else:
            c.env.pop("CUTRANS_INSTANCE_BYTES", None)
        return c

    def save():
        proof.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")

    inputs = []
    install_services(host, home, plugins, env=connect().env, services=["mcp", "encode.wav"])
    with connect() as c:
        process = c.process
        for name in ("ct.media", "ct.singing.voice", "ct.score.sheet", "ct.listen", "ct.singing",
                     "ct.timeline", "ct.singing.editor", "ct.speech", "ct.speech.samples", "ct.tts", "ct.subtitle"):
            receipt, = (args.release / "Packages" / name).glob("*/package.json")
            inputs.append(receipt.parent)
        inputs.extend(fixtures(root, plugins, args.banks, args.models))
        for folder in inputs:
            manifest = json.loads((folder / "package.json").read_bytes())
            report["packages"][manifest["name"]] = manifest["digest"]
            c.call("install", path=str(folder))
        c.call("env.create", environment=TITLE)
        space = c.call("open", environment=TITLE)["space"]
        song = banks(c, space, root, report)
        save()
        target, captions = speech(c, space, report)
        flushed = c.call("env.flush", space=space)
        environment = json.loads((home / "Environments" / TITLE / "environment.json").read_bytes())
        dependencies = report["dependencies"] = sorted(environment["plugins"])
        assert BANKS in dependencies and not {MODELS, "probe.adapter", "ct.speech.samples"}.intersection(dependencies)
        save()
    assert process.returncode == 0

    with connect(budget=0) as c:
        process = c.process
        space = c.call("open", environment=TITLE)["space"]
        assert c.call("read", space=space, id=song)["revision"] == flushed["revision"]
        assert sha256(audio(c, space, song)).hexdigest() == report["bankPcm"]["a"]
        expected = report["takes"]["gsv.cold"]["pcm"]
        assert sha256(audio(c, space, target, frames=RATE * 6)).hexdigest() == expected
        before = snapshot(c, report, "private.reopen")
        assert not before["entries"] and before["rejected"] > 0
        actual, low = synthesize(c, space, target, report, "private.gsv")
        assert actual == expected and not low["entries"] and low["rejected"] > before["rejected"]
        actual, low = recognize(c, space, captions, report, "private.asr")
        assert actual == report["recognition"]["asr.cold"]["wordsAndTiming"] and not low["entries"]
        assert low["creates"] == 0 and low["rejected"] >= 2 + len(RECOGNITION)
    assert process.returncode == 0
    save()
    # A nonzero budget allows opening a GSV session, but cannot retain the
    # first large archive. Run the private path twice and check the partial
    # dictionaries do not grow. MLX buffers exceed the same budget at open.
    with connect(budget=128 << 20) as c:
        process = c.process
        space = c.call("open", environment=TITLE)["space"]
        actual, partial = synthesize(c, space, target, report, "partial.gsv")
        assert actual == expected and partial["creates"] == partial["idle"] == 1
        assert partial["bytes"] < 128 << 20 and partial["scratch"]["peakBytes"] > 1 << 30
        again, repeated = synthesize(c, space, target, report, "partial.repeat")
        assert again == expected and repeated["hits"] == 1
        assert repeated["bytes"] == partial["bytes"]
        assert repeated["unknownCount"] == partial["unknownCount"] == 1
        snapshot(c, report, "partial.gsv.trim", trim=True)
        actual, fallback = recognize(c, space, captions, report, "partial.asr")
        assert actual == report["recognition"]["asr.cold"]["wordsAndTiming"]
        assert fallback["failures"] >= repeated["failures"] + 2
        assert not {row["kind"] for row in fallback["entries"]} & {"qwen3-asr/2", "qwen3-forced-aligner/2"}
        snapshot(c, report, "partial.asr.trim", trim=True)
    assert process.returncode == 0
    report["complete"] = True
    save()
    print(proof)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, required=True)
    parser.add_argument("--banks", type=Path, nargs=2, required=True)
    parser.add_argument("--models", type=Path, required=True)
    options = parser.parse_args()
    options.release = options.release.resolve()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as work:
        run(options, Path(work))
