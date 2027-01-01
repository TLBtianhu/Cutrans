"""Drive the bundled packer, MCP and desktop against generated station records."""
import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import random
import statistics
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parent
NORTH = "field.maps/north"
SOUTH = "field.maps/south"
PLUGIN = "field.changes"
COUNTERS = 256 * 256 * 2
SIZE = COUNTERS + 8  # One pointer in the 64-bit pool object.


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def create_payload(folder):
    payload = folder / "payload"
    for name, table in (("north", IDENTITY), ("south", REVERSE)):
        station = payload / name
        station.mkdir(parents=True)
        (station / "codes.bin").write_bytes(table)
    return payload


def prepare(folder, sdk):
    payload = create_payload(folder)

    def package(source, out, *options):
        result = folder / out
        subprocess.run([sys.executable, "-B", sdk / "pack.py", ROOT / source, result, *options],
                       cwd=folder, check=True, timeout=180)
        return result

    dep = ["--lib", ROOT / "formats"]
    base = [package("formats", "formats.cti"), package("query", "query.cti", *dep),
            package("maps", "maps", *dep, "--files", payload)]
    (payload / "north" / "codes.bin").write_bytes(SHIFT)
    return base, package("maps", "maps-new", *dep, "--files", payload)


IDENTITY = bytes(range(256))
REVERSE = IDENTITY[::-1]
SHIFT = IDENTITY[128:] + IDENTITY[:128]
PAIR = (11, 29)
TESTS = [PAIR, (0, 255), (30, 41), (100, 200), (92, 101), (11, 11), (244, 226)]


def records(seed):
    random_part = random.Random(seed).randbytes(2 * 1024 * 1024)
    return (random_part + bytes(PAIR) * (seed * 100) + bytes([244, 226]) * (seed * 200)
            + bytes([139, 157]) * (seed * 300))


def expected(data, codebook, pair):
    # Independent reference including overlapping matches, e.g. AA in AAA.
    translated = data.translate(codebook)
    p = bytes(pair)
    i, count = translated.find(p), 0
    while i >= 0:
        count += 1
        i = translated.find(p, i + 1)
    return count


def memory(client):
    """Read macOS rusage_info_v0 from our live isolated MCP process."""
    class Usage(ctypes.Structure):
        _fields_ = [("uuid", ctypes.c_uint8 * 16)] + [
            (name, ctypes.c_uint64) for name in (
                "user", "system", "idle_wakes", "intr_wakes", "pageins", "wired",
                "resident", "footprint", "start", "exit")]
    info = Usage()
    libc = ctypes.CDLL(None)
    assert libc.proc_pid_rusage(client.process.pid, 0, ctypes.byref(info)) == 0
    assert info.resident > 0 and info.footprint > 0
    return {"rssBytes": info.resident, "physicalFootprintBytes": info.footprint}


def meter(c, trim=False):
    r = c.call("runtime.trim" if trim else "runtime.resources", instances="all")
    assert r["device"]["creates"] == r["device"]["callbacks"] == 0
    assert r["leases"] == r["active"] == r["creating"] == r["destroying"] == 0, r
    assert r["idle"] * SIZE == r["idleBytes"] == r["bytes"] == r["managedBytes"], r
    assert r["knownBytes"] == r["estimatedBytes"] == r["unknownCount"] == 0, r
    for instance in r["entries"]:
        assert instance["provider"] == PLUGIN and instance["mode"] == "shared"
        assert instance["bytes"] == instance["managedBytes"] == SIZE and instance["status"] == "idle" and instance["leases"] == 0
    keys = ["budgetBytes", "requests", "hits", "creates", "failures", "rejected", "destroys",
            "idle", "leases", "bytes", "managedBytes", "peakBytes", "trimmed"]
    return {key: r[key] for key in keys if key in r}


def observe(c, k, correct, pair=PAIR, *, stats=True):
    start = time.perf_counter_ns()
    result = c.call("observe", **k, request=dict(source=pair[0], target=pair[1]), stats=stats)
    cost = (time.perf_counter_ns() - start) / 1e6
    assert result["value"] == {"ready": True, "count": correct}, (result, correct)
    if stats:
        assert result["stats"]["renders"] == 1
    return round(cost, 4)


def flush(c, space):
    r = c.call("env.flush", space=space)
    assert r["revision"] == r["savedRevision"] and not r["pending"] and r["error"] is None, r
    return r["revision"]


def setup(c, folder, env, data, station=NORTH):
    c.call("env.create", environment=env)
    space = c.call("open", environment=env)["space"]
    path = folder / "records.bin"
    path.write_bytes(data)
    asset = c.call("asset.import", space=space, path=str(path))
    assert asset["id"] == 1 and asset["sha"] == sha(path)
    item = c.call("create", space=space, plugin=PLUGIN, values=dict(station=station, samples=asset["id"]))
    assert item["id"] == 2
    return dict(space=space, id=item["id"])


def change(c, k, key, value):
    before = c.call("read", **k)
    c.call("patch", **k, revision=before["revision"],
           patches=[dict(op="replace", path="/" + key, value=value)])
    after = c.call("read", **k)
    assert after["value"][key] == value and after["revision"] == before["revision"] + 1


def compare_export(c, folder, k, name, selected):
    path = folder / name
    c.call("env.export", space=k["space"], path=str(path))
    env = json.loads((path / "environment.json").read_bytes())
    expected_names = {"field.codebook", PLUGIN}
    if selected:
        expected_names.add("field.maps")
    assert set(env["plugins"]) == expected_names, env["plugins"]
    values = json.loads((path / "Compositions" / f"{k['id']}.cut").read_bytes())["values"]
    assert set(values) == {"samples", "station"}
    assert values["station"] == selected
    return env["plugins"]


def exercise(c, folder, packages, updated, data, other):
    report = {}
    for package in packages:
        c.call("install", path=str(package))
    a = setup(c, folder, "North", data)
    b = setup(c, folder, "West", other)
    c2 = setup(c, folder, "Twin", data)
    overflow = setup(c, folder, "Frequent", bytes(PAIR) * 65536)
    assert meter(c)["requests"] == 0
    opts = c.call("candidates", **a, path="/station")
    assert opts["kind"] == "resource"
    names = {row["value"]: row["label"] for row in opts["items"]}
    assert set(names) == {"", NORTH, SOUTH} and names[NORTH] != names[SOUTH]
    report["choices"] = names
    counts = [expected(data, IDENTITY, pair) for pair in TESTS]
    south = expected(data, REVERSE, PAIR)
    west = expected(other, IDENTITY, PAIR)
    shifted = expected(data, SHIFT, PAIR)
    assert len(set([counts[0], west, south, shifted])) == 4
    report["identities"] = dict(assetId=1, north=counts[0], west=west, south=south, northNew=shifted,
                                 northSHA=hashlib.sha256(data).hexdigest(), westSHA=hashlib.sha256(other).hexdigest())
    report["beforeFirst"] = memory(c)
    report["firstMs"] = observe(c, a, counts[0])
    report["first"] = meter(c)
    assert report["first"]["creates"] == 1 and report["first"]["idle"] == 1
    observe(c, c2, counts[0])
    report["sameBytes"] = meter(c)
    assert report["sameBytes"]["hits"] == 1, "Equal bytes at another environment must reuse the table"
    observe(c, b, west)
    report["twoAssets"] = meter(c)
    assert report["twoAssets"]["creates"] == 2
    change(c, a, "station", SOUTH)
    observe(c, a, south)
    assert meter(c)["creates"] == 3
    c.call("undo", space=a["space"])
    assert c.call("read", **a)["value"]["station"] == NORTH
    observe(c, a, counts[0])
    report["undo"] = meter(c)
    assert report["undo"]["hits"] == 2
    # Also exercise ordinary projection memoization during both retargets.
    observe(c, a, counts[0], stats=False)
    change(c, a, "station", SOUTH)
    observe(c, a, south, stats=False)
    change(c, a, "station", NORTH)
    observe(c, a, counts[0], stats=False)
    path = folder / "second.bin"
    path.write_bytes(other)
    second = c.call("asset.import", space=a["space"], path=str(path))
    change(c, a, "samples", second["id"])
    observe(c, a, west, stats=False)
    change(c, a, "samples", 1)
    observe(c, a, counts[0], stats=False)
    assert meter(c)["creates"] == 3
    change(c, c2, "station", "")
    empty = c.call("observe", **c2, stats=True)
    assert empty["value"] == {"ready": False}
    report["noSelection"] = compare_export(c, folder, c2, "plain", "")
    report["selection"] = compare_export(c, folder, a, "selected", NORTH)
    c.call("install", path=str(updated))
    d = setup(c, folder, "Revised", data)
    report["newSelection"] = compare_export(c, folder, d, "retargeted", NORTH)
    assert report["selection"]["field.maps"] != report["newSelection"]["field.maps"]
    observe(c, d, shifted)
    observe(c, a, counts[0])
    assert meter(c)["creates"] == 4
    before = meter(c)
    observe(c, overflow, 65536)
    report["failedBuild"] = dict(meter(c), directCount=65536)
    assert report["failedBuild"]["failures"] == before["failures"] + 1
    assert report["failedBuild"]["idle"] == 4
    assert report["failedBuild"]["managedBytes"] == before["managedBytes"]
    assert report["failedBuild"]["peakBytes"] == 5 * SIZE
    report["beforeTrim"] = memory(c)
    original = c.call("read", **a)
    report["trim"] = meter(c, trim=True)
    assert report["trim"]["trimmed"] == 4 and report["trim"]["idle"] == 0
    assert report["trim"]["destroys"] == report["trim"]["creates"] == 4
    report["afterTrim"] = memory(c)
    cold, hot = [], []
    for trial in range(7):
        if trial:
            assert meter(c, trim=True)["trimmed"] == 1
        pre = meter(c)
        cold.append(observe(c, a, counts[0]))
        hot.extend(observe(c, a, n, p) for n, p in zip(counts, TESTS))
        post = meter(c)
        assert post["creates"] == pre["creates"] + 1 and post["hits"] == pre["hits"] + len(TESTS)
    assert c.call("read", **a) == original
    report["compare"] = dict(bytes=len(data), coldMs=cold, reuseMs=hot, pairs=TESTS, counts=counts,
                             coldMedianMs=statistics.median(cold), reuseMedianMs=statistics.median(hot))
    report["last"] = post
    for k in (a, b, c2, d, overflow):
        flush(c, k["space"])
    report["savedRevision"] = flush(c, a["space"])
    return report


def test(folder, proof, app):
    proof.mkdir(exist_ok=True)
    sdk = app / "SDK"
    bindir = app / "Cutrans 0.49.app/Contents/MacOS"
    host, desktop = bindir / "cutrans-headless", bindir / "cutrans"
    sys.path.insert(0, str(sdk))
    from client import Client, install_services
    home = folder / "home"
    packages, updated = prepare(folder, sdk)
    services = install_services(host, home, app / "Plugins", services={"gui", "mcp"})
    data, other = records(5), records(8)
    report = dict(desktop=sha(desktop), host=sha(host), services=services)
    os.environ["CUTRANS_INSTANCE_BYTES"] = str(8 * SIZE)
    with Client(host, home=home, mode="isolated") as c:
        report["mcp"] = exercise(c, folder, packages, updated, data, other)

    # Nonzero budget, one byte short. The pool object fits, then allocating
    # the array fails. Repeating the call must not retain either allocation.
    os.environ["CUTRANS_INSTANCE_BYTES"] = str(SIZE - 1)
    with Client(host, home=home, mode="isolated") as c:
        k = dict(space=c.call("open", environment="North")["space"], id=2)
        for attempt in range(1, 3):
            observe(c, k, report["mcp"]["identities"]["north"])
            short = meter(c)
            assert short["budgetBytes"] == SIZE - 1 and short["peakBytes"] == SIZE - COUNTERS, short
            assert short["requests"] == short["failures"] == attempt, short
            assert short["bytes"] == short["creates"] == short["rejected"] == 0, short
        report["shortBudget"] = short

    os.environ["CUTRANS_INSTANCE_BYTES"] = "0"
    with Client(host, home=home, mode="isolated") as c:
        k = dict(space=c.call("open", environment="North")["space"], id=2)
        assert meter(c)["budgetBytes"] == 0
        counts = report["mcp"]["compare"]["counts"]
        timings = [observe(c, k, n, p) for n, p in zip(counts, TESTS)]
        report["zeroBudget"] = meter(c)
        assert report["zeroBudget"]["rejected"] == len(TESTS) and report["zeroBudget"]["creates"] == 0
        assert report["zeroBudget"]["peakBytes"] == report["zeroBudget"]["failures"] == 0
        report["zeroBudget"]["directMs"] = timings
        report["zeroBudget"]["directMedianMs"] = statistics.median(timings)
    os.environ["CUTRANS_INSTANCE_BYTES"] = str(8 * SIZE)
    print(report["zeroBudget"], flush=True)
    from gui import desktop_run
    rev = report["mcp"]["savedRevision"]
    identities = report["mcp"]["identities"]
    report["gui"] = []
    for dark, start, dest, expected_key in [(False, NORTH, SOUTH, "south"), (True, SOUTH, NORTH, "north")]:
        result = desktop_run(folder, proof, host, desktop, home, start, dest,
                             identities[expected_key], rev, dark, meter=meter, observe=observe, flush=flush)
        report["gui"].append(result)
        rev = result["revision"]
    with Client(host, home=home, mode="isolated") as c:
        assert meter(c)["creates"] == 0
        for env, target in [("North", "north"), ("Revised", "northNew")]:
            k = dict(space=c.call("open", environment=env)["space"], id=2)
            saved = c.call("read", **k)
            assert saved["value"] == {"samples": 1, "station": NORTH}
            if env == "North":
                assert saved["revision"] == rev
            observe(c, k, identities[target])
        report["reopened"] = meter(c)
        assert report["reopened"]["creates"] == 2
    report["limits"] = ["macOS native host only", "No GPU or audio", "No concurrent cancellation",
                        "MCP timings include local transport, outside load not controlled",
                        "Memory is a process snapshot. Freed tables need not immediately reduce RSS."]
    report["experience"] = ["同包资源摘要相同，资源标识也要放进键。不同环境的编号会重复。",
                            "stats=True 才能排除投影结果缓存。timing 记录的是 MCP 完整调用时长。",
                            "桌面在进入检查器时已经计算，改选后两份表都可能闲置。使用计数差验证清理。"]
    report["authorFiles"] = {str(file.relative_to(ROOT)): sha(file) for file in
                             sorted(ROOT.rglob("*")) if file.suffix in (".py", ".json", ".zig")}
    report["ok"] = True
    path = proof / "report.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(path, report["mcp"]["compare"]["coldMedianMs"], report["mcp"]["compare"]["reuseMedianMs"])


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("This validation requires Python assertions.")
    parser = argparse.ArgumentParser()
    parser.add_argument("--release", type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as temp:
        os.environ["TMPDIR"] = temp
        test(Path(temp), Path(os.environ["CUTRANS_PROOF_DIR"]) / "catalog", args.release.resolve())
