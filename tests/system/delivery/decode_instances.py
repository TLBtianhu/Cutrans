"""Verify shared, rejected and rebuilt movie inputs on a signed headless runtime.

Run inside a managed task with --release DIR. Only request PCM and pixels.
One round also checks exact-size reuse, eviction and a one-byte shortfall.
Repeat with --rounds 6 for alternating fresh processes and isolated profiles.
No device or playback session is opened. Elapsed times include MCP transfer.
Use delivery/decode.py --concurrent after a single-lane run for the 4K
fixture that retires the index before either private cursor must finish.

runtime.trim retires idle index objects. A private reader still owns its
immutable input while in use, so the process footprint can remain higher
than the index budget. Report retained, scratch, detached and physical memory separately.
"""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
import tempfile
from time import monotonic, perf_counter_ns, sleep

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from frontends.runtime import Peer
from performance.desktop_actions import background, memory
from service_fixture import install_packages


def movies(work, ffmpeg):
    # Keep length, track layout, video and filename constant. Flip only the
    # sign of short impulses to catch keys made from names, ids or sizes.
    paths = []
    for label, sign in (("positive", "0.7"), ("negative", "-0.7")):
        folder = work / label
        folder.mkdir()
        dest = folder / "input.mov"
        subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i",
                        "testsrc2=size=320x180:rate=24:duration=2", "-f", "lavfi", "-i",
                        rf"aevalsrc=eq(mod(n\,419)\,12)*{sign}:s=48000:d=2",
                        "-c:v", "libx264", "-g", "48", "-bf", "3", "-pix_fmt", "yuv420p",
                        "-threads", "1", "-c:a", "pcm_s16le", dest], check=True)
        paths.append(dest)
    assert paths[0].stat().st_size == paths[1].stat().st_size
    assert paths[0].read_bytes() != paths[1].read_bytes()
    return paths


def sample(client, target, tick=0, **request):
    space, number = target
    start = perf_counter_ns()
    row = client.call("observe", space=space, id=number, stats=True,
                      request=dict(t=tick / 24, **request))
    elapsed = perf_counter_ns() - start
    assert row["stats"]["renders"] == 1, row["stats"]
    if row.get("frame"):
        assert client.call("frame.release", space=space, frame=row["frame"])["released"]
    return {k: sha256(base64.b64decode(row[k], validate=True)).hexdigest()
            for k in ("image", "audio") if k in row}, elapsed


def close_readers(owner, targets):
    for space, _ in targets:
        owner.call("close", space=space)
    trimmed = owner.call("runtime.trim")["trimmed"]
    deadline = monotonic() + 5
    while True:
        stats = owner.call("runtime.resources")
        if not stats["detached"]["bytes"] and not stats["detached"]["unknownCount"]:
            break
        assert monotonic() < deadline, stats
        sleep(.01)
    assert not stats["bytes"] and not stats["unknownCount"] and stats["creates"] == stats["destroys"]
    for group in ("scratch", "detached"):
        memory_stats = stats[group]
        assert not memory_stats["leaks"] and not memory_stats["bytes"] and not memory_stats["unknownCount"]
        assert memory_stats["allocations"] == memory_stats["releases"], memory_stats
    return trimmed


def check(owner, a, b, paths, shared):
    report, results = {}, {}

    def snapshot(label, count):
        info = owner.call("runtime.resources", instances="all")
        assert info["device"]["starts"] == info["leases"] == 0, info
        assert len(info["entries"]) == (count if shared else 0), info
        for entry in info["entries"]:
            assert (entry["provider"], entry["kind"], entry["mode"], entry["status"]) == (
                "ct.decode", "media-index/1", "shared", "idle"), entry
            # Index holds one pointer and two tickets (five words).
            assert entry["managedBytes"] == 40 and entry["bytes"] == paths[0].stat().st_size + 40, entry
            assert entry["knownBytes"] == paths[0].stat().st_size and not entry["estimatedBytes"], entry
            assert entry["unknownCount"] == 1, entry
        assert info["bytes"] == info["idleBytes"] == sum(e["bytes"] for e in info["entries"])
        assert info["managedBytes"] + info["knownBytes"] == info["bytes"] and not info["estimatedBytes"]
        assert info["unknownCount"] == len(info["entries"])
        assert not info["scratch"]["bytes"] and not info["scratch"]["unknownCount"]
        report[label] = {k: info[k] for k in ("requests", "creates", "hits", "rejected", "failures",
                                              "destroys", "idle", "bytes", "budgetBytes", "peakBytes",
                                              "scratch", "detached", "managedBytes", "knownBytes",
                                              "unknownCount", "estimatedBytes")}
        report[label]["entries"] = info["entries"]
        report[label]["process"] = memory(owner.p.pid)
        return info

    def source(path):
        space = owner.call("blank")["space"]
        return space, owner.call("asset.import", space=space, path=str(path))["id"]

    def make(src, name="ct.decode.video"):
        space, asset = src
        return space, owner.call("create", space=space, plugin=name, values=dict(asset=asset))["id"]

    primary, duplicate, changed = map(source, (paths[0], paths[0], paths[1]))
    assert primary[1] == duplicate[1] == changed[1]
    video, other = make(primary), make(duplicate)
    combined, audio = make(duplicate, "ct.decode"), make(primary, "ct.decode.audio")
    contrast = make(changed, "ct.decode.audio")
    still = make(primary, "ct.decode.image")
    batches = [make(primary) for _ in range(6)]
    rebuilt = make(duplicate)
    image_req, pcm_req = dict(width=128, height=72), dict(rate=48000, frames=4096)
    blank, _ = sample(a, make((primary[0], 0)), **image_req)
    assert sample(a, video, -1, **image_req)[0] == blank
    bad_file = paths[0].parent / "bad.mov"
    bad_file.write_bytes(b"invalid movie input")
    malformed = make(source(bad_file))
    assert sample(a, malformed, -1, **image_req)[0] == blank
    assert not snapshot("unused", 0)["requests"]
    revisions = {s: owner.call("state", space=s)["revision"] for s, _ in (primary, duplicate, changed)}

    # The first actual request is audio only. No generator or video reader
    # is needed. The other three plugins can use the same input index.
    sound, report["firstAudioNs"] = sample(a, audio, **pcm_req)
    assert set(sound) == {"audio"}
    first = snapshot("audioOnly", 1)
    assert first["creates" if shared else "rejected"] == 1
    picture, report["firstVideoNs"] = sample(a, video, **image_req)
    assert set(picture) == {"image"}
    still_result = a.call("observe", space=still[0], id=still[1], stats=True, request=image_req)
    assert sha256(base64.b64decode(still_result["image"])).hexdigest() == picture["image"]
    a.call("frame.release", space=still[0], frame=still_result["frame"])
    for signal, expected in (("audio", sound), ("image", picture), ("both", {**sound, **picture})):
        actual, _ = sample(b, combined, signal=signal, **image_req, **pcm_req)
        assert actual == expected, signal
    same = snapshot("fourProjections", 1)
    assert not shared or (same["creates"] == 1 and same["hits"] >= 3)
    assert same["bytes"] == first["bytes"]
    opposite, _ = sample(a, contrast, **pcm_req)
    assert opposite != sound
    results.update(first=picture, audio=sound, opposite=opposite)
    setup = snapshot("differentBytes", 2)

    # Each target has a cold private cursor. Warm the command and codec paths
    # before recording. Only the shared pool budget changes.
    times = []
    for target in batches:
        row, elapsed = sample(a, target, **image_req)
        assert row == picture
        times.append(elapsed)
    report.update(freshCursorNs=times, medianNs=median(times))
    before = snapshot("beforeTrim", 2)
    counter = "hits" if shared else "rejected"
    assert before[counter] - setup[counter] == len(batches)
    assert before["bytes"] == setup["bytes"] == 2 * first["bytes"]
    assert before["peakBytes"] == before["bytes"]
    if not shared:
        assert before["detached"]["peakBytes"] >= paths[0].stat().st_size
    trimmed = owner.call("runtime.trim")
    assert trimmed["trimmed"] == (2 if shared else 0), trimmed
    after = snapshot("afterTrim", 0)
    assert not shared or after["destroys"] >= before["destroys"] + 2
    assert sample(b, rebuilt, **image_req)[0] == picture
    restored = snapshot("rebuilt", 1)
    assert not shared or restored["creates"] > before["creates"]

    # Separate compositions and MCP connections walk the same movie in
    # opposite directions. Include seeks, near steps and repeated positions.
    ticks = (0, 1, 2, 3, 34, 33, 1, 2, 15, 16, 17, 0)

    def frames(client, target, order):
        return [sample(client, target, t, **image_req)[0]["image"] for t in order]

    with ThreadPoolExecutor(2) as pool:
        forward = pool.submit(frames, a, video, ticks)
        reverse = pool.submit(frames, b, other, reversed(ticks))
        results["frames"] = forward.result()
        assert results["frames"] == reverse.result()[::-1]
    assert len(set(results["frames"])) == len(set(ticks))
    report["ticks"] = ticks
    snapshot("afterReads", 1)
    from client import ToolError
    try:
        sample(a, malformed, **image_req)
    except ToolError as error:
        assert error.payload["err"] == "PluginFailed" and "ct.decode.video" in error.payload["message"]
        report["malformed"] = dict(error=error.payload["err"], message=error.payload["message"])
    else:
        raise AssertionError("Bad movie was not rejected at its first visible sample")
    final = snapshot("afterError", 1)
    if shared:
        assert final["failures"] == 1
    assert revisions == {s: owner.call("state", space=s)["revision"] for s in revisions}
    report["unchangedRevisions"] = revisions
    close_readers(owner, (primary, duplicate, changed, malformed))
    snapshot("closed", 0)
    return report, results


def check_limits(owner, a, b, paths, budget, expected):
    # The same input in two spaces can use an exactly full retained pool.
    # A different digest must evict it before another allocation is admitted.
    size = paths[0].stat().st_size
    fits = budget == size + 40
    history = []

    def target(path):
        space = owner.call("blank")["space"]
        asset = owner.call("asset.import", space=space, path=str(path))["id"]
        return space, owner.call("create", space=space, plugin="ct.decode.audio", values=dict(asset=asset))["id"]

    original, other, changed = map(target, (paths[0], paths[0], paths[1]))
    for client, source, key in ((a, original, "audio"), (b, other, "audio"),
                                (b, changed, "opposite"), (a, original, "audio")):
        got, _ = sample(client, source, rate=48000, frames=4096)
        assert got == expected[key]
        stats = owner.call("runtime.resources")
        assert stats["budgetBytes"] == budget and stats["peakBytes"] <= budget, stats
        assert stats["bytes"] == (budget if fits else 0) and not stats["estimatedBytes"], stats
        assert stats["knownBytes"] == (size if fits else 0) and stats["managedBytes"] == (40 if fits else 0)
        assert stats["idle"] == stats["unknownCount"] == int(fits)
        assert not stats["leases"] and not stats["scratch"]["bytes"]
        history.append({k: stats[k] for k in ("requests", "creates", "hits", "failures", "rejected", "allocationDenied",
                                               "evictions", "destroys", "bytes", "managedBytes", "knownBytes", "peakBytes",
                                               "unknownCount", "scratch", "detached")})
    if fits:
        assert [h["creates"] for h in history] == [1, 1, 2, 3], history
        assert not stats["failures"] and not stats["allocationDenied"], stats
        assert stats["evictions"] == 2 and stats["hits"] == 1, stats
    else:
        # The lease reports a budget refusal, even when the first allocation
        # fitted and only the account for the encoded bytes was denied.
        assert stats["peakBytes"] == 40 and not stats["creates"], stats
        assert stats["failures"] == stats["allocationDenied"] == 4 and not stats["rejected"], stats
        assert stats["detached"]["peakBytes"] >= size, stats
    trimmed = close_readers(owner, (original, other, changed))
    assert trimmed == int(fits)
    return dict(budgetBytes=budget, samples=history, trimmed=trimmed)


def run(release, plugins, work, paths, shared, *, budget=None, expected=None):
    from client import Client, install_services

    host, = release.glob("*.app/Contents/MacOS/cutrans-headless")
    assert sha256(host.read_bytes()).hexdigest() == json.loads((release / "frozen.json").read_bytes())["headless"]
    home = work / ("shared" if shared else "private")
    env = {k: v for k, v in os.environ.items() if not k.startswith("CUTRANS_")}
    env.update(CUTRANS_HOME=str(home), HOME=str(work), CFFIXED_USER_HOME=str(work),
               TMPDIR=str(work) + "/", CUTRANS_INSTANCE_BYTES=str(budget if budget is not None else (64 << 20 if shared else 0)))
    install_services(host, home, plugins, env=env, services=["mcp", "encode.png", "encode.wav"])
    with Peer(dict(exe=host, settings=dict(cwd=work, env=env)), "serve") as owner:
        install_packages(owner, plugins, "ct.decode.audio", "ct.decode.image", "ct.decode.video")
        a, b = (Client(host, mode="attach") for _ in range(2))
        a.env = b.env = env
        with a, b:
            if budget is not None:
                return check_limits(owner, a, b, paths, budget, expected)
            return check(owner, a, b, paths, shared)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", required=True, type=Path)
    parser.add_argument("--plugins", type=Path)
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--rounds", type=int, default=1)
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("--rounds must be positive")
    release = args.release.resolve()
    plugins = (args.plugins or release / "Plugins").resolve()
    sys.path.insert(0, str(release / "SDK"))
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        work = Path(tmp)
        paths = movies(work, args.ffmpeg)
        data = dict(inputs=[sha256(path.read_bytes()).hexdigest() for path in paths],
                    inputBytes=paths[0].stat().st_size,
                    host=json.loads((release / "frozen.json").read_bytes())["headless"],
                    decoder=sha256((plugins / "ct.decode.cti").read_bytes()).hexdigest())
        modes = ("private", "shared")
        rounds = []
        for i in range(args.rounds):
            pair = {}
            for mode in modes[::(-1)**i]:
                load = background()
                with tempfile.TemporaryDirectory(dir=work) as profile:
                    timings, outputs = run(release, plugins, Path(profile), paths, mode == "shared")
                timings["background"] = dict(before=load, after=background())
                assert outputs == data.setdefault("outputs", outputs)
                pair[mode] = timings
            rounds.append(pair)
            print("Pair", i+1, "private/shared fresh cursor medians including MCP in ms",
                  *(pair[m]["medianNs"] / 1e6 for m in modes), flush=True)
        if args.rounds == 1:
            data.update(rounds[0])
            for name, extra in (("oneByteShort", 39), ("exactFit", 40)):
                with tempfile.TemporaryDirectory(dir=work) as profile:
                    data[name] = run(release, plugins, Path(profile), paths, True,
                                     budget=data["inputBytes"] + extra, expected=data["outputs"])
            name = "decode-instances.json"
        else:
            data.update(rounds=rounds, summary={})
            for mode in modes:
                samples = sorted(t for r in rounds for t in r[mode]["freshCursorNs"])
                data["summary"][mode] = dict(
                    count=len(samples), medianNs=median(samples), p95Ns=samples[-1-len(samples)//20],
                    firstAudioMedianNs=median(r[mode]["firstAudioNs"] for r in rounds),
                    firstVideoMedianNs=median(r[mode]["firstVideoNs"] for r in rounds),
                    batchCpuMedianNs=median(r[mode]["beforeTrim"]["process"]["cpuNs"]
                                           - r[mode]["differentBytes"]["process"]["cpuNs"] for r in rounds))
            name = "decode-timing.json"
        proof = Path(os.environ["CUTRANS_PROOF_DIR"]) / name
        proof.write_text(json.dumps(data, indent=2) + "\n")
