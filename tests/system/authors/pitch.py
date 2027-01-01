"""Public SDK-only build. Compare full, segmented and random Float32 pulls on the host."""
import argparse
import array
import base64
import hashlib
import json
import math
import os
from pathlib import Path
import random
import shutil
import statistics
import struct
import subprocess
import sys
import tempfile
import time
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services
from sdk_fixture import copy_sdk
from playback.audio_meter import check_device, check_pcm, live_revision, now_ns, wait_frames, wait_update

ROOT = Path(__file__).resolve().parents[3]
HERE = Path(__file__).resolve().parents[1]
FS, ORIGIN = 48000, 576001
TOTAL, BLOCK = 40 * FS, 1600
TAIL = ORIGIN + TOTAL - BLOCK
ENVIRONMENT = "pitch32"
PYTHON = [sys.executable, "-B"]


def sha(data):
    return hashlib.sha256(data).hexdigest()


def build(work, sdk_root, kernel):
    sdk = copy_sdk(sdk_root, work / "SDK")
    source = shutil.copytree(ROOT / "examples/pitch_adapter", work / "author")
    # No app, build caches, recordings or projects from the independent software.
    for path in sorted((kernel / "src").rglob("*.zig")):
        target = source / "tune/pitch" / path.relative_to(kernel / "src")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
    shutil.copyfile(kernel / "NOTICE.md", source / "tune/NOTICE.md")
    packages = []
    for directory in (sdk / "deps/ct.media", source / "tone", source / "tune"):
        name = json.loads((directory / "plugin.json").read_text())["name"]
        archive = work / (name + ".cti")
        deps = [] if directory == sdk / "deps/ct.media" else ["--lib", sdk / "deps/ct.media"]
        subprocess.run([*PYTHON, sdk / "pack.py", directory, archive, *deps], cwd=work, check=True)
        packages.append(archive)
    sys.path.insert(0, str(sdk))
    return packages


def request(first, frames, rate=FS):
    return dict(t=first / rate, frames=frames, rate=rate)


def elapsed_ms(begin):
    return round((time.perf_counter_ns() - begin) / 1e6, 3)


def timings(samples):
    return dict(count=len(samples), median_ms=round(statistics.median(samples), 4), max_ms=max(samples))


def check_tuning(pcm, rate, shift):
    # A simple spectral check at the expected frequency catches a dry bypass even
    # when all block hashes agree with each other.
    samples = array.array("f", pcm[:rate])  # 1/4 second, 4 bytes per sample
    def power(hz):
        step = 2 * math.pi * hz / rate
        return sum(
            sum(x * f(i * step) for i, x in enumerate(samples)) ** 2 for f in (math.cos, math.sin))
    target = 200 * (2 ** (shift / 12))
    assert power(target) > max(100, 10 * power(200)), (rate, target)


def compare(render, engine, rate):
    # Leave room beyond the resampling filter's ringing for a silence check.
    start = math.floor(ORIGIN * rate / FS) - 1024
    count = 40 * rate + 2200
    end = start + count
    middle = round((ORIGIN + TOTAL // 2 + 12345) * rate / FS)
    def pull(first, n):
        data = render(request(first, n, rate))
        assert len(data) == n * 4
        return data
    full = pull(start, count)
    assert full[:256 * 4] == full[-256 * 4:] == bytes(256 * 4)
    assert pull(-1207, 901) == bytes(901 * 4)
    for seconds, shift in ((3, 1), (38, 3)):
        check_tuning(full[seconds * rate * 4:(seconds * 4 + 1) * rate], rate, shift)
    def matches(first, n):
        begin = time.perf_counter_ns()
        block = pull(first, n)
        duration = elapsed_ms(begin)
        idx = (first - start) * 4
        expected = full[idx:idx + len(block)]
        if block != expected:
            i = next(i for i, (x, y) in enumerate(zip(block, expected)) if x != y)
            raise AssertionError((engine, rate, first, n, "different sample", first + i // 4))
        return duration

    # Include one-frame windows, new sessions at the note join and a block
    # straddling the join. Changing block sizes must preserve the complete signal.
    cuts = {start, start + 1, start + 1025, middle - 741, middle + 623, end - 1177, end}
    rng = random.Random(31)
    i = start
    while i < end:
        cuts.add(i)
        i += rng.randint(rate // 3, 2 * rate)
    cuts = sorted(cuts)
    for a, b in zip(cuts, cuts[1:]):
        matches(a, b - a)
    matches(middle, 173)
    matches(middle - 311, 311)
    samples = [matches(rng.randrange(start, end - BLOCK), BLOCK) for _ in range(24)]
    continuous = [matches(end - 1177 - 24 * BLOCK + i * BLOCK, BLOCK) for i in range(24)]
    return dict(frames=count, sha256=sha(full), cuts=len(cuts)-1,
                seeks=timings(samples), sequential=timings(continuous))


def decode(reply, q):
    wav = base64.b64decode(reply["audio"], validate=True)
    assert wav[:4] == b"RIFF" and wav[8:12] == b"WAVE"
    offset = 12
    fmt = pcm = None
    while offset + 8 <= len(wav):
        name, size = struct.unpack_from("<4sI", wav, offset)
        offset += 8
        if name == b"fmt ":
            fmt = struct.unpack_from("<HHIIHH", wav, offset)
        elif name == b"data":
            pcm = wav[offset:offset + size]
        offset += size + (size & 1)
    assert fmt == (3, 1, q["rate"], q["rate"] * 4, 4, 32), fmt
    assert pcm and len(pcm) == q["frames"] * 4
    return pcm


def audition(proof, name, pcm):
    values = array.array("f", pcm)
    assert all(math.isfinite(x) for x in values)
    with wave.open(str(proof / (name + ".wav")), "wb") as file:
        file.setparams((1, 2, FS, 0, "NONE", ""))
        file.writeframes(array.array("h", (round(max(-1, min(1, x)) * 32767) for x in values)).tobytes())


def playback(c, space, ids, report, work, on_playing):
    def render(item, first, count):
        q = request(ORIGIN + first, count)
        return decode(c.call("observe", space=space, id=item, request=q), q)

    # Run both synthesis engines on the actual host. The two clips share
    # the same source and adopted analysis but have separate editable notes.
    old = {name: render(item, 0, TOTAL) for name, item in ids.items()}
    sessions = {}
    for name, item in ids.items():
        begin = now_ns()
        started = c.call("playback.start", space=space, id=item, t=ORIGIN/FS, silent=True)
        assert begin <= started["startedNs"] <= now_ns()
        sessions[name] = started["session"]
    assert len(set(sessions.values())) == 2
    if on_playing is not None:
        on_playing()
    print("40 s device playback", sessions, flush=True)
    # Analyse the same source again without adopting the result. Import an
    # unrelated 128 MiB binary asset while analysis and playback are active.
    # Both streams must play through this revision without a PCM switch.
    path = work / "import.f32"
    digest = hashlib.sha256()
    block = old["waveform"][:1 << 20]
    with path.open("wb") as file:
        for _ in range(128):
            file.write(block)
            digest.update(block)
    pre = {name: wait_frames(c, session, FS) for name, session in sessions.items()}
    def call(op, **kwargs):
        return c.call(op, space=space, **kwargs)
    begin = now_ns()
    job = call("job.start", id=ids["waveform"], name="analyze", args={})["job"]
    while (state := call("job.status", job=job))["status"] == "queued":
        assert now_ns() - begin < 5_000_000_000
        time.sleep(.005)
    assert state["status"] == "running", state
    revision = call("state")["revision"]
    sent = now_ns()
    asset = call("asset.import", revision=revision, path=str(path))
    import_ns = now_ns() - sent
    assert asset["sha"] == digest.hexdigest() and asset["size"] == path.stat().st_size, asset
    sent = now_ns()
    saved = call("env.flush")
    flush_ns = now_ns() - sent
    assert not saved["pending"] and saved["savedRevision"] == revision + 1 and not saved["error"], saved
    while (state := call("job.status", job=job))["status"] in ("queued", "running"):
        assert now_ns() - begin < 35_000_000_000
        time.sleep(.02)
    assert state["status"] == "ready", state
    duration = now_ns() - begin
    call("job.discard", job=job)
    late = {name: c.call("playback.status", session=session) for name, session in sessions.items()}
    advance = {}
    for name, state in late.items():
        check_device(state)
        advance[name] = state["outputFrames"] - pre[name]["outputFrames"]
        assert advance[name] > 0 and state["switches"] == 0 and state["skippedUpdates"] == 1, state
    report["during_playback"] = dict(import_ns=import_ns, asset_size=asset["size"], asset_sha=asset["sha"],
                                     flush_ns=flush_ns, saved=saved, analysis_observed_ns=duration,
                                     discarded=True, output_frames=advance)
    print("During playback", report["during_playback"], flush=True)
    edits = {}
    for name, item in ids.items():
        session = sessions[name]
        before = wait_frames(c, session, 39 * FS)
        check_device(before)
        assert before["switches"] == 0, before
        revision = c.call("state", space=space)["revision"]
        sent = now_ns()
        c.call("patch", space=space, id=item, revision=revision,
               patches=[dict(op="replace", path="/notes/@tail/shift", value=-2)])
        edits[name] = dict(command_at_frame=before["outputFrames"],
                           command_ns=sent, patch_round_trip_ns=now_ns() - sent,
                           edit_to_observed_update_ns=wait_update(c, session, sent))
    for name, session in sessions.items():
        wait_frames(c, session, TOTAL)
        stats = c.call("playback.stop", session=session)
        check_device(stats)
        assert stats["switches"] == 1 and stats["skippedUpdates"] == 2, stats
        stats.update(edits[name])
        stats["edit_to_callback_ns"] = stats["startedNs"] + stats["firstUpdateNs"] - stats["command_ns"]
        assert 0 < stats["edit_to_callback_ns"] <= stats["edit_to_observed_update_ns"], stats
        report["engines"][name]["playback"] = stats
    for name, item in ids.items():
        stats = report["engines"][name]["playback"]
        cut = stats["firstUpdateFrame"]
        frames = stats["outputFrames"]
        assert stats["command_at_frame"] <= cut < TOTAL and frames >= TOTAL, stats
        new = render(item, cut, frames-cut)
        assert old[name][cut*4:] != new[:(TOTAL-cut)*4]
        stats["reference_checksum"] = check_pcm(stats["checksum"], frames, live_revision(old[name], new, stats))
        print(name, stats, flush=True)


def host_test(args, work, packages, proof, on_playing=None):
    from client import Client
    home = work / "profile"
    prepare_services(args.host, home, runtime=args.runtime)
    def session():
        client = Client(args.host, home=home, mode="isolated")
        client.env.update(CUTRANS_RUNTIME=str(args.runtime), HOME=str(work), TMPDIR=str(work) + "/")
        return client
    def call(op, **kw):
        return c.call(op, space=s, **kw)
    def observe(q, item=None):
        return decode(call("observe", request=q, id=tune if item is None else item), q)
    def patch(edits, revision=None):
        if revision is None:
            revision = call("state")["revision"]
        return call("patch", revision=revision, id=tune, patches=[
            dict(op="replace", path=path, value=value) for path, value in edits.items()])
    def values():
        return call("state")["comps"][str(tune)]["values"]
    report = {"host_sha256": sha(args.host.read_bytes()), "runtime_sha256": sha(args.runtime.read_bytes()),
              "engines": {}}
    with session() as c:
        for archive in packages:
            assert c.call("install", path=str(archive))["name"] == archive.stem
        c.call("env.create", environment=ENVIRONMENT)
        s = c.call("open", environment=ENVIRONMENT)["space"]
        tone = call("create", plugin="test.vowel32")["id"]
        tune = call("create", plugin="test.pitch32", values={"source": tone})["id"]
        begin = time.perf_counter_ns()
        job = call("job.start", id=tune, name="analyze", args={})["job"]
        while True:
            result = call("job.status", job=job)
            if result["status"] not in ("running", "queued"):
                break
            assert elapsed_ms(begin) < 60000, result
            time.sleep(.02)
        report["analysis_to_ready_ms"] = elapsed_ms(begin)
        assert result["status"] == "ready" and not result["stale"], result
        assert values()["analysis"] == 0
        q = request(ORIGIN, BLOCK)
        proposed = decode(call("job.observe", job=job, request=q), q)
        assert values()["analysis"] == 0
        committed = call("job.commit", job=job)
        asset = values()["analysis"]
        assert asset > 0 and len(committed["createdAssets"]) == 1
        begin = time.perf_counter_ns()
        assert observe(q) == proposed
        report["first_observe_after_commit_ms"] = elapsed_ms(begin)
        call("undo")
        assert values()["analysis"] == 0
        call("redo")
        assert values()["analysis"] == asset
        patch({"/notes/@head/shift": 0, "/notes/@tail/shift": 0})
        for first in (ORIGIN - 234, ORIGIN + 31203, TAIL + 171):
            q = request(first, BLOCK)
            assert observe(q) == observe(q, tone)
        excerpt = request(TAIL + BLOCK - FS, FS)
        audition(proof, "dry", observe(excerpt))
        patch({"/notes/@head/shift": 1, "/notes/@tail/shift": 1, "/boundary": 12345})
        ids = {}
        for engine in ("waveform", "model"):
            if engine == "model":
                # Separate compositions share one adopted pitch asset. Later
                # device tests can change either one in a fresh isolated process.
                next_values = dict(values(), engine=engine)
                next_values["notes"][1]["shift"] = 1
                tune = call("create", plugin="test.pitch32", values=next_values)["id"]
            ids[engine] = tune
            before = observe(request(TAIL, BLOCK))
            revision = call("state")["revision"]
            begin = time.perf_counter_ns()
            patch({"/notes/@tail/shift": 3}, revision=revision)
            commit = elapsed_ms(begin)
            after = observe(request(TAIL, BLOCK))
            timings_ms = elapsed_ms(begin)
            assert before != after
            call("undo")
            assert observe(request(TAIL, BLOCK)) == before
            call("redo")
            assert observe(request(TAIL, BLOCK)) == after
            audition(proof, engine, observe(excerpt))
            results = report["engines"][engine] = dict(
                patch_ms=commit, patch_to_tail_block_ms=timings_ms, rates={})
            for rate in (44100, 48000, 96000):
                results["rates"][rate] = compare(observe, engine, rate)
                print(engine, rate, results["rates"][rate], flush=True)
        saved = values()
    with session() as c:
        s = c.call("open", environment=ENVIRONMENT)["space"]
        assert values() == saved and saved["analysis"] == asset
        assert observe(request(TAIL, BLOCK)) == after
        report["reopened"] = True
        if args.device:
            playback(c, s, ids, report, work, on_playing)
    if args.playback:
        for engine, item in ids.items():
            command = [*PYTHON, HERE / "playback/playback.py", "--environment", ENVIRONMENT,
                       "--id", str(item), "--start", str(ORIGIN / FS), "--duration", "40",
                       "--edit-after", "39", "--edit-path", "/notes/@tail/shift", "--edit-value", "-2"]
            env = dict(os.environ, CUTRANS_HOME=str(home), CUTRANS_RUNTIME=str(args.runtime))
            print("Starting 40 s playback", engine, flush=True)
            stats = json.loads(subprocess.check_output(command, env=env))
            print(engine, stats, flush=True)
            report["engines"][engine]["playback"] = stats
            assert stats["first_signal_ns"] and stats["edit_to_signal_ns"] and stats["peak"] > 0, stats
            assert stats["underruns"] == stats["missing_frames"] == 0, stats
    return report


def main(argv=None, on_playing=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--kernel", type=Path, default=ROOT.parent / "调音插件开发")
    p.add_argument("--sdk", type=Path, default=ROOT / "sdk")
    p.add_argument("--host", type=Path)
    p.add_argument("--runtime", type=Path)
    sink = p.add_mutually_exclusive_group()
    sink.add_argument("--playback", action="store_true", help="use a local probe with simulated callbacks")
    sink.add_argument("--device", action="store_true", help="use the supplied host with silent hardware output")
    args = p.parse_args(argv)
    if bool(args.host) != bool(args.runtime) or (args.playback or args.device) and not args.host:
        p.error("host tests require --host and --runtime")
    sys.path.insert(0, str(ROOT / "tools"))
    from freeze import release, verify
    if any(path and path.resolve().is_relative_to(release) for path in (args.sdk, args.host, args.runtime)):
        verify()
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        work = Path(tmp)
        os.environ.update(TMPDIR=tmp)
        packages = build(work, args.sdk.resolve(), args.kernel.resolve())
        report = dict(analysis_rate=FS, origin=ORIGIN, total=TOTAL, block=BLOCK,
                      packages={p.stem: sha(p.read_bytes()) for p in packages})
        if args.host:
            args.host, args.runtime = args.host.resolve(), args.runtime.resolve()
            if not args.host.is_relative_to(release):
                args.host = shutil.copy2(args.host, work / args.host.name)
            report.update(host_test(args, work, packages, proof, on_playing))
            name = "pitch-host.json"
        else:
            from authors import pitch_mock
            report.update(pitch_mock.run(work, packages, compare))
            name = "pitch-mock.json"
    path = proof / name
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(path)


if __name__ == "__main__":
    main()
