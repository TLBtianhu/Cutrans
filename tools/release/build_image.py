"""组装本机发行镜像，挂载后核对交付范围、每份文件和程序签名。"""
import argparse
import os
import sys
from pathlib import Path
import subprocess
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from freeze import app, binary, check_signatures, files, guide, release, require, save, sha, verify


def build_image():
    rec = verify()
    output = release.parent / (release.name + ".dmg")
    require(not output.exists(), "已有同名镜像，请另起构建")
    # The installer has no dependency on an author SDK or a local repository.
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as work:
        root = Path(work)
        stage, mount, image = root / "stage", root / "readback", root / "stage.dmg"
        stage.mkdir()
        mount.mkdir()
        for item in (app, guide):
            subprocess.run(["/bin/cp", "-R", release / item, stage / item], check=True)
        expected = files(stage)
        require(set(expected)=={guide}|{f"{app}/{path}" for path in rec["app"]},
                "镜像只包含签名应用和使用说明")
        subprocess.run(["hdiutil", "create", "-quiet", "-fs", "APFS", "-volname", Path(app).stem,
                        "-format", "UDZO", "-srcfolder", stage, image], check=True)
        subprocess.run(["hdiutil", "attach", "-readonly", "-nobrowse", "-mountpoint", mount, image], check=True)
        try:
            check_signatures(mount)
            for path, checksum in expected.items():
                require(sha(mount / path) == checksum, f"镜像文件不符 {path}")
            require(sha(mount / app / binary) == rec["binary"], "镜像中的宿主与冻结版不符")
            require({f.name for f in mount.iterdir() if not f.name.startswith(".")} == {app,guide},
                    "镜像根目录存在其他交付物")
        finally:
            subprocess.run(["hdiutil", "detach", mount], check=True)
        image.rename(output)
    record = dict(mounted=True, name=output.name, app=rec["binary"], files=len(expected),
                  digest=sha(output), packages=0, bytes=output.stat().st_size)
    save(Path(os.environ["CUTRANS_PROOF_DIR"]) / "image.json", record)
    print(record)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    if not os.environ.get("CUTRANS_SCRATCH_DIR") or not os.environ.get("CUTRANS_PROOF_DIR"):
        parser.error("请通过 tools/dev_task.py run 执行")
    build_image()
