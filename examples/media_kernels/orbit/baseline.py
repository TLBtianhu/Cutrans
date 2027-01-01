"""Freeze an independent command-line rendering and in-process timing."""
import ctypes
import hashlib
import json
import os
from pathlib import Path
import platform
from statistics import median
import subprocess as sp
import tempfile
from time import perf_counter_ns

ROOT = Path(__file__).resolve().parent
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"])
SOURCES = ["orbit.h", "orbit.c", "orbit_cli.c", "baseline.py"]
FLAGS = ["clang", "-O3", "-std=c11", "-Wall", "-Wextra", "-Werror", "-ffp-contract=off"]
CASES = [(640, 360, 0.0, 21), (640, 360, 0.0, -12), (640, 360, 0.0, 36),
         (640, 360, 1.25, 21), (359, 201, 0.0, 21), (1920, 1080, 0.0, 21)]


def sha(data):
    return hashlib.sha256(data).hexdigest()


def digest(path):
    return sha(path.read_bytes())


def isolate(tmp):
    home = tmp / "home"
    home.mkdir()
    os.environ.update(HOME=str(home), CFFIXED_USER_HOME=str(home), CUTRANS_HOME=str(home / "data"),
                      TMPDIR=str(tmp), CLANG_MODULE_CACHE_PATH=str(tmp / "clang"))
    os.chdir(tmp)


def compile_core(tmp):
    cli = tmp / "orbit"
    sp.run([*FLAGS, ROOT / "orbit.c", ROOT / "orbit_cli.c", "-o", cli], check=True)
    lib = tmp / "liborbit.dylib"
    sp.run([*FLAGS, "-dynamiclib", ROOT / "orbit.c", "-o", lib], check=True)
    draw = ctypes.CDLL(str(lib)).orbit_draw
    draw.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int, ctypes.c_int,
                     ctypes.c_double, ctypes.c_double]
    draw.restype = None
    return cli, draw


def measure(cli, draw, args):
    w, h, t, tilt = args
    tic = perf_counter_ns()
    raw = sp.check_output([cli, *map(str, args)])
    cli_ms = (perf_counter_ns() - tic) / 1e6
    assert len(raw) == w*h*4
    pitch = w*4 + 16
    buf = ctypes.create_string_buffer(pitch*h)
    samples = []
    for _ in range(12):
        tic = perf_counter_ns()
        draw(buf, pitch, w, h, t, tilt)
        samples.append((perf_counter_ns() - tic) / 1e6)
    padded = memoryview(buf).cast("B")
    assert raw == b"".join(padded[y*pitch:y*pitch+w*4] for y in range(h))
    assert all(not any(padded[y*pitch+w*4:(y+1)*pitch]) for y in range(h))
    return dict(args=args, rgba=sha(raw), cli_pipe_ms=cli_ms, first_draw_ms=samples[0],
                median_draw_ms=median(samples[1:]), warm_samples=11,
                alpha=[min(raw[3::4]), max(raw[3::4])])


def main():
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as d:
        tmp = Path(d)
        isolate(tmp)
        cli, draw = compile_core(tmp)
        result = dict(sources={s: digest(ROOT / s) for s in SOURCES},
                      lines={s: len((ROOT / s).read_text().splitlines()) for s in SOURCES},
                      flags=FLAGS, machine=platform.machine(),
                      compiler=sp.check_output(["clang", "--version"], text=True).splitlines()[0],
                      format="straight RGBA8 sRGB", units=["width", "height", "seconds", "degrees"],
                      cases=[measure(cli, draw, case) for case in CASES])
        print(json.dumps(result, indent=2))
        with (PROOF / "baseline.json").open("x") as file:
            json.dump(result, file, indent=2)
        print("baseline SHA256", digest(PROOF / "baseline.json"))


if __name__ == "__main__":
    main()
