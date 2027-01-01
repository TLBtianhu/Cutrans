"""Run under dev_task.py. Exercise the private host adapter and the public SDK separately."""
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]
SDK = ROOT / "sdk"
HOST = "src/host/test.zig"
SOURCES = (
    HOST, "src/host/execution/bridge/abi.zig", "src/host/execution/bridge/context.zig",
    "src/host/execution/bridge/frame.zig", "src/host/execution/bridge/completion.zig",
    "src/host/delivery/device.zig", "src/host/platform/metal.zig", "src/host/delivery/pixel_block.zig",
    "src/host/delivery/media.zig", "src/host/execution/bridge_pool.zig", "src/host/execution/bridge.zig",
    "src/host/delivery/frames.zig", "src/desktop/observation.zig",
    "sdk/api/Metal.h", "sdk/docs/Metal.md", "sdk/docs/Delivery.md", "sdk/api/Cutrans.h",
    "tests/integration/media/gpu.m", "tests/integration/media/gpu.zig", "tests/integration/media/gpu.py",
)
TARGETS = {"x86_64-windows-msvc": 0x8664, "x86_64-linux-gnu": 62, "aarch64-linux-gnu": 183}


def run(*args, cwd=ROOT, env=None):
    proc = subprocess.run(args, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, env=env, timeout=300)
    if proc.returncode:
        print(proc.stdout, file=sys.stderr)
        proc.check_returncode()
    return proc.stdout.strip()


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def pack_example(work):
    # Compile what authors see. No private host paths are passed to pack.py.
    source = work / "monitor"
    (source / "platform").mkdir(parents=True)
    doc = (SDK / "docs/Metal.md").read_text()
    zig = re.findall(r"```zig\n(.*?)```", doc, re.S)
    objc = re.findall(r"```objective-c\n(.*?)```", doc, re.S)
    (source / "plugin.zig").write_text(next(code for code in zig if "export fn ct_play(" in code))
    (source / "platform/apple.m").write_text(next(code for code in objc if "CTV showSurface(" in code))
    (source / "build.json").write_text(json.dumps({"bridge": "platform/apple.m"}))
    (source / "plugin.json").write_text(json.dumps({
        "abi": 46, "name": "test.monitor", "title": "Metal display",
        "frameworks": ["Foundation", "Metal"], "formats": {"demo.surface": {"present": "opaque"}},
        "player": {"for": "demo.surface", "as": "image"},
    }))
    env = os.environ.copy()
    local = ROOT / "vendor/native/llvm22/bin/llvm-link"
    if local.is_file() and not env.get("CUTRANS_LLVM_LINK"):
        env["CUTRANS_LLVM_LINK"] = str(local)
        zstd = Path("/opt/homebrew/opt/zstd/lib")
        if zstd.is_dir():
            env.setdefault("DYLD_LIBRARY_PATH", str(zstd))
    dest = work / "monitor.cti"
    run(sys.executable, "-B", SDK / "pack.py", source, dest, "--target", "aarch64-macos",
        cwd=work, env=env)
    assert json.loads(dest.read_text())["bitcode"]
    return digest(dest)


def object_probe(work, target):
    # This exercises every branch of gpuCpuProbe, independent of executable
    # startup, UI and the availability of a cross-linker's system libraries.
    output = work / (target + ".o")
    flags = ["-target", target, "-O", "safe", "-fstrip"]
    run("zig", "build-obj", "-lc", *flags, "--dep", "host", "-Mroot=tests/integration/media/gpu.zig",
        *flags, "-Mhost=" + HOST, "-femit-bin=" + str(output))
    obj = output.read_bytes()
    if "linux" in target:
        assert obj.startswith(b"\x7fELF\x02\x01")
        machine = int.from_bytes(obj[18:20], "little")
    else:
        machine = int.from_bytes(obj[:2], "little")
    assert machine == TARGETS[target] and b"gpuCpuProbe" in obj
    assert all(name not in obj for name in [b"objc_msgSend", b"objc_retain", b"libobjc.A", b"Metal.framework"])
    return dict(machine=machine, bytes=len(obj), sha256=digest(output), executed=False)


def verify(work):
    report = dict(system=platform.platform(), zig=run("zig", "version"),
                  sources={path: digest(ROOT / path) for path in SOURCES})
    args = ["zig", "test", "-lc"]
    if sys.platform == "darwin":
        output = work / "gpu.o"
        run("clang", "-fobjc-arc", "-fblocks", "-isystem", SDK / "api", "-Wall", "-Wextra", "-Werror",
            "-c", "tests/integration/media/gpu.m", "-o", output)
        args.extend([output, "-framework", "Foundation", "-framework", "Metal"])
        report["sdkExample"] = pack_example(work)
        print("SDK example", report["sdkExample"], flush=True)
    output = run(*args, "--dep", "host", "-Mroot=tests/integration/media/gpu.zig", "-Mhost=" + HOST)
    print(output, flush=True)
    report["native"] = output.splitlines()
    if sys.platform == "darwin":
        assert "All 2 tests passed." in output
        report["metal"] = []
        for row in output.splitlines():
            if row.startswith("metal mode="):
                item = {k: int(v) for k, v in re.findall(r"(\w+)=(\d+)", row)}
                item.update(storage="private" if item["mode"] & 2 else "shared",
                            format="BGRA" if item["mode"] & 1 else "RGBA")
                report["metal"].append(item)
        assert len(report["metal"]) == 4
    report["units"] = {}
    for source in ["pixel_block", "media", "frames"]:
        result = run("zig", "test", "-lc", HOST, "--test-filter", f"delivery.{source}")
        assert re.search(r"All [1-9]\d* tests passed\.", result) and f"delivery.{source}.test." in result, result
        report["units"][source] = result.splitlines()[-1]
        print(source, report["units"][source], flush=True)
    report["cross"] = {}
    for target in TARGETS:
        report["cross"][target] = object_probe(work, target)
        print(target, report["cross"][target], flush=True)
    return report


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        result = verify(Path(tmp))
    proof = Path(os.environ["CUTRANS_PROOF_DIR"]) / "gpu.json"
    proof.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
    print(proof)
