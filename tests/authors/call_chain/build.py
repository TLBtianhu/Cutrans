"""Pack one package at a time with an unmodified public SDK."""
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
PACKAGES = ("loom.lifts", "loom.draft", "loom.swatch", "loom.cloth")
ORDER = (0, 2, 4, 6, 1, 3, 5, 7)


def expected(pick):
    return dict(pick=pick, lift=ORDER[pick], mask=1 << ORDER[pick])


def hashes(directory):
    return {p.relative_to(directory).as_posix(): sha256(p.read_bytes()).hexdigest()
            for p in sorted(directory.rglob("*")) if p.is_file() and "__pycache__" not in p.parts}


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def isolate(tmp):
    os.environ.update(CUTRANS_SCRATCH_DIR=str(tmp), TMPDIR=str(tmp),
                      ZIG_LOCAL_CACHE_DIR=str(tmp / "local-cache"),
                      ZIG_GLOBAL_CACHE_DIR=str(tmp / "global-cache"),
                      CUTRANS_HOME=str(tmp / "user"))
    for key in ("CUTRANS_RUNTIME", "CUTRANS_PROVIDERS", "CUTRANS_INSTANCE_BYTES", "CUTRANS_INSTANCE_IDLE_MS"):
        os.environ.pop(key, None)


def pack(sdk, tmp):
    output = tmp / "packages"
    output.mkdir()
    deps = []
    for i, name in enumerate(PACKAGES):
        target = output / (name + ".cti" if i else name)
        extra = [] if i else ["--files", HERE / name / "files"]
        subprocess.run([sys.executable, "-B", sdk / "pack.py", HERE / name, target,
                        *extra, *deps], cwd=tmp, check=True)
        cti = target if i else target / (name + ".cti")
        manifest = json.loads(json.loads(cti.read_text())["manifest"])
        assert manifest.get("requires", []) == list(PACKAGES[max(0, i - 1):i])
        assert manifest.get("link", []) == ([PACKAGES[i - 1]] if i in (1, 3) else [])
        deps.extend(["--lib", cti])
    shutil.copyfile(HERE / "Contract.md", output / "Contract.md")
    return output


def mock(sdk, tmp):
    deps = [item for name in PACKAGES[:-1] for item in ("--lib", HERE / name)]
    cmd = [sys.executable, "-B", sdk / "mock.py", HERE / PACKAGES[-1], *deps]
    result = {}
    for key, args in (("reuse", ["--warmup", "{}"]), ("zero", ["--memory-budget", "0"])):
        report = json.loads(subprocess.check_output([*cmd, *args], cwd=tmp))
        assert report["result"] == expected(2), report
        counts = report.get("instances", {})
        if key == "reuse":
            assert {row["provider"] for row in report["entries"]} == set(PACKAGES), report
            assert all(counts[attr] == 4 for attr in ("creates", "hits", "destroys")), report
        else:
            assert not counts.get("creates") and not report.get("entries"), report
        result[key] = {k: report.get(k) for k in ("result", "instances", "entries")}
    return result


def build(sdk, tmp, proof):
    draft = proof / "draft.json"
    if not draft.exists():
        write_json(draft, hashes(HERE))
    output = pack(sdk, tmp)
    write_json(proof / "mock.json", mock(sdk, tmp))
    return output


if __name__ == "__main__":
    sdk = Path(sys.argv[1]).resolve()
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    scratch = Path(os.environ["CUTRANS_SCRATCH_DIR"])
    with tempfile.TemporaryDirectory(dir=scratch) as folder:
        tmp = Path(folder)
        isolate(tmp)
        packages = build(sdk, tmp, proof)
        transfer = scratch / "transfer"
        if transfer.exists():
            assert hashes(packages) == hashes(transfer), "Existing transfer differs. Preserve it for comparison."
        else:
            shutil.copytree(packages, transfer)
        print(transfer)
