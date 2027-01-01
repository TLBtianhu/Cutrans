#!/usr/bin/env python3
"""Standalone SDK generation and rejection checks. No installed host needed."""
import argparse
import base64
import ctypes as C
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile


HERE = Path(__file__).resolve().parent
TARGETS = {
    "aarch64-macos": ("aarch64-apple-macosx15.0.0-unknown", "Mach-O ARM64", bytes.fromhex("cffaedfe0c000001")),
    "aarch64-linux-gnu": ("aarch64-unknown-linux-gnu", "ELF AArch64", bytes.fromhex("b700")),
    "x86_64-linux-gnu": ("x86_64-unknown-linux-gnu", "ELF x86-64", bytes.fromhex("3e00")),
    "x86_64-windows-msvc": ("x86_64-unknown-windows-msvc", "COFF AMD64", bytes.fromhex("6486")),
}
BAD = {
    "aggregate": ("const Pair=extern struct { x:f32,y:f32 }; export fn raw(p: Pair) f32 {return p.x;}", "Pair"),
    "platformInt": ("export fn raw(x:c_long) c_long {return x;}", "c_long"),
    "shortABI": ("export fn raw(x:u16) u16 {return x;}", "u16"),
    "targetQuery": ('export fn raw() u32 {return @intFromEnum(@import("builtin").cpu.arch);}', "builtin"),
    "systemAPI": ("extern fn getpid() i32; export fn raw() i32 {return getpid();}", "getpid"),
    "reserved": ("export fn ct_render(a:*u8,_:*u8) *u8 {return a;}", "ct_render"),
    "pointerInt": ("export fn raw(x:*u8) u64 {return @intFromPtr(x);}", "ptrtoint"),
    "indirect": ("export fn raw(p:*u64) u64 {const f:*const fn() callconv(.c) u64=@ptrCast(p);return f();}", "间接"),
    "global": ("var g:u64=0; export fn raw(x:u64) u64 { g +%= x; return g; }", "只读"),
    "inlineAsm": ('export fn raw() void { asm volatile ("nop"); }', "asm"),
    "wide": ("export fn raw(x:u64) u64 {return @intCast((@as(u128,x)*x)>>64);}", "i128"),
    "vector": ("export fn raw(x:*f32) f32 {const p:*align(4) const @Vector(4,f32)=@ptrCast(x);"
               "return @reduce(.Add,p.*);}", "LLVM"),
    "atomic": ("export fn raw(x:*u32) u32 {return @atomicLoad(u32,x,.seq_cst);}", "atomic"),
    "volatile": ("export fn raw(x:*u32) u32 {const p:*volatile u32=x; return p.*;}", "volatile"),
}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def decoded(data):
    archive = json.loads(data)
    assert set(archive) == {"bitcode", "manifest", "sha256"}
    bc = base64.b64decode(archive["bitcode"], validate=True)
    assert archive["sha256"] == sha(archive["manifest"].encode() + b"\0" + bc)
    return bc


def reject(report, name, message, build):
    try:
        build()
    except ValueError as exc:
        assert message in str(exc), (name, exc)
        report[name] = str(exc)[:200]
    else:
        raise AssertionError("incorrectly accepted " + name)


def samples(module):
    fn = module.portable_gain
    fn.argtypes = [C.POINTER(C.c_float), C.c_uint64, C.c_float]
    fn.restype = None
    scale = module.portable_scale
    scale.argtypes, scale.restype = [C.c_int32, C.c_double], C.c_double
    count, checksums = 0, []
    for n in (0, 1, 3, 8, 257, 4097):
        values = [13.0] + [((i * 11) % 19 - 9) / 8 for i in range(n)] + [-17.0]
        data = (C.c_float * len(values))(*values)
        ptr = C.cast(C.byref(data, C.sizeof(C.c_float)), C.POINTER(C.c_float))
        fn(ptr, n, -0.25)
        assert list(data) == [13.0, *[v * -0.25 for v in values[1:-1]], -17.0]
        assert scale(n, 1.25) == math.sqrt(n * 1.25)
        checksums.append(sha(bytes(data)))
        count += n
    return dict(samples=count, cases=len(checksums), sha256=checksums)


def run(work, sdk):
    shutil.copytree(sdk, work / "SDK", ignore=shutil.ignore_patterns("__pycache__"))
    sys.path.insert(0, str(work / "SDK"))
    import mock
    import pack
    portable = pack.portable
    source = shutil.copytree(HERE / "portable", work / "sample")
    other = shutil.copytree(source, work / "第二个包目录")
    data = pack.build(source)
    assert data == pack.build(source, "native")
    (other / "build.json").unlink()
    assert data == pack.build(other, "portable64")
    bc = decoded(data)
    ir = subprocess.check_output([pack.ZIG, "-cc1", "-triple", portable.TRIPLE, "-Werror=override-module",
                                  "-emit-llvm", "-x", "ir", "-", "-o", "-"], cwd=work, input=bc).decode()
    assert f'target datalayout = "{portable.LAYOUT}"' in ir and portable.FLAG in ir
    assert not re.search('target-cpu|target-features|target-abi|signext|zeroext|uwtable|noredzone|frame-pointer', ir)
    assert str(work) not in ir and str(sdk) not in ir
    assert "define void @portable_gain(" in ir and "define double @portable_scale(" in ir
    report = dict(archive=sha(data), bitcode=sha(bc), targets={}, rejected={})
    for target, (triple, format_name, magic) in TARGETS.items():
        native = decoded(pack.build(source, target))
        assert native != bc and b"cutrans.portable64" not in native
        # The SDK's frontend has already verified this exact module. Only
        # lower that one module, never an arbitrary native plugin.
        obj = work / (target + ".o")
        subprocess.run([pack.ZIG, "-cc1", "-triple", triple, "-Wno-override-module",
                        "-emit-obj", "-x", "ir", "-", "-o", obj], cwd=work, input=bc, check=True)
        body = obj.read_bytes()
        if "linux" in target:
            assert body.startswith(b"\x7fELF\x02\x01") and body[18:20] == magic
        else:
            assert body.startswith(magic)
        report["targets"][target] = dict(format=format_name, bytes=len(body), object=sha(body), platformBC=sha(native))

    for directory, kind in [(source, "portable"), (other, "native")]:
        tmp = work / kind
        tmp.mkdir()
        spec = pack.preflight(directory)[0][0]
        lib, _ = mock.load_modules(tmp, directory, spec, {}, spec)
        assert ((tmp / "module0.bc").read_bytes() == bc) == (kind == "portable")
        report[kind] = samples(lib)
    assert report["portable"] == report["native"]

    bad = report["rejected"]
    zig, config = other / "plugin.zig", other / "build.json"
    for name, (snippet, msg) in BAD.items():
        zig.write_text(snippet)
        reject(bad, name, msg, lambda: pack.build(other, "portable64"))

    zig.write_text('export fn raw(x:i32) i32 {return x;}')
    assert decoded(pack.build(other, "portable64"))
    zig.write_text('export fn raw(x:i32) u32 {return @abs(x);}')
    assert decoded(pack.build(other, "portable64"))
    zig.write_text('export fn raw(x:u32) u32 {return "A; signext <>"[x%13];}')
    literal = decoded(pack.build(other, "portable64"))
    assert b"A; signext <>" in subprocess.check_output(
        [pack.ZIG, "-cc1", "-triple", portable.TRIPLE, "-Werror=override-module",
         "-emit-llvm", "-x", "ir", "-", "-o", "-"], input=literal, cwd=work)
    zig.write_text('export fn raw(x:f32) f32 {return @import("shared").twice(x);}')
    config.write_text('{"modules":{"shared":"../shared.zig"}}')
    (work / "shared.zig").write_text("pub fn twice(x:f32) f32 { return x*2; }")
    assert decoded(pack.build(other, "portable64"))
    (work / "shared.zig").write_text('pub fn twice(x:f32) f32 { return x*@import("factor.zig").factor; }')
    (work / "factor.zig").write_text('pub const factor=if (@import("builtin").cpu.arch==.riscv64) 2 else 3;')
    reject(bad, "sharedTarget", "factor.zig", lambda: pack.build(other, "portable64"))

    spec = json.loads((other / "plugin.json").read_text())
    spec["frameworks"] = ["Foundation"]
    (other / "plugin.json").write_text(json.dumps(spec))
    config.write_text('{"modules":{"shared":"../shared.zig"},"appleOnlyFrameworks":true}')
    (work / "shared.zig").write_text(
        'const ct = @import("cutrans"); pub fn twice(x:f32) f32 { _ = ct.CT; return x*2; }')
    for target in TARGETS:
        manifest = json.loads(json.loads(pack.build(other, target))["manifest"])
        assert ("frameworks" in manifest) == (target == "aarch64-macos")
    reject(bad, "framework", "frameworks", lambda: pack.build(other, "portable64"))
    config.write_text('{"modules":{"std":"../shared.zig"}}')
    reject(bad, "reservedModule", "std", lambda: pack.build(other))
    config.unlink()
    zig.unlink()
    spec.pop("frameworks")
    (other / "plugin.json").write_text(json.dumps(spec))
    (other / "plugin.c").write_text("#include <math.h>\ndouble sample(double x){ return sin(x); }")
    reject(bad, "cSource", "Zig", lambda: pack.build(other, "portable64"))
    assert b"x86_64-unknown-windows-msvc" in decoded(pack.build(other, "x86_64-windows-msvc"))
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--sdk", type=Path, default=HERE.parents[2] / "sdk")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        result = run(Path(tmp), args.sdk.resolve())
    out = Path(os.environ["CUTRANS_PROOF_DIR"]) / "portable-sdk.json"
    out.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
    print(f"{len(result['targets'])} object formats, {len(result['rejected'])} rejections, "
          f"{result['native']['samples']} native and portable samples matched. {out}")
