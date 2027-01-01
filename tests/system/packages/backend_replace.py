"""Replace code and data below two independent Zig call paths via a real MCP process.

python3 -B tools/dev_task.py run TASK -- python3 -B tests/system/packages/backend_replace.py
"""
import argparse
import json
import os
from hashlib import sha256
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "tests/system")]
import disk
import freeze

CORE = "probe.factor"
# public endpoint, intermediate library, whether the endpoint links the library
PATHS = [("probe.area", "probe.sheet", False), ("probe.duration", "probe.scale", True)]
# The second release changes only code. The third changes only the attachment.
VERSIONS = [(3, False), (5, False), (5, True)]

# Each instance stores a copy of the package digest. Holding the caller's
# pointer would leave an invalid address as soon as the invocation ends.
COMMON = '''const ct = @import("cutrans");
const Cell = struct {
    factor: u32,
    stamp: [64:0]u8,

    pub fn init(_: *ct.Memory, input: Cell) !Cell { return input; }
};

fn remember(c: ct.Call, out: ct.Value, factor: u32, stamp: ct.String) u32 {
    var record = Cell{ .factor = factor, .stamp = undefined };
    @memcpy(record.stamp[0..64], stamp[0..64]);
    record.stamp[64] = 0;
    const b = ct.Pool(Cell, Cell).borrow(c, .{ .kind = "coefficient", .key = "" }, record) orelse return 0;
    defer b.release();
    if (!c.putText(out, "stamp", &b.item.stamp)) return 0;
    return b.item.factor;
}
'''
BOTTOM = '''
export fn coefficient(raw: *ct.CT, out: ct.Value) u32 {
    const c = ct.Call{ .raw = raw };
    const digest = c.fileDigest(null, "index.txt") orelse return 0;
    const extra: u32 = if (c.file(null, "plus.flag") != null) 2 else 0;
    return remember(c, out, FACTOR + extra, digest);
}
'''
MIDDLE = '''
export fn measure(raw: *ct.CT, out: ct.Value) u32 {
    const c = ct.Call{ .raw = raw };
    const factor = fetch(c, out);
    if (factor == 0) return 0;
    const stamp = c.text(c.get(out, "stamp")) orelse return 0;
    return remember(c, out, factor, stamp);
}
'''
TOP = '''const ct = @import("cutrans");
export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const out = c.object() orelse return null;
    const factor = fetch(c, out);
    if (factor == 0) return c.fail("coefficient unavailable");
    const n = c.number(values, "units") + c.number(c.request(), "offset");
    if (!c.putNumber(out, "value", n * @as(f64, @floatFromInt(factor)))) return null;
    return out;
}
'''


def fetch(dep, entry, linked):
    if linked:
        return f'''
extern fn {entry}(*ct.CT, ct.Value) u32;
fn fetch(c: ct.Call, out: ct.Value) u32 {{
    const child = c.linked("{dep}") orelse return 0;
    return {entry}(child.raw, out);
}}
'''
    return f'''
fn fetch(c: ct.Call, out: ct.Value) u32 {{
    const child = c.bind("{dep}", "{entry}") orelse return 0;
    return child.invoke(*const fn (*ct.CT, ct.Value) callconv(.c) u32, .{{out}});
}}
'''


def read(path):
    return json.loads(path.read_bytes())


def build(root, sdk):
    def pack(name, code, *, dep=None, link=False, projection=False, bonus=None, version=1):
        directory = root / name
        directory.mkdir(exist_ok=True)
        manifest = dict(abi=49, name=name, title=name)
        output = root / (name + ".cti")
        args = []
        if dep:
            manifest["requires"] = [dep]
            if link:
                manifest["link"] = [dep]
            args.extend(("--lib", root / dep))
        if projection:
            fmt = name + ".result"
            request = dict(type="object", fields=dict(offset=dict(type="integer", default=0)))
            manifest.update(projection=fmt, formats={fmt: dict(present="value", request=request)},
                            schema=dict(type="object", fields=dict(units=dict(type="integer", default=7))))
            args.extend(("--lib", root / CORE))
        if bonus is not None:
            output = root / f"backend-{version}"
            assets = directory / "files"
            assets.mkdir(exist_ok=True)
            (assets / "index.txt").write_text("reference")
            if bonus:
                (assets / "plus.flag").write_text("enabled")
            args.extend(("--files", assets, "--release", str(version)))
        (directory / "plugin.json").write_text(json.dumps(manifest))
        (directory / "plugin.zig").write_text(code)
        subprocess.run([sys.executable, "-B", sdk / "pack.py", directory, output, *args],
                       check=True, cwd=root, stdout=subprocess.DEVNULL, timeout=180)
        archive = output / (name + ".cti") if bonus is not None else output
        assert json.loads(read(archive)["manifest"]) == manifest
        return output

    backends = []
    for version, (factor, bonus) in enumerate(VERSIONS, 1):
        backends.append(pack(CORE, COMMON + BOTTOM.replace("FACTOR", str(factor)), bonus=bonus, version=version))
        if version == 1:
            # Compile all the upper packages exactly once, before either update exists.
            upper = {}
            for name, lib, link in PATHS:
                upper[lib] = pack(lib, COMMON + MIDDLE + fetch(CORE, "coefficient", not link),
                                  dep=CORE, link=not link)
                upper[name] = pack(name, TOP + fetch(lib, "measure", link), dep=lib, link=link, projection=True)
    receipts = [read(p / "package.json") for p in backends]
    assert len({r["digest"] for r in receipts}) == 3
    assert [r["release"] for r in receipts] == [1, 2, 3]
    a, b, c = [r["files"] for r in receipts]
    assert a[0] != b[0] == c[0] and a[1:] == b[1:] == c[1:2] and c[2]["path"] == "files/plus.flag"
    assert len({read(p / (CORE + ".cti"))["manifest"] for p in backends}) == 1
    return upper, backends, receipts


def exercise(host, services, work, upper, backends, receipts, runtime=None):
    from client import Client, ToolError, install_services

    home = work / "reader"
    env = dict(HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/",
               CUTRANS_HOME=str(home), PATH="/no-tools")
    if runtime:
        env["CUTRANS_RUNTIME"] = str(runtime)
    install_services(host, home, services, services="mcp", env=env)
    upper_bytes = {name: p.read_bytes() for name, p in upper.items()}
    upper_pins = {name: read(p)["sha256"] for name, p in upper.items()}
    versions = [r["digest"] for r in receipts]
    report = dict(host=freeze.sha(host), upper={k: freeze.sha(v) for k, v in upper.items()},
                  releases=receipts, checks=[], resources={}, cache=[], archives=[])
    folders = [home / "Environments" / f"pass-{i}" for i in range(len(versions))]
    cuts = []
    installed = {}

    def connection():
        c = Client(host, mode="isolated")
        c.env = env
        return c

    def verify_files(used):
        # Compare installed archives with the exact original bytes. A matching
        # internal digest alone wouldn't detect a rewrite of the outer CTI.
        packages = disk.packages(home)
        assert {r["digest"] for r in packages[CORE]} == set(used)
        hashes = {}
        for name, before in upper_bytes.items():
            archive, = (home / "Packages" / name).glob("*/*.cti")
            assert archive.read_bytes() == before == upper[name].read_bytes()
            hashes[name] = freeze.sha(archive)
            stamp = disk.stamp(home / "Packages" / name)
            assert stamp == installed.setdefault(name, stamp)
        for i, archive in enumerate(cuts):
            assert disk.files(folders[i] / "Compositions") == archive == cuts[0]
            assert disk.read(folders[i])["packages"] == {**upper_pins, CORE: versions[i]}

        report["archives"].append(dict(installed=used, ctis=hashes, environments=len(cuts),
                                       cuts={n: sha256(b).hexdigest() for n, b in cuts[0].items()}))

    def check(c, i, space, phase, reverse=False, offset=0):
        observed = []
        for target in ((2, 1) if reverse else (1, 2)):
            v = c.call("observe", space=space, id=target, request={"offset": offset})["value"]
            assert v == dict(stamp=versions[i], value=(7 + offset) * (3, 5, 7)[i]), (phase, i, target, v)
            observed.append(v)
        report["checks"].append(dict(phase=phase, release=i+1, offset=offset, values=observed))

    def resources(c, tag, used, action="runtime.resources"):
        stats = c.call(action, instances="all")
        assert stats["leases"] == 0 and stats["failures"] == 0, stats
        rows = stats["entries"]
        assert len(rows) == len(used) * 3, stats
        assert all(r["status"] == "idle" and r["leases"] == 0 and r["kind"] == "coefficient"
                   and r["bytes"] > 0 for r in rows), rows
        for owner in [CORE, *(lib for _, lib, _ in PATHS)]:
            unique = {r["digest"] for r in rows if r["provider"] == owner}
            assert len(unique) == len(used), rows
            if owner == CORE:
                assert unique == set(used), rows
                assert all(r["hits"] >= 1 for r in rows if r["provider"] == owner), rows
        report["resources"][tag] = {k: stats[k] for k in ("creates", "hits", "destroys", "bytes", "entries")}
        return {(r["provider"], r["digest"]) for r in rows}

    def cache():
        return {p.name: (p.stat().st_mtime_ns, freeze.sha(p))
                for p in (home / "Cache").rglob("*.dylib")}

    with connection() as c:
        spaces = []
        before = cache()
        for i, folder in enumerate(folders):
            assert c.call("install", path=str(backends[i]))["name"] == CORE
            if not i:
                for name, archive in upper.items():
                    assert c.call("install", path=str(archive))["name"] == name
            c.call("env.create", environment=folder.name)
            space = c.call("open", environment=folder.name)["space"]
            spaces.append(space)
            for target, (name, _, _) in enumerate(PATHS, 1):
                assert c.call("create", space=space, plugin=name)["id"] == target
            assert c.call("env.flush", space=space)["savedRevision"] == 2
            cuts.append(disk.files(folder / "Compositions"))
            assert len(cuts[-1]) == 2
            verify_files(versions[:i+1])
            for j in reversed(range(i+1)):
                check(c, j, spaces[j], f"after-{i+1}")
            all_active = resources(c, f"after-{i+1}", versions[:i+1])
            after = cache()
            assert before.items() <= after.items()
            delta = sorted(after.keys() - before.keys())
            # Top + linked library and dynamic library + linked bottom give
            # one new image per route when code changes. Data reuses both.
            assert len(delta) == (4, 2, 0)[i], (i, delta)
            report["cache"].append(delta)
            before = after
        for space in spaces:
            c.call("close", space=space)
        initial = c.process
    assert initial.returncode == 0

    with connection() as c:
        restarted = c.process
        assert restarted.pid != initial.pid
        resources(c, "empty-restart", [])
        spaces = [c.call("open", environment=folder.name)["space"] for folder in folders]
        for i in reversed(range(len(spaces))):
            check(c, i, spaces[i], "restart", reverse=True)
        assert cache() == before
        assert resources(c, "restart", versions) == all_active
        verify_files(versions)
        remove = dict(plugin=CORE, digest=versions[1], force=True)
        try:
            c.call("uninstall", **remove)
            raise AssertionError("removed a version in use")
        except ToolError as err:
            assert err.payload["err"] == "PackageInUse", err.payload
        c.call("close", space=spaces[1])
        c.call("uninstall", **remove)
        # Two releases share code. Only the removed release and its dependent
        # instances are retired. Siblings must stay usable in this process.
        remaining = [versions[0], versions[2]]
        verify_files(remaining)
        assert resources(c, "retired", remaining) < all_active
        # Force a fresh call in each survivor. A cached projection could hide
        # the premature retirement of a still-usable runtime instance.
        for i in (0, 2):
            check(c, i, spaces[i], "retired", offset=1)
        resources(c, "survivors", remaining)
        retired, current = (report["resources"][k] for k in ("retired", "survivors"))
        assert current["creates"] == retired["creates"] and current["hits"] == retired["hits"] + 8
        c.call("install", path=str(backends[1]))
        spaces[1] = c.call("open", environment=folders[1].name)["space"]
        check(c, 1, spaces[1], "reinstalled")
        assert resources(c, "reinstalled", versions) == all_active
        verify_files(versions)
        assert cache() == before
        for space in spaces:
            c.call("close", space=space)
        resources(c, "trim", [], "runtime.trim")
        assert report["resources"]["trim"]["bytes"] == 0
    assert restarted.returncode == 0
    # Exercise the public desktop inspector on the same installed versions.
    # The MCP read is from a new process after the desktop commits and exits.
    install_services(host, home, services, services="gui", env=env)
    desktop = host.with_name(freeze.binary.name)
    report["desktop"] = freeze.sha(desktop)
    report["gui"] = []
    for i, folder in enumerate(folders):
        image = work / f"factor-{i+1}.png"
        command = [desktop, "--studio", "--silent", "--environment", folder.name, "--id", "2",
                   "--nanoui-script=resize:960x680;id:field/units;type:10;key:enter;live:0.1",
                   f"--nanoui-snapshot={image}"]
        state = json.loads(subprocess.check_output(command, cwd=work, env=env, timeout=60))
        assert state["id"] == 2 and state["revision"] == 3, state
        assert image.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
        with connection() as c:
            s = c.call("open", environment=folder.name)["space"]
            updated = c.call("observe", space=s, id=2)["value"]
            assert updated == dict(stamp=versions[i], value=(30, 50, 70)[i]), updated
            assert c.call("observe", space=s, id=1)["value"]["value"] == (21, 35, 49)[i]
            c.call("write", space=s, id=2, values={"units": 7}, revision=3)
            assert c.call("env.flush", space=s)["savedRevision"] == 4
            check(c, i, s, "restore")
        verify_files(versions)
        report["gui"].append(dict(release=i+1, output=updated, screenshot=freeze.sha(image)))
        if not runtime:
            (Path(os.environ["CUTRANS_PROOF_DIR"]) / image.name).write_bytes(image.read_bytes())
    return report


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--release", type=Path, default=freeze.release)
    p.add_argument("--pack-only", action="store_true", help="compile fixtures against the development SDK")
    args = p.parse_args()
    release = args.release.resolve()
    sdk = ROOT / "sdk" if args.pack_only else release / "SDK"
    with TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        work = Path(tmp).resolve()
        upper, backends, receipts = build(work, sdk)
        if args.pack_only:
            print("PASS 4 upper CTIs, 3 distinct installation digests")
            return
        sys.path.insert(0, str(sdk))
        host = release / freeze.app / freeze.headless
        for program in (host, host.with_name(freeze.binary.name)):
            subprocess.run(["codesign", "--verify", "--strict", program], check=True)
        report = exercise(host, release / "Plugins", work, upper, backends, receipts)
        freeze.save(Path(os.environ["CUTRANS_PROOF_DIR"]) / "backend-replace.json", report)
        print("PASS backend replacement, unchanged upper CTIs, instance sharing, removal and restart")


if __name__ == "__main__":
    main()
