"""A/B the 4K decoder under dev_task.py run. Give --reference and optionally
--release the two distribution directories containing SDK/ and Plugins/.
Each executable is linked against only its own SDK. No host or GPU display.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
from statistics import median
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sdk_fixture import copy_sdk
from delivery.decode import HERE, ROOT, build, png, run, sample, summary


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def executable(work, label, release, rebuild):
    sdk = copy_sdk(release / "SDK" if release else ROOT / "sdk", work / (label + "-SDK"))
    if rebuild:
        src = shutil.copytree(ROOT / "plugins/src/ct.decode", work / "decoder")
        pkg = work / "decoder.cti"
        for dest in (pkg, work / "repeat.cti"):
            run(work, sys.executable, "-B", sdk / "pack.py", src, dest, "--lib", sdk / "deps/ct.media")
        assert pkg.read_bytes() == dest.read_bytes(), "non-reproducible decoder package"
        if release:
            assert pkg.read_bytes() == (release / "Plugins/ct.decode.cti").read_bytes()
    else:
        pkg = release / "Plugins/ct.decode.cti"
    manifest = json.loads(json.loads(pkg.read_bytes())["manifest"])
    frameworks = [x for name in manifest["frameworks"] for x in ("-framework", name)]
    run(work, "zig", "cc", "-target", "aarch64-macos", "-I", sdk / "api", "-O2", "-std=c11",
        "-Dct_render=ct_grade", "-c", "grade.c", "-o", "grade.o")
    content = build(work, sdk, label, pkg, frameworks)
    return dict(package=digest(pkg), content=content, header=digest(sdk / "api/Cutrans.h"))


def movie(work, name, size, seconds, *args):
    dest = work / (name + ".mov")
    run(work, "ffmpeg", "-v", "error", "-f", "lavfi", "-i",
        f"testsrc2=size={size}:rate=30:duration={seconds}", *args, dest)
    return dest


def check(work, label, asset, req, expected):
    pairs, hashes, usage = sample(work, label, asset, req)
    for index, (old, new) in enumerate(zip(expected.setdefault(asset.name, hashes), hashes)):
        assert old == new, (asset.name, label, req[index], old, new)
    return pairs, usage


def cases(work, codec):
    # Non-divisible strip boundaries, B frames, repeated requests, skewed
    # display geometry, variable durations, rotated video and alpha fallback.
    uneven = movie(work, "uneven", "2686x1618", .2, *codec)
    yield uneven, [[tick/30, 2686, 1618, 0, 0, 0, 0] for tick in range(5)]
    times = (0, 0, .001, 1/30, 2/30, .075, .099, .1, .19, .2, .299, .3, .399, .4, .41, .1, .333)
    requests = [[t, 320, 180, 0, 0, 0, 0] for t in times]
    vfr = movie(work, "vfr", "320x180", .4, "-vf", r"select=not(eq(mod(n\,3)\,1))",
                "-fps_mode", "vfr", *codec)
    yield vfr, requests
    rotate = work / "rotate.mov"
    run(work, "ffmpeg", "-v", "error", "-i", vfr, "-c", "copy", "-metadata:s:v:0", "rotate=90", rotate)
    yield rotate, requests
    yield movie(work, "wide", "320x180", .4, "-vf", "setsar=3/2", *codec), requests
    for fmt in ("yuv420p", "yuv420p10le"):
        yield movie(work, fmt, "320x180", .4, "-c:v", "libx265", "-x265-params",
                    "log-level=error:pools=1", "-tag:v", "hvc1", "-pix_fmt", fmt), requests
    alpha = work / "alpha.png"
    alpha.write_bytes(png(257, 91))
    yield alpha, [[0, 257, 91, 0, 0, 0, 0], [0, 257, 91, 7, 3, 1, 1],
                  [0, 512, 179, 43, 20, 459, 127], [-1, 257, 91, 0, 0, 0, 0]]


def bench(work, args):
    shutil.copyfile(HERE / "delivery/decode.c", work / "decode.c")
    shutil.copyfile(HERE / "prerender33/plugin.c", work / "grade.c")
    builds = dict(reference=executable(work, "reference", args.reference, False),
                  current=executable(work, "current", args.release, True))
    codec = ("-c:v", "libx264", "-threads", "1", "-g", "120", "-bf", "3",
             "-sc_threshold", "0", "-pix_fmt", "yuv420p")
    clip = movie(work, "testsrc", "3840x2160", 4, *codec)
    seq = [[tick/30, 3840, 2160, 0, 0, 0, 0] for tick in range(37)]
    seq += [[.2, 3840, 2160, 7, 23, 257, 99], [1.9, 959, 541, 0, 0, 0, 0],
            [.2, 3840, 2160, 7, 23, 257, 99], [4, 120, 65, 0, 0, 0, 0]]
    expected, requests = {}, {clip.name: seq}
    timings, memory = ({k: [] for k in builds} for _ in range(2))
    for i in range(args.rounds):
        for label in list(builds)[::(-1)**i]:
            ns, usage = check(work, label, clip, seq, expected)
            timings[label].append(ns)
            memory[label].append(usage)
            print(label, i+1, "first / second / steady ms", *(round(x / 1e6, 2)
                  for x in (ns[0][0], ns[1][0], median(d for d, _ in ns[2:37]))), flush=True)
    target = expected[clip.name]
    assert target[37] == target[39] and len(set(x for x, _ in target[:37])) == 37
    display = {}
    for asset, req in cases(work, codec):
        requests[asset.name] = req
        if asset.name == "wide.mov":
            # The previous sequential reader ignored pixel aspect ratio.
            # Compare against individually sought frames instead, and retain
            # both old results so that the original inconsistency is visible.
            display["reference_sequential"] = sample(work, "reference", asset, req)[1]
            expected[asset.name] = [sample(work, "reference", asset, [q])[1][0] for q in req]
            assert expected[asset.name][0] == expected[asset.name][2]
            check(work, "current", asset, req, expected)
            continue
        for label in builds:
            check(work, label, asset, req, expected)
    data = run(work, work / "current", clip, "dual", timeout=60, text=True, stdout=subprocess.PIPE)
    lanes = {"A": [], "B": []}
    for line in data.stdout.splitlines():
        lane, tick, sha = line.split()
        assert int(tick) == len(lanes[lane])
        lanes[lane].append(sha)
    assert lanes["A"] == lanes["B"] == [row[0] for row in target[:12]]
    results = {k: summary(rows) for k, rows in timings.items()}
    for item in results.values():
        item["second"] = item.pop("reader")
    report = dict(builds=builds, movie_sha256=digest(clip), grade_sha256=digest(work / "grade.c"),
                  requests=requests, sha256=expected, timings_ns=timings, summary_ms=results,
                  movie_process_memory=memory, dual=lanes, display_geometry=display)
    print(json.dumps(results, indent=2))
    out = Path(os.environ["CUTRANS_PROOF_DIR"]) / "decode38.json"
    out.write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--release", type=Path)
    parser.add_argument("--rounds", type=int, default=4)
    options = parser.parse_args()
    if options.rounds < 1:
        parser.error("Need at least one round")
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        bench(Path(tmp), options)
