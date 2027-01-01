"""Use dev_task.py run. Capture the current SDK-built decoder with --capture
before changing it, then compare via --compare. A plain run needs no baseline.
The filter, frame size and input follow tests/system/playback/prerender.py. This measures separate
stages in one lane, not scheduling, presentation or device performance.
"""
import argparse
import base64
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
from statistics import median
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sdk_fixture import copy_sdk
from delivery.video_region import png

HERE = Path(__file__).resolve().parents[1]
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from plugins.factory import compiler_environment


def run(path, *argv, **kwargs):
    return subprocess.run(argv, check=True, cwd=path, **kwargs)


def pack(path, sdk, *args):
    run(path, sys.executable, "-B", sdk / "pack.py", *args, env=compiler_environment())


def build(path, sdk, label, package, frameworks):
    doc = json.loads(package.read_bytes())
    manifest = json.loads(doc["manifest"])
    assert manifest["name"] == "ct.decode"
    blob = base64.b64decode(doc["bitcode"], validate=True)
    assert hashlib.sha256(doc["manifest"].encode() + b"\0" + blob).hexdigest() == doc["sha256"]
    (path / "decoder.bc").write_bytes(blob)
    # Use Zig's LLVM to read the actual SDK package. Apple's clang links
    # system frameworks and the CT fixture, never the decoder's source.
    target = re.search(rb"(?:arm64|aarch64)-apple-macosx[\d.]+(?:-unknown)?", blob).group().decode()
    run(path, "zig", "-cc1", "-triple", target, "-O2", "-emit-obj", "-x", "ir",
        "decoder.bc", "-o", "decoder.o")
    run(path, "clang", "-O2", "-I", sdk / "api", "decode.c", "decoder.o", "grade.o",
        "-lobjc", *frameworks, "-o", label)
    return doc["sha256"]


def sample(path, label, asset, requests):
    payload = "".join(" ".join(map(str, req)) + "\n" for req in requests)
    rows = run(path, "/usr/bin/time", "-l", path / label, asset, input=payload,
               text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    rss = int(re.search(r"(\d+)\s+maximum resident set size", rows.stderr)[1])
    peak = int(re.search(r"(\d+)\s+peak memory footprint", rows.stderr)[1])
    pairs, digests, resources = [], [], []
    for row in rows.stdout.splitlines():
        dec, grade, before, after, cpu, resident, footprint = row.split()
        pairs.append([int(dec), int(grade)])
        digests.append([before, after])
        resources.append([int(cpu), int(resident), int(footprint)])
    assert len(pairs) == len(requests)
    return pairs, digests, dict(max_rss_bytes=rss, peak_footprint_bytes=peak,
                                cpu_us_post_rss_post_footprint=resources)


def summary(rounds):
    # Cold first frame includes the movie open. Tick one starts the forward reader.
    samples = [pair for one in rounds for pair in one[2:37]]

    def stats(values):
        vals = sorted(x / 1e6 for x in values)
        return dict(median=median(vals), p95=vals[math.ceil(len(vals)*.95)-1])

    return dict(first=stats(r[0][0] for r in rounds), reader=stats(r[1][0] for r in rounds),
                decode=stats(x for x, _ in samples), grade=stats(y for _, y in samples),
                chain=stats(x+y for x, y in samples), count=len(samples))


def bench(path, args, scratch):
    reference = scratch / "baseline.json"
    sdk = Path(copy_sdk(ROOT / "sdk", path / "SDK"))
    source = shutil.copytree(ROOT / "plugins/src/ct.decode", path / "decoder")
    package = path / "decoder.cti"
    pack(path, sdk, source, package, "--lib", sdk / "deps/ct.media")
    if args.capture:
        if reference.exists():
            raise FileExistsError(reference)
        shutil.copyfile(package, reference)
        return
    shutil.copyfile(HERE / "delivery/decode.c", path / "decode.c")
    shutil.copyfile(HERE / "prerender33/plugin.c", path / "grade.c")
    run(path, "zig", "cc", "-target", "aarch64-macos", "-I", sdk / "api", "-O2", "-std=c11",
        "-Dct_render=ct_grade", "-c", "grade.c", "-o", "grade.o")
    packages = {"current": package}
    if args.compare:
        packages["baseline"] = reference
    # Use exactly the same linker arguments for both decoder builds.
    manifest = json.loads(json.loads(package.read_bytes())["manifest"])
    frameworks = [arg for item in manifest["frameworks"] for arg in ("-framework", item)]
    built = {k: build(path, sdk, k, f, frameworks) for k, f in packages.items()}
    clip = path / "testsrc.mov"
    run(path, "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=3840x2160:rate=30:duration=4",
        "-c:v", "libx264", "-threads", "1", "-g", "120", "-bf", "3", "-sc_threshold", "0",
        "-pix_fmt", "yuv420p", clip)
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    run(path, path / "current", clip, "cancel", timeout=30)
    if args.concurrent:
        prior = json.loads((proof / "decode37.json").read_text())
        assert prior["packages"]["current"] == built["current"]
        expected = [pair[0] for pair in prior["sha256"][clip.name][:12]]
        data = run(path, path / "current", clip, "dual", timeout=60, text=True, capture_output=True)
        observed = {"A": [], "B": []}
        for line in data.stdout.splitlines():
            lane, tick, digest = line.split()
            assert int(tick) == len(observed[lane])
            observed[lane].append(digest)
        assert observed["A"] == observed["B"] == expected
        retained = {k: dict(bytes=int(size), unknownCount=int(count))
                    for k, size, count in re.findall(r"^(beforeTrim|afterTrim|afterClose) (\d+) (\d+)$",
                                                      data.stderr, re.M)}
        assert retained["beforeTrim"] == dict(bytes=clip.stat().st_size+40, unknownCount=1)
        assert retained["afterTrim"] == dict(bytes=clip.stat().st_size, unknownCount=1)
        assert retained["afterClose"] == dict(bytes=0, unknownCount=0)
        (proof / "dual37.json").write_text(json.dumps(dict(**observed, memory=retained), indent=2))
        print("Two decode lanes matched all 12 single-lane frames each")
        return
    # Keep actual system slices after dropping both the index and the original
    # file mapping. Compile this adapter test separately from the CTI timer.
    shutil.copyfile(HERE / "delivery/decode_slices.m", path / "slices.m")
    run(path, "clang", "-O2", "-fobjc-arc", "-fobjc-arc-exceptions", "-I", sdk / "api",
        "-I", source / "platform", "slices.m", *frameworks, "-o", "slices")
    slices = json.loads(run(path, path / "slices", clip, timeout=30, stdout=subprocess.PIPE).stdout)
    assert slices["ranges"] > 1 and slices["bytes"] == clip.stat().st_size
    assert slices["inputReleases"] == slices["frameworkReleases"] == 1
    still = path / "alpha.png"
    still.write_bytes(png(257, 91))
    uneven = path / "uneven.mov"
    run(path, "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=2686x1618:rate=30:duration=0.2",
        "-c:v", "libx264", "-threads", "1", "-pix_fmt", "yuv420p", uneven)
    strips = [[tick/30, 2686, 1618, 0, 0, 0, 0] for tick in range(4)]
    movie = [[tick/30, 3840, 2160, 0, 0, 0, 0] for tick in range(37)]
    movie += [[.2, 3840, 2160, 7, 23, 257, 99], [1.9, 959, 541, 0, 0, 0, 0],
              [.2, 3840, 2160, 7, 23, 257, 99], [4, 120, 65, 0, 0, 0, 0]]
    alpha = [[0, 257, 91, 0, 0, 0, 0], [0, 257, 91, 7, 3, 1, 1],
             [0, 257, 91, 23, 7, 35, 71], [0, 135, 73, 0, 0, 0, 0],
             [0, 512, 179, 43, 20, 459, 127], [-1, 257, 91, 0, 0, 0, 0]]
    timings = {k: [] for k in built}
    memory = {k: [] for k in built}
    expected = {}
    for i in range(args.rounds):
        for k in list(built)[::(-1)**i]:
            for file, requests in ((clip, movie), (still, alpha), (uneven, strips)):
                pairs, hashes, usage = sample(path, k, file, requests)
                if file == clip:
                    timings[k].append(pairs)
                    memory[k].append(usage)
                    assert hashes[37] == hashes[39] and len(set(x for x, _ in hashes[:37])) == 37
                previous = expected.setdefault(file.name, hashes)
                for index, (old, new) in enumerate(zip(previous, hashes)):
                    assert old == new, (k, file.name, requests[index], old, new)
    denied = run(path, path / "current", clip, "deny", timeout=30, text=True, stdout=subprocess.PIPE)
    denied_hashes = denied.stdout.split()
    assert denied_hashes == [expected[clip.name][0][0]] * 5
    results = {k: summary(raw) for k, raw in timings.items()}
    print(json.dumps(results, indent=2))
    for k, rounds in memory.items():
        steady = [row for r in rounds for row in r["cpu_us_post_rss_post_footprint"][2:37]]
        print(k, "median chain CPU us, post-release RSS and physical footprint bytes:",
              *map(median, zip(*steady)), "max RSS and physical footprint bytes:",
              max(r["max_rss_bytes"] for r in rounds), max(r["peak_footprint_bytes"] for r in rounds))
    report = dict(method="CT fixture, 4K 30 fps, decode+grade in series, digest outside timings",
                  deniedAllocation=dict(zip(("encoded", "framework", "holdEncoded", "holdFramework", "index"), denied_hashes)),
                  cancellation=["before render", "while denied", "while granted"],
                  slices=slices, packages=built, movie_sha256=hashlib.sha256(clip.read_bytes()).hexdigest(),
                  grade_sha256=hashlib.sha256((path / "grade.c").read_bytes()).hexdigest(),
                  requests={clip.name: movie, still.name: alpha, uneven.name: strips}, sha256=expected,
                  timings_ns=timings, summary_ms=results, movie_process_memory=memory)
    dest = proof / "decode37.json"
    dest.write_text(json.dumps(report, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--capture", action="store_true")
    mode.add_argument("--compare", action="store_true")
    mode.add_argument("--concurrent", action="store_true", help="Verify two lanes against the prior run")
    parser.add_argument("--rounds", type=int, default=2)
    options = parser.parse_args()
    if options.rounds < 1:
        parser.error("Need at least one round")
    root = Path(os.environ["CUTRANS_SCRATCH_DIR"])
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        bench(Path(tmp), options, root)
