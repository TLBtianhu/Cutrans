"""Recheck an existing current-format work bundle and deliver the verified copy.

Run inside a managed task. Without --publish, check the current delivery in place.
To deliver, pass --publish --bundle "$CUTRANS_SCRATCH_DIR/作品环境".
"""
import argparse
import base64
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import disk
from frontends.install import native
from works.pinned_work import BASE, REFERENCE, ROOT, SOURCE, TITLE, freeze, read


def bare_import(bundle, measured, work):
    """A recipient without a single service can still import and compute the work."""
    profile = work / "empty"
    env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/",
               CUTRANS_HOME=str(profile))
    for k in ("CUTRANS_RUNTIME", "CUTRANS_PROVIDERS", "CUTRANS_SERVICES", "CUTRANS_SOURCE"):
        env.pop(k, None)
    host = BASE / freeze.app / freeze.headless
    assert not profile.exists()
    with native(host, env) as run:
        assert not run("plugins")["plugins"] and not run("env.list")["environments"]
        imported = run("env.import", environment=TITLE, path=str(bundle))
        assert imported["packages"] == measured["pins"] and imported["revision"] == 18
        assert disk.packages(profile) == disk.packages(bundle)
        assert not run("service.list")["services"]
        space = run("open", environment=TITLE)["space"]
        assert not run("editors", space=space, id=1)["editors"]
        hashes = {}
        for frame, pair in measured["frames"].items():
            request = dict(width=measured["width"], height=measured["height"],
                           t=int(frame)/measured["fps"], signal="image")
            result = run("observe", space=space, id=1, request=request, delivery=dict(encoding="rgba"))
            hashes[frame] = freeze.digest(base64.b64decode(result["rgba"], validate=True))
            assert hashes[frame] == pair["image"], frame
        status = run("env.status", space=space)
        assert status["savedRevision"] == status["revision"] == 18 and not status["error"] and not status["pending"]
    assert freeze.files(profile / "Environments" / TITLE) == measured["hashes"]
    return dict(version=measured["version"], host=freeze.sha(host), serviceCount=0, pins=imported["packages"],
                revision=status["revision"], unchanged=measured["originalFilesUnchanged"], image=hashes)


def check(bundle, proof):
    seal = freeze.check_delivery(BASE)
    doc = read(bundle / "Environments" / TITLE / "environment.json")
    files = freeze.files(bundle)
    assert len(files) == 47 and len(doc["plugins"]) == 16
    assert int((bundle / "Environments" / TITLE / "next").read_text()) == 13
    assert set(p.name for p in bundle.iterdir()) == {"root.json", "Environments", "Packages"}
    assert set(disk.packages(bundle)) == doc["plugins"].keys()
    subprocess.run([sys.executable, "-B", ROOT / "tools/plugins/profile_root.py", "check", bundle], check=True)
    for script, args in (("work_grid.py", ["--release", BASE]), ("pinned_work.py", [])):
        subprocess.run([sys.executable, "-B", Path(__file__).with_name(script), "--bundle", bundle, *args], check=True)
    grid = read(proof / "work-grid.json")
    measured = read(proof / "pinned-work.json")
    assert measured["reference"] == freeze.sha(REFERENCE)
    assert measured["version"] == seal["version"] and measured["sdk"] == seal["archive"]
    assert measured["binary"] == grid["gui"] == seal["binary"]
    assert measured["headless"] == grid["host"] == seal["headless"]
    assert grid["revision"] == doc["revision"] == measured["resume"]["revision"] == 18
    assert measured["resume"]["overview"]["position"]["t"] == 15.625
    assert measured["resume"]["afterSeek"]["position"]["t"] == 37.125
    assert len(grid["restored"]["bindings"]) == 2
    assert grid["restored"]["navigation"] == grid["offset"]["parent"]["navigation"] == {
        key: [36.016, 36, 36, 36.5, 36.516] for key in ("6", "8")}
    assert read(REFERENCE)["frames"] == measured["frames"] == grid["frames"] == (
        measured["beforeInstall"]["frames"]) == measured["afterRemoval"]["frames"]
    assert len(files) == measured["originalFilesUnchanged"] == grid["originalFilesUnchanged"] == measured["reexportFiles"]
    assert measured["pins"] == doc["plugins"]
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        bare = bare_import(bundle, measured, Path(tmp))
    assert files == freeze.files(bundle)
    freeze.save(proof / "native.json", bare)
    return dict(version=seal["version"], revision=doc["revision"], id=doc["id"], pins=doc["plugins"],
                hashes=measured["hashes"], all=files, untouched=len(files))


def publish(bundle, expected, scratch):
    """Stage a separate copy on the same volume. Never update or remove an existing delivery."""
    if SOURCE.parent.exists():
        raise FileExistsError(SOURCE.parent)
    with tempfile.TemporaryDirectory(dir=scratch) as directory:
        folder = Path(directory) / SOURCE.parent.name
        shutil.copytree(bundle, folder / SOURCE.name)
        assert freeze.files(folder / SOURCE.name) == expected
        SOURCE.parent.parent.mkdir(parents=True, exist_ok=True)
        folder.rename(SOURCE.parent)
    assert freeze.files(SOURCE) == expected


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("请保留 Python 断言")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, default=SOURCE)
    parser.add_argument("--publish", action="store_true")
    options = parser.parse_args()
    bundle = options.bundle.resolve(strict=True)
    scratch = Path(os.environ["CUTRANS_SCRATCH_DIR"]).resolve()
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    if options.publish and (not bundle.is_relative_to(scratch) or SOURCE.parent.exists()):
        parser.error("仅可将临时验收副本交付到空缺的新构建目录")
    original = disk.stamp(bundle)
    try:
        report = check(bundle, proof)
    finally:
        assert disk.stamp(bundle) == original
    if options.publish:
        publish(bundle, report["all"], scratch)
    freeze.save(proof / "current-work.json", report)
    print("核对通过", SOURCE if options.publish else bundle, len(report["all"]), "份文件")
