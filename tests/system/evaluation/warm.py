"""Kept plugin states never show in a picture. Compare them with cold evaluations."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]
FIXTURES = ROOT / "tests/system/fixtures"


def check(work, runtime):
    sys.path.insert(0, str(ROOT / "sdk"))
    exe = work / "warm"
    subprocess.run(["zig", "build-exe", "--dep", "session", "-Mroot=tests/system/evaluation/warm.zig", "-lc",
                    *(["-framework", "AudioToolbox"] if sys.platform == "darwin" else []),
                    "-Msession=src/host/session.zig", f"-femit-bin={exe}"], cwd=ROOT, check=True)
    sys.path.insert(0, str(ROOT / "tools"))
    from plugins import profile_root
    packages = work / "built"
    packages.mkdir()
    for name in ("warm.leaf", "warm.sum"):
        subprocess.run([sys.executable, "-B", ROOT / "sdk/pack.py", FIXTURES / name, packages / (name + ".cti"),
                        "--lib", FIXTURES / "warm.leaf"][: None if name == "warm.sum" else -2],
                       cwd=work, check=True, stdout=subprocess.DEVNULL)
        profile_root.plugin(work / "home", packages / (name + ".cti"))
    subprocess.run([exe], cwd=work, env=dict(os.environ, CUTRANS_PROJECTION_CACHE='0', CUTRANS_HOME=str(work / "home"), CUTRANS_RUNTIME=str(runtime)),
                   check=True, timeout=120)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        check(Path(tmp), Path(sys.argv[-1]).resolve())
