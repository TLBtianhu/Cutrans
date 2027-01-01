"""Build the voice adapters outside the host, verify ONNX lifetimes and vDSP
alignment, then compare fresh signed MCP results with a previous reference.

Pass --models <model package files>, optionally --release <frozen release>.
For signed cross-checks run voice_instances.py first and pass --reference
pointing to the previous run's voice-instances.json.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import ctypes as ct
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"])


def probe(folder, models):
    lib = ct.CDLL(str(folder / "probe.dylib"))
    pointer = ct.c_void_p
    lib.openModel.argtypes, lib.openModel.restype = [ct.c_char_p], pointer
    lib.modelEnv.argtypes, lib.modelEnv.restype = [pointer], ct.c_size_t
    lib.inputs.argtypes, lib.inputs.restype = [pointer], ct.c_size_t
    lib.closeModel.argtypes, lib.closeModel.restype = [pointer], None
    miss = bytes(folder / "missing.ort")
    counts = folder / "counts.txt"
    # Observe each unload before process exit, including an isolated failure.
    assert not lib.openModel(miss)
    assert counts.read_text().splitlines() == ["1 1"]
    n = 8
    barrier = threading.Barrier(n)

    def acquire(i):
        basename = ("nani_enc.onnx", "nani_model.onnx")[i % 2]
        barrier.wait(timeout=30)
        return lib.openModel(bytes(models / "speech/Frontend/ja" / basename))

    with ThreadPoolExecutor(max_workers=n) as workers:
        sessions = list(workers.map(acquire, range(n)))
        assert all(sessions) and len(set(map(lib.modelEnv, sessions))) == 1
        assert all(lib.inputs(h) > 0 for h in sessions)
        # Failed initialization while existing references are live.
        assert not lib.openModel(miss)
        list(workers.map(lib.closeModel, sessions[:-1]))
        assert counts.read_text().splitlines() == ["1 1"]
        assert lib.inputs(sessions[-1]) > 0
        lib.closeModel(sessions[-1])
    rows = counts.read_text().splitlines()
    assert rows == ["1 1", f"{n + 1} {n + 1}"], rows

    accelerate = ct.CDLL("/System/Library/Frameworks/Accelerate.framework/Accelerate")
    lib.features.argtypes = [pointer, pointer, ct.c_size_t, pointer]
    lib.features.restype = ct.c_size_t
    frames = 4800
    pcm = (ct.c_float * frames)(*(math.sin(i * 0.041) for i in range(frames)))
    storage = ct.create_string_buffer(ct.sizeof(pcm) + 128)
    base = (ct.addressof(storage) + 63) & ~63
    digests = []
    for offset in range(0, 64, 4):
        ct.memmove(base + offset, pcm, ct.sizeof(pcm))
        digest = ct.create_string_buffer(32)
        calls = lib.features(accelerate.vDSP_DFT_Execute, base + offset, frames, digest)
        # 3,200 resampled points, windows at 640 and 320 point intervals.
        assert calls == 5 + 10, (offset, calls)
        digests.append(digest.raw.hex())
    assert len(set(digests)) == 1
    return dict(concurrentSessions=n, sharedEnvironment=True, released=True,
                onUnload=rows, failedModelOpens=2, dftAlignmentBytes=64,
                dftLengths=[2048, 1280], dftIdentical=True, dftCalls=len(digests)*calls,
                inputOffsets=len(digests), digest=digests[0])


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def run(args, work):
    assets = ROOT / "plugins/assets/ct.speech.gsv5"
    if args.release:
        assets, = (args.release / "Packages/ct.speech.gsv5").glob("*/files")
    assert not (assets / "libcutrans-speech.dylib").exists()
    for line in (assets / "SHA256SUMS.txt").read_text().splitlines():
        sha, relative = line.split("  ", 1)
        path = assets / relative if relative.startswith("./") else ROOT / relative
        assert sha == digest(path), relative
    ort = ROOT / "vendor/native/ort"
    shutil.copytree(ROOT / "plugins/native/ct.speech/voice", work / "voice")
    # Expose only the two native units the probe needs. Keep their module
    # root at voice/ so both can share the adapter's internal imports.
    (work / "voice/units.zig").write_text(
        'pub const Session = @import("text/frontend/g2pw.zig").Session;\n'
        'pub const audio = @import("semantic/audio.zig");\n')
    shutil.copy(HERE / "voice_native.zig", work)
    subprocess.run(["xcrun", "clang", "-std=c11", "-dynamiclib", "-I", ort / "include",
                    HERE / "voice_ort_counts.c", "-o", "libonnxruntime.dylib"], cwd=work, check=True)
    subprocess.run(["zig", "build-lib", "-dynamic", "-O", "ReleaseFast", "--dep", "voice",
                    "-Mroot=voice_native.zig", "--dep", "ort", "-Mvoice=voice/units.zig",
                    f"-Mort={ort}/ort.zig", "-lc", "-framework", "Accelerate",
                    "-femit-bin=probe.dylib"], cwd=work, check=True)
    env = dict(os.environ, CUTRANS_TEST_REAL_ORT=str(assets / "libonnxruntime.dylib"),
               CUTRANS_TEST_ORT_LOG=str(work / "counts.txt"))
    raw = subprocess.check_output([sys.executable, "-B", Path(__file__).resolve(),
                                   "--models", args.models, "--probe"], cwd=work, env=env, timeout=80)
    result = json.loads(raw)
    result.update(voiceLibrary=digest(assets / "libcutrans-voice.dylib"),
                  sourceDigest=digest(assets / "SHA256SUMS.txt"))
    if args.reference:
        previous = json.loads(args.reference.read_bytes())
        current = json.loads((PROOF / "voice-instances.json").read_bytes())
        assert args.release and current["host"] == json.loads((args.release / "frozen.json").read_bytes())["headless"]
        baseline = {key: row["pcm"] for key, row in previous["takes"].items()}
        for key, pcm in baseline.items():
            assert current["takes"][key]["pcm"] == pcm, key
        assert baseline["gsv.cold"] == current["takes"]["gsv.afterShrink"]["pcm"]
        assert current["bankPcm"] == previous["bankPcm"]
        alignment = {key: row["wordsAndTiming"] for key, row in previous["recognition"].items()}
        for key, words in alignment.items():
            assert current["recognition"][key]["wordsAndTiming"] == words, key
        result["signedComparison"] = dict(samples=baseline, referenceHost=previous["host"],
                                           currentHost=current["host"], entries=len(baseline),
                                           banks=current["bankPcm"], alignedEntries=len(alignment))
    (PROOF / "native.json").write_text(json.dumps(result, indent=2))
    print(result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--models", type=Path, required=True)
    parser.add_argument("--release", type=Path)
    parser.add_argument("--reference", type=Path)
    parser.add_argument("--probe", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    args.models = args.models.resolve()
    if args.probe:
        print(json.dumps(probe(Path.cwd(), args.models)))
    else:
        if args.release:
            args.release = args.release.resolve()
        with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as temp:
            run(args, Path(temp))
