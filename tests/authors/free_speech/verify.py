"""Rebuild the speech provider and exercise the frozen package through MCP and NanoUI."""
import base64
import ctypes
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import wave


HERE = Path(__file__).resolve().parent
PROVIDER = "solo.mandarin"
RELEASE = Path(sys.argv[1]).resolve()
SDK = RELEASE / "SDK"
BIN = RELEASE / "Cutrans 0.49.app/Contents/MacOS"
HEADLESS = BIN / "cutrans-headless"
PLUGINS = RELEASE / "Plugins"
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"])
ENVIRONMENT = "小词表盲测"
sys.path.insert(0, str(SDK))
from client import Client, install_services
from automation import Pause


def digest(data):
    return hashlib.sha256(data).hexdigest()


def compile_voice(tmp):
    plugin = HERE / PROVIDER
    cti = tmp / (PROVIDER + ".cti")
    subprocess.run([sys.executable, "-B", SDK / "pack.py", plugin, cti, "--lib",
                    SDK / "deps/ct.speech"], check=True, cwd=tmp)
    source = {p.name: digest(p.read_bytes()) for p in [*sorted(plugin.iterdir()), cti]}
    print("freeze", source, flush=True)
    lib = tmp / "reference.dylib"
    subprocess.run([os.environ.get("ZIG", "zig"), "build-lib", "-dynamic", "-O", "ReleaseFast",
                    "-fllvm", HERE / "reference.zig", "-femit-bin=" + str(lib)], check=True, cwd=tmp)
    reference = ctypes.CDLL(str(lib)).reference
    reference.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_uint8, ctypes.c_void_p, ctypes.c_size_t]
    reference.restype = ctypes.c_size_t

    def pcm(text, quick=False):
        utf8 = text.encode()
        samples = ctypes.create_string_buffer(1024 * 1024)
        size = reference(utf8, len(utf8), int(quick), samples, len(samples))
        return bytes(samples.raw[:size])
    assert not pcm("测试") and not pcm("。") and not pcm("妈" * 1001)
    return cti, source, pcm


SENTENCES = ["妈妈爱我", "我爱妈妈", "爸爸爱我", "你好", "小猫来了吗"]
FAST = "你好，妈妈爱我"
BASE = {"ct.tts", "ct.media", "ct.speech"}


def wait(c, space, job):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        status = c.call("job.status", space=space, job=job)
        if status["status"] not in ("queued", "running"):
            return status
        time.sleep(.02)
    raise TimeoutError(job)


def desktop(tmp, home, create):
    shot = "adopted.png" if create else "reopen.png"
    targets = tmp / "targets.json"
    commands = ["resize:1240x900", "id:composition/1", "id:tab/inspector", "live:0.2"]
    if create:
        gate = Pause(tmp)
        commands += ["id:action/synthesize", "id:argument/synthesize/field/provider",
                     "id:argument/synthesize/option/provider/solo.mandarin",
                     "id:argument/synthesize/option/options/pace/quick",
                     "snap:" + str(tmp / "choice.png"), "id:submit/synthesize",
                     "id:tab/tasks", gate.step, "live:0.1", "click:采纳", "live:0.2", "id:tab/inspector"]
    commands += ["live:0.3", "targets:" + str(targets)]
    args = [BIN / "cutrans", "--studio", "--silent", "--environment", ENVIRONMENT,
            "--nanoui-snapshot=" + str(tmp / shot), "--nanoui-script=" + ";".join(commands)]
    proc = subprocess.Popen(args, cwd=tmp, text=True, stdout=subprocess.PIPE,
                            env=dict(os.environ, CUTRANS_HOME=str(home)))
    try:
        if create:
            gate.wait(proc)
            try:
                with Client(HEADLESS, home=home, mode="attach") as c:
                    space = c.call("open", environment=ENVIRONMENT)["space"]
                    jobs = c.call("job.list", space=space)["jobs"]
                    job, = [j for j in jobs if j["name"] == "synthesize"]
                    status = wait(c, space, job["job"])
                    assert status["status"] == "ready" and status["stagedCount"] == 1, status
                    assert c.call("read", space=space, id=1)["value"]["segments"][0]["asset"] == 0
            finally:
                gate.resume()
        out, _ = proc.communicate(timeout=30)
        assert proc.returncode == 0, out[-1000:]
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    fields = {r["id"].rsplit("/", 1)[-1]: r["value"] for r in json.loads(targets.read_bytes())
              if r["id"].startswith("field/segments/")}
    print("desktop", fields)
    assert fields["provider"] == PROVIDER and "pace=quick" in fields["recipe"]
    assert fields["text"] == FAST
    return fields


def providers(c, loc):
    result = c.call("candidates", **loc, action="synthesize", path="/provider")
    return [item["value"] for item in result["items"] if item["value"]]


def identity(home, upstream):
    file, = (home / "Packages" / upstream.stem).glob("*/" + upstream.name)
    assert file.read_bytes() == upstream.read_bytes()
    receipt = json.loads((file.parent / "package.json").read_bytes())
    info, = receipt["files"]
    assert receipt["name"] == upstream.stem and info["path"] == file.name
    assert info["sha256"] == digest(file.read_bytes()) and info["size"] == file.stat().st_size
    return {"cti": info["sha256"], "version": file.parent.name, "digest": receipt["digest"]}


def generate(c, space):
    args = {"provider": PROVIDER, "options": {"pace": "normal"}}
    first = c.call("create", space=space, plugin="ct.tts", title="快读",
                   values={"segments": [{"text": FAST}]})
    assert first["id"] == 1
    second = c.call("create", space=space, plugin="ct.tts", title="换词和调序",
                    values={"segments": [{"text": t, "start": i * 2} for i, t in enumerate(SENTENCES)]})
    at = dict(space=space, id=second["id"])
    assert providers(c, at) == [PROVIDER]
    schema = c.call("candidates", **at, action="synthesize", args={"provider": PROVIDER}, path="")["schema"]
    assert schema["fields"]["options"]["fields"]["pace"]["enum"] == ["normal", "quick"]
    before = c.call("read", **at)
    job = c.call("job.start", **at, name="synthesize", args=args, revision=before["revision"])["job"]
    status = wait(c, space, job)
    assert status["status"] == "ready" and status["stagedCount"] == len(SENTENCES), status
    assert c.call("read", **at) == before
    saved = c.call("job.commit", space=space, job=job)
    after = c.call("read", **at)
    assert saved["createdAssets"] == [r["asset"] for r in after["value"]["segments"]]
    assert saved["revision"] == before["revision"] + 1 == after["revision"]
    return saved


def check_failure(c):
    draft = c.call("blank")["space"]
    obj = c.call("create", space=draft, plugin="ct.tts",
                 values={"segments": [{"text": "你好"}, {"text": "测试"}]})
    at = dict(space=draft, id=obj["id"])
    old = c.call("read", **at)
    job = c.call("job.start", **at, name="synthesize", revision=old["revision"],
                 args={"provider": PROVIDER, "options": {"pace": "normal"}})["job"]
    outcome = wait(c, draft, job)
    assert outcome["status"] == "failed" and outcome["stagedCount"] == 0, outcome
    assert "未收录" in outcome["error"]
    assert c.call("read", **at) == old
    c.call("close", space=draft)
    return outcome["error"]


def validate_audio(c, space, tmp, reference, filename, row, ident, fast):
    path = tmp / filename
    c.call("asset.export", space=space, id=row["asset"], path=str(path))
    pace = "quick" if fast else "normal"
    assert row["recipe"] == f"solo.mandarin/v1 zh 24000Hz pace={pace}"
    assert row["provider"] == PROVIDER
    with wave.open(str(path), "rb") as audio:
        assert (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) == (1, 2, 24000)
        pcm = audio.readframes(audio.getnframes())
    expected = reference(row["text"], fast)
    assert expected and expected == pcm, (row, digest(expected), digest(pcm))
    samples = memoryview(pcm).cast("h")
    assert 6000 < max(map(abs, samples)) < 30000
    observed = c.call("observe", space=space, id=ident,
                      request=dict(t=row["start"], rate=24000, frames=len(samples)))
    wav = base64.b64decode(observed["audio"])
    assert wav.startswith(b"RIFF") and observed["channels"] == 1
    offset = wav.index(b"data") + 8
    rendered = memoryview(wav)[offset:].cast("f")
    assert len(rendered) == len(samples)
    error = max(abs(v - x / 32768) for v, x in zip(rendered, samples))
    assert error == 0, error
    return dict(record=row, file=filename, frames=len(samples), pcm_sha256=digest(pcm),
                wav_sha256=digest(path.read_bytes()), projection_sha256=digest(wav),
                max_projection_error=error, native_bit_equal=True)


def check_env(c, tmp, reference, installed):
    tmp.mkdir()
    space = c.call("open", environment=ENVIRONMENT)["space"]
    reports = []
    for ident, texts, fast in [(1, [FAST], True), (2, SENTENCES, False)]:
        loc = dict(space=space, id=ident)
        assert providers(c, loc) == ([PROVIDER] if installed else [])
        rows = c.call("read", **loc)["value"]["segments"]
        assert [row["text"] for row in rows] == texts
        for i, row in enumerate(rows):
            name = "quick.wav" if fast else f"line{i + 1}.wav"
            reports.append(validate_audio(c, space, tmp, reference, name, row, ident, fast))
    status = c.call("env.flush", space=space)
    assert status["revision"] == status["savedRevision"] and not status["pending"]
    return reports, status["revision"]


def compare_words(tmp):
    def pcm(num):
        with wave.open(str(tmp / f"line{num}.wav"), "rb") as w:
            return w.readframes(w.getnframes())

    mom, switched, dad = pcm(1), pcm(2), pcm(3)
    assert len(mom) == len(switched) and mom != switched
    # The unaltered suffix 爱我 spans 271 + 347 + 45 ms.
    tail = (271 + 347 + 45) * 24 * 2
    assert mom[-tail:] == dad[-tail:] and mom[:-tail] != dad[:-tail]
    # 爱 occupies the same samples even when moved from third to second position.
    start1, start2 = (296 + 188) * 48, 347 * 48
    assert mom[start1:start1 + 271 * 48] == switched[start2:start2 + 271 * 48]
    return dict(shared_suffix_frames=tail // 2, moved_frames=271 * 24)


def main(tmp):
    cti, source, reference = compile_voice(tmp)
    home = tmp / "User"
    assert not home.exists()
    upstream = PLUGINS / "ct.tts.cti"
    sha = json.loads((PLUGINS / "index.json").read_bytes())["ct.tts"]["sha256"]
    assert digest(upstream.read_bytes()) == sha
    services = install_services(HEADLESS, home, PLUGINS, services=["gui", "mcp", "encode.wav"])
    with Client(HEADLESS, home=home, mode="isolated") as c:
        for name in ["ct.media", "ct.speech", "ct.tts", PROVIDER]:
            path = cti if name == PROVIDER else PLUGINS / (name + ".cti")
            result = c.call("install", path=str(path))
            assert result["name"] == name
        installed = sorted(p["name"] for p in c.call("plugins")["plugins"])
        assert set(installed) == set(services) | BASE | {PROVIDER}
        tts = identity(home, upstream)
        provider = identity(home, cti)
        assert tts["cti"] == sha and provider["cti"] == source[cti.name]
        rejected = check_failure(c)
        c.call("env.create", environment=ENVIRONMENT)
        space = c.call("open", environment=ENVIRONMENT)["space"]
        committed = generate(c, space)
        c.call("env.flush", space=space)
    fields = desktop(tmp, home, True)
    with Client(HEADLESS, home=home, mode="isolated") as c:
        before, revision = check_env(c, tmp / "first", reference, True)
        assert revision == committed["revision"] + 1
    word_test = compare_words(tmp / "first")
    doc = home / "Environments" / ENVIRONMENT / "environment.json"
    disk = doc.read_bytes()
    packages = json.loads(disk)["plugins"]
    assert set(packages) == BASE and packages["ct.tts"] == tts["digest"], packages
    with Client(HEADLESS, home=home, mode="isolated") as c:
        c.call("uninstall", plugin=PROVIDER)
    assert not list((home / "Packages" / PROVIDER).glob("*/*.cti"))
    assert desktop(tmp, home, False) == fields
    with Client(HEADLESS, home=home, mode="isolated") as c:
        assert sorted(p["name"] for p in c.call("plugins")["plugins"]) == sorted(set(installed) - {PROVIDER})
        after, revision2 = check_env(c, tmp / "again", reference, False)
    assert before == after and revision2 == revision and doc.read_bytes() == disk
    assert tts == identity(home, upstream)
    assert len(reference(FAST, True)) < len(reference(FAST, False))
    report = dict(source=source, packages=installed, ct_tts=tts, provider=provider, on_disk=packages, revision=revision,
                  GUI=fields, MCP=committed, rejected=rejected, word_test=word_test, checks=before,
                  reopened_after_uninstall=True)
    for img in ["choice.png", "adopted.png", "reopen.png"]:
        shutil.copyfile(tmp / img, PROOF / img)
    for row in before:
        shutil.copyfile(tmp / "first" / row["file"], PROOF / row["file"])
    (PROOF / "result.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print("passed", PROOF / "result.json")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as root:
        main(Path(root))
