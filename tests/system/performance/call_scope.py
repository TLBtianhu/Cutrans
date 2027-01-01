"""Compare manual and typed bindings for the same three-package MCP workload.

Each subprocess builds with its own release's SDK, installs into a new user,
and verifies every answer and the number and identity of all table leases.
"""
import argparse
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time


MODES = {"baseline": (48, False), "manual": (49, False), "typed": (49, True)}


def build(sdk, work, abi, typed):
    dep = {}
    table, bridge = "measure.table", "measure.bridge"
    if typed:
        (work / "calls.zig").write_text("""
const ct = @import("cutrans");
const Signature = fn (*ct.CT, u8) callconv(.c) u32;
pub const At = ct.Function("measure.table", "at", Signature);
pub const Lookup = ct.Function("measure.bridge", "lookup", Signature);
""")

    def pack(name, code, **meta):
        src = work / name
        src.mkdir()
        if typed:
            (src / "build.json").write_text(json.dumps(dict(modules={"api": "../calls.zig"})))
            code = 'const api = @import("api");\n' + code
        (src / "plugin.zig").write_text('const ct = @import("cutrans");\n' + code)
        (src / "plugin.json").write_text(json.dumps(dict(abi=abi, name=name, title=name, **meta)))
        output = work / (name + ".cti")
        args = [item for path in dep.values() for item in ["--lib", path]]
        subprocess.run([sys.executable, "-B", sdk / "pack.py", src, output, *args],
                       check=True, cwd=work, stdout=subprocess.DEVNULL, timeout=120)
        dep[name] = output

    pack(table, """
const Table = struct {
    a: [256]u32,
    pub fn init(_: *ct.Memory, _: void) !Table {
        var t: Table = undefined;
        for (&t.a, 0..) |*v,i| v.* = @intCast(i*i);
        return t;
    }
};
EXPORT
fn at(raw: *ct.CT, i: u8) callconv(.c) u32 {
    const lease = ct.Pool(Table,void).borrow(.{.raw=raw},.{
        .kind="squares", .key="",
    },{}) orelse return 0xffffffff;
    defer lease.release();
    return lease.item.a[i];
}
""".replace("EXPORT", 'comptime { api.At.implement(&at); }' if typed else
            'comptime { @export(&at, .{.name="at"}); }'))
    pack(bridge, """
comptime { api.Lookup.implement(&lookup); }
fn lookup(raw: *ct.CT, i: u8) callconv(.c) u32 {
    const child = api.At.linked(.{.raw=raw}) orelse return 0xffffffff;
    return child.invoke(.{i});
}
""" if typed else """
extern fn at(raw: *ct.CT, i: u8) u32;
export fn lookup(raw: *ct.CT, i: u8) u32 {
    const c = ct.Call{.raw=raw};
    const child = c.linked("measure.table") orelse return 0xffffffff;
    return at(child.raw,i);
}
""", requires=[table], link=[table])
    bind = ('const lookup = api.Lookup.dynamic(c) orelse return null;' if typed else
            '''const b = c.bind("measure.bridge", "lookup") orelse return null;
               const lookup = b.function(*const fn (*ct.CT, u8) callconv(.c) u32);''')
    invoke = ("lookup.invoke(.{@truncate(start+k)})" if typed else "lookup(b.call.raw, @truncate(start+k))")
    pack("measure.query", """
export fn ct_render(raw: *ct.CT, _: ct.Value) ct.Value {
    const c = ct.Call{.raw=raw};
    const start: u32 = @intFromFloat(c.number(c.request(),"start"));
    const count: u32 = @intFromFloat(c.number(c.request(),"length"));
    var sum: u64 = 0;
    if (c.number(c.request(), "repeat") == 0) {
        BIND
        for (0..count) |k| sum += INVOKE;
    } else {
        for (0..count) |k| {
            BIND
            sum += INVOKE;
        }
    }
    const result = c.object() orelse return null;
    if (!c.putNumber(result,"sum",@floatFromInt(sum))) return null;
    return result;
}
""".replace("BIND", bind).replace("INVOKE", invoke), requires=[bridge],
        projection="measure.values", schema=dict(type="object", fields={}),
        formats={"measure.values": dict(present="value", request=dict(type="object", fields={
            k: dict(type="integer", default=0) for k in ("start", "length", "repeat")}))})
    return dep


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def trial(d, mode, rounds, temp):
    sys.path.insert(0, str(d / "SDK"))
    from client import Client, install_services
    abi, typed = MODES[mode]
    app, = d.glob("*.app")
    host = app / "Contents/MacOS/cutrans-headless"
    seal = json.loads((d / "frozen.json").read_bytes())
    assert digest(host) == seal["headless"] and f"0.{abi}." in seal["version"], seal["version"]
    subprocess.run(["codesign", "--verify", "--deep", "--strict", app], check=True)
    home = temp / "home"
    paths = build(d / "SDK", temp, abi, typed)
    packages = {name: digest(path) for name, path in paths.items()}
    env = dict(os.environ, HOME=str(temp), CFFIXED_USER_HOME=str(temp), TMPDIR=str(temp) + "/")
    install_services(host, home, d / "Plugins", services="mcp", env=env)
    client = Client(host, home=home, mode="isolated")
    client.env.update({k: env[k] for k in ("HOME", "CFFIXED_USER_HOME", "TMPDIR")})

    def cache():
        return {path.name for path in (home / "Cache").rglob("*.dylib")}

    with client as c:
        space = c.call("blank")["space"]
        before = cache()
        for name, path in paths.items():
            assert c.call("install", path=str(path))["name"] == name
        installed = cache()
        i = c.call("create", space=space, plugin="measure.query", values={})["id"]
        created = cache()
        start = time.perf_counter_ns()
        job = c.call("runtime.prepare", space=space, id=i)
        submitted = time.perf_counter_ns()
        while job["status"] in ("queued", "running"):
            assert time.perf_counter_ns() - start < 10_000_000_000
            time.sleep(.0002)
            job = c.call("job.status", space=space, job=job["job"])
        ready = time.perf_counter_ns()
        assert job["status"] == "prepared" and job["phase"] == "code" and not job["sampleNs"], job
        prepared = cache()
        assert not c.call("runtime.resources")["creates"]
        cold = dict(codeMs=job["codeNs"]/1e6, submitMs=(submitted-start)/1e6, waitMs=(ready-start)/1e6)
        phases = [("1", 1, 0), ("128", 128, 0), ("rebind", 128, 1)]
        timings = {key: [] for key, *_ in phases}
        for j in range(rounds + 5):
            shift = j % len(phases)
            order = phases[shift:] + phases[:shift]
            if j // len(phases) % 2:
                order.reverse()
            for key, length, repeat in order:
                t = time.perf_counter_ns()
                reply = c.call("observe", space=space, id=i, request=dict(start=j, length=length, repeat=repeat))
                ms = (time.perf_counter_ns()-t) / 1e6
                assert reply["value"]["sum"] == sum(((j+k) % 256)**2 for k in range(length)), reply
                if j == 0 and key == "1":
                    first = cache()
                    assert before <= installed <= created <= prepared <= first
                    assert len(first - before) == 2, (before, installed, created, prepared, first)
                    cold.update(firstMs=ms, images=dict(install=len(installed-before), create=len(created-installed),
                                prepare=len(prepared-created), first=len(first-prepared)))
                if j >= 5:
                    timings[key].append(ms)
        # Same queries, 127 extra bindings. This is a paired estimate, not an instruction timer.
        timings["extraBinding"] = [(each-once)/127 for each, once in zip(timings["rebind"], timings["128"])]
        stats = c.call("runtime.resources", **({"instances": "all"} if abi == 49 else {}))
        assert (stats["creates"], stats["hits"], stats["leases"]) == (1, 257*(rounds+5)-1, 0), stats
        assert [r["provider"] for r in stats["entries"]] == ["measure.table"], stats
        assert stats["entries"][0]["kind"] == "squares" and not stats["failures"]
        final = c.call("runtime.trim")
        assert final["destroys"] == 1 and final["idle"] == 0 and not final["bytes"], final
        return dict(mode=mode, version=seal["version"], abi=abi, times=timings, cold=cold, packages=packages,
                    creates=stats["creates"], hits=stats["hits"], leases=0, destroys=final["destroys"],
                    provider=stats["entries"][0]["provider"], executable=seal["headless"])


def run():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--rounds", type=int, default=301)
    p.add_argument("--trial", choices=MODES)
    p.add_argument("--baseline", type=Path, default=Path("out/releases/Cutrans 0.48 · 构建 113"))
    p.add_argument("--release", type=Path, default=Path("out/releases/Cutrans 0.49 · 构建 116"))
    args = p.parse_args()
    if args.rounds < 1:
        p.error("--rounds must be positive")
    if args.trial:
        with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
            release = args.baseline if args.trial == "baseline" else args.release
            print(json.dumps(trial(release.resolve(), args.trial, args.rounds, Path(tmp))))
        return
    log = []
    modes = list(MODES)
    for i in range(len(modes)):
        for mode in modes[i:] + modes[:i]:
            cmd = [sys.executable, "-B", __file__, "--trial", mode, *sys.argv[1:]]
            log.append(json.loads(subprocess.check_output(cmd)))
    metrics = {}
    for mode in modes:
        metrics[mode] = {}
        cases = [item for item in log if item["mode"] == mode]
        assert all(item["packages"] == cases[0]["packages"] for item in cases)
        for field in ("codeMs", "waitMs", "firstMs"):
            metrics[mode][field] = statistics.median(item["cold"][field] for item in cases)
        for length in ("1", "128", "rebind", "extraBinding"):
            times = sorted(t for item in cases for t in item["times"][length])
            metrics[mode][length] = dict(n=len(times), medianMs=statistics.median(times),
                                         p90Ms=times[math.ceil(len(times)*.9)-1])
    print(json.dumps(metrics, indent=2))
    (Path(os.environ["CUTRANS_PROOF_DIR"]) / "call-scope.json").write_text(
        json.dumps(dict(log=log, metrics=metrics), indent=2) + "\n")


if __name__ == "__main__":
    run()
