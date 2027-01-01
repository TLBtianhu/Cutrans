#!/usr/bin/env python3
"""Run a Linux ELF in an ephemeral, disconnected Virtualization.framework VM."""
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import plistlib
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
KERNEL_URL = ("https://deb.debian.org/debian/dists/trixie/main/installer-arm64/"
              "20250803+deb13u8/images/netboot/debian-installer/arm64/linux")
KERNEL_SHA256 = "0c57da85c644612106cba32d3528151c73b752ad72eb0f20b898f677406e5e65"


def digest(path):
    sha = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            sha.update(block)
    return sha.hexdigest()


def prepare_kernel(scratch, source):
    kernel = source or (scratch / "linux.out")
    if not source and not kernel.exists():
        download = kernel.with_suffix(".tmp")
        subprocess.run(["curl", "--proto", "=https", "--proto-redir", "=https",
                        "-fsSL", "--retry", "2", "--max-time", "360",
                        KERNEL_URL, "-o", download], check=True)
        if digest(download) != KERNEL_SHA256:
            raise SystemExit("Debian kernel download has unexpected SHA-256")
        download.replace(kernel)
    if digest(kernel) != KERNEL_SHA256:
        raise SystemExit(f"Unexpected Linux kernel SHA-256 in {kernel}")
    return kernel.resolve()


def assemble(work, args, arch):
    vm = work / "vm"
    entitlements = work / "virtualization.plist"
    entitlements.write_bytes(plistlib.dumps({"com.apple.security.virtualization": True}))
    subprocess.run(["clang", "-fobjc-arc", "-framework", "Virtualization", "-framework",
                    "Foundation", HERE / "vm.m", "-o", vm], check=True)
    signed = subprocess.run(["codesign", "-s", "-", "-f", "--entitlements", entitlements, vm],
                            stderr=subprocess.PIPE, text=True)
    if signed.returncode:
        raise SystemExit(signed.stderr)
    root = work / "root"
    root.mkdir()
    for name in ("dev", "sys", "proc", "tmp", "rosetta"):
        (root / name).mkdir()
    subprocess.run([os.getenv("ZIG", "zig"), "cc", "-target", "aarch64-linux-musl", "-static", "-Os",
                    "-s", HERE / "init.c", "-o", root / "init"], check=True)
    command = ["/probe", *args.arguments]
    if arch == "x86_64":
        command.insert(0, "/rosetta/rosetta")
    if len(command) > 1023:
        raise SystemExit("Too many guest arguments")
    (root / "args").write_bytes(b"".join(os.fsencode(s) + b"\0" for s in command))
    if args.stdin:
        shutil.copyfile(args.stdin, root / "stdin")
    else:
        (root / "stdin").touch()
    shutil.copyfile(args.elf, root / "probe")
    (root / "probe").chmod(0o755)
    files = {"/probe": digest(root / "probe"), "/stdin": digest(root / "stdin")}
    for spec in args.file:
        src, sep, dest = spec.rpartition("=")
        guest = PurePosixPath(dest)
        if (not sep or guest.root != "/" or len(guest.parts) < 2 or ".." in guest.parts or
                guest.parts[1] in ("dev", "proc", "sys", "rosetta", "stdout", "stderr")):
            raise SystemExit(f"Expected host_path=/guest/path, got {spec!r}")
        target = root / guest.relative_to("/")
        if target.exists():
            raise SystemExit(f"Duplicate guest path {guest}")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, target)
        target.chmod(0o755)
        files[str(guest)] = digest(target)
    archive = work / "initramfs"
    subprocess.run(["/usr/bin/tar", "--format", "newc", "-cf", archive, "."],
                   cwd=root, check=True)
    return vm, archive, files


def run():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--file", action="append", default=[], metavar="HOST=/GUEST")
    parser.add_argument("--stdin", type=Path)
    parser.add_argument("--report", help="JSON filename in CUTRANS_PROOF_DIR")
    parser.add_argument("--kernel", type=Path, help="Use a predownloaded Debian kernel")
    parser.add_argument("--timeout", type=float, default=90)
    parser.add_argument("elf", type=Path)
    parser.add_argument("arguments", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if args.report and not re.fullmatch(r"[\w.-]+\.json", args.report):
        parser.error("--report expects a single JSON filename")
    with args.elf.open("rb") as f:
        header = f.read(20)
    arch = {183: "aarch64", 62: "x86_64"}.get(int.from_bytes(header[18:20], "little"))
    if header[:7] != b"\x7fELF\x02\x01\x01" or not arch:
        parser.error("Expected a little-endian aarch64 or x86_64 Linux ELF64 executable")
    scratch = Path(os.environ["CUTRANS_SCRATCH_DIR"])
    kernel = prepare_kernel(scratch, args.kernel)
    with TemporaryDirectory(dir=scratch) as tmp:
        os.environ["TMPDIR"] = tmp
        vm, archive, files = assemble(Path(tmp), args, arch)
        raw = subprocess.check_output([vm, kernel, archive, arch], timeout=args.timeout)
    header = re.search(rb"\nCT-GUEST (Linux \S+ aarch64)\ninterfaces (lo)\n"
                       rb"result (\d+) (\d+) (\d+)\n", raw)
    if not header:
        raise SystemExit(f"Missing guest result or unexpected interfaces: {raw[:1500]!r}")
    uname, interfaces = [s.decode() for s in header.groups()[:2]]
    code, n, m = map(int, header.groups()[2:])
    payload = raw[header.end():]
    if len(payload) < n + m:
        raise SystemExit("Truncated guest result")
    out, err = payload[:n], payload[n:n + m]
    print(f"{uname}, interfaces={interfaces}, ELF={arch}, exit={code}", file=sys.stderr)
    if args.report:
        report = {
            "kernelUrl": KERNEL_URL, "kernelSha256": KERNEL_SHA256,
            "uname": uname, "interfaces": interfaces.split(), "elf": arch,
            "rosetta": arch == "x86_64", "sha256": files, "args": args.arguments,
            "exit": code,
        }
        for name, data in [("stdout", out), ("stderr", err)]:
            report[name + "Bytes"] = len(data)
            report[name + "Sha256"] = hashlib.sha256(data).hexdigest()
            report[name] = data[:8192].decode("utf-8", "replace")
        (Path(os.environ["CUTRANS_PROOF_DIR"]) / args.report).write_text(
            json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    sys.stderr.buffer.write(err)
    sys.stdout.buffer.write(out)
    return code


if __name__ == "__main__":
    sys.exit(run())
