#!/usr/bin/env python3
"""Test the Linux headless host, installed CTIs and an actual LLVM cache rebuild."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from run import digest, KERNEL_SHA256

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
ZIG = os.environ.get("ZIG", "zig")


def extract_pair(work, sdk, target, library, caller):
    """Check both real LLVM targets and the dependency closure through the SDK."""
    sources = [library, caller]
    files = [json.loads(path.read_bytes()) for path in sources]
    lib, app = [json.loads(data["manifest"]) for data in files]
    names = [lib["name"], app["name"]]
    if app.get("link") != names[:1] or app.get("requires") != names[:1]:
        raise ValueError(f"Expected {names[1]} to depend on and link {names[0]}")
    bundle = [sys.executable, "-B", sdk / "bundle.py"]
    store, selection = work / "store", work / "selected"
    subprocess.run([*bundle, "create", store, *sources], cwd=sdk, check=True)
    index = json.loads((store / "index.json").read_bytes())
    expected = {name: {kind: digest(src)} for name, kind, src in
                zip(names, ("portable64", target), sources)}
    if index["packages"] != expected:
        raise ValueError(f"Unexpected bundle target or file hash {index}")
    paths = json.loads(subprocess.check_output(
        [*bundle, "extract", store, selection, "--target", target, names[1]], cwd=sdk))
    selected = [selection / (name + ".cti") for name in names]
    if [str(p) for p in selected] != paths or any(
            actual.read_bytes() != original.read_bytes() for actual, original in zip(selected, sources)):
        raise ValueError("Extracted CTI bytes or dependency order changed")
    bitcode = {name: hashlib.sha256(base64.b64decode(entry["bitcode"], validate=True)).hexdigest()
               for name, entry in zip(names, files)}
    return selected, dict(bundle=index, bitcodeSha256=bitcode, installOrder=names)


def dial_requests(work):
    space = {"space": "s1"}
    dial = dict(space, id=1)
    observe = ("observe", dict(dial, request={"unit": "percent"}))
    opened = ("open", {"environment": "lab"})
    cold = [("install", {"path": "/demo.scale.cti"}),
            ("install", {"path": "/demo.dial.cti"}),
            ("env.create", {"environment": "lab"}), opened,
            ("create", dict(space, plugin="demo.dial")), observe,
            ("action", dict(dial, name="set", args={"value": 0.6})), observe,
            ("undo", space), observe, ("redo", space), observe, ("env.flush", space)]
    reopen = [opened, observe, ("observe", dial), ("state", space)]
    for name, ops in (("cold", cold), ("reopen", reopen)):
        (work / f"{name}.jsonl").write_text("".join(
            json.dumps(dict(op=op, args=args)) + "\n" for op, args in ops))
    return len(cold), len(reopen)


def validate(raw, stderr, arch, names, cold, reopened):
    info = re.search(r"(Linux \S+ aarch64), interfaces=lo, ELF=(\S+), exit=0", stderr)
    guest = re.search(r"headless guest (Linux \S+ (\S+))", stderr)
    first = re.search(r"native images created=(\d+) retained=(\d+)", stderr)
    images = re.search(r"native images discarded=(\d+) rebuilt=(\d+)", stderr)
    if (not info or not guest or info[2] != arch or guest[2] != arch or not images or
            not first or int(images[1]) <= 0 or first.groups() != images.groups() or
            images[1] != images[2]):
        raise RuntimeError(f"Missing Linux boot or cache evidence\n{stderr}")
    rows = [json.loads(line) for line in raw.splitlines()]
    errors = [row for row in rows if "err" in row]
    if len(rows) != cold + 2 * reopened or errors:
        raise RuntimeError(f"Invalid host replies ({len(rows)}) {errors[:2]}")
    installed = [(r.get("abi"), r.get("name")) for r in rows[:2]]
    if installed != [(46, name) for name in names]:
        raise RuntimeError(f"Unexpected plugin ABI or name {installed}")
    if rows[cold:cold + reopened] != rows[cold + reopened:]:
        raise RuntimeError("Deleting the native images changed the replay results")
    return rows, {"uname": info[1], "processUname": guest[1], "interfaces": ["lo"],
                  "kernelSha256": KERNEL_SHA256, "rosetta": arch == "x86_64",
                  "imagesCreated": int(first[1]), "imagesRetained": int(first[2]),
                  "imagesRemoved": int(images[1]), "imagesRebuilt": int(images[2]),
                  "abi": 46, "replies": len(rows)}


def check_dial(rows, cold, _reopened):
    saved = rows[cold - 1]
    if (saved["revision"] != 4 or saved["savedRevision"] != 4 or
            saved["pending"] is not False or saved["error"] is not None):
        raise RuntimeError(f"Guest profile was not saved {saved}")
    actual = [(row["revision"], row["value"]["fraction"], row["value"]["reading"])
              for row in rows if row.get("format") == "demo.level"]
    expected = [(1, .25, 25), (2, .6, 60), (3, .25, 25), (4, .6, 60),
                (4, .6, 60), (4, .6, .6), (4, .6, 60), (4, .6, .6)]
    if actual != expected or set(rows[-1]["packages"]) != {"demo.scale", "demo.dial"}:
        raise RuntimeError(f"Unexpected readings or package dependencies {actual}")
    return {"savedRevision": saved["savedRevision"], "packages": rows[-1]["packages"],
            "readings": [dict(revision=r, fraction=x, reading=y) for r, x, y in actual]}


def arguments(description):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--arch", choices=["aarch64", "x86_64"], default="aarch64")
    parser.add_argument("--sdk", type=Path, default=ROOT / "sdk")
    parser.add_argument("--host", type=Path, help="Prebuilt Linux headless ELF")
    parser.add_argument("runtime", type=Path, help="Linux runtime zip from tools/build/portable")
    return parser


def run_pair(args, label, prepare, requests, verify):
    """Run a pair of CTI files using two JSONL inputs, checking cold, cached and rebuilt output."""
    target = f"{args.arch}-linux-gnu"
    scratch = Path(os.environ["CUTRANS_SCRATCH_DIR"])
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    label += "-" + args.arch
    with TemporaryDirectory(dir=scratch) as tmp:
        work = Path(tmp)
        os.environ["TMPDIR"] = tmp
        host = args.host.resolve() if args.host else work / "cutrans"
        if not args.host:
            subprocess.run([ZIG, "build-exe", ROOT / "src/host/main.zig", "-target", target,
                            "-lc", "-O", "ReleaseSafe", f"-femit-bin={host}"], cwd=work, check=True)
        driver = work / "driver"
        subprocess.run([ZIG, "cc", "-target", args.arch + "-linux-musl", "-Os", "-static",
                        "-s", HERE / "headless.c", "-o", driver], cwd=work, check=True)
        sdk = work / "sdk"
        shutil.copytree(args.sdk, sdk)
        library, caller = prepare(work, sdk, target)
        selected, package_report = extract_pair(work, sdk, target, library, caller)
        lengths = requests(work)
        files = {"/cutrans": host}
        for path in [*selected, work / "cold.jsonl", work / "reopen.jsonl"]:
            files["/" + path.name] = path
        with ZipFile(args.runtime) as archive:
            for name in archive.namelist():
                if not re.fullmatch(r"lib(?:64)?/[^/]+", name):
                    raise ValueError(f"Unexpected runtime path {name}")
                files["/" + name] = Path(archive.extract(name, work))
        command = [sys.executable, "-B", HERE / "run.py"]
        for dest, source in files.items():
            command.extend(["--file", f"{source}={dest}"])
        proc = subprocess.run([*command, driver], cwd=work, capture_output=True)
        (scratch / (label + ".jsonl")).write_bytes(proc.stdout)
        (scratch / (label + ".log")).write_bytes(proc.stderr)
        stderr = proc.stderr.decode("utf-8", "replace")
        print(stderr, file=sys.stderr, end="")
        if proc.returncode:
            raise SystemExit(f"Guest driver exited {proc.returncode}. See {scratch / (label + '.log')}")
        rows, report = validate(proc.stdout, stderr, args.arch, package_report["installOrder"], *lengths)
        report.update(verify(rows, *lengths))
        report.update(package_report)
        report["sdkPackerSha256"] = digest(sdk / "pack.py")
        report["sdkBundleSha256"] = digest(sdk / "bundle.py")
        report.update(target=target, sha256={dest: digest(src) for dest, src in files.items()},
                      zig=subprocess.check_output([ZIG, "version"], cwd=work, text=True).strip())
        (proof / (label + ".json")).write_text(
            json.dumps(report, indent=2, ensure_ascii=False) + "\n")
        print(target, report["readings"])
        return report


if __name__ == "__main__":
    parser = arguments(__doc__)
    parser.add_argument("--scale", type=Path, help="Reuse this demo.scale portable64 CTI")
    args = parser.parse_args()

    def prepare(work, sdk, target):
        pack = [sys.executable, "-B", sdk / "pack.py"]
        scale, dial = work / "demo.scale.cti", work / "demo.dial.cti"
        if args.scale:
            shutil.copyfile(args.scale, scale)
        else:
            subprocess.run([*pack, "example/demo.scale", scale, "--target", "portable64"],
                           cwd=sdk, check=True)
        subprocess.run([*pack, "example/demo.dial", dial, "--target", target,
                        "--lib", "example/demo.scale"], cwd=sdk, check=True)
        return scale, dial

    run_pair(args, "headless", prepare, dial_requests, check_dial)
