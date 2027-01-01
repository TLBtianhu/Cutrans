"""Compare the same Zig service in isolated, signed builds 105 and 107 on macOS."""
import argparse
import ctypes
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import platform
import shutil
from statistics import median
import struct
import subprocess
import sys
import tempfile
from time import monotonic_ns

SOURCE = Path(__file__).resolve().parent
NAME = "bench.allocation"
PAGE = 65536
BATCH = 96
HEAP = ("many", "fixed", "slab", "arena")
MEMORY = ("many", "slab", "arena")
# Both builds get the same schedule; the second libc pass on 105 is a null control.
MODES = ("stack", *HEAP, "instance", *("libc." + m for m in HEAP), "noResize.arena")
LIBC = ctypes.CDLL(None, use_errno=True)


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def memory(pid):
    # rusage_info_v4. RSS includes shared mappings. Physical footprint is the
    # system's charge for the process, including its lifetime high-water mark.
    usage = (ctypes.c_uint64 * 37)()
    if LIBC.proc_pid_rusage(pid, 4, ctypes.byref(usage)):
        raise OSError(ctypes.get_errno(), "proc_pid_rusage")
    return dict(rss=usage[8], physical=usage[9], peakPhysical=usage[30])


def compile_fixture(directory, sdk, abi):
    root = directory / str(abi)
    source = root / NAME
    source.mkdir(parents=True)
    shutil.copyfile(SOURCE / "plugin.zig", source / "plugin.zig")
    shutil.copyfile(SOURCE / f"abi{abi}.zig", root / "storage.zig")
    (source / "build.json").write_text(json.dumps(dict(modules=dict(storage="../storage.zig"))))
    manifest = dict(abi=abi, name=NAME, title="分配测试", services=["allocation"])
    (source / "plugin.json").write_text(json.dumps(manifest, ensure_ascii=False))
    cti = root / (NAME + ".cti")
    subprocess.run([sys.executable, "-B", sdk / "pack.py", source, cti],
                   cwd=root, timeout=180, check=True)
    archive = json.loads(cti.read_bytes())
    assert json.loads(archive["manifest"]) == manifest
    return cti


def prepare(directory, release, abi):
    seal = json.loads((release / "frozen.json").read_bytes())
    assert seal["version"] == {44: "Cutrans 0.44.0 (105)", 45: "Cutrans 0.45.0 (107)"}[abi]
    app, = release.glob("*.app")
    subprocess.run(["codesign", "--verify", "--deep", "--strict", app], check=True)
    host = app / "Contents/MacOS/cutrans-headless"
    assert digest(host) == seal["headless"]
    assert digest(app / "Contents/Resources/Runtime/libcutrans-llvm.dylib") == seal["compiler"]
    sdk = release / "SDK"
    assert all(digest(sdk / rel) == value for rel, value in seal["sdk"].items())
    cti = compile_fixture(directory, sdk, abi)
    info = {key: seal[key] for key in ("version", "headless", "compiler", "archive")}
    info.update(cti=digest(cti), adapter=digest(SOURCE / f"abi{abi}.zig"))
    return host, cti, info


def call(process, op, **arguments):
    wire = json.dumps(dict(op=op, args=arguments)) + "\n"
    process.stdin.write(wire)
    process.stdin.flush()
    line = process.stdout.readline()
    if not line:
        raise RuntimeError(f"process closed during {op}")
    reply = json.loads(line)
    assert "err" not in reply, (op, reply)
    return reply


def reference(seed):
    # Sum of squares of 16,384 consecutive integers, without the tile loop.
    def squares(n):
        return n * (n + 1) * (2 * n + 1) // 6
    return squares(seed + PAGE // 4 - 1) - squares(seed - 1)


def compute(proc, treatment, seed, count=1, audit=False):
    backend, _, mode = treatment.rpartition(".")
    data = dict(mode=mode, backend=backend or "default",
                seed=seed, count=count, phase="audit" if audit else "time")
    start = monotonic_ns()
    result = call(proc, "service.call", service="allocation", name=NAME, input=data)["value"]
    elapsed = monotonic_ns() - start
    energies = result["energy"]
    assert energies == [reference(seed + i) for i in range(count)], (treatment, seed, energies[:3])
    if audit:
        assert result["allocs"] == result["frees"] and result["acquired"] == result["released"]
        if mode == "arena":
            assert 1 < result["allocs"] < 256 and result["acquired"] >= PAGE
        else:
            assert result["allocs"] == {"many": 256, "fixed": 1, "slab": 1}.get(mode, 0)
            assert result["acquired"] == (PAGE if mode in HEAP else 0)
        return {k: v for k, v in result.items() if k not in ("ns", "energy")}
    values = result["ns"]
    assert len(values) == count and 0 < min(values) and sum(values) <= elapsed
    return values, elapsed, struct.pack(f"<{count}Q", *map(int, energies))


def snapshot(proc, abi, held, trim=False):
    stats = call(proc, "runtime.trim" if trim else "runtime.resources")
    assert stats["idle"] == len(stats["entries"]) == held
    assert stats["creates"] == stats["destroys"] + held
    assert stats["requests"] == stats["hits"] + stats["creates"]
    assert all(stats[k] == 0 for k in ("active", "leases", "creating", "destroying", "failures", "rejected"))
    assert all(row["provider"] == NAME and row["mode"] == "exclusive" for row in stats["entries"])
    if abi == 44:
        assert stats["cpuBytes"] == stats["idleCpuBytes"] == PAGE * held and stats["gpuBytes"] == 0
    else:
        assert stats["bytes"] == stats["idleBytes"] == stats["managedBytes"] == PAGE * held
        scratch = stats["scratch"]
        assert scratch["bytes"] == scratch["leaks"] == scratch["denied"] == 0, stats
        assert scratch["allocations"] == scratch["releases"]
    if trim:
        assert stats["trimmed"] == 1 and held == 0
    return {k: stats[k] for k in ("requests", "hits", "creates", "destroys", "trimmed", "idle",
                                   "cpuBytes", "managedBytes", "peakCpuBytes", "peakBytes",
                                   "scratch") if k in stats}


def summary(samples):
    ordered = sorted(samples)
    count = len(ordered)
    return dict(n=count, p50Ns=median(ordered), p95Ns=ordered[math.ceil(.95 * count) - 1],
                p99Ns=ordered[math.ceil(.99 * count) - 1], perSecond=round(count * 1e9 / sum(ordered)))


def paired(trials):
    # Keep process pairs as independent units. The pooled percentiles reported
    # separately describe individual calls, not the variation between processes.
    rows = {(r["pair"], r["abi"]): r["sample"] for r in trials}

    def difference(treatment, baseline, reference_abi):
        changes = []
        for i in range(len(trials) // 2):
            before = rows[i, reference_abi][baseline]["p50Ns"]
            after = rows[i, 45][treatment]["p50Ns"]
            changes.append(after - before)
        return dict(medianNs=median(changes), byPairNs=changes)

    return dict(signed={mode: difference(mode, mode, 44) for mode in MODES},
                within107={mode: difference(mode, "libc." + mode, 45) for mode in HEAP},
                sameArenaGrowth=difference("arena", "noResize.arena", 45))


def measure(proc, abi, trial, samples, batches):
    initial = snapshot(proc, abi, 0)
    mem = dict(start=memory(proc.pid))
    first = compute(proc, "stack", 0)
    mem["loaded"] = memory(proc.pid)
    audit = {}
    for mode in MODES:
        audit[mode] = compute(proc, mode, 1, audit=True)
    assert audit["noResize.arena"]["resized"] == 0
    if abi == 45:
        assert audit["arena"] == audit["noResize.arena"]
    warmed = snapshot(proc, abi, 1)
    assert initial["requests"] == 0 and warmed["creates"] == warmed["requests"] == 1
    for mode in MODES:
        compute(proc, mode, 2, BATCH)
    before = snapshot(proc, abi, 1)
    mem["before"] = memory(proc.pid)
    order = MODES if trial % 2 == 0 else MODES[::-1]
    checksums = {mode: sha256() for mode in MODES}
    timings = {mode: [] for mode in MODES}
    for index in range(len(order)):
        seed = 1000 + (trial * len(order) + index) * BATCH
        for mode in order[index:] + order[:index]:
            values, elapsed, packed = compute(proc, mode, seed, BATCH)
            timings[mode].extend(values)
            batches[mode].append(elapsed)
            checksums[mode].update(packed)
    output, = {h.hexdigest() for h in checksums.values()}
    after = snapshot(proc, abi, 1)
    mem["after"] = memory(proc.pid)
    hits = len(order) * BATCH
    assert after["requests"] - before["requests"] == after["hits"] - before["hits"] == hits
    assert before["creates"] == after["creates"] == 1
    if abi == 45:
        expected = hits * sum(audit[mode]["allocs"] for mode in HEAP)
        actual = after["scratch"]["allocations"] - before["scratch"]["allocations"]
        assert actual == expected, (before, after, expected)
    clean = snapshot(proc, abi, 0, trim=True)
    mem["clean"] = memory(proc.pid)
    rebuilt = compute(proc, "instance", 1)
    final = snapshot(proc, abi, 0, trim=True)
    assert final["creates"] == final["destroys"] == 2
    for mode, values in timings.items():
        samples[mode].extend(values)
    return dict(pair=trial, abi=abi, energySha256=output, memory=mem, audit=audit, warmed=warmed,
                before=before, after=after, clean=clean, final=final,
                firstCommandNs=first[1], rebuildNs=rebuilt[0][0],
                sample={k: summary(v) for k, v in timings.items()})


def footprint(proc, abi, mode):
    # Every treatment starts a new process. Warm code without touching the heap
    # of the operation, then take two kernel measurements inside the plugin.
    compute(proc, "stack", 0)
    before = snapshot(proc, abi, 0)
    result = call(proc, "service.call", service="allocation", name=NAME,
                  input=dict(mode=mode, phase="memory"))["value"]
    assert result["energy"] == sum(reference(i + 1) for i in range(128))
    after = snapshot(proc, abi, 0)
    if abi == 45:
        scratch = after["scratch"]
        assert scratch["peakBytes"] >= 128 * PAGE
        if mode != "arena":
            expected = 128 * 256 if mode == "many" else 1
            assert scratch["allocations"] - before["scratch"]["allocations"] == expected
            assert scratch["peakBytes"] == 128 * PAGE
    delta = {k: result[k + "Live"] - result[k + "Before"] for k in ("physical", "rss")}
    return dict(abi=abi, mode=mode, sample=result, deltaBytes=delta, released=memory(proc.pid),
                scratch=after.get("scratch"))


def run(directory, product, abi, trial, samples, batches, mode=None):
    host, cti, info = product
    assert digest(cti) == info["cti"]
    home = directory / f"session-{trial}-{abi}-{mode}"
    home.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith("CUTRANS_")}
    env.update(HOME=str(home), CFFIXED_USER_HOME=str(home), TMPDIR=str(home) + "/",
               CUTRANS_HOME=str(home / "user"))
    with subprocess.Popen([host, "run", "--isolated"], cwd=home, env=env,
                          text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
        installed = call(proc, "install", path=str(cti))
        assert installed["name"] == NAME and installed["abi"] == abi
        report = footprint(proc, abi, mode) if mode else measure(proc, abi, trial, samples, batches)
    assert proc.returncode == 0
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--old", type=Path, required=True, help="signed 105 directory")
    other = parser.add_mutually_exclusive_group(required=True)
    other.add_argument("--new", type=Path, help="signed 107 directory")
    other.add_argument("--check-sdk", type=Path, help="compile ABI 45 and rehearse only on 105")
    args = parser.parse_args()
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as scratch:
        root = Path(scratch)
        products = {44: prepare(root, args.old.resolve(), 44)}
        if args.new:
            products[45] = prepare(root, args.new.resolve(), 45)
        else:
            compile_fixture(root, args.check_sdk.resolve(), 45)
        samples = {abi: {mode: [] for mode in MODES} for abi in products}
        batches = {abi: {mode: [] for mode in MODES} for abi in products}
        trials = []
        for trial in range(6 if args.new else 1):
            pair = []
            for abi in (list(products) if trial % 2 == 0 else list(reversed(products))):
                report = run(root, products[abi], abi, trial, samples[abi], batches[abi])
                pair.append(report)
            assert len({item["energySha256"] for item in pair}) == 1
            trials.extend(pair)
        resident = []
        for trial in range(3 if args.new else 1):
            for mode in MEMORY[trial:] + MEMORY[:trial]:
                for abi in (list(products) if trial % 2 == 0 else list(reversed(products))):
                    resident.append(run(root, products[abi], abi, trial, None, None, mode))

    def summarize(table):
        return {abi: {mode: summary(values) for mode, values in rows.items()} for abi, rows in table.items()}

    footprint_medians = {
        abi: {mode: {key: median(s["deltaBytes"][key] for s in resident
                                 if s["abi"] == abi and s["mode"] == mode)
                     for key in ("rss", "physical")} for mode in MEMORY}
        for abi in products
    }
    result = dict(products={abi: p[2] for abi, p in products.items()},
                  kernel=digest(SOURCE / "plugin.zig"), driver=digest(Path(__file__)),
                  platform=platform.platform(), pageBytes=PAGE, batch=BATCH, modes=MODES,
                  operation=summarize(samples), roundTrip=summarize(batches), trials=trials,
                  livePayload=PAGE * 128, medianDeltaBytes=footprint_medians, footprint=resident)
    if args.new:
        result["pairedDelta"] = paired(trials)
    file = proof / ("allocation.json" if args.new else "rehearsal.json")
    file.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(file, result["operation"], footprint_medians)


if __name__ == "__main__":
    main()
