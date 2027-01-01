"""Repeatedly close one real MLX model and measure the surviving model.

Run in a managed task with --models <local payload>, --release <signed release>
and optionally --baseline <previous release>. --assets substitutes the two new
native attachment directories during preflight. Limit probes run only on disposable copies of the process.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
from statistics import median
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[3]


def sha(path):
    h = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(4 << 20), b""):
            h.update(block)
    return h.hexdigest()


def files(release, package):
    path, = (release.resolve() / "Packages" / package).glob("*/files")
    return path


def build(work, name, speech, mlx):
    target = work / name
    args = ["xcrun", "clang++", "-std=c++20", "-O2", "-I", ROOT / "vendor/native/mlx/include",
            "-L", speech, "-lcutrans-speech", f"-Wl,-rpath,{speech}"]
    args.extend(["-L", mlx, "-lcutrans-mlx", f"-Wl,-rpath,{mlx}"])
    assert not any((speech / f).exists() for f in ("libmlx.dylib", "mlx.metallib", "libjaccl.dylib",
                                                 "libcutrans-voice.dylib", "libonnxruntime.dylib"))
    args.extend(["-lmlx", Path(__file__).with_suffix(".cpp").resolve(), "-o", target])
    subprocess.run(args, cwd=work, check=True)
    return dict(model=sha(speech / "libcutrans-speech.dylib"), mlx=sha(mlx / "libmlx.dylib"),
                provider=sha(mlx / "libcutrans-mlx.dylib"))


def check(row, current):
    active = row["liveBytes"] + row["before"]["active"]
    assert row["closed"]["active"] == row["before"]["active"]
    assert row["closed"]["cache"] == row["before"]["cache"]
    for trial in row["rounds"]:
        both = active + trial["otherBytes"]
        assert trial["both"]["active"] == trial["beforeClose"]["active"] == both
        assert trial["afterClose"]["active"] == trial["survivor"]["active"] == active
        assert trial["afterClose"]["cache"] > 0 and trial["beforeClose"]["cache"] > 0, trial
        # MLX enforces this soft limit on the next allocation.
        assert trial["survivor"]["cache"] <= trial["limit"] + (1 << 20), trial
    if current and row["originalLimit"] >= 2 << 30:
        assert any(t["limit"] > row["cacheGoal"] for t in row["rounds"])
    assert row["warning"]["active"] == row["reused"]["active"] == active
    assert row["warning"]["cache"] == 0 < row["reused"]["cache"]
    assert row["modelsClosed"]["cache"] > 0
    row["medians"] = {k: median(t[k] for t in row["rounds"]) for k in ("warmMs", "closeMs", "reuseMs")}
    for stage in ("beforeClose", "afterClose", "survivor"):
        row["medians"][stage] = {k: median(t[stage][k] for t in row["rounds"])
                                  for k in ("footprint", "active", "cache")}
    print(row["medians"], flush=True)


def run(args, work):
    sample_dir = files(args.release, "ct.speech.samples") / "AISHELL-3/aishell3_0011"
    sample = json.loads((sample_dir / "voice.json").read_text())["samples"][0]
    wav = sample_dir / sample["path"]
    assert sha(wav) == sample["sha256"]
    subprocess.run(["ffmpeg", "-v", "error", "-i", wav, "-ac", "1", "-ar", "16000",
                    "-f", "f32le", work / "pcm"], check=True)
    models = args.models.resolve() / "speech/Models"
    weights = [models / model / "model.safetensors"
               for model in ("Qwen3-ASR-1.7B-8bit", "Qwen3-ForcedAligner-0.6B-bf16")]
    results = dict(sample=sample["sha256"], weights=list(map(sha, weights)), load=os.getloadavg())
    current = [args.assets.resolve() / pkg if args.assets else files(args.release, pkg)
               for pkg in ("ct.speech.asr", "ct.mlx")]
    results["current"] = build(work, "current", *current)
    order = ["current"]
    if args.baseline:
        before = files(args.baseline, "ct.speech.asr")
        results["baseline"] = build(work, "baseline", before, files(args.baseline, "ct.mlx"))
        assert results["baseline"]["mlx"] == results["current"]["mlx"]
        order.insert(0, "baseline")
    for align, kind in enumerate(("recognizer", "aligner")):
        for name in order:
            row = json.loads(subprocess.check_output(
                [work / name, *weights, work / "pcm", str(align), str(args.rounds)],
                cwd=work, timeout=180))
            print(name, kind, flush=True)
            check(row, name == "current")
            results[name][kind] = row
        assert len({tuple(results[name][kind]["tokens"]) for name in order}) == 1
        order.reverse()
    proof = Path(os.environ["CUTRANS_PROOF_DIR"]) / ("mlx-preflight.json" if args.assets else "mlx.json")
    proof.write_text(json.dumps(results, indent=2) + "\n")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--release", type=Path, required=True)
    p.add_argument("--baseline", type=Path)
    p.add_argument("--models", type=Path, required=True)
    p.add_argument("--rounds", type=int, default=8)
    p.add_argument("--assets", type=Path)
    args = p.parse_args()
    assert args.rounds > 0
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        run(args, Path(tmp))
