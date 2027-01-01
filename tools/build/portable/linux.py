"""Build the current LLVM backend for the isolated GNU/Linux test guest."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
DEBIAN = {"aarch64": HERE / "debian-arm64.txt",
          "x86_64": HERE / "debian-amd64.txt"}
LLVM = ROOT / "src/llvm"
SOURCES = [LLVM / "Backend.cpp", ROOT / "tools/build/link.cpp"]
RUNTIME = "libcutrans-llvm.so"
LIBS = """ libc.so.6 libpthread.so.0 libdl.so.2 librt.so.1
libgcc_s.so.1 libm.so.6 libz.so.1 liblzma.so.5 libtinfo.so.6 libLLVM.so.22.1
libstdc++.so.6 libedit.so.2 libffi.so.8 libxml2.so.2 libzstd.so.1 libz3.so.4
libbsd.so.0 libmd.so.0 libicuuc.so.72 libicudata.so.72""".split()


def fetch(row):
    digest, url = row.split()
    path = Path(os.environ["CUTRANS_SCRATCH_DIR"]) / (url.split("/")[-1] + ".tmp")
    if not path.exists() or sha256(path.read_bytes()).hexdigest() != digest:
        subprocess.run(["curl", "--proto", "=https", "--proto-redir", "=https", "--max-time",
                        "180", "--retry", "2", "-fsSL", url, "-o", path], check=True)
        if sha256(path.read_bytes()).hexdigest() != digest:
            raise RuntimeError(f"Unexpected package digest for {url}")
    return path


def build(work, arch):
    """Stage /lib under work. Caller owns the temporary directory and its lifetime."""
    target = arch + "-linux-gnu"
    loader = "ld-linux-aarch64.so.1" if arch == "aarch64" else "ld-linux-x86-64.so.2"
    output = work / "lib"
    output.mkdir()
    with ThreadPoolExecutor(max_workers=4) as pool:
        packages = list(pool.map(fetch, DEBIAN[arch].read_text().splitlines()))
    with tempfile.TemporaryDirectory(dir=work) as tmp:
        root = Path(tmp)
        for package in packages:
            payload = subprocess.check_output(["tar", "-xOf", package, "data.tar.xz"])
            subprocess.run(["tar", "-xf", "-", "-C", root, "--exclude", "./usr/share",
                            "--exclude", "./usr/lib/llvm-22/lib/libLLVM*"], input=payload, check=True)
        inc = root / "usr/include"
        llvm = root / "usr/lib/llvm-22"
        lib = root / "usr/lib" / target
        for name in [loader, *LIBS]:
            path = Path("lib") / target / name
            source = root / path if (root / path).exists() else root / "usr" / path
            shutil.copyfile(source, output / name)
        cc = [os.environ.get("ZIG", "zig"), "cc", "-target", target + ".2.36"]
        headers = [inc / "c++/12", inc / target / "c++/12", inc / "llvm-22",
                   inc / "llvm-c-22", llvm / "include", LLVM]
        includes = [opt for path in headers for opt in ("-I", path)]
        fingerprint = sha256()
        for path in [*SOURCES, *sorted(LLVM.glob("*.h")), Path(__file__), DEBIAN[arch]]:
            fingerprint.update(path.read_bytes())
        version = root / "exports.map"
        version.write_text("{ global: ct30_version; ct30_inspect; ct30_compile; ct30_dylib; local: *; };\n")
        objects = []
        for source in SOURCES:
            obj = root / (source.stem + ".o")
            subprocess.run([*cc, "-std=c++20", "-O2", "-DNDEBUG", "-fPIC", "-fno-rtti",
                            "-fno-exceptions", "-fvisibility-inlines-hidden", "-nostdinc++",
                            "-g0", "-fno-sanitize=undefined", *includes,
                            f'-DCT_COMPILER_DIGEST="{fingerprint.hexdigest()}"',
                            "-c", source, "-o", obj], cwd=root, check=True)
            objects.append(obj)
        subprocess.run([*cc, "-shared", "-Wl,-z,defs", "-Wl,-z,nodelete", "-Wl,-z,now",
                        "-Wl,-z,relro", "-Wl,--version-script=" + str(version),
                        "-Wl,-soname," + RUNTIME, *objects, llvm / "lib/liblldELF.a",
                        llvm / "lib/liblldCommon.a", lib / "libLLVM-22.so",
                        lib / "libstdc++.so.6", lib / "libzstd.so.1",
                        root / "lib" / target / "libz.so.1",
                        root / "lib" / target / "libgcc_s.so.1", "-lc", "-o", output / RUNTIME],
                       cwd=root, check=True)
        digest = sha256((output / RUNTIME).read_bytes()).hexdigest()
        (output / (RUNTIME + ".sha256")).write_text(digest + "\n")
    return output


if __name__ == "__main__":
    import argparse
    import zipfile

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arch", choices=DEBIAN.keys(), default="aarch64")
    arch = parser.parse_args().arch

    scratch = Path(os.environ["CUTRANS_SCRATCH_DIR"])
    archive = scratch / ("linux-llvm.zip" if arch == "aarch64" else "linux-llvm-x86_64.zip")
    with tempfile.TemporaryDirectory(dir=scratch) as tmp:
        work = Path(tmp)
        os.environ["TMPDIR"] = tmp
        lib = build(work, arch)
        ready = work / archive.name
        with zipfile.ZipFile(ready, "w") as f:
            for path in sorted(lib.iterdir()):
                directory = "lib64" if path.name == "ld-linux-x86-64.so.2" else "lib"
                f.write(path, f"{directory}/{path.name}")
        ready.replace(archive)
        print(archive, (lib / (RUNTIME + ".sha256")).read_text().strip())
