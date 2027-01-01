"""Check dynamic calls and actual cross-package inlining in signed macOS arm64 images."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory


CONTRACT = """
const ct = @import("cutrans");
pub const Weight = ct.Function("sample.math", "sample_weight", fn (*ct.CT, f64) callconv(.c) f64);
pub const Offset = ct.Function("sample.math", "sample_offset", fn (f64) callconv(.c) f64);
"""
IMPORTS = """
const ct = @import("cutrans");
const api = @import("api");
"""
PROVIDER = """
comptime {
    api.Weight.implement(&weight);
    api.Offset.implement(&offset);
}
fn weight(raw: *ct.CT, x: f64) callconv(.c) f64 {
    const c = ct.Call{ .raw = raw };
    if (c.file(null, "active.txt") == null) return -1;
    return x * 1.25;
}
fn offset(x: f64) callconv(.c) f64 {
    return x + 3.5;
}
"""
RENDER = """
export fn ct_render(raw: *ct.CT, _: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const x = c.number(c.request(), "x");
    ROUTE
    const answer = c.object() orelse return null;
    if (!c.putNumber(answer, "value", y)) return null;
    return answer;
}
"""
ROUTES = {
    "dynamic": """
    const weight = api.Weight.dynamic(c) orelse return null;
    const offset = api.Offset.dynamic(c) orelse return null;
    const y = offset.invoke(.{weight.invoke(.{x})});
""",
    "linked": """
    const weight = api.Weight.linked(c) orelse return null;
    const y = api.Offset.pure(.{weight.invoke(.{x})});
""",
}

# The reference application uses its own SDK and the same provider arithmetic.
REFERENCE = {
    "dynamic": """
    const weight = c.bind("sample.math", "sample_weight") orelse return null;
    const offset = c.bind("sample.math", "sample_offset") orelse return null;
    const shift = offset.function(*const fn (f64) callconv(.c) f64);
    const y = shift(weight.invoke(*const fn (*ct.CT, f64) callconv(.c) f64, .{x}));
""",
    "linked": """
    const weight = c.linked("sample.math") orelse return null;
    const y = sample_offset(sample_weight(weight.raw, x));
""",
}


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def build(work, sdk, reference=False):
    if not reference:
        (work / "api.zig").write_text(CONTRACT)
    paths = {}

    def pack(name, code, **fields):
        src = work / name
        src.mkdir()
        meta = dict(abi=48 if reference else 49, name=name, title=name, **fields)
        (src / "plugin.json").write_text(json.dumps(meta))
        if not reference:
            (src / "build.json").write_text(json.dumps(dict(modules={"api": "../api.zig"})))
        (src / "plugin.zig").write_text(('const ct = @import("cutrans");\n' if reference else IMPORTS) + code)
        if fields.get("requires"):
            target = work / (name + ".cti")
            args = ["--lib", work / "sample.math"]
        else:
            target = work / "provider"
            (src / "files").mkdir()
            (src / "files/active.txt").write_text("apply weight")
            args = ["--files", src / "files"]
        subprocess.run([sys.executable, "-B", sdk / "pack.py", src, target, *args], cwd=work,
                       stdout=subprocess.DEVNULL, check=True, timeout=120)
        paths[name] = target

    provider, render = PROVIDER, RENDER
    if reference:
        provider = PROVIDER.replace("api.Weight.implement(&weight)", '@export(&weight, .{.name="sample_weight"})')
        provider = provider.replace("api.Offset.implement(&offset)", '@export(&offset, .{.name="sample_offset"})')
        render = "extern fn sample_weight(*ct.CT, f64) f64; extern fn sample_offset(f64) f64;\n" + RENDER
    pack("sample.math", provider)
    for route, code in (REFERENCE if reference else ROUTES).items():
        fmt = "sample." + route + ".value"
        request = dict(type="object", fields=dict(x=dict(type="number", default=0)))
        pack("sample." + route, render.replace("ROUTE", code), requires=["sample.math"],
             **({"link": ["sample.math"]} if route == "linked" else {}),
             schema=dict(type="object", fields={}), projection=fmt,
             formats={fmt: dict(present="value", request=request)})
    return paths


def assembly(paths):
    images, renders = {}, []
    for path in sorted(paths):
        instructions = subprocess.check_output(["xcrun", "otool", "-tvV", path], text=True)
        images[path.name] = digest(path)
        _, found, body = instructions.partition("_ct_render:\n")
        if found:
            renders.append((path.name, body.split("\n_")[0].strip()))
    assert len(renders) == 1, (images, renders)
    image, body = renders[0]
    # The provider alone multiplies by 1.25 and adds 3.5 to a runtime input.
    # Both operations must move into the linked caller. Host callbacks remain indirect.
    return dict(images=images, caller=image, instructions=body.splitlines(),
                multiply=bool(re.search(r"\bfmul\s", body)), add=bool(re.search(r"\bfadd\s", body)),
                directCall=bool(re.search(r"\bbl\s|_sample_(weight|offset)", body)))


def verify(release, work, reference):
    sdk = release / "SDK"
    sys.path.insert(0, str(sdk))
    from client import Client, install_services
    app, = release.glob("*.app")
    host = app / "Contents/MacOS/cutrans-headless"
    seal = json.loads((release / "frozen.json").read_bytes())
    assert digest(host) == seal["headless"], seal["version"]
    subprocess.run(["codesign", "--verify", "--deep", "--strict", app], check=True)
    paths = build(work, sdk, reference)
    report = dict(version=seal["version"], host=digest(host), api=digest(sdk / "api/Cutrans.zig"),
                  packages={k: digest(v / (k + ".cti") if v.is_dir() else v) for k, v in paths.items()})
    home = work / "home"
    env = dict(HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/")
    install_services(host, home, release / "Plugins", services="mcp", env={**os.environ, **env})
    client = Client(host, home=home, mode="isolated")
    client.env.update(env)
    with client as c:
        process = c.process
        space = c.call("blank")["space"]
        before = set((home / "Cache").rglob("*.dylib"))
        for name, path in paths.items():
            assert c.call("install", path=str(path))["name"] == name
            if name == "sample.math":
                continue
            route = name.split(".")[1]
            target = c.call("create", space=space, plugin=name)["id"]
            checks = []
            for x in (-5, 0, 0.25, 9.5, 12345.125):
                value = c.call("observe", space=space, id=target, request=dict(x=x))["value"]
                assert value == dict(value=x * 1.25 + 3.5), (name, x, value)
                checks.append(dict(x=x, value=value["value"]))
            after = set((home / "Cache").rglob("*.dylib"))
            report[route] = dict(assembly(after - before), outputs=checks)
            before = after
    assert process.returncode == 0
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, required=True)
    parser.add_argument("--baseline", type=Path, help="also compare the ABI 48 manual bindings")
    parser.add_argument("--reference", action="store_true", help=argparse.SUPPRESS)
    opts = parser.parse_args()
    with TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as temp:
        report = verify(opts.release.resolve(), Path(temp).resolve(), opts.reference)
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    output = proof / ("manual-calls.json" if opts.reference else "typed-calls.json")
    output.write_text(json.dumps(report, indent=2) + "\n")
    dynamic, linked = report["dynamic"], report["linked"]
    assert dynamic["outputs"] == linked["outputs"]
    assert len(dynamic["images"]) == 2 and len(linked["images"]) == 1, output
    assert not dynamic["multiply"] and not dynamic["add"], output
    assert linked["multiply"] and linked["add"] and not linked["directCall"], output
    dispatch = "\n".join(dynamic["instructions"])
    combined = "\n".join(linked["instructions"])
    assert all(name in dispatch and name not in combined for name in ("sample_weight", "sample_offset")), output
    assert "active.txt" not in dispatch and "active.txt" in combined, output
    assert "#1.25" in combined and "#3.50" in combined, output
    if opts.baseline:
        # Keep the two releases' Python clients and compilers separate.
        subprocess.run([sys.executable, "-B", __file__, "--reference", "--release", opts.baseline], check=True)
        baseline = json.loads((proof / "manual-calls.json").read_bytes())
        report["reference"] = baseline["version"]
        for key in ROUTES:
            assert baseline[key]["outputs"] == report[key]["outputs"]
            left = baseline[key]["instructions"]
            right = report[key]["instructions"]
            # Different string table order changes the PC-relative displacement of ADR.
            def normalize(lines):
                return [re.sub(r"#-?\d+(?= ; literal pool for:)", "#", line) for line in lines]
            report[key]["comparison"] = dict(reference=len(left), current=len(right),
                                             sameExceptLiteralOffsets=normalize(left) == normalize(right))
        output.write_text(json.dumps(report, indent=2) + "\n")
    print("Verified dynamic and linked arithmetic, provider context and inlining", output)


if __name__ == "__main__":
    main()
