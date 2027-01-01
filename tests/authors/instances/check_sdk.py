"""Compile the three author cases and validate their outputs without a host."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile

from catalog import replay as station
from exclusive import check as ripple
from shared import verify as grid


def check(sdk, tmp):
    packages = grid.build(sdk, tmp)
    paths, updated = station.prepare(tmp, sdk)
    maps = [folder / "field.maps.cti" for folder in (paths[-1], updated)]
    wave = tmp / "wave.cti"
    subprocess.run([sys.executable, "-B", sdk / "pack.py", ripple.SOURCE, wave], cwd=tmp, check=True)
    report = dict(abi=49, packages={}, tests={})
    for path in [*packages.values(), *paths[:-1], *maps, wave]:
        obj = json.loads(path.read_bytes())
        manifest = json.loads(obj["manifest"])
        assert manifest["abi"] == report["abi"]
        item = dict(name=manifest["name"], ctiDigest=obj["sha256"])
        if path in maps:
            item["packageDigest"] = json.loads((path.parent / "package.json").read_text())["digest"]
        report["packages"][str(path.relative_to(tmp))] = item
    original, newer = [report["packages"][str(path.relative_to(tmp))] for path in maps]
    assert original["ctiDigest"] == newer["ctiDigest"] and original["packageDigest"] != newer["packageDigest"]

    def mock(name, src, budget, *options, peak, retained, allocations, creates, denied=0):
        command = [sys.executable, "-B", sdk / "mock.py", src, "--memory-budget", str(budget), *options]
        output = json.loads(subprocess.check_output(command, cwd=tmp, timeout=180))
        memory = output["memory"]
        assert memory["budgetBytes"] == budget and not any(memory["current"].values()), memory
        assert memory["peak"]["managedBytes"] == memory["peak"]["bytes"] == peak, memory
        assert memory["peak"]["retainedBytes"] == retained, memory
        assert memory["allocations"] == memory["releases"] == allocations and memory["denied"] == denied, memory
        if "instances" in output:
            stats = output["instances"]
            assert stats["creates"] == stats["destroys"] == creates, stats
        else:
            assert not creates
        value = output.pop("result")
        if "cells" in value:
            output["cellsSHA256"] = sha256(struct.pack("<512i", *map(int, value["cells"]))).hexdigest()
        else:
            output["result"] = value
        report["tests"][name] = output
        return value

    for consumer in (grid.LIGHT, grid.EDGE):
        for label, budget in (("exact", grid.SIZE), ("short", grid.SIZE - 1), ("zero", 0)):
            built = int(budget == grid.SIZE)
            cells = mock(f"{consumer}-{label}", tmp / consumer, budget,
                         "--lib", tmp / grid.LIB, "--lib", tmp / grid.KERNEL,
                         "--request", json.dumps(dict(probe="verify")),
                         peak=built * grid.SIZE, retained=built * grid.SIZE, allocations=built,
                         creates=built, denied=1 - built)
            assert cells["cells"] == grid.reference(consumer, 23, 1536, 1536, 0)

    expected = ripple.reference()
    for probe, budget in [("borrow", ripple.COST), ("private", ripple.COST), ("borrow", 0)]:
        value = mock(f"wave-{probe}-{budget}", ripple.SOURCE, budget, "--request",
                     json.dumps(dict(ripple.SHAPE, probe=probe)), peak=ripple.COST,
                     retained=budget if probe != "private" else 0, allocations=1,
                     creates=int(probe == "borrow" and budget != 0), denied=int(budget == 0))
        assert value == dict(bytes=len(expected), sha256=ripple.digest(expected))

    failed = subprocess.run([sys.executable, "-B", sdk / "mock.py", ripple.SOURCE,
                             "--memory-budget", str(ripple.COST), "--request",
                             json.dumps(dict(ripple.SHAPE, probe="fail"))],
                            cwd=tmp, capture_output=True, text=True, timeout=180)
    assert failed.returncode == 1, failed
    error = json.loads(failed.stderr.splitlines()[-1])["error"]
    assert "涟漪工作区构造失败" in error, error
    report["tests"]["wave-failed"] = dict(error=error)

    # The mock resolves attachments next to the author sources. Only use
    # a temporary copy so the two codebooks never touch the originals.
    sources = shutil.copytree(station.ROOT / "maps", tmp / "station-src")
    shutil.copytree(paths[-1] / "files", sources / "files")
    asset = tmp / "pairs.bin"
    for count, budget in [(65535, station.SIZE), (65536, station.SIZE), (65535, station.SIZE - 1)]:
        asset.write_bytes(bytes(station.PAIR) * count)
        short = budget < station.SIZE
        peak = station.SIZE - station.COUNTERS if short else station.SIZE
        value = mock(f"pairs-{count}-{budget}", station.ROOT / "query", budget,
                     "--lib", station.ROOT / "formats", "--lib", sources,
                     "--asset", f"1={asset}", "--values", json.dumps(dict(station=station.NORTH, samples=1)),
                     peak=peak, retained=peak, allocations=1 if short else 2,
                     creates=int(count == 65535 and not short), denied=int(short))
        assert value == dict(ready=True, count=count)
    return dict(ok=True, **report)


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("验收需启用 Python 断言")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk", required=True, type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as folder:
        os.environ["TMPDIR"] = folder
        results = check(args.sdk.resolve(), Path(folder))
    proof = Path(os.environ["CUTRANS_PROOF_DIR"]) / "sdk.json"
    proof.write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n")
    print(proof, len(results["packages"]), "packages,", len(results["tests"]), "checks")
