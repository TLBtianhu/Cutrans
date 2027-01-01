"""Re-run unmodified SDK-only author probes against the current sealed host."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools"))
from freeze import release, verify, sha, save

SCRIPTS = {
    "adapter": ("verify.py", "SDK", "report.json"),
    "packets": ("verify.py", "", "report.json"),
    "shell": ("exercise.py", "", "results.json"),
    "hybrid": ("verify.py", "SDK", "report.json"),
}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", choices=list(SCRIPTS))
    cfg = parser.parse_args()
    seal = verify()
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    for author, (filename, arg, report) in SCRIPTS.items():
        if cfg.only and cfg.only != author:
            continue
        base = ROOT / "examples/services" / author
        out = proof / author
        out.mkdir(exist_ok=True)
        print("独立接入", author, flush=True)
        subprocess.run([sys.executable, "-B", base / filename, release / arg], cwd=base,
                       env=dict(os.environ, CUTRANS_PROOF_DIR=str(out)), timeout=210, check=True)
        if not json.loads((out / report).read_bytes()):
            raise ValueError("没有验收结果 " + author)
        save(out / "verified.json", dict(binary=seal["binary"], sdk=seal["archive"], script=sha(base/filename),
            evidence=sha(out/report), files={str(f.relative_to(base)):sha(f) for f in base.rglob("*")
            if f.suffix in (".m", ".c", ".h", ".zig", ".json")}))
        print("通过", author, flush=True)


if __name__ == "__main__":
    main()
