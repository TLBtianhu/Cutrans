"""Developer-side linkage for an optional native API adapter. Not needed at load time."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile


def linker():
    binary = os.getenv("CUTRANS_LLVM_LINK") or shutil.which("llvm-link-22") or shutil.which("llvm-link")
    if not binary:
        raise ValueError("混合源码包需要 llvm-link 22.1.8。用 CUTRANS_LLVM_LINK 指定编译机上的可执行文件")
    version = subprocess.check_output([binary, "--version"], text=True)
    if not re.search(r"\b22\.1\.8\b", version):
        raise ValueError("llvm-link 必须与 Zig 所用的 LLVM 22.1.8 一致")
    return Path(binary).resolve()


def link_bridge(directory, target, frameworks, bitcode, source, compile_c, entries):
    source = Path(source)
    objc = source.suffix == ".m"
    if not source.parts or source.parts[0] != "platform" or ".." in source.parts:
        raise ValueError("bridge 需为本包 platform 目录中的桥接文件")
    if (objc or frameworks) and target != "aarch64-macos":
        raise ValueError(f"Apple 平台桥接不能在 {target} 上使用")
    if target == "portable64":
        raise ValueError("公共位码不允许系统桥接")
    link = linker()
    with tempfile.TemporaryDirectory(dir=os.getenv("CUTRANS_SCRATCH_DIR")) as tmp:
        work = Path(tmp)
        (work / "main.bc").write_bytes(bitcode)
        ir = compile_c(directory, source, target, work, frameworks, bridge=True)
        if any(name in entries for name in re.findall(r"^define .*?@(ct_\w+)\(", ir, re.MULTILINE)):
            raise ValueError("系统桥接不能定义业务入口")
        # Relative filenames avoid embedding scratch paths. Only pull in referenced API functions.
        subprocess.run([link, "--only-needed", "main.bc", "bridge.ll", "-o", "combined.bc"],
                       cwd=work, check=True)
        return (work / "combined.bc").read_bytes()
