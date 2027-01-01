"""Replay the five public-SDK author suites against the current frozen release."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools"))
from freeze import files, release, save, sha, verify


# Each author accepts either the SDK directory or its enclosing release.
CASES = {
    "kiln": ("concurrent_edits/kiln", "check.py", "SDK", "timeline.json"),
    "moss": ("concurrent_edits/moss", "check.py", "", "moss.json"),
    "blend": ("dependencies/blend", "accept.py", "", "blend82.json"),
    "vistas": ("dependencies/workshop", "verify.py", "", "report.json"),
    "react": ("dependencies/restock", "verify.py", "SDK", "report.json"),
}


def replay(name, work, proof, signed):
    case, script, entry, report = CASES[name]
    source = ROOT / "examples" / case
    original = files(source)
    author = shutil.copytree(source, work / name)
    assert files(author) == original
    for manifest in author.rglob("plugin.json"):
        assert json.loads(manifest.read_bytes())["abi"] == 46, manifest
    # Stage the output in an empty location so an old report cannot pass a rerun.
    stage = work / "proof"
    stage.mkdir()
    env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/",
               CUTRANS_HOME=str(work / "profile"), CUTRANS_SCRATCH_DIR=str(work),
               CUTRANS_PROOF_DIR=str(stage))
    env.pop("CUTRANS_RUNTIME", None)
    start = time.monotonic()
    proc = subprocess.run([sys.executable, "-B", author / script, release / entry],
                          cwd=work, env=env, check=True)
    elapsed = time.monotonic() - start
    assert files(author) == original == files(source)
    assert json.loads((stage / report).read_bytes())
    captures = {p.name: sha(p) for p in sorted(stage.glob("*.png"))}
    assert captures and all((stage / p).read_bytes().startswith(b"\x89PNG\r\n\x1a\n") for p in captures)
    dest = proof / name
    dest.mkdir(exist_ok=True)
    for filename in (report, *captures):
        shutil.copyfile(stage / filename, dest / filename)
    evidence = dest / "replay36.json"
    save(evidence, dict(signed, case=case, script=script, source=original, elapsed=elapsed,
                        returncode=proc.returncode, report=report, sha256=sha(stage / report),
                        captures=captures))
    return dict(evidence=str(evidence.relative_to(proof)), sha256=sha(evidence),
                pictures=len(captures), elapsed=round(elapsed, 3))


def main():
    rec = verify()
    signed = {key: rec[key] for key in ("version", "binary", "headless", "compiler", "archive")}
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    records = {}
    for name in CASES:
        with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as folder:
            records[name] = replay(name, Path(folder), proof, signed)
            print(name, records[name], flush=True)
    assert verify() == rec
    save(proof / "authors36.json", dict(signed, records=records))


if __name__ == "__main__":
    main()
