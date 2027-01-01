"""Compare runtime.resources and an uncached table lookup through signed MCP.

Run within a managed task, passing the 0.48 and 0.49 release folders to
--baseline and --release. Both take full readings. The latter additionally
reads a summary, eight rows by provider, and one row by instance number.
Each SDK compiles the same Zig source. A third package additionally reports
the pool on every lookup. All six permutations run in fresh processes. Times
include MCP framing, transfer and client parsing. Construction, installation,
assertions and the first seven calls for each operation are outside the timer.
"""
import argparse
import hashlib
import importlib.util
import itertools
import json
import math
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time


# Compile identical code per SDK. Only the optional third probe publishes a
# sample on each use. No compatibility path is built into any of the packages.
SOURCE = """
const ct = @import("cutrans");
const Row = struct {
    data: [256]u8,
    owner: *ct.Memory,
    pub fn init(m: *ct.Memory, byte: u8) !Row {
        return .{.data = @splat(byte), .owner = m};
    }
};
export fn ct_render(raw: *ct.CT, _: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const n: usize = @intFromFloat(c.number(c.request(), "rows"));
    var sum: u32 = 0;
    for (0..n) |i| {
        const key = [_]u8{@intCast(i)};
        const row = ct.Pool(Row, u8).borrow(c, .{ .kind = "table", .key = &key }, key[0])
            orelse return c.fail("table unavailable");
        defer row.release();
        // optional observation
        sum += row.item.data[i];
    }
    const result = c.object() orelse return null;
    return if (c.putNumber(result, "sum", @floatFromInt(sum))) result else null;
}
"""


def prepare(release, work, sampled):
    sdk = release / "SDK"
    app, = release.glob("*.app")
    host = app / "Contents/MacOS/cutrans-headless"
    assert hashlib.sha256(host.read_bytes()).hexdigest() == json.loads((release / "frozen.json").read_bytes())["headless"]
    subprocess.run(["/usr/bin/codesign", "--verify", host], check=True)
    spec = importlib.util.spec_from_file_location("client", sdk / "client.py")
    client = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(client)
    source = work / "bench.rows"
    source.mkdir(parents=True)
    env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/")
    for name in list(env):
        if name.startswith("CUTRANS_"):
            del env[name]
    abi = json.loads((sdk / "example/demo.dial/plugin.json").read_bytes())["abi"]
    rows = dict(type="integer", min=0, max=256, default=0)
    request = dict(type="object", fields=dict(rows=rows))
    manifest = dict(abi=abi, name=source.name, title="表", schema=dict(type="object", fields={}),
                    projection="bench.sum", formats={"bench.sum": dict(present="value", request=request)})
    (source / "plugin.json").write_text(json.dumps(manifest))
    program = SOURCE
    if sampled:
        program = program.replace("// optional observation",
                                  "row.item.owner.reportPool(row.item.owner, 128, 128, 128, 0);")
    (source / "plugin.zig").write_text(program)
    packet = work / "bench.rows.cti"
    subprocess.run([sys.executable, "-B", sdk / "pack.py", source, packet],
                   check=True, cwd=work, env=env, stdout=subprocess.DEVNULL, timeout=120)
    home = work / "user"
    client.install_services(host, home, release / "Plugins", env=env, services=["mcp"])
    connection = client.Client(host, home=home, mode="isolated")
    connection.env = dict(env, CUTRANS_HOME=str(home))
    with connection as session:
        session.call("install", path=str(packet))
    return connection, dict(build=release.name, abi=abi, host=hashlib.sha256(host.read_bytes()).hexdigest(),
                            source=hashlib.sha256(program.encode()).hexdigest(),
                            cti=hashlib.sha256(packet.read_bytes()).hexdigest())


def measure(connection, count, name):
    samples, body_sizes = {}, {}
    full = {} if name == "baseline" else dict(instances="all")
    with connection as c:
        space = c.call("blank")["space"]
        obj = c.call("create", space=space, plugin="bench.rows")["id"]
        for rows in (0, 1, 64, 256):
            def check(snapshot):
                assert snapshot["idle"] == rows and snapshot["creates"] == rows
                assert snapshot["bytes"] == 264 * rows and snapshot["leases"] == 0
                assert snapshot["managedBytes"] == snapshot["bytes"] == snapshot["idleBytes"]

            args = dict(id=obj, space=space, request=dict(rows=rows), stats=True)
            expected = rows * (rows - 1) // 2
            assert c.call("observe", **args)["value"]["sum"] == expected
            before = c.call("runtime.resources", **full)
            check(before)
            entries = before["entries"]
            assert len(entries) == rows and all(e["provider"] == "bench.rows" and e["bytes"] == 264 for e in entries)
            queries = {"full": (full, entries)}
            if name != "baseline":
                if rows == 256:
                    maximum = c.call("runtime.resources", instances={"limit": 256})
                    assert maximum["entries"] == entries and maximum["entryPage"]["nextAfter"] is None
                    seen = []
                    query = {}
                    for _ in range(4):
                        part = c.call("runtime.resources", instances=query)
                        check(part)
                        assert len(part["entries"]) == 64 and part["entryPage"]["offset"] == len(seen)
                        seen.extend(part["entries"])
                        query = {"after": part["entryPage"]["nextAfter"]}
                    assert query["after"] is None and seen == entries
                number = entries[-1]["instance"] if rows else 1
                queries.update(summary=({}, None),
                               page=(dict(instances=dict(provider="bench.rows", limit=8)), entries[:8]),
                               instance=(dict(instances=dict(instance=number)), entries[-1:]))
            queries["observe"] = (args, None)
            for key, (payload, expected_rows) in queries.items():
                op = "observe" if key == "observe" else "runtime.resources"
                ns = []
                for i in range(7 + count):
                    start = time.perf_counter_ns()
                    result = c.call(op, **payload)
                    elapsed = time.perf_counter_ns() - start
                    if op == "observe":
                        assert result["value"]["sum"] == expected
                    else:
                        check(result)
                        if expected_rows is None:
                            assert "entries" not in result and "entryPage" not in result
                        else:
                            assert result["entries"] == expected_rows
                            if name != "baseline":
                                assert result["entryPage"]["total"] == (min(1, rows) if key == "instance" else rows)
                                more = key == "page" and rows > 8
                                assert result["entryPage"]["nextAfter"] == (entries[7]["instance"] if more else None)
                    if i >= 7:
                        ns.append(elapsed)
                label = f"{key}-{rows}"
                samples[label] = ns
                if op == "runtime.resources":
                    # Compact content only. Keep this serialization outside the timer.
                    body_sizes[label] = len(json.dumps(result, separators=(",", ":"), ensure_ascii=False).encode())
            after = c.call("runtime.resources", **full)
            check(after)
            assert after["creates"] == rows and after["hits"] - before["hits"] == rows * (count + 7)
            if name == "report":
                assert all(e["pool"]["reports"] >= count + 8 for e in after["entries"])
        assert c.call("runtime.trim")["bytes"] == 0
    return samples, body_sizes


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--baseline", type=Path, required=True)
    p.add_argument("--release", type=Path, required=True)
    p.add_argument("--rounds", type=int, default=61)
    p.add_argument("--cycles", type=int, default=1)
    args = p.parse_args()
    if min(args.rounds, args.cycles) < 1:
        p.error("--rounds and --cycles must be positive")
    cases = {"baseline": args.baseline, "current": args.release, "report": args.release}
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as folder:
        runs, inputs, series = {}, {}, {}
        for name, path in cases.items():
            runs[name], inputs[name] = prepare(path.resolve(), Path(folder) / name, name == "report")
        assert inputs["baseline"]["source"] == inputs["current"]["source"]
        assert [inputs[key]["abi"] for key in cases] == [48, 49, 49]
        trials = []
        for cycle in range(args.cycles):
            for order in itertools.permutations(cases):
                for label in order:
                    data, sizes = measure(runs[label], args.rounds, label)
                    trials.append(dict(cycle=cycle, name=label, ns=data, compactBodyBytes=sizes))
                    for operation, values in data.items():
                        series.setdefault(operation, {}).setdefault(label, []).extend(values)
        def stats(values):
            return dict(count=len(values), medianUs=statistics.median(values) / 1e3,
                        p90Us=sorted(values)[math.ceil(.9 * len(values)) - 1] / 1e3)
        summary = {op: {k: stats(v) for k, v in by_case.items()} for op, by_case in series.items()}
        report = dict(inputs=inputs, trials=trials, summary=summary)
        (Path(os.environ["CUTRANS_PROOF_DIR"]) / "resource-queries.json").write_text(json.dumps(report))
        print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
