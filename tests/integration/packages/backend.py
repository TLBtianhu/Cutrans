#!/usr/bin/env python3
"""Exercise the signed compiler without a host, SDK installation or persistent cache.

python3 -B tools/dev_task.py run NAME -- python3 -B tests/integration/packages/backend.py [compiler.zip]
"""
import base64
import ctypes as ct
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
import zipfile

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools"))
from build.build_runtime import DYLIB, IR, sha


def check(ok, message):
    if not ok:
        raise AssertionError(message)


class Compiler:
    def __init__(self, runtime, work):
        self.work = work
        self.runtime = runtime
        self.report = {"compiler": sha(runtime), "rejected": {}, "accepted": []}
        self.lib = ct.CDLL(str(runtime))
        end = [ct.c_char_p, ct.c_size_t]
        self.lib.ct30_version.restype = ct.c_char_p
        self.lib.ct30_inspect.argtypes = [IR, *end, *end]
        self.lib.ct30_compile.argtypes = [IR, ct.POINTER(IR), ct.c_size_t, ct.c_char_p, *end]
        self.lib.ct30_dylib.argtypes = [ct.c_char_p, ct.c_char_p, *end]
        self.report["target"] = self.lib.ct30_version().decode()
        self.error = ct.create_string_buffer(2048)
        self.names = ct.create_string_buffer(4096)

    def compile(self, name, data, expect, libs=(), reject="", link_error=False):
        obj, out = self.work / (name + ".o"), self.work / (name + ".dylib")
        ir = IR(data, len(data))
        args = self.error, len(self.error)
        inspected = self.lib.ct30_inspect(ir, self.names, len(self.names), *args)
        diag = self.error.value.decode()
        check(inspected == int(not reject or link_error), f"{name} inspect: {diag}")
        imports = (IR * len(libs))(*(IR(b, len(b)) for b in libs))
        compiled = self.lib.ct30_compile(ir, imports, len(libs), os.fsencode(obj), *args)
        message = self.error.value.decode()
        check(compiled == int(not reject) and obj.exists() == bool(compiled), f"{name} compile: {message}")
        if reject:
            check(reject in message and (link_error or diag == message), (name, diag, message))
            self.report["rejected"][name] = message
            return
        check(self.names.value.decode().splitlines() == expect, (name, self.names.value))
        linked = self.lib.ct30_dylib(os.fsencode(obj), os.fsencode(out), *args)
        check(linked and out.is_file(), f"{name} link: {self.error.value}")
        self.report["accepted"].append(name)
        return ct.CDLL(str(out)), obj


PORTABLE = '''target datalayout = "e-m:e-p:64:64-i64:64-i128:128-n32:64-S128"
target triple = "riscv64-unknown-none"
!llvm.module.flags = !{!0}
!0 = !{i32 1, !"cutrans.portable64", i32 46}
'''
SCALE = '''define double @dial_scale(double %a, double %b) {
  %product = fmul double %a, %b
  ret double %product
}
'''


def test_cache(compiler, sdk):
    """Exercise link vs requires, including an indirect dependency and a bad stamp."""
    work = compiler.work
    cache = work / "Cache"
    cache.mkdir()
    tool = work / "registry"
    subprocess.run([os.getenv("ZIG", "zig"), "build-exe", "-fstrip", "-lc", "--dep", "registry",
                    f"-Mroot={ROOT}/tests/integration/packages/backend_cache.zig", f"-Mregistry={ROOT}/src/host/session.zig",
                    f"-femit-bin={tool}"], cwd=work, check=True)

    def package(name, code, deps=(), links=(), title=None, target="aarch64-macos"):
        folder = work / name
        folder.mkdir(exist_ok=True)
        info = dict(abi=46, name=name, title=title or name)
        if deps:
            info["requires"] = list(deps)
        if links:
            info["link"] = list(links)
        (folder / "plugin.json").write_text(json.dumps(info))
        if code:
            (folder / "plugin.zig").write_text(code)
        out = work / (name + ".cti")
        args = [arg for dep in deps for arg in ("--lib", work / dep)]
        if name == "test.apply":
            args.extend(["--lib", work / "demo.scale"])
        subprocess.run([sys.executable, "-B", sdk / "pack.py", folder, out, "--target", target, *args],
                       cwd=work, check=True, stdout=subprocess.DEVNULL)
        return out

    scale = work / "demo.scale.cti"
    extra = package("test.extra", "", title="First")
    relay = package("test.relay", """
        extern fn dial_scale(a: f64, b: f64) f64;
        export fn relay(x: f64) f64 { return dial_scale(x, 1.25); }
    """, ["demo.scale"], ["demo.scale"])
    root = package("test.apply", """
        extern fn relay(x: f64) f64;
        export fn apply(x: f64) f64 { return relay(x); }
    """, ["test.relay", "test.extra"], ["test.relay"])
    report = compiler.report

    def load(expected):
        subprocess.run([tool, compiler.runtime, cache, str(expected), scale, extra, relay, root],
                       cwd=work, check=True)
        key = hashlib.sha256(b"Cutrans/ABI46/LLVM\0" + bytes.fromhex(report["compiler"]) +
                             report["target"].encode() + b"\0")
        for item in (scale, relay, root):
            key.update(bytes.fromhex(json.loads(item.read_bytes())["sha256"]))
        image = cache / (key.hexdigest() + ".dylib")
        check(sha(image) == Path(str(image) + ".sha256").read_text().strip(), image)
        return image

    first = load(3.75)
    before = first.stat().st_mtime_ns
    package("test.extra", "", title="Second")
    check(load(3.75) == first and first.stat().st_mtime_ns == before, "unrelated requires rebuilt")
    Path(str(first) + ".sha256").write_text("0" * 64)
    check(load(3.75) == first and first.stat().st_mtime_ns != before, "damaged stamp reused")
    package("demo.scale", "export fn dial_scale(a:f64,b:f64) f64 {return a+b;}", target="portable64")
    second = load(4.25)
    check(second != first and set(cache.glob("*.dylib")) == {first, second}, "indirect link digest")
    report["cache"] = dict(keys=[first.stem, second.stem], freshProcesses=4, requiresReused=True,
                           badStampRebuilt=True, indirectLinkResults=[3.75, 4.25])


def test(compiler):
    work = compiler.work
    llvm = Path(os.getenv("CUTRANS_LLVM_ROOT", ROOT / "vendor/native/llvm22"))
    env = dict(os.environ, DYLD_LIBRARY_PATH=f"{llvm}/lib:/opt/homebrew/opt/zstd/lib")

    def assemble(ir):
        # llvm-as preserves deliberately wrong target triples and layouts.
        return subprocess.check_output([llvm / "bin/llvm-as", "-o", "-", "-"],
                                       cwd=work, env=env, input=ir.encode())

    def source(c):
        path = work / "source.c"
        path.write_text(c)
        output = work / "source.ll"
        subprocess.run([os.getenv("ZIG", "zig"), "cc", "-target", "aarch64-macos",
                        "-O2", "-g0", "-fPIC", "-S", "-emit-llvm", "-x", "c",
                        "-Wno-unused-command-line-argument", path, "-o", output],
                       cwd=work, check=True)
        return output.read_text()

    native = source("extern double dial_scale(double, double);\n"
                    "double apply(double a) { return dial_scale(a, 1.25); }")
    root = assemble(native)
    valid = assemble(PORTABLE + SCALE)
    # LLVM reconstructs attribute groups on intrinsic declarations while
    # reading bitcode. Check each advertised family against the validator.
    common = [PORTABLE, SCALE, "@x = private unnamed_addr constant [2 x float] [float 1.0, float 2.0]"]
    for result, suffix, names, args in (
        ("double", ".f64", "fabs sqrt sin cos floor ceil trunc round", "double"),
        ("double", ".f64", "minnum maxnum minimum maximum", "double,double"),
        ("double", ".f64", "fma fmuladd", "double,double,double"),
        ("i32", ".i32", "abs ctlz cttz", "i32,i1 immarg"),
        ("i32", ".i32", "smin smax umin umax", "i32,i32"),
        ("i32", ".i32", "ctpop bswap bitreverse", "i32"),
        ("i32", ".i32", "fshl fshr", "i32,i32,i32"),
        ("void", "", "assume", "i1"),
        ("void", ".p0", "lifetime.start lifetime.end", "ptr"),
        ("void", ".p0.p0.i64", "memcpy memmove", "ptr,ptr,i64,i1"),
        ("void", ".p0.i64", "memset", "ptr,i8,i64,i1"),
    ):
        common.extend(f"declare {result} @llvm.{name}{suffix}({args})" for name in names.split())
    compiler.compile("intrinsic_declarations", assemble("\n".join(common)), ["dial_scale"])
    for name, text in {
        "flag_version": PORTABLE.replace("i32 46", "i32 47"),
        "flag_behavior": PORTABLE.replace("i32 1,", "i32 2,"),
        "flag_type": PORTABLE.replace("i32 46", "i64 46"),
        "layout": PORTABLE.replace("p:64:64", "p:32:32"),
        "triple": PORTABLE.replace("riscv64-unknown-none", "aarch64-unknown-none"),
        "extra_flag": PORTABLE.replace("!{!0}", "!{!0,!1}") + '!1 = !{i32 1, !"target-abi", !"lp64"}\n',
    }.items():
        compiler.compile(name, assemble(text + SCALE), [], reject="portable64")
    for name, text in {
        "assembly": 'module asm "nop"',
        "mutable": "@x = private global i64 0",
        "extern": "declare i32 @getpid()",
        "tls": "@x = private thread_local constant i32 2",
        "alias": "@a = alias double (double, double), ptr @dial_scale",
        "vector": "define i64 @g() { %n = extractelement <2 x i64> zeroinitializer, i64 0 ret i64 %n }",
        "x86_intrinsic": "declare i64 @llvm.x86.rdtsc()",
        "unused_bad_intrinsic": "declare void @llvm.memcpy.p0.p0.i64()",
        "counter": "declare i64 @llvm.readcyclecounter()",
        "addrspace": "define ptr addrspace(1) @g() { ret ptr addrspace(1) null }",
        "narrow": "define i8 @g() { ret i8 0 }",
        "cc": "define fastcc i64 @g() { ret i64 0 }",
        "attribute": 'define i64 @g() "target-features"="+v" { ret i64 0 }',
        "extension": "define signext i32 @g() { ret i32 0 }",
        "ct_entry": "define ptr @ct_render(ptr %c, ptr %x) { ret ptr %x }",
        "indirect": "define i64 @g(ptr %p) { %x = call i64 %p() ret i64 %x }",
        "inline_asm": 'define void @g() { call void asm sideeffect "nop", ""() ret void }',
        "byval": "define void @g(ptr byval(i64) %p) { ret void }",
        "atomic": "define i32 @g(ptr %p) { %x = load atomic i32, ptr %p monotonic, align 4 ret i32 %x }",
        "volatile": "define i32 @g(ptr %p) { %x = load volatile i32, ptr %p ret i32 %x }",
        "to_pointer": "define ptr @g(i64 %i) { %p = inttoptr i64 %i to ptr ret ptr %p }",
        "from_pointer": "define i64 @g(ptr %p) { %i = ptrtoint ptr %p to i64 ret i64 %i }",
    }.items():
        compiler.compile(name, assemble(PORTABLE + SCALE + text + "\n"), [], reject="portable64")
    compiler.compile("missing_marker", assemble(PORTABLE.split("!")[0] + SCALE), [], reject="target")
    compiler.compile("wrong_os", assemble(native.replace("apple-macosx", "apple-ios")), [], reject="target")
    compiler.compile("wrong_layout", assemble(native.replace("i64:64", "i64:32")), [], reject="layout")
    compiler.compile("wrong_cpu", assemble(native.replace("apple-m1", "not-a-cpu")), [], reject="CPU")
    compiler.compile("wrong_features", assemble(re.sub(r'"target-features"="[^"]+"',
                                                       '"target-features"="+sve"', native)), [], reject="+sve")
    compiler.compile("bad_import", root, [], [assemble(PORTABLE + SCALE + "declare i64 @ext()")],
                     reject="portable64", link_error=True)
    compiler.compile("bad_prototype", assemble(source("extern int dial_scale(double, double);\n"
                                                     "int apply(double x){return dial_scale(x, 3);}")),
                     [], [valid], reject="signature mismatch", link_error=True)
    compiler.compile("duplicate", root, [], [valid, valid], reject="Duplicate", link_error=True)
    compiler.compile("portable_import", valid, [], [valid], reject="cannot import", link_error=True)
    direct = native[native.index("target datalayout"):native.index("define ")]
    wrong_call = direct + """declare double @dial_scale(double, double)
define double @apply(double %x) {
  %bad = call double @dial_scale(double %x)
  ret double %bad
}
"""
    compiler.compile("wrong_call", assemble(wrong_call), [], [valid],
                     reject="Library call signature mismatch", link_error=True)

    standalone, _ = compiler.compile("standalone", valid, ["dial_scale"])
    scale = standalone.dial_scale
    scale.restype = ct.c_double
    scale.argtypes = [ct.c_double, ct.c_double]
    check(scale(3, 4) == 12, "standalone")
    sdk = shutil.copytree(ROOT / "sdk", work / "sdk")

    def package(path):
        directory = shutil.copytree(path, work / path.name)
        sample = work / (path.name + ".cti")
        subprocess.run([sys.executable, "-B", sdk / "pack.py", directory, sample, "--target", "portable64"],
                       cwd=work, check=True)
        data = base64.b64decode(json.loads(sample.read_text())["bitcode"], validate=True)
        compiler.report[path.name] = dict(archive=sha(sample), bitcode=hashlib.sha256(data).hexdigest())
        return data

    data = package(sdk / "example/demo.scale")
    combined, obj = compiler.compile("joint", root, ["apply"], [data])
    apply = combined.apply
    apply.restype = ct.c_double
    apply.argtypes = [ct.c_double]
    check(apply(3) == 3.75 and apply(-2) == -2.5, "combined")
    assembly = subprocess.check_output(["xcrun", "otool", "-tvV", obj], text=True).splitlines()[1:]
    body = "\n".join(assembly)
    check("_apply:" in body and "fmul" in body and "dial_scale" not in body and
          not re.search(r"\b(?:blr?|b)\s+", body), body)
    compiler.report["inlined_mach_o"] = assembly
    changed = assemble(PORTABLE + SCALE.replace("fmul", "fadd"))
    new, _ = compiler.compile("changed", root, ["apply"], [changed])
    new.apply.restype = ct.c_double
    new.apply.argtypes = [ct.c_double]
    check(new.apply(3) == 4.25 and apply(3) == 3.75, "independent linked images")

    probe, _ = compiler.compile("probe", package(ROOT / "tests/integration/packages/portable"), ["portable_gain", "portable_scale"])
    probe.portable_gain.argtypes = [ct.POINTER(ct.c_float), ct.c_uint64, ct.c_float]
    probe.portable_gain.restype = None
    probe.portable_scale.argtypes = [ct.c_int32, ct.c_double]
    probe.portable_scale.restype = ct.c_double
    samples = (ct.c_float * 4)(1, -2, 3, 4)
    probe.portable_gain(samples, 3, 1.5)
    check(samples[:] == [1.5, -3.0, 4.5, 4.0] and probe.portable_scale(9, 4) == 6, "portable buffers")

    pan, _ = compiler.compile("panner", package(ROOT / "plugins/src/ct.pan"),
                              ["ct_pan_speaker", "ct_pan_weights"])
    doubles = ct.POINTER(ct.c_double)
    pan.ct_pan_speaker.argtypes = [ct.c_int32, ct.c_int32, doubles]
    pan.ct_pan_weights.argtypes = [doubles, doubles, doubles, ct.c_int32, ct.c_int32]
    point = (ct.c_double * 3)(0.5, 0, 0)
    gain = (ct.c_double * 4)()
    layout = (ct.c_double * 12)()
    check(pan.ct_pan_weights(gain, point, None, 2, 1) == 1 and
          gain[0] == 0.5 and gain[1] == math.sqrt(0.75), "stereo")
    for i in range(4):
        speaker = (ct.c_double * 3)()
        check(pan.ct_pan_speaker(i, 4, speaker) == 1, "speaker")
        layout[3*i:3*i+3] = speaker[:]
    check(pan.ct_pan_weights(gain, point, layout, 4, 0) == 1 and gain[1] > gain[3] and
          abs(sum(x*x for x in gain) - 1) < 1e-13, "normalized ring")
    compiler.report["ct.pan"]["ring"] = gain[:]

    # This Mac has no Windows process. Use the public MSVC-target package to
    # exercise the COFF link options separately from the in-process macOS run.
    windows = work / "windows.cti"
    zig = os.getenv("ZIG", "zig")
    subprocess.run([sys.executable, "-B", sdk / "pack.py", sdk / "example/demo.scale",
                    windows, "--target", "x86_64-windows-msvc"], cwd=work, check=True)
    binary = base64.b64decode(json.loads(windows.read_bytes())["bitcode"], validate=True)
    compiler.compile("wrong_windows_target", binary, [], reject="target")
    source_ir = subprocess.check_output([llvm / "bin/llvm-dis", "-o", "-", "-"],
                                        cwd=work, env=env, input=binary).decode()
    # Mirror the two Windows-only emission steps. Keep the package's triple,
    # data layout, function body, attributes and optimization flags unchanged.
    ir = source_ir.replace("define double @dial_scale", "define dllexport double @dial_scale")
    ir += "\n@_fltused = global i32 0\n"
    subprocess.run([llvm / "bin/llc", "-O2", "-filetype=obj", "-o", "scale.obj", "-"],
                   cwd=work, input=ir.encode(), env=env, check=True)
    subprocess.run([zig, "lld-link", "/dll", "/noentry", "/nodefaultlib", "/noimplib", "/machine:x64",
                    "/brepro", "/out:scale.dll", "scale.obj"], cwd=work, check=True)
    table = subprocess.check_output([llvm / "bin/llvm-readobj", "--coff-exports", "--coff-imports",
                                     "scale.dll"], cwd=work, env=env, text=True)
    check("Format: COFF-x86-64" in table and "Name: dial_scale" in table and "Import {" not in table, table)
    compiler.report["windows"] = dict(archive=sha(windows), dll=sha(work / "scale.dll"),
                                      linkedOn="macOS", executed=False, table=table.splitlines())
    test_cache(compiler, sdk)


def main():
    scratch = Path(os.environ["CUTRANS_SCRATCH_DIR"])
    archive = Path(sys.argv[1]) if len(sys.argv) > 1 else scratch / "compiler.zip"
    with tempfile.TemporaryDirectory(dir=scratch) as tmp:
        work = Path(tmp)
        with zipfile.ZipFile(archive) as files:
            runtime = Path(files.extract("Runtime/" + DYLIB, work))
            files.extract("Runtime/" + DYLIB + ".sha256", work)
            check(sha(runtime) == json.loads(files.read("frozen.json"))["compiler"], "compiler digest")
        compiler = Compiler(runtime, work)
        test(compiler)
        report = Path(os.environ["CUTRANS_PROOF_DIR"]) / "backend.json"
        report.write_text(json.dumps(compiler.report, indent=2, ensure_ascii=False) + "\n")
        print(report)


if __name__ == "__main__":
    main()

