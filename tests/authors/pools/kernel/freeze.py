"""Record the original command line program before any integration."""
import hashlib
import json
import os
from pathlib import Path
import statistics
import subprocess
import tempfile

here = Path(__file__).resolve().parent
proof = Path(os.environ["CUTRANS_PROOF_DIR"])
scratch = Path(os.environ["CUTRANS_SCRATCH_DIR"])
sites = [[0, 0], [113, 201], [255, 35], [137, 128]]


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def measure():
    with tempfile.TemporaryDirectory(dir=scratch) as work:
        exe = Path(work) / "standalone"
        args = ["zig", "build-exe", "standalone.zig", "-O", "ReleaseFast", "-lc"]
        subprocess.run([*args, "-femit-bin=" + str(exe)], cwd=here, check=True)
        proc = subprocess.run([exe], cwd=work, text=True, capture_output=True, check=True)
        results = {}
        for line in proc.stderr.splitlines():
            seed, trial, cold, warm, first, *values, total = map(int, line.split())
            assert first == values[0] and total == sum(values) * 256
            r = results.setdefault(str(seed), dict(outputs=values, cold_ns=[], warm_ns_per_call=[]))
            assert values == r["outputs"] and trial == len(r["cold_ns"])
            r["cold_ns"].append(cold)
            r["warm_ns_per_call"].append(warm / 1024)
        assert len(results) == 2
        for r in results.values():
            assert len(r["cold_ns"]) == 11
            r["median_cold_ns"] = statistics.median(r["cold_ns"])
            r["median_warm_ns"] = statistics.median(r["warm_ns_per_call"])
        return dict(sources={f: sha(here / f) for f in ["field.zig", "standalone.zig", "freeze.py"]},
                    zig=subprocess.check_output(["zig", "version"], text=True).strip(),
                    command=args, binary=sha(exe), sites=sites, seeds=results,
                    sample_count=1024, cache_bytes=256 * 256 * 2)


if __name__ == "__main__":
    baseline = measure()
    dest = proof / "baseline.json"
    with dest.open("x") as stream:
        json.dump(baseline, stream, indent=2)
    print(dest, sha(dest), json.dumps(baseline))
