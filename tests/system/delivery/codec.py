"""Run via tools/dev_task.py. Optional CUTRANS_RUNTIME points to the LLVM dylib."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools"))
from freeze import archive, compiler, embedded, release

RUNTIME = Path(os.environ.get("CUTRANS_RUNTIME", release / embedded / compiler)).resolve()


def pack(work, providers, aliases=None):
    """The provider build sees a separate directory with public SDK inputs only."""
    author = work / "author"
    author.mkdir()
    if (release / archive).is_file():
        with zipfile.ZipFile(release / archive) as sdk:
            sdk.extractall(author)
    else:
        shutil.copytree(ROOT / "sdk", author / "SDK")
    hashes = {}
    for name in providers:
        original = (aliases or {}).get(name, name)
        shutil.copytree(ROOT / "plugins/src" / original, author / name)
        if original != name:
            manifest = author / name / "plugin.json"
            declaration = json.loads(manifest.read_text())
            declaration["name"] = name
            manifest.write_text(json.dumps(declaration) + "\n")
        path = work / (name + ".cti")
        subprocess.run([sys.executable, "-B", "SDK/pack.py", name, path], cwd=author, check=True)
        hashes[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    return hashes


def main():
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        work = Path(tmp)
        os.environ.update(TMPDIR=tmp, CLANG_MODULE_CACHE_PATH=str(work / "modules"))
        # A controlled selector test, with the exact same kernels under new IDs.
        aliases = {"demo.picture": "ct.png", "demo.wave": "ct.wav"}
        hashes = pack(work, ("ct.png", "ct.wav", *aliases), aliases)
        (work / "cache").mkdir()
        subprocess.run(["zig", "build-exe", "-O", "safe", "-fllvm", "--dep", "host",
                        "-Mroot=tests/system/delivery/codec.zig", "-lc", "-O", "safe",
                        "-Mhost=src/host/session.zig", f"-femit-bin={work / 'probe'}"],
                       check=True, cwd=ROOT)
        cmd = [work / "probe", RUNTIME, work / "cache", work / "ct.png.cti", work / "ct.wav.cti"]
        checks = {}
        env = dict(os.environ)
        env.pop("CUTRANS_PROVIDERS", None)
        for label in ("automatic", "explicit"):
            if label == "explicit":
                env.update(CUTRANS_PROVIDERS=json.dumps({"encode.png": "demo.picture", "encode.wav": "demo.wave"}))
                cmd.extend([work / (plugin + ".cti") for plugin in aliases])
            result = subprocess.run(cmd, cwd=work, env=env, text=True, stderr=subprocess.PIPE)
            if result.returncode:
                raise RuntimeError(result.stderr)
            checks[label] = result.stderr.strip()
        report = dict(packages=hashes, compiler=hashlib.sha256(RUNTIME.read_bytes()).hexdigest(),
                      checks=checks)
        print(report)
        (Path(os.environ["CUTRANS_PROOF_DIR"]) / "codec37.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
