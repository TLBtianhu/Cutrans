"""Measure MLX buffers separately from the process and model receipts.

Use two fresh helper processes. An artificial process-wide cache limit in
one helper tests whether a change is attributable to the shared allocator.
Neither the app nor any installed plugin is modified.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[3]
PROBE = r"""
#include <mlx/memory.h>
#include <cassert>
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <vector>
namespace mx = mlx::core;
extern "C" void *ct_qwen_open(const char *, bool, size_t *);
extern "C" void ct_qwen_close(void *);
extern "C" int ct_qwen_asr(void *, const float *, int, uint32_t, uint32_t *, int);
void snapshot(const char *phase) {
    printf("\"%s\":{\"active\":%zu,\"cache\":%zu,\"peakActive\":%zu},",
           phase, mx::get_active_memory(), mx::get_cache_memory(), mx::get_peak_memory());
}
int main(int argc, char **argv) {
    assert(argc == 5);
    std::ifstream pcm(argv[3], std::ios::binary | std::ios::ate);
    assert(pcm);
    std::vector<float> input(pcm.tellg() / sizeof(float));
    pcm.seekg(0);
    pcm.read(reinterpret_cast<char *>(input.data()), input.size() * sizeof(float));
    assert(pcm);
    const size_t limit = strtoull(argv[4], nullptr, 10);
    if (limit) mx::set_cache_limit(limit);
    size_t first, second;
    printf("{");
    snapshot("before");
    auto *recognizer = ct_qwen_open(argv[1], false, &first);
    auto *aligner = ct_qwen_open(argv[2], true, &second);
    assert(recognizer && aligner);
    snapshot("loaded");
    printf("\"modelBuffers\":%zu,", first + second);
    uint32_t tokens[512];
    int n = ct_qwen_asr(recognizer, input.data(), input.size(), 8453, tokens, 512);
    assert(n > 0);
    snapshot("transcribed");
    ct_qwen_close(aligner);
    snapshot("oneLeft");
    ct_qwen_close(recognizer);
    snapshot("closed");
    // Only query via set_cache_limit at the end of this isolated process.
    printf("\"finalLimit\":%zu,\"tokens\":[", mx::set_cache_limit(0));
    for (int i=0; i<n; ++i) printf("%s%u", i ? "," : "", tokens[i]);
    printf("]}\n");
}
"""


def run(args, work):
    packages = args.release.resolve() / "Packages"
    lib, = (packages / "ct.speech").glob("*/files")
    sample_dir, = (packages / "ct.speech.samples").glob("*/files/AISHELL-3/aishell3_0011")
    sample = json.loads((sample_dir / "voice.json").read_text())["samples"][0]
    wav = sample_dir / sample["path"]
    assert hashlib.sha256(wav.read_bytes()).hexdigest() == sample["sha256"]
    subprocess.run(["ffmpeg", "-v", "error", "-i", wav, "-ac", "1", "-ar", "16000",
                    "-f", "f32le", work / "pcm"], check=True)
    subprocess.run(["xcrun", "clang++", "-std=c++20", "-O2", "-I", ROOT / "vendor/native/mlx/include",
                    "-L", lib, "-lmlx", "-lcutrans-speech", f"-Wl,-rpath,{lib}", "-x", "c++", "-",
                    "-o", "probe"], cwd=work, input=PROBE.encode(), check=True)
    models = args.models.resolve() / "speech/Models"
    results = {}
    for name, limit in (("default", 0), ("limit128", 128 << 20)):
        row = json.loads(subprocess.check_output([
            work / "probe", models / "Qwen3-ASR-1.7B-8bit/model.safetensors",
            models / "Qwen3-ForcedAligner-0.6B-bf16/model.safetensors", work / "pcm", str(limit)
        ], cwd=work, timeout=60))
        if limit:
            assert row["finalLimit"] == limit
        row["overrideLimit"] = limit or None
        assert row["loaded"]["active"] - row["before"]["active"] == row["modelBuffers"]
        assert 0 < row["oneLeft"]["active"] < row["loaded"]["active"]
        for field in ("active", "cache"):
            assert row["closed"][field] == row["before"][field], (field, row)
        results[name] = row
        print(name, row["modelBuffers"], row["transcribed"], row["closed"])
    assert results["default"]["tokens"] == results["limit128"]["tokens"]
    assert results["default"]["finalLimit"] != results["limit128"]["finalLimit"]
    results["sample"] = sample["sha256"]
    results["library"] = hashlib.sha256((lib / "libcutrans-speech.dylib").read_bytes()).hexdigest()
    (Path(os.environ["CUTRANS_PROOF_DIR"]) / "mlx.json").write_text(json.dumps(results, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, required=True)
    parser.add_argument("--models", type=Path, required=True)
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        run(parser.parse_args(), Path(tmp))
