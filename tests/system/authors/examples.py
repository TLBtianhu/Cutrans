"""Rebuild the current example packages, install in an empty profile and reopen.

Use python3 -B tools/dev_task.py run NAME -- python3 -B tests/system/authors/examples.py.
Only the tune adapter needs an external kernel. Check its manifest without
reading the independent project's source, media, settings or caches.
"""
from concurrent.futures import ThreadPoolExecutor
from graphlib import TopologicalSorter
from typing import NamedTuple
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services
from sdk_fixture import copy_sdk, sdk_libraries
import disk

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools"))
from freeze import app, headless, release, save, sha, verify
from plugins.factory import ABI, compiler_environment

MANIFEST_ONLY = Path("examples/pitch_adapter/tune")
CATALOG = Path("tests/authors/instances/catalog/maps")


def inventory():
    """Identify current examples by source directory, even if two share a package name."""
    return {str(path.parent.relative_to(ROOT)): sha(path)
            for root in (ROOT / "examples", ROOT / "tests/authors")
            for path in sorted(root.rglob("plugin.json"))
            if not path.is_relative_to(ROOT / "examples/history")}


def read(file):
    return json.loads(file.read_bytes())


class Profile(NamedTuple):
    targets: dict[str, Path]
    dependencies: dict[str, Path]


def profiles(paths):
    groups = {}
    for path in paths:
        source = Path(path)
        root, category, *rest = source.parts
        if category == "workspaces":
            # pair and single both publish tide.desk, targeting different compositions.
            group = "single" if rest[0] == "single" else "workspaces"
        elif root == "tests" or category in ("navigation", "editor_packages", "view_entries", "zig_plugins"):
            group = "editors"
        else:
            group = "examples"
        name = read(ROOT / source / "plugin.json")["name"]
        groups.setdefault(group, {}).setdefault(name, []).append(source)

    plans = {}
    for group, packages in groups.items():
        targets = {}
        variants = {}
        for name, sources in packages.items():
            if len(sources) == 1:
                targets[name] = sources[0]
                continue
            # Alternate implementations live beside the package whose name
            # their manifests reuse. Never pick a provider by directory order.
            canonical = [src for src in sources if src.name == name]
            if len(canonical) != 1 or len({src.parent for src in sources}) != 1:
                raise ValueError(f"无法确定同名包的依赖来源 {name} · {sources}")
            targets[name] = canonical[0]
            for src in sources:
                if src != canonical[0]:
                    variants[src] = name
        plans[group] = Profile(targets, {})
        for src, name in variants.items():
            # Install the variant alone plus its actual dependency closure.
            plans[str(src)] = Profile({name: src}, targets)
    return plans


def pack_examples(work, sdk, profile):
    copied = set()

    def stage(path):
        # Include sibling Zig modules used via build.json.
        folder = Path(*path.parts[:2])
        if folder in (Path("examples/workspaces"), Path("tests/authors")):
            folder /= path.parts[2]
        if folder not in copied:
            shutil.copytree(ROOT / folder, work / folder)
            copied.add(folder)
        return work / path

    sources = {name: stage(src) for name, src in profile.targets.items()}
    coverage = {str(src.relative_to(work)): sha(src / "plugin.json") for src in sources.values()}
    manifests = {name: read(path / "plugin.json") for name, path in sources.items()}
    required = [dep for spec in manifests.values() for dep in spec.get("requires", [])]
    while required:
        name = required.pop()
        if name in sources:
            continue
        sources[name] = stage(profile.dependencies[name]) if name in profile.dependencies else sdk / "deps" / name
        manifests[name] = read(sources[name] / "plugin.json")
        required.extend(manifests[name].get("requires", []))
    for name, spec in manifests.items():
        assert spec["name"] == name and type(spec["abi"]) is int and spec["abi"] == ABI, sources[name]
    dependencies = {name: spec.get("requires", []) for name, spec in manifests.items()}
    order = list(TopologicalSorter(dependencies).static_order())
    assert set(order) == set(sources), set(order) - set(sources)
    out = work / "out"
    out.mkdir()

    # Apple platform bridges need llvm-link at build time only.
    build_env = dict(compiler_environment(), HOME=str(work), TMPDIR=str(work) + "/",
                     CFFIXED_USER_HOME=str(work), CUTRANS_SCRATCH_DIR=str(work))

    # Generate the same two station tables used in the dedicated catalog test.
    generated = {}
    if work / CATALOG in sources.values():
        folder = (work / CATALOG).parent
        generated[work / CATALOG] = runpy.run_path(str(folder / "replay.py"))["create_payload"](folder)

    def pack(name):
        src = sources[name]
        args = [sys.executable, "-B", sdk / "pack.py", src]
        libraries = sdk_libraries(sources, name)
        if src == work / MANIFEST_ONLY:
            result = json.loads(subprocess.check_output([*args, "--check", *libraries], cwd=work, env=build_env))
            assert result == dict(name="test.pitch32", status="checked", missing=[]), result
            return result
        files = generated.get(src, src / "files")
        target = out / (name if files.is_dir() else name + ".cti")
        attachments = ["--files", files] if files.is_dir() else []
        subprocess.run([*args, target, *libraries, *attachments], cwd=work, env=build_env,
                       check=True, stdout=subprocess.DEVNULL)
        archive = target / (name + ".cti") if files.is_dir() else target
        assert json.loads(read(archive)["manifest"]) == manifests[name], name
        result = dict(src=str(src.relative_to(work)), abi=manifests[name]["abi"], sha256=sha(archive),
                      dependencyOnly=name not in profile.targets)
        if files.is_dir():
            result["receipt"] = sha(target / "package.json")
        return result

    with ThreadPoolExecutor(2) as pool:
        packages = dict(zip(order, pool.map(pack, order)))
    skipped = packages.pop("test.pitch32") if str(MANIFEST_ONLY) in coverage else None
    packed = {record["src"] for record in packages.values() if not record["dependencyOnly"]}
    expected = coverage.keys() - {str(MANIFEST_ONLY)}
    assert packed == expected, packed ^ expected
    return manifests, packages, skipped, coverage


def exercise(work, sdk_root, executable, profile, runtime=None):
    sdk = copy_sdk(sdk_root, work / "SDK")
    manifests, packages, skipped, coverage = pack_examples(work, sdk, profile)
    sys.path.insert(0, str(sdk))
    from client import Client
    out = work / "out"
    home = work / "profile"
    env = dict(os.environ, HOME=str(work), CUTRANS_HOME=str(home), CFFIXED_USER_HOME=str(work),
               TMPDIR=str(work) + "/", CUTRANS_SCRATCH_DIR=str(work))
    env.pop("CUTRANS_RUNTIME", None)
    if runtime is not None:
        env["CUTRANS_RUNTIME"] = str(runtime)

    services = prepare_services(executable, home, env=env, services="mcp")
    def session():
        client = Client(executable, mode="isolated")
        client.env = env
        return client

    with session() as c:
        assert {r["name"] for r in c.call("library")["packages"]} == services == {"ct.mcp"}
        for name, record in packages.items():
            path = out / (name if "receipt" in record else name + ".cti")
            assert c.call("install", path=str(path)) == manifests[name], name
    with session() as c:
        reopened = c.call("library")
        assert not reopened["broken"] and len(reopened["packages"]) == len(packages) + len(services)
        assert {row["name"] for row in reopened["packages"]} == set(packages) | services
    receipts = disk.packages(home)
    assert set(receipts) == set(packages) | services
    for name, record in packages.items():
        note, = receipts[name]
        stored, = (home / "Packages" / name).glob("*/package.json")
        assert sha(stored.parent / (name + ".cti")) == record["sha256"], name
        if "receipt" in record:
            assert note == read(out / name / "package.json"), name
    return dict(host=sha(executable), manifestChecks=len(coverage), manifestOnly=skipped,
                sources=coverage, examples=len(coverage) - int(bool(skipped)),
                reopened=len(reopened["packages"]), services=sorted(services), packages=packages)


def summarize(proof, rec, reports):
    """Keep just the evidence needed to replay the signed-package checks."""
    files = (f"abi{ABI}.json", f"abi{ABI}-additional.json")
    save(proof / files[0], reports["examples"])
    save(proof / files[1], {k: v for k, v in reports.items() if k != "examples"})
    details = {}
    variants = {}
    declarations = []
    for name, report in reports.items():
        profile = "base" if name == "examples" else name
        packages = report["packages"]
        if report["manifestOnly"]:
            declarations.append(report["manifestOnly"])
        for key, item in packages.items():
            if not item["dependencyOnly"]:
                variants.setdefault(key, []).append(dict(profile=profile, src=item["src"], sha256=item["sha256"]))
        details[profile] = dict(manifestChecks=report["manifestChecks"], examples=report["examples"],
                                reopensIncludingServicesAndDeps=report["reopened"],
                                receiptChecks=sorted(key for key, item in packages.items() if "receipt" in item))
    duplicates = {key: rows for key, rows in variants.items() if len(rows) > 1}
    for name, rows in duplicates.items():
        assert len({row["profile"] for row in rows}) == len(rows), name
    summary = dict(version=rec["version"], archive=rec["archive"], headless=rec["headless"],
                   profiles=details, sameNameIsolated=duplicates,
                   manifests=sum(r["manifestChecks"] for r in reports.values()),
                   installedAndReopened=sum(r["examples"] for r in reports.values()),
                   declarationOnly=declarations, evidence={name: sha(proof / name) for name in files})
    save(proof / "examples-signed.json", summary)


def main():
    rec = verify()
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])

    def check(profile):
        with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
            report = exercise(Path(tmp), release / "SDK", release / app / headless, profile)
        assert report["host"] == rec["headless"]
        report.update(version=rec["version"], archive=rec["archive"])
        return report

    expected = inventory()
    reports = {name: check(profile) for name, profile in profiles(expected).items()}
    covered = {source: digest for report in reports.values() for source, digest in report["sources"].items()}
    checked = sum(report["manifestChecks"] for report in reports.values())
    installed = sum(report["examples"] for report in reports.values())
    assert checked == len(covered), "一份清单被重复核对"
    assert str(MANIFEST_ONLY) in covered and installed == checked - 1
    for actual in (covered, inventory()):
        changed = sorted(name for name in expected.keys() | actual.keys() if expected.get(name) != actual.get(name))
        assert not changed, f"示例清单有遗漏、增删或内容变化 {changed}"
    assert rec == verify()
    summarize(proof, rec, reports)
    print("Example manifests", checked, "packed and reopened", installed, "profiles", len(reports))


if __name__ == "__main__":
    main()
