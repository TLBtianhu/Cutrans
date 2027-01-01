#!/usr/bin/env python3
"""Run the published SDK commands in an independent folder. No host source or installed plugins."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


HERE = Path(__file__).resolve().parent
MAC, ARM, LINUX, WIN = TARGETS = (
    "aarch64-macos", "aarch64-linux-gnu", "x86_64-linux-gnu", "x86_64-windows-msvc")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def variant(path, output, **change):
    """Exercise package-level diagnostics even when both digests are correct."""
    data = json.loads(path.read_bytes())
    manifest = json.loads(data["manifest"])
    manifest.update(change)
    data["manifest"] = json.dumps(manifest, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    data["sha256"] = sha(data["manifest"].encode() + b"\0" + base64.b64decode(data["bitcode"]))
    output.write_text(json.dumps(data, ensure_ascii=False))


def run(work, sdk):
    shutil.copytree(sdk, work / "SDK", ignore=shutil.ignore_patterns("__pycache__"))
    rejected = {}

    def cli(tool, *args, reject=None):
        p = subprocess.run([sys.executable, "-B", "SDK/" + tool + ".py", *args], cwd=work,
                           capture_output=True, text=True, timeout=180)
        if reject:
            key, cause, output = reject
            assert p.returncode != 0 and cause in p.stderr and not (work / output).exists(), (key, p.stderr)
            rejected[key] = p.stderr.splitlines()[-1].replace(str(work), ".")
            return
        assert p.returncode == 0, (args, p.stderr)
        if tool == "bundle":
            return json.loads(p.stdout)

    cli("pack", "SDK/example/demo.scale", "library.cti", "--target", "portable64")
    library = (work / "library.cti").read_bytes()
    for target in TARGETS:
        cli("pack", "SDK/example/demo.dial", target + ".cti", "--target", target, "--lib", "SDK/example/demo.scale")
    # A third root exercises a transitive requires → link edge and repeated imports.
    (work / "entry").mkdir()
    (work / "entry/plugin.json").write_text(
        '{"abi":49,"name":"demo.entry","title":"Entry","requires":["demo.dial"]}')
    cli("pack", "entry", "entry.cti", "--lib", "SDK/example/demo.dial", "--lib", "SDK/example/demo.scale")
    all_inputs = ["entry.cti", "library.cti", *[target + ".cti" for target in TARGETS], "library.cti"]
    summary = cli("bundle", "create", "dist", *all_inputs)
    assert summary == dict(packages=3, objects=6, targets=sorted(TARGETS)), summary
    store = work / "dist"
    index_file = store / "index.json"
    index = json.loads(index_file.read_bytes())
    packages = index["packages"]
    assert packages["demo.scale"] == {"portable64": sha(library)}
    assert set(packages["demo.dial"]) == set(TARGETS)
    objects = list((store / "objects").iterdir())
    assert len(objects) == 6 and sum(obj.read_bytes() == library for obj in objects) == 1
    for obj in objects:
        assert obj.name == sha(obj.read_bytes()) + ".cti"
    reference = {name: (work / name).read_bytes() for name in set(all_inputs)}
    selections = {}

    def extract(target, *roots, folder):
        files = cli("bundle", "extract", "dist", folder, "--target", target, *roots)
        expected = ["demo.scale.cti", "demo.dial.cti"]
        if "demo.entry" in roots:
            expected.append("demo.entry.cti")
        assert files == [str(Path(folder) / name) for name in expected]
        src = ["library.cti", target + ".cti", "entry.cti"]
        assert {p.name for p in (work / folder).iterdir()} == set(expected)
        for item, actual in zip(src, files):
            assert (work / actual).read_bytes() == reference[item]
        return {Path(f).name: sha((work / f).read_bytes()) for f in files}

    for target in TARGETS:
        selections[target] = extract(target, "demo.dial", folder=target)
    transitive = extract(MAC, "demo.entry", "demo.dial", "demo.scale", folder="transitive")
    assert len({row["demo.dial.cti"] for row in selections.values()}) == 4
    assert len({row["demo.scale.cti"] for row in selections.values()}) == 1

    def reject(name, message, *args):
        dest = "fail-" + name
        if not args:
            cli("bundle", "extract", "dist", dest, "--target", MAC, "demo.dial", reject=(name, message, dest))
        else:
            cli("bundle", "create", dest, *args, reject=(name, message, dest))

    mac = store / "objects" / (packages["demo.dial"][MAC] + ".cti")
    mac.write_bytes(b"wrong target content")
    assert extract(LINUX, "demo.dial", folder="linux-unrelated") == selections[LINUX]
    reject("corruptSelected", "摘要不符")
    mac.unlink()
    assert extract(WIN, "demo.dial", folder="windows-unrelated") == selections[WIN]
    reject("missingSelected", "缺少普通内容文件")
    mac.write_bytes(reference[MAC + ".cti"])
    wrong = json.loads(index_file.read_bytes())
    wrong["packages"]["demo.dial"][MAC] = packages["demo.dial"][LINUX]
    index_file.write_text(json.dumps(wrong))
    reject("swappedTarget", "内容与索引不一致")
    wrong["packages"]["demo.dial"][MAC] = "../bad"
    index_file.write_text(json.dumps(wrong))
    reject("invalidDigest", "对象摘要无效")
    index_file.write_text(json.dumps(index))
    # Even a correctly hashed archive may carry a foreign or noninteger ABI.
    for key, abi in (("oldAbi", 48), ("floatAbi", 49.0), ("textAbi", "49")):
        index_file.write_text(json.dumps(dict(index, abi=abi)))
        reject(key + "Index", "分发目录格式错误")
        index_file.write_text(json.dumps(index))
        variant(work / "library.cti", work / "wrong-abi.cti", abi=abi)
        reject(key + "Archive", "ABI 49", "wrong-abi.cti")
    reject("missingDependency", "demo.scale", MAC + ".cti")
    (work / "bad.cti").write_bytes(library.replace(b"demo.scale", b"demo.other"))
    reject("badArchive", "内容摘要不符", "bad.cti")
    variant(work / "library.cti", work / "duplicate.cti", title="Conflict")
    reject("commonConflict", "同名包冲突", "duplicate.cti", "library.cti")
    variant(work / (MAC + ".cti"), work / "duplicate.cti", title="Conflict")
    reject("targetConflict", "同名包冲突", "duplicate.cti", MAC + ".cti", "library.cti")
    cli("pack", "SDK/example/demo.scale", "specific.cti", "--target", MAC)
    reject("ambiguous", "同名包冲突", "library.cti", "specific.cti")
    variant(work / "entry.cti", work / "bad-link.cti", link=["demo.dial"])
    reject("notLibrary", "NotLinkLibrary", "bad-link.cti", MAC + ".cti", "library.cti")
    variant(work / "entry.cti", work / "bad-edge.cti", link=["demo.scale"])
    reject("undeclaredLink", "UndeclaredLink", "bad-edge.cti", MAC + ".cti", "library.cti")
    variant(work / "entry.cti", work / "bad-entry.cti", services=["dial.engine"])
    reject("missingCode", "需要平台位码", "bad-entry.cti", MAC + ".cti", "library.cti")
    variant(work / "library.cti", work / "bad-platform.cti", frameworks=["Foundation"])
    reject("portableFrameworks", "frameworks", "bad-platform.cti")
    variant(work / "library.cti", work / "cycle.cti", requires=["demo.dial"])
    reject("cycle", "DependencyCycle", "cycle.cti", MAC + ".cti")
    return dict(summary=summary, selections=selections, rejected=rejected, transitive=transitive,
                libraryBytes=len(library), objectsBytes=sum(f.stat().st_size for f in objects),
                indexBytes=index_file.stat().st_size, sharedCopies=1,
                readsWithUnrelatedCorruptObject=LINUX, readsWithUnrelatedMissingObject=WIN)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--sdk", type=Path, default=HERE.parents[2] / "sdk")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        result = run(Path(tmp), args.sdk.resolve())
    out = Path(os.environ["CUTRANS_PROOF_DIR"]) / "bundle-sdk.json"
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(f"Four targets, one shared CTI, {len(result['rejected'])} failures rejected. {out}")
