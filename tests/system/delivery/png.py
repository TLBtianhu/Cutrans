"""Run via tools/dev_task.py. Compare a reconstructed b86 direct loop with a real CTI service."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import random
from statistics import median
import struct
import subprocess
import sys
import tempfile
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from delivery.codec import RUNTIME, pack

ROOT = Path(__file__).resolve().parents[3]
FILES = ("tests/system/delivery/png.zig", "tests/system/delivery/png.py", "src/host/delivery/media.zig",
         "plugins/src/ct.png/png_stream.zig", "plugins/src/ct.png/plugin.zig",
         "src/host/delivery/codecs.zig", "src/host/registry/services.zig", "src/host/delivery/pixel_block.zig",
         "src/host/delivery/device.zig", "src/host/platform/metal.zig",
         "examples/native_adapters/luma/bench.c",
         "examples/native_adapters/luma/luma.c", "examples/native_adapters/luma/luma.h")
FIELDS = ("encode_ns", "base64_ns", "total_ns", "cpu_ns")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def validate(path, width, height, rgba):
    png = base64.b64decode(path.read_bytes(), validate=True)
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    offset = 8
    parts = {}
    for expected in (b"IHDR", b"IDAT", b"IEND"):
        size, name = struct.unpack_from(">I4s", png, offset)
        assert name == expected
        end = offset + 8 + size
        assert zlib.crc32(png[offset + 4:end]) == struct.unpack_from(">I", png, end)[0]
        parts[name] = png[offset + 8:end]
        offset = end + 4
    assert offset == len(png) and not parts[b"IEND"]
    assert parts[b"IHDR"] == struct.pack(">II5B", width, height, 8, 6, 0, 0, 0)
    decoder = zlib.decompressobj()
    pixels = decoder.decompress(parts[b"IDAT"]) + decoder.flush()
    assert decoder.eof and not decoder.unused_data and not decoder.unconsumed_tail
    stride = width * 4
    assert len(pixels) == (stride + 1) * height
    for y in range(height):
        start = y * (stride + 1)
        assert pixels[start] == 0
        assert pixels[start + 1:start + 1 + stride] == rgba[y * stride:(y + 1) * stride]
    return {"png_bytes": len(png), "png_sha256": digest(png)}


def measure(work, case, width, height, repeats):
    src = work / "kernel.rgba"
    if case == "luma":
        subprocess.run(["./luma", str(width), str(height), "1"], cwd=work,
                       stdout=subprocess.DEVNULL, check=True)
    elif case == "flat":
        src.write_bytes(b"\x21\x42\x73\xff" * (width * height))
    elif case == "transparent":
        src.write_bytes(b"\xdd\xaa\xfb\x00" * (width * height))
    else:
        src.write_bytes(random.Random(777).randbytes(width * height * 4))
    rgba = src.read_bytes()
    cmd = ["./png", str(width), str(height), str(repeats), RUNTIME, work / "cache"]
    result = subprocess.run(cmd, cwd=work, text=True, stderr=subprocess.PIPE,
                            env=dict(os.environ, CUTRANS_MEDIA_TIMING="1"))
    if result.returncode:
        raise RuntimeError(result.stderr)
    lines = result.stderr.splitlines()
    assert len(lines) == (repeats + 1) * 4, lines
    samples = ([], [])
    initial = {}
    for i in range(repeats + 1):
        for j in range(2):
            n = 4 * i + 2 * j
            event, body = lines[n].split(" ", 1)
            tag, index, mode, cpu_ns = lines[n + 1].split()
            k = (i + j) % 2
            assert (event, tag, int(index), int(mode)) == ("CT_PNG", "TAG", i, k)
            sample = json.loads(body)
            assert (sample.pop("w"), sample.pop("h")) == (width, height)
            sample["cpu_ns"] = int(cpu_ns)
            if i:
                samples[k].append(sample)
            else:
                initial[("old", "new")[k]] = sample
    row = dict(first=initial, case=case, width=width, height=height, rgba_sha256=digest(rgba))
    for mode, series in zip(("old", "new"), samples):
        metrics = validate(work / (mode + ".b64"), width, height, rgba)
        assert all(s["png_bytes"] == metrics["png_bytes"] for s in series)
        metrics.update({field: median(s[field] for s in series) for field in FIELDS})
        metrics["samples"] = series
        row[mode] = metrics
    assert row["old"]["png_sha256"] == row["new"]["png_sha256"]
    if (case, width, height) == ("luma", 3840, 2160):
        # Matched against b83's signed application, not an image of the GUI.
        assert row["rgba_sha256"] == "669c072e8bccee26f38bc3597528037bb882b895f3a406a478f3826de820d783"
    print(case, width, height, "bytes", row["old"]["png_bytes"], row["new"]["png_bytes"])
    for key in FIELDS:
        print(" ", key, row["old"][key], "->", row["new"][key])
    return row


def main():
    if not __debug__:
        raise RuntimeError("Assertions must be enabled")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--matched", action="store_true",
                        help="compile both the direct driver and CTI kernel at ReleaseFast")
    matched = parser.parse_args().matched
    mode = "fast" if matched else "safe"
    report = dict(
        driver_opt=mode, plugin_opt="fast", compiler_sha256=digest(RUNTIME.read_bytes()),
        zig=subprocess.check_output(["zig", "version"], text=True).strip(),
        cpu=subprocess.check_output(["sysctl", "-n", "machdep.cpu.brand_string"], text=True).strip(),
        sources={name: digest((ROOT / name).read_bytes()) for name in FILES},
        method="Paired direct/CTI calls, alternating order. Exclude one warm pair. "
               "Stage medians in nanoseconds. Old reconstructs b86 with the same current compression kernel as the CTI. "
               "New includes binding lookup plus the real CTI. Only first case starts with empty compilation cache. Base64 includes allocation. "
               "Total wall time excludes logging, teardown, hashes and file I/O. "
               "CPU is process CPU time for the encoder call including logging and teardown. "
               "Checked stable results, PNG structure, CRCs, zlib termination, RGBA equality.",
    )
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as name:
        work = Path(name)
        os.environ.update(TMPDIR=name, CLANG_MODULE_CACHE_PATH=str(work / "modules"))
        (work / "cache").mkdir()
        report["cti_sha256"] = pack(work, ("ct.png",))
        subprocess.run(["cc", "-std=c11", "-O3", "examples/native_adapters/luma/bench.c",
                        "examples/native_adapters/luma/luma.c", "-o", work / "luma"], cwd=ROOT, check=True)
        subprocess.run(["zig", "build-exe", "-O", mode, "-fllvm", "--dep", "host", "--dep", "stream",
                        "-Mroot=tests/system/delivery/png.zig",
                        "-lc", "-O", mode, "-Mhost=src/host/session.zig",
                        "-O", mode, "-Mstream=plugins/src/ct.png/png_stream.zig",
                        f"-femit-bin={work / 'png'}"], cwd=ROOT, check=True)
        report["rows"] = [measure(work, *case) for case in (
            ("luma", 3840, 2160, 15), ("flat", 3840, 2160, 5), ("luma", 1920, 1080, 7),
            ("luma", 320, 180, 5), ("noise", 1291, 871, 5), ("transparent", 1, 1, 3))]
    target = Path(os.environ["CUTRANS_PROOF_DIR"]) / ("png35-matched.json" if matched else "png35.json")
    target.write_text(json.dumps(report, indent=2) + "\n")
    print(target)


if __name__ == "__main__":
    main()
