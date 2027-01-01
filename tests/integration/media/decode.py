"""Compare SDK-built ct.decode with a released decoder using the same CT fixture.
Pass --reference for a release using this ABI, or --reference-report for
a recorded run with identical inputs, avoiding an old ABI shim.
Run under dev_task.py run. Give --sdk the public SDK, --release the same frozen
distribution to also check the four delivered packages byte for byte.
"""
import argparse
import base64
import hashlib
import re
import json
import os
from pathlib import Path
import shutil
from statistics import median
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
FIXTURE = ROOT / "tests/system"
sys.path.insert(0, str(FIXTURE))
from sdk_fixture import copy_sdk
from delivery.compare_decode import cases, digest, movie
from delivery.decode import pack, run, summary

SINGLE, SEQUENCE, PREDICTED = 0, 1, 2
CODEC = ("-c:v", "libx264", "-threads", "1", "-g", "120", "-bf", "3",
         "-sc_threshold", "0", "-pix_fmt", "yuv420p")


def executable(work, args, label):
    current = label == "current"
    src_sdk = args.sdk if current else args.reference / "SDK"
    sdk = copy_sdk(src_sdk, work / (label + "-SDK"))
    packages = {}
    if current:
        for name in ("ct.decode", "ct.decode.image", "ct.decode.video", "ct.decode.audio"):
            plugin = shutil.copytree(ROOT / "plugins/src" / name, work / name)
            output = work / (name + ".cti")
            deps = [sdk / "deps/ct.media"] + ([work / "ct.decode"] if name != "ct.decode" else [])
            for dest in (output, work / ("repeat-" + name + ".cti")):
                pack(work, sdk, plugin, dest,
                     *[x for dep in deps for x in ("--lib", dep)])
            assert output.read_bytes() == dest.read_bytes(), ("non-reproducible", name)
            if args.release:
                assert output.read_bytes() == (args.release / "Plugins" / output.name).read_bytes(), name
            packages[name] = digest(output)
        package = work / "ct.decode.cti"
    else:
        package = args.reference / "Plugins/ct.decode.cti"
        packages["ct.decode"] = digest(package)
    headers = sdk / "api"
    content = link(work, headers, label, package)
    return dict(packages=packages, content=content, header=digest(headers / "Cutrans.h"))


def link(work, sdk, label, package):
    manifest = json.loads(json.loads(package.read_bytes())["manifest"])
    flags = [x for name in manifest["frameworks"] for x in ("-framework", name)]
    if label != "reference":
        flags.append("-DTEST_HINTS")
    run(work, "zig", "cc", "-target", "aarch64-macos", "-I", sdk, "-O2", "-std=c11",
        "-Dct_render=ct_grade", "-c", "grade.c", "-o", "grade.o")
    record = json.loads(package.read_bytes())
    blob = base64.b64decode(record["bitcode"], validate=True)
    content = hashlib.sha256(record["manifest"].encode() + b"\0" + blob).hexdigest()
    assert content == record["sha256"] and manifest["name"] == "ct.decode"
    (work / "decoder.bc").write_bytes(blob)
    target = re.search(rb"(?:arm64|aarch64)-apple-macosx[\d.]+(?:-unknown)?", blob).group().decode()
    run(work, "zig", "-cc1", "-triple", target, "-O2", "-emit-obj", "-x", "ir",
        "decoder.bc", "-o", "decoder.o")
    run(work, "clang", "-O2", "-I", sdk, "decode.c", "decoder.o", "grade.o",
        "-lobjc", *flags, "-o", label)
    return content


def query(t, w, h, x=0, y=0, tw=0, th=0, *, hint=SINGLE, reset=False, pause=0, offset=0):
    return (hint, int(reset), pause, t, w, h, x, y, tw, th, offset)


def sample(work, label, asset, queries, mode="video"):
    payload = "".join(" ".join(map(str, q)) + "\n" for q in queries)
    proc = run(work, "/usr/bin/time", "-l", work / label, asset.resolve(), mode,
               capture_output=True, input=payload, text=True, timeout=180)
    rss = int(re.search(r"(\d+)\s+maximum resident set size", proc.stderr)[1])
    peak = int(re.search(r"(\d+)\s+peak memory footprint", proc.stderr)[1])
    lines = proc.stdout.splitlines()
    assert len(lines) == len(queries) + 2 and lines[0].startswith("asset ") and lines[-1].startswith("dispose ")
    timing, memory, hashes = [], [], []
    for row in lines[1:-1]:
        decode, grade, frame, result, cpu, *usage = row.split()
        timing.append([int(decode), int(grade)])
        hashes.append([frame, result])
        memory.append(list(map(int, (cpu, *usage))))
    # A reset after an entirely negative image range can have no decoder.
    # Each occupied state must still be released exactly once.
    occupied = 0
    for i, row in enumerate(memory):
        if mode == "audio" or queries[i][3] + queries[i][-1] >= 0:
            assert row[-2] > 0, (label, i, row)
        if i + 1 == len(queries) or queries[i+1][1]:
            occupied += int(row[-2] > 0)
    assert int(lines[-1].split()[-1]) == occupied
    events = [row[6:] for row in proc.stderr.splitlines() if row.startswith("DECODE")]
    return dict(sha256=hashes, times_ns=timing, events=events, process=dict(
        maximum_rss=rss, peak_footprint=peak, cpu_us_rss_footprint_resource_releases=memory,
        asset=list(map(int, lines[0].split()[1:])), dispose=list(map(int, lines[-1].split()[1:]))))


def identical(reference, result, name, queries):
    assert len(reference) == len(result) == len(queries)
    for i, (a, b) in enumerate(zip(reference, result)):
        assert a == b, (name, i, queries[i], a, b)


def reader_probe(work, recorded):
    # In a disposable adapter only, mark API boundaries. No change to
    # selection policy, comparison packages or measured executables.
    sdk = work / "current-SDK"
    copy = shutil.copytree(work / "ct.decode", work / "counter")
    apple = copy / "platform/apple.m"
    text = apple.read_text()
    for name in ("begin", "end", "pull", "seek"):
        match = re.search(rf"\bdec_{name}\([^)]*\) \{{", text)
        assert match, name
        text = text[:match.end()] + f' fprintf(stderr,"DECODE{name}\\n");' + text[match.end():]
    apple.write_text("#include <stdio.h>\n" + text)
    pkg = work / "counter.cti"
    pack(work, sdk, copy, pkg, "--lib", sdk / "deps/ct.media")
    content = link(work, sdk / "api", "probe", pkg)
    asset = work / "fast.mov"
    run(work, "ffmpeg", "-v", "error", "-f", "lavfi", "-i",
        "testsrc2=size=320x180:rate=120:duration=1", *CODEC, asset)
    trials = {}
    for name, requests in {
        "still": [(0, SINGLE)],
        "prediction": [(0, PREDICTED), (1, PREDICTED)],
        "declared": [(0, SEQUENCE), (1, SEQUENCE)],
        "observed": [(0, SINGLE), (1, SINGLE)],
        "joined": [(0, SEQUENCE)] + [(i, PREDICTED) for i in range(1, 43)],
        "jump": [(0, SEQUENCE), (80, SEQUENCE)],
        "limited": [(0, SEQUENCE), (26, SEQUENCE)],
        "back": [(40, SEQUENCE), (0, SEQUENCE)],
        "revisit": [(0, SINGLE), (80, SINGLE), (40, SINGLE), (0, SINGLE)],
    }.items():
        queries = [query(i / 120, 320, 180, hint=h) for i, h in requests]
        got = sample(work, "probe", asset, queries)
        normal = sample(work, "current", asset, queries)
        if recorded:
            target = recorded["reader"]["trials"][name]
            assert digest(asset) == recorded["reader"]["input"]
            assert target["queries"] == [list(q) for q in queries]
        else:
            target = sample(work, "reference", asset, queries)
        identical(target["sha256"], got["sha256"], name, queries)
        identical(normal["sha256"], got["sha256"], name, queries)
        trials[name] = dict(events=got["events"], queries=queries, sha256=got["sha256"])
    events = {k: r["events"] for k, r in trials.items()}
    assert events["still"] == ["seek"] and events["prediction"] == ["seek", "seek"], events
    assert events["declared"] == ["begin", "pull", "pull", "end"], events
    assert events["observed"] == ["seek", "begin", "pull", "end"], events
    assert events["joined"] == ["begin"] + ["pull"] * 43 + ["end"], events
    assert events["jump"] == events["back"] == ["begin", "pull", "end", "seek"], events
    assert events["limited"] == ["begin"] + ["pull"] * 13 + ["end", "seek"], events
    assert events["revisit"] == ["seek"] * 3, events
    return dict(content=content, input=digest(asset), trials=trials)


def verify(work, data, recorded):
    data["reader"] = reader_probe(work, recorded)
    reports = {}
    for asset, points in cases(work, CODEC):
        # seek = independent reader and exact positioning on *every* point.
        checks = {}
        for kind, hints, reset in (("old", [0], False), ("seek", [SINGLE], True),
                                   ("play", [SEQUENCE], False),
                                   ("mixed", [SINGLE, PREDICTED, SEQUENCE], False)):
            queries = [query(*p, hint=hints[i % len(hints)], reset=reset) for i, p in enumerate(points)]
            if recorded and kind == "old":
                baseline = recorded["pictures"][asset.name]
                assert baseline["input"] == digest(asset) and baseline["points"] == points
                checks[kind] = baseline["sha256"]["seek"]
                continue
            rows = sample(work, "reference" if kind == "old" else "current", asset, queries)
            identical(checks.setdefault("old", rows["sha256"]), rows["sha256"], asset.name, queries)
            checks[kind] = rows["sha256"]
        reports[asset.name] = dict(points=points, sha256=checks, input=digest(asset))
    data["pictures"] = reports
    # Deterministic dual-channel impulse train. Include sub-sample offsets and
    # cross a quarter-second boundary to exercise AAC trim and overlap.
    audio = {}
    for codec, ext in (("pcm_s16le", "wav"), ("aac", "m4a")):
        asset = work / ("ticks." + ext)
        run(work, "ffmpeg", "-v", "error", "-f", "lavfi", "-i",
            r"aevalsrc=eq(mod(n\,419)\,12)*0.7|eq(mod(n\,919)\,7)*0.6:s=44100:d=1.35",
            "-c:a", codec, asset)
        queries = [query(t, hz, n, offset=offset) for t, hz, n, offset in
                   ((0, 44100, 960, 0), (0, 48000, 8192, .0001), (.2, 48000, 21890, .0123),
                    (.485, 32000, 2000, -.002), (.25, 44100, 960, 0),
                    (-.05, 44100, 4096, .02), (1.23, 48000, 12000, .01))]
        hashes = [sample(work, k, asset, queries, "audio")["sha256"] for k in data["builds"]]
        if recorded:
            baseline = recorded["audio"][ext]
            assert baseline["input"] == digest(asset) and baseline["queries"] == [list(q) for q in queries]
            hashes.insert(0, baseline["sha256"])
        identical(*hashes, ext, queries)
        audio[ext] = dict(input=digest(asset), queries=queries, sha256=hashes[0])
    data["audio"] = audio
    print("Independent seeks, sequence and mixed hints matched for", len(reports), "assets. PCM & AAC matched.")


def measure(work, data, rounds):
    clip = movie(work, "testsrc", "3840x2160", 4, *CODEC)
    queries = [query(i/30, 3840, 2160, hint=SEQUENCE) for i in range(37)]
    queries.extend([query(.2, 3840, 2160, 7, 23, 257, 99), query(1.9, 959, 541),
                    query(.2, 3840, 2160, 7, 23, 257, 99), query(4, 120, 65)])
    result = {label: [] for label in data["builds"]}
    expected = None
    for i in range(rounds):
        for label in list(result)[::(-1)**i]:
            rows = sample(work, label, clip, queries, "grade")
            expected = expected or rows["sha256"]
            identical(expected, rows.pop("sha256"), label, queries)
            result[label].append(rows)
            times = rows["times_ns"]
            print(label, i+1, "first / second / steady ms", *(round(t/1e6, 3) for t in
                  (times[0][0], times[1][0], median(d for d, _ in times[2:37]))), flush=True)
    assert expected[37] == expected[39] and len(set(x for x, _ in expected[:37])) == 37
    checks = {}
    for hint in (SINGLE, PREDICTED):
        extra = [query(i / 30, 3840, 2160, hint=hint) for i in range(4)]
        check = sample(work, "current", clip, extra, "grade")
        identical(expected[:4], check.pop("sha256"), "hint", extra)
        checks[hint] = check
    lanes = {"A": [], "B": []}
    dual = run(work, work / "current", clip, "dual", timeout=60, text=True, stdout=subprocess.PIPE)
    for line in dual.stdout.splitlines():
        lane, tick, sha = line.split()
        assert int(tick) == len(lanes[lane])
        lanes[lane].append(sha)
    assert lanes["A"] == lanes["B"] == [row[0] for row in expected[:12]]
    stats = {k: summary([r["times_ns"] for r in rows]) for k, rows in result.items()}
    for item in stats.values():
        item["second"] = item.pop("reader")
    data["timing"] = dict(input=digest(clip), queries=queries, sha256=expected, rounds=result,
                          summary_ms=stats, hints=checks, dual=lanes)
    print(json.dumps(stats, indent=2))


def footage(work, data, asset, duration):
    queries = [query(0, 1050, 584, reset=True, pause=180000) for _ in range(3)]
    queries += [query(36, 1050, 584, pause=180000)]
    queries += [query(36 + i/24, 1050, 584, hint=SEQUENCE) for i in range(1, 24*duration+1)]
    queries += [query(t, 1050, 584) for t in (11, 36, 0, 36, 10, 36)]
    result = {}
    for label in data["builds"]:
        result[label] = sample(work, label, asset, queries)
        print(label, "process peak MiB", round(result[label]["process"]["peak_footprint"]/2**20, 2))
    identical(*(r["sha256"] for r in result.values()), asset.name, queries)
    data["footage"] = dict(input=digest(asset), queries=queries, results=result)


def bench(work, args):
    shutil.copyfile(FIXTURE / "delivery/decode.c", work / "fixture.c")
    shutil.copyfile(FIXTURE / "prerender33/plugin.c", work / "grade.c")
    shutil.copyfile(HERE / "decode.c", work / "decode.c")
    recorded = json.loads(args.reference_report.read_bytes()) if args.reference_report else None
    labels = ("current",) if recorded else ("reference", "current")
    data = dict(builds={k: executable(work, args, k) for k in labels},
                filter=digest(work / "grade.c"), fixture=digest(work / "decode.c"))
    if recorded:
        data["reference"] = dict(report=digest(args.reference_report), build=recorded["builds"]["current"])
    if not args.only_timing:
        verify(work, data, recorded)
    if args.rounds:
        measure(work, data, args.rounds)
    if args.footage:
        footage(work, data, args.footage, args.duration)
    report = Path(os.environ["CUTRANS_PROOF_DIR"]) / args.report
    report.write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    reference = parser.add_mutually_exclusive_group(required=True)
    reference.add_argument("--reference", type=Path)
    reference.add_argument("--reference-report", type=Path)
    parser.add_argument("--release", type=Path)
    parser.add_argument("--sdk", type=Path)
    parser.add_argument("--rounds", type=int, default=0)
    parser.add_argument("--only-timing", action="store_true")
    parser.add_argument("--footage", type=Path)
    parser.add_argument("--duration", type=int, default=8)
    parser.add_argument("--report", default="decode.json")
    args = parser.parse_args()
    args.sdk = args.sdk or (args.release / "SDK" if args.release else ROOT / "sdk")
    if args.reference_report and (args.rounds or args.footage or args.only_timing):
        parser.error("Timing comparisons require a reference package")
    if args.only_timing and not (args.rounds or args.footage):
        parser.error("--only-timing needs --rounds or --footage")
    if args.rounds < 0 or args.duration < 1:
        parser.error("Invalid sample count")
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        bench(Path(tmp), args)
