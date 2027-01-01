"""Build the Apple Silicon LLVM component from source inside a managed task.

python3 -B tools/dev_task.py run NAME -- python3 -B tools/build/build_runtime.py
The output in scratch/compiler.zip is ready for build_release.py --runtime.
"""
import ctypes
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[2]
ABI = 46
VERSION = f"Cutrans LLVM 22.1.8 · ABI {ABI}"
DYLIB = "libcutrans-llvm.dylib"
SOURCES = ("src/llvm/Backend.h", "src/llvm/Backend.cpp", "src/llvm/Target.h",
           "src/llvm/Portable.h", "tools/build/link26-min.py",
           "tools/build/build_linker.sh", "tools/build/link.cpp", "tools/build/llvm.sh", "tools/build/build_runtime.py")


def sha(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def inputs():
    return {key: sha(ROOT / key) for key in SOURCES}


class IR(ctypes.Structure):
    _fields_ = [("data", ctypes.c_char_p), ("size", ctypes.c_size_t)]


def check_entry(dylib, work):
    """Both discovery and compilation must reject incompatible C entry points."""
    lib = ctypes.CDLL(str(dylib))
    lib.ct30_inspect.argtypes = [IR, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t]
    lib.ct30_compile.argtypes = [IR, ctypes.POINTER(IR), ctypes.c_size_t, ctypes.c_char_p,
                                ctypes.c_char_p, ctypes.c_size_t]
    return {name: check_pair(lib, name, work) for name in ("ct_locate", "ct_service")}


def check_pair(lib, entry, work):
    result = {}
    for name, signature in [
        ("correct", "void *ct_locate(void *c, const void *v) { return c; }"),
        ("wrong_count", "void *ct_locate(void *c) { return c; }"),
        ("wrong_type", "void *ct_locate(void *c, long i) { return c; }"),
        ("wrong_return", "long ct_locate(void *c, void *v) { return 1; }"),
        ("varargs", "void *ct_locate(void *c, void *v, ...) { return c; }"),
    ]:
        signature = signature.replace("ct_locate", entry)
        bc = work / "entry.bc"
        obj = work / (entry + "-" + name + ".o")
        # Use the SDK frontend and platform baseline. Apple's separate Clang
        # may request features unavailable in upstream LLVM's CPU model.
        subprocess.run([os.getenv("ZIG", "zig"), "cc", "-target", "aarch64-macos",
                        "-O2", "-g0", "-fPIC", "-emit-llvm", "-c", "-x", "c", "-", "-o", bc],
                       input=signature.encode(), cwd=work, check=True)
        data = bc.read_bytes()
        ir = IR(data, len(data))
        names = ctypes.create_string_buffer(256)
        error = ctypes.create_string_buffer(1024)
        good = name == "correct"
        inspected = lib.ct30_inspect(ir, names, len(names), error, len(error))
        if inspected != int(good) or (good and entry.encode() not in names.value.splitlines()):
            raise ValueError(f"ct30_inspect {name}: {error.value!r}")
        diagnostic = error.value
        if not good and f"ABI {ABI} signature mismatch: {entry}".encode() not in diagnostic:
            raise ValueError(f"Unexpected failure {name}: {diagnostic!r}")
        compiled = lib.ct30_compile(ir, None, 0, os.fsencode(obj), error, len(error))
        if compiled != int(good) or obj.exists() != good or error.value != diagnostic:
            raise ValueError(f"ct30_compile {name}: {error.value!r}")
        result[name] = dict(inspect=inspected, compile=compiled, message=diagnostic.decode())
    return result


def make(work, scratch):
    source_hashes = inputs()
    llvm = Path(os.getenv("CUTRANS_LLVM_ROOT", ROOT / "vendor/native/llvm22"))
    lld = ROOT / "vendor/native/link26"
    zstd = Path(os.getenv("CUTRANS_ZSTD_ARCHIVE", "/opt/homebrew/opt/zstd/lib/libzstd.a"))
    runtime = work / "Runtime"
    runtime.mkdir()
    compiler = runtime / DYLIB
    env = dict(os.environ, CLANG_MODULE_CACHE_PATH=str(work / "modules"))
    subprocess.run(["sh", ROOT / "tools/build/llvm.sh", compiler], cwd=ROOT, check=True, env=env)
    subprocess.run(["codesign", "--force", "--sign", "-", "--timestamp=none", compiler], check=True)
    subprocess.run(["codesign", "--verify", "--strict", "--deep", compiler], check=True)
    (runtime / (DYLIB + ".sha256")).write_text(sha(compiler) + "\n")
    shutil.copyfile(llvm / "LICENSE.TXT", runtime / "LLVM-LICENSE.txt")
    shutil.copyfile(lld / "LICENSE.TXT", runtime / "LLD-LICENSE.txt")
    shutil.copyfile(zstd.parent.parent / "LICENSE", runtime / "Zstd-LICENSE.txt")
    (runtime / "NOTICE.txt").write_text(
        "Cutrans 修改了 LLVM LLD 22.1.8 的 Mach-O 驱动，仅链接已经编译的本机对象，并关闭重复的链接时优化阶段。\n")
    checks = check_entry(compiler, work)
    if source_hashes != inputs():
        raise ValueError("编译过程中运行组件源码发生变化")
    runtime_hashes = {path.name: sha(path) for path in sorted(runtime.iterdir())}
    record = dict(version=VERSION, compiler=runtime_hashes[DYLIB], runtime=runtime_hashes,
                  inputs=source_hashes, abi=checks)
    frozen = json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True).encode() + b"\n"
    archive = work / "compiler.zip"
    with zipfile.ZipFile(archive, "x") as out:
        out.writestr(zipfile.ZipInfo("frozen.json"), frozen)
        for name in runtime_hashes:
            item = zipfile.ZipInfo("Runtime/" + name)
            item.external_attr = (0o755 if name == DYLIB else 0o644) << 16
            out.writestr(item, (runtime / name).read_bytes(), zipfile.ZIP_DEFLATED)
    dest = scratch / archive.name
    archive.replace(dest)
    (Path(os.environ["CUTRANS_PROOF_DIR"]) / "compiler.json").write_bytes(frozen)
    print(VERSION, record["compiler"])
    print("ct_locate 和 ct_service 正确签名均通过，检查和编译入口各拒绝四种错误签名。", dest)


if __name__ == "__main__":
    scratch = Path(os.environ["CUTRANS_SCRATCH_DIR"])
    with tempfile.TemporaryDirectory(dir=scratch) as tmp:
        make(Path(tmp), scratch)
