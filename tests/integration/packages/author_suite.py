"""Replay the six independent author fixtures against one signed 0.49 build."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
from tempfile import TemporaryDirectory

AUTHORS = Path(__file__).resolve().parents[2] / "authors"
CASES = ("call_chain", "alternate_backend", "pool_lifetime", "external_device",
         "identity_review", "cold_start")


def run(release, case, transfer, expected):
    directory = AUTHORS / case
    proof = Path(os.environ["CUTRANS_PROOF_DIR"]) / case
    proof.mkdir(exist_ok=True)
    env = dict(os.environ, CUTRANS_PROOF_DIR=str(proof))
    entry = "check.py" if case == "alternate_backend" else "verify.py"
    args = [sys.executable, "-B", directory / entry]
    if case in {"alternate_backend","identity_review","cold_start"}:
        args.append("--release")
    args.append(release)
    if case == "call_chain":
        args.append(transfer)
    if case == "alternate_backend":
        args.extend(["--packages", transfer])
    print("Testing", case, flush=True)
    subprocess.run(args, cwd=directory, env=env, check=True, timeout=240)
    data = (proof / "result.json").read_bytes()
    if case == "call_chain":
        assert json.loads(data)["transferSha256"] == expected
    return sha256(data).hexdigest()


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--release", type=Path, required=True)
    ap.add_argument("cases", nargs="*")
    opts = ap.parse_args()
    if set(opts.cases) - set(CASES):
        ap.error(", ".join(CASES))
    d = opts.release.resolve(strict=True)
    seal = json.loads((d / "frozen.json").read_bytes())
    application, = d.glob("*.app")
    subprocess.run(["codesign","--verify","--strict","--deep",application], check=True)
    receipts = dict(version=seal["version"], desktop=seal["binary"], host=seal["headless"], cases={})
    with TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as work:
        transfer = None
        expected = {}
        if not opts.cases or set(opts.cases).intersection(CASES[:2]):
            # Handoff contains only binaries, public contract and attached data.
            packer = runpy.run_path(str(AUTHORS/"call_chain/build.py"))
            transfer = packer["pack"](d/"SDK", Path(work))
            expected = packer["hashes"](transfer)
            receipts["transfer"] = expected
        for case in opts.cases or CASES:
            receipts["cases"][case] = run(d, case, transfer, expected)
    out = Path(os.environ["CUTRANS_PROOF_DIR"]) / "authors.json"
    out.write_text(json.dumps(receipts,indent=2,ensure_ascii=False)+"\n")
    print("Verified", len(receipts["cases"]), "author trials", out)


if __name__ == "__main__":
    main()
