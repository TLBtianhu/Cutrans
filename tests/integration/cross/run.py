#!/usr/bin/env python3
"""Check one portable64 archive on Darwin and in Linux with the actual LLVM component."""
import argparse
from array import array
import base64
from collections import Counter
import ctypes
from hashlib import sha256
import json
import math
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
import tempfile
import time
import zipfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
GUEST = HERE.parent / "guest/run.py"
ZIG = os.environ.get("ZIG", "zig")
KINDS = ("portable", "target", "direct")
MAC = "aarch64-macos"
ARM = "aarch64-linux-gnu"
X86 = "x86_64-linux-gnu"


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def compiler_counts():
    names = subprocess.check_output(["ps", "-A", "-o", "comm="], text=True).splitlines()
    counts = Counter(Path(name.strip()).name for name in names)
    return {name: counts[name] for name in ("zig", "clang", "clang++", "ld", "ld.lld", "ld64.lld")
            if counts[name]}


def cpu_ticks():
    # macOS HOST_CPU_LOAD_INFO, all logical CPUs. Include the measured
    # process, and for Linux include the VM launcher and setup as well.
    lib = ctypes.CDLL(None)
    ticks = (ctypes.c_uint * 4)()
    count = ctypes.c_uint(4)
    if lib.host_statistics(lib.mach_host_self(), 3, ticks, ctypes.byref(count)) or count.value != 4:
        raise RuntimeError("Cannot read host CPU counters")
    return list(ticks)


def quiet_period(limit):
    # Gate *before* a measurement. Never drop a row if load goes up during it.
    start = time.monotonic()
    while time.monotonic() - start < 120:
        compilers = compiler_counts()
        a = cpu_ticks()
        time.sleep(0.25)
        elapsed = [(b - t) % 2**32 for t, b in zip(a, cpu_ticks())]
        busy = 100 * (1 - elapsed[2] / sum(elapsed))
        if busy < limit and not compilers and not compiler_counts():
            return dict(busyPercent=busy, limit=limit, waitedSeconds=time.monotonic() - start)
    raise RuntimeError("No quiet interval for a local control")


def pack(sdk, source, directory, target, supplied=None):
    path = directory / f"{target}.cti"
    subprocess.run([sys.executable, "-B", sdk / "pack.py", source, path,
                    "--target", target], cwd=directory, check=True)
    if supplied and path.read_bytes() != supplied.read_bytes():
        raise ValueError(f"Public SDK rebuild differs from {supplied}")
    doc = json.loads(path.read_bytes())
    bc = base64.b64decode(doc["bitcode"], validate=True)
    if not bc or sha256(doc["manifest"].encode() + b"\0" + bc).hexdigest() != doc["sha256"]:
        raise ValueError(f"Invalid package {path}")
    out = path.with_suffix(".bc")
    out.write_bytes(bc)
    return out, {"packageSha256": digest(path), "bytes": len(bc), "sha256": digest(out)}


def build(directory, target, source, workload):
    triple = target if target == MAC else target + ".2.36"
    driver = directory / "driver"
    direct = directory / "direct.dso"
    # Rosetta in this guest crashed before main for an ELF with a BSS-only
    # PT_LOAD segment. Change only the driver's zero-initialized buffers.
    flags = ["-fno-zero-initialized-in-bss"] if target == X86 else []
    subprocess.run([ZIG, "cc", "-O2", "-g0", "-ffp-contract=off", "-target", triple, *flags,
                    "-I", ROOT / "src/llvm", "-I", HERE, HERE / "driver.c", workload,
                    "-lm", "-ldl", "-o", driver], cwd=directory, check=True)
    config = source / "build.json"
    modules = json.loads(config.read_text()).get("modules", {}) if config.exists() else {}
    args = [arg for name in sorted(modules) for arg in ("--dep", name)]
    shared = [f"-M{name}={path}" for name, path in sorted(modules.items())]
    subprocess.run([ZIG, "build-lib", "-target", triple, "-dynamic", "-fstrip", "-fllvm",
                    "-O", "ReleaseFast", "-fPIC", "-lc", f"-femit-bin={direct}",
                    *args, "-Mroot=plugin.zig", *shared], cwd=source, check=True)
    return driver, direct


def execute(driver, direct, portable, target_bc, backend, iteration, wait):
    directory = driver.parent
    reverse = str(iteration % 2)
    if backend.is_file():
        args = [driver, directory, backend, portable, target_bc, direct, reverse, "0"]
        return subprocess.check_output(args, cwd=directory), {}
    files = {"/" + str(f.relative_to(backend)): f for f in backend.rglob("*") if f.is_file()}
    files.update({"/portable.bc": portable, "/target.bc": target_bc, "/direct.dso": direct})
    args = [sys.executable, "-B", GUEST, "--report", "vm.json"]
    for dest, src in files.items():
        args.extend(["--file", f"{src}={dest}"])
    args.extend([driver, "/tmp", "/lib/libcutrans-llvm.so", "/portable.bc",
                 "/target.bc", "/direct.dso", reverse, str(int(wait))])
    out = subprocess.check_output(args, cwd=directory,
                                  env={**os.environ, "CUTRANS_PROOF_DIR": str(directory)})
    record = json.loads((directory / "vm.json").read_text())
    for key in ("stdout", "stderr"):
        record.pop(key)
    if record["sha256"]["/portable.bc"] != digest(portable) or record["exit"] != 0:
        raise RuntimeError("Guest did not consume the selected bitcode")
    return out, record


def parse(raw):
    text, sep, payload = raw.partition(b"samples\n")
    if not sep or not payload or len(payload) % (8 * len(KINDS)):
        raise ValueError("Missing or incomplete binary64 samples")
    samples = array("d", payload)
    if not all(map(math.isfinite, samples)):
        raise ValueError("Non-finite result")
    size = len(samples) // len(KINDS)
    values = {kind: samples[i * size:(i + 1) * size] for i, kind in enumerate(KINDS)}
    row = {"cold": {}, "batches": {}, "outputsPerKind": size,
           "outputSha256": {k: sha256(v).hexdigest() for k, v in values.items()},
           "maxAbsDiffFromDirect": {k: max(abs(a - b) for a, b in zip(v, values["direct"]))
                                    for k, v in values.items() if k != "direct"}}
    for line in text.decode().splitlines():
        tag, *parts = line.split()
        if tag == "system":
            row["system"] = " ".join(parts)
        elif tag == "random":
            ready, wait, ns = map(int, parts)
            row["kernelRandom"] = {"readyAtStart": bool(ready), "prewait": bool(wait), "prewaitNs": ns}
        elif tag == "direct":
            row["directLoadNs"] = int(parts[0])
        elif tag == "backend":
            row["backendLoadNs"] = int(parts[0])
            row["backendVersion"] = " ".join(parts[1:])
        elif tag == "compile":
            impl, size, inspect, emit, link, load = map(int, parts)
            row["cold"][KINDS[impl]] = dict(bytes=size, inspectNs=inspect, emitNs=emit,
                                           linkNs=link, loadNs=load, totalNs=inspect + emit + link + load)
        elif tag == "needed":
            row["cold"][KINDS[int(parts[0])]].setdefault("needed", []).append(parts[1])
        elif tag == "batch":
            calls, index, impl, elapsed = map(int, parts[1:])
            case = row["batches"].setdefault(parts[0], {"calls": calls, "ns": []})
            if index == len(case["ns"]):
                case["ns"].append({})
            if calls != case["calls"] or elapsed <= 0 or KINDS[impl] in case["ns"][index]:
                raise RuntimeError("Inconsistent batch")
            case["ns"][index][KINDS[impl]] = elapsed
        else:
            raise ValueError(line)
    if not row["batches"] or set(row["cold"]) != {"portable", "target"}:
        raise ValueError("Incomplete results")
    return row, values["portable"]


def describe(data):
    return {"median": median(data), "p95": sorted(data)[math.ceil(0.95 * len(data)) - 1]}


def summary(rows):
    result = {}
    for name in rows[0]["batches"]:
        batches = [b for row in rows for b in row["batches"][name]["ns"]]
        count = rows[0]["batches"][name]["calls"]
        if len(batches) != 12 * len(rows):
            raise ValueError("Incomplete rounds")
        case = {"batches": len(batches), "callsPerBatch": count}
        for kind in KINDS:
            per_call = describe([b[kind] / count for b in batches])
            case[kind] = {"nsPerCall": per_call, "millionCallsPerSec": 1000 / per_call["median"]}
        for kind in ("direct", "target"):
            case["portableOver" + kind.title()] = describe([b["portable"] / b[kind] for b in batches])
        result[name] = case
    return result


def inspect_gain(directory):
    # Read the exact loaded images from the final Darwin trial, after timing.
    code = {}
    for kind in KINDS:
        image = directory / f"{kind}.dso"
        assembly = subprocess.check_output(["otool", "-tvV", image], text=True)
        _, found, instructions = assembly.partition("_portable_gain:\n")
        if not found:
            raise ValueError(f"Cannot find the measured gain routine in {image}")
        code[kind] = {"imageSha256": digest(image), "instructions": instructions.split("\n_")[0].splitlines()}
    return code


def run(args, work):
    portable, shared = pack(args.sdk, args.source, work, "portable64", args.archive)
    result = {"portable": shared, "zig": subprocess.check_output([ZIG, "version"], text=True).strip(),
              "sdkSha256": {name: digest(args.sdk / name) for name in ("pack.py", "tools/portable.py")},
              "checkedArchive": args.archive is not None, "absoluteTolerance": args.atol,
              "hardware": subprocess.check_output(["sysctl", "-n", "machdep.cpu.brand_string"], text=True).strip(),
              "logicalCpus": os.cpu_count(),
              "sourceSha256": digest(args.source / "plugin.zig"),
              "workloadSha256": digest(args.workload), "driverSha256": digest(HERE / "driver.c"),
              "benchHeaderSha256": digest(HERE / "bench.h"),
              "targets": {}}
    plan = {MAC: args.mac}
    if args.linux:
        plan[ARM] = args.linux
    if args.x86:
        plan[X86] = args.x86
    builds = {}
    for target, image in plan.items():
        directory = work / target
        directory.mkdir()
        backend = image
        if target != MAC or image.suffix == ".zip":
            staging = directory / "runtime"
            with zipfile.ZipFile(image) as z:
                z.extractall(staging)
            backend = staging / "Runtime/libcutrans-llvm.dylib" if target == MAC else staging
        runtime = backend if target == MAC else backend / "lib/libcutrans-llvm.so"
        stamp = Path(str(runtime) + ".sha256")
        if stamp.exists() and digest(runtime) != stamp.read_text().strip():
            raise ValueError(f"Runtime digest mismatch for {target}")
        target_bc, packed = pack(args.sdk, args.source, directory, target)
        if packed["sha256"] == shared["sha256"]:
            raise ValueError("Expected a separate target-specific compilation")
        driver, direct = build(directory, target, args.source, args.workload)
        builds[target] = driver, direct, portable, target_bc, backend
        result["targets"][target] = {"runtimeSha256": digest(runtime), "targetBc": packed,
                                     "driverSha256": digest(driver), "directSha256": digest(direct),
                                     "translated": target == X86, "trials": []}

    reference = None
    schedule = [(i, t, False) for i in range(args.repeats)
                for t in (list(plan) if i % 2 == 0 else reversed(list(plan)))]
    if args.boot_controls:
        schedule.extend((i, ARM, True) for i in range(2))
    for iteration, target, control in schedule:
        print(f"{target} {'boot control' if control else 'trial'} {iteration + 1}", flush=True)
        idle = quiet_period(args.quiet_below) if args.quiet_below else None
        before = compiler_counts()
        ticks = cpu_ticks()
        load = os.getloadavg()
        raw, vm = execute(*builds[target], iteration, args.boot_controls and target == ARM and not control)
        elapsed = [(b - a) % 2**32 for a, b in zip(ticks, cpu_ticks())]
        after = compiler_counts()
        row, samples = parse(raw)
        if idle:
            row["beforeTrial"] = idle
        row["hostLoadBefore"] = load
        row["hostCpuTicks"] = elapsed
        row["hostBusyPercent"] = 100 * (1 - elapsed[2] / sum(elapsed)) if sum(elapsed) else None
        row["compilersBeforeLaunch"] = before
        row["compilersAfterReturn"] = after
        if vm:
            row["vm"] = vm
            if args.workload == HERE / "pan.c" and "libm.so.6" not in row["cold"]["portable"].get("needed", []):
                raise RuntimeError("Linux ct.pan did not record its GNU math library dependency")
        if reference is None:
            reference = samples
        if len(samples) != len(reference) or row["cold"]["portable"]["bytes"] != shared["bytes"]:
            raise ValueError("Inconsistent sample count or input length")
        row["maxAbsDiffFromFirstMac"] = max(abs(a - b) for a, b in zip(samples, reference))
        if max(row["maxAbsDiffFromFirstMac"], *row["maxAbsDiffFromDirect"].values()) > args.atol:
            raise ValueError(f"Results differ in {target} beyond {args.atol}")
        key = "bootControls" if control else "trials"
        result["targets"][target].setdefault(key, []).append(row)
    for target, info in result["targets"].items():
        info["steady"] = summary(info["trials"])
        print(target, json.dumps(info["steady"]))
    if args.workload == HERE / "gain.c":
        result["targets"][MAC]["lastGainLoop"] = inspect_gain(work / MAC)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk", type=Path, default=ROOT / "sdk")
    parser.add_argument("--source", type=Path, default=ROOT / "plugins/src/ct.pan")
    parser.add_argument("--archive", type=Path, help="require byte-identical CTI from public SDK")
    parser.add_argument("--workload", type=Path, default=HERE / "pan.c", help="C workload using bench.h")
    parser.add_argument("--mac", required=True, type=Path, help="runtime .dylib or compiler.zip")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--linux", type=Path, help="ARM64 Linux runtime .zip")
    mode.add_argument("--mac-only", action="store_true", help="local control run without intervening VMs")
    parser.add_argument("--quiet-below", type=float, help="wait for no compiler and less than this host busy percentage")
    parser.add_argument("--x86", type=Path, help="optional translated amd64 GNU/Linux runtime .zip")
    parser.add_argument("--repeats", type=int, default=4, help="processes per OS, alternating cold order")
    parser.add_argument("--boot-controls", action="store_true",
                        help="ARM Linux only: measure random readiness first and add two trials without waiting")
    parser.add_argument("--atol", type=float, default=2e-12)
    parser.add_argument("--report", default="cross-pan.json")
    args = parser.parse_args()
    if args.quiet_below is not None and not 0 < args.quiet_below <= 100:
        parser.error("--quiet-below expects a percentage in (0,100]")
    if args.mac_only and (args.boot_controls or args.x86):
        parser.error("--mac-only cannot start guest trials")
    if args.repeats < 1 or not 0 <= args.atol < math.inf:
        parser.error("Use positive repeats and nonnegative, finite tolerance")
    if Path(args.report).name != args.report or not args.report.endswith(".json"):
        parser.error("Use a JSON file name for --report")
    for key, path in vars(args).items():
        if isinstance(path, Path):
            setattr(args, key, path.resolve(strict=True))
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        os.environ["TMPDIR"] = tmp
        result = run(args, Path(tmp))
    report = Path(os.environ["CUTRANS_PROOF_DIR"]) / args.report
    report.write_text(json.dumps(result, indent=2) + "\n")
    print(report)


if __name__ == "__main__":
    main()
