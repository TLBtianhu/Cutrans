"""Extract the published SDK into an independent author directory and run its tests."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools"))
from freeze import archive, build, compare, files, release, require, save, verify


def main():
    seal = verify()
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        work = Path(tmp)
        with zipfile.ZipFile(release / archive) as kit:
            kit.extractall(work)
        sdk = work / "SDK"
        compare(files(sdk), seal["sdk"], "解压后的公开 SDK")
        env = dict(os.environ, HOME=tmp, TMPDIR=tmp + "/", PYTHONDONTWRITEBYTECODE="1")
        env.pop("PYTHONPATH", None)
        tests = sorted((sdk / "tests").glob("test_*.py"))
        require({"test_instances", "test_author", "test_protocol", "test_delivery", "test_view_types"}.issubset(
            {path.stem for path in tests}), "SDK 缺少独立测试")
        results = {}
        for path in tests:
            print("执行独立作者试验", path.stem, flush=True)
            subprocess.run([sys.executable, "-B", path], cwd=sdk, env=env, check=True)
            compare(files(sdk), seal["sdk"], "作者测试后的公开 SDK")
            results[path.stem] = "identical"
        save(proof / "isolated.json", dict(build=build, files=len(seal["sdk"]), archive=seal["archive"], tests=results))


if __name__ == "__main__":
    main()
