"""Measure background Session sampling and device callbacks in a managed scratch home.
Without --environment, use a fresh synthetic sine-wave composition. The default
sink simulates 256-frame callbacks. --device --silent uses the actual device
clock and clears samples after metering, before they reach the speaker.
"""
import argparse
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sdk_fixture import copy_sdk

ROOT = Path(__file__).resolve().parents[3]
HERE = ROOT / "tests/system"


def build(unit, exe, env=None):
    cmd = ["zig", "test" if unit else "build-exe", "-lc"]
    if sys.platform == "darwin":
        cmd += ["-framework", "AudioToolbox"]
    if not unit:
        cmd += ["-OReleaseSafe", f"-femit-bin={exe}"]
    probe = HERE / "playback" / ("playback_test.zig" if unit else "playback.zig")
    cmd += ["--dep", "session", f"-Mroot={probe}", "-Msession=src/host/session.zig"]
    subprocess.run(cmd, check=True, cwd=ROOT, env=env)


def fixture(work, env, sdk_root=ROOT / "sdk"):
    sdk = work / "SDK"
    copy_sdk(sdk_root, sdk)
    tone = work / "tone"
    shutil.copytree(HERE / "playback_tone", tone)
    paths = []
    for source in (sdk / "deps/ct.media", tone):
        path = work / (source.name + ".cti")
        deps = ["--lib", sdk / "deps/ct.media"] if source == tone else []
        subprocess.run([sys.executable, "-B", sdk / "pack.py", source, path, *deps],
                       check=True, cwd=work, env=env, stdout=subprocess.DEVNULL)
        paths.append(path)
    return paths


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--unit", action="store_true", help="Run queue tests and, with CUTRANS_RUNTIME, worker tests")
    p.add_argument("--environment")
    p.add_argument("--id", type=int, default=1)
    p.add_argument("--start", type=float, default=0)
    p.add_argument("--duration", type=float, default=2)
    p.add_argument("--device", action="store_true")
    p.add_argument("--silent", action="store_true")
    p.add_argument("--edit-after", type=float)
    p.add_argument("--edit-path")
    p.add_argument("--edit-value", type=float)
    args = p.parse_args()
    scratch = Path(os.environ["CUTRANS_SCRATCH_DIR"]).resolve()
    edit = [v is not None for v in (args.edit_after, args.edit_path, args.edit_value)]
    if any(edit) and not all(edit):
        p.error("--edit-after, --edit-path and --edit-value must be specified together")
    if not (math.isfinite(args.start) and 0 < args.duration <= 3600 and args.id > 0):
        p.error("Invalid probe window")
    if any(edit) and not (0 <= args.edit_after < args.duration and math.isfinite(args.edit_value)):
        p.error("Invalid edit time or value")
    env = dict(os.environ)
    if args.unit and "CUTRANS_RUNTIME" not in env:
        build(True, None)
        return
    if "CUTRANS_RUNTIME" not in env:
        p.error("Set CUTRANS_RUNTIME to the path to the current libcutrans-llvm component")
    if args.environment and not Path(env["CUTRANS_HOME"]).resolve().is_relative_to(scratch):
        p.error("Use a managed test environment under CUTRANS_SCRATCH_DIR")
    with tempfile.TemporaryDirectory(dir=scratch) as tmp:
        work = Path(tmp)
        env.update(HOME=tmp, TMPDIR=tmp + "/")
        archives = []
        if args.unit or not args.environment:
            env["CUTRANS_HOME"] = str(work / "test-home")
            archives = fixture(work, env)
        if args.unit:
            env.update(CUTRANS_TEST_PLAYBACK_MEDIA=str(archives[0]), CUTRANS_TEST_PLAYBACK_TONE=str(archives[1]))
            build(True, None, env)
            return
        exe = work / "probe"
        build(False, exe)
        delay = args.edit_after if any(edit) else args.duration
        cmd = [exe, args.environment or "tone", str(args.id), str(args.start),
               str(round(args.duration * 1e9)), "coreaudio" if args.device else "simulated",
               "silent" if args.silent else "signal", str(round(delay * 1e9)),
               args.edit_path or "", str(args.edit_value or 0), *archives]
        result = json.loads(subprocess.check_output(cmd, cwd=work, env=env, timeout=args.duration + 90))
        if archives and (result["peak"] <= 0 or result["first_signal_ns"] is None):
            raise ValueError(f"Missing synthetic signal {result}")
        print(json.dumps(result))


if __name__ == "__main__":
    main()
