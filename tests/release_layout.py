"""核对独立交付的签名应用、SDK、出厂归档、仓库和离线包。

归档不带插件源码。默认检查来源清单的结构、入口、SDK 摘要和本机库附件。
要逐文件确认源码与打包时相同，请在对应的源码目录使用 --compare-sources。
"""
import argparse
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import freeze
from plugins import factory, plugin, profile_root, publish, repository_cli as repo, studio_user

require = factory.require
COMPOSITIONS = 63
EDITOR_PACKAGES = 30
COMPUTE_PACKAGES = 81


def independent_files(roots):
    """APFS clones have distinct file identities. Hard links do not."""
    seen = {}
    for root in roots:
        require(root == root.resolve() and root.is_dir(), f"缺少独立目录 {root}")
        for path in root.rglob("*"):
            require(not path.is_symlink(), f"不能依赖链接 {path}")
            if path.is_dir():
                continue
            require(path.is_file(), f"发现特殊文件 {path}")
            stat = path.stat()
            other = seen.setdefault((stat.st_dev, stat.st_ino), path)
            require(other == path, f"不同文件共用了同一个硬链接 {path} 和 {other}")


def record(path):
    value = factory.read(path)
    require(isinstance(value, dict) and factory.encoded(value) == path.read_bytes(),
            f"出厂记录格式不符 {path}")
    return value


def archive_inputs(path, sdk, names):
    sources = record(path)
    freeze.compare({k[4:]: v for k, v in sources.items() if k.startswith("sdk/")}, sdk, "归档所用 SDK")
    for key, digest in sources.items():
        parts = Path(key).parts
        require(isinstance(digest, str) and re.fullmatch("[a-f0-9]{64}", digest)
                and Path(key).as_posix() == key and ".." not in parts and "\\" not in key
                and (key.startswith("sdk/") or key.startswith("plugins/shared/")
                     or (key.startswith("plugins/src/") and len(parts) >= 4 and parts[2] in names)),
                f"来源路径或摘要不符 {key}")
    for key, digest in sdk.items():
        if key.startswith("deps/"):
            require(sources.get("plugins/src/" + key[5:]) == digest, f"SDK 与出厂依赖来源不符 {key}")
    return sources


def native_inputs(name, directory, hashes, sdk, compare_sources):
    """Verify the inputs recorded by speech.sh without requiring a checkout for a release audit."""
    inventory = "files/SHA256SUMS.txt"
    require(inventory in hashes, f"{name} 缺少本机库附件清单")
    records = {}
    for line in (directory / inventory).read_text().splitlines():
        digest, _, path = line.partition("  ")
        require(re.fullmatch("[a-f0-9]{64}", digest) and path not in records
                and path.startswith(("./", "sdk/api/", "plugins/native/", "vendor/native/", "tools/plugins/"))
                and ".." not in Path(path).parts, f"{name} 的本机库来源或摘要无效 {path}")
        records[path] = digest
    attached = {k[6:]: v for k, v in hashes.items() if k.startswith("files/") and k != inventory}
    freeze.compare({k[2:]: v for k, v in records.items() if k.startswith("./")}, attached, f"{name} 本机库附件")
    api = {k[4:]: v for k, v in records.items() if k.startswith("sdk/api/")}
    if api or name == "ct.speech.gsv5":
        freeze.compare(api, {k: v for k, v in sdk.items() if k.startswith("api/")}, f"{name} 编译所用 SDK")
    if compare_sources:
        for key, digest in records.items():
            if not key.startswith(("./", "sdk/")):
                source = ROOT / key
                require(source == source.resolve() and source.is_file() and freeze.sha(source) == digest,
                        f"{name} 的本机库来源与当前源码不符 {key}")


def check_factory_roles(manifests):
    """Follow every composition dependency in the shipped archives, including shared libraries."""
    compositions = {name for name, spec in manifests.items() if "schema" in spec}
    editors = {name for name, spec in manifests.items() if spec.get("editors")}
    require(len(compositions) == COMPOSITIONS and len(editors) == EDITOR_PACKAGES, "出厂合成或独立编辑器包数量不符")
    for name in editors:
        spec = manifests[name]
        for key, editor in spec["editors"].items():
            target = editor["target"]
            require(target in compositions and target in spec.get("requires", []),
                    f"{name}/{key} 未直接依赖目标合成 {target}")
    used = set()
    pending = list(compositions)
    while pending:
        name = pending.pop()
        if name in used:
            continue
        used.add(name)
        spec = manifests[name]
        require(not any(spec.get(key) for key in ("editors", "viewTypes", "services", "uses", "implements")),
                f"出厂合成的依赖图包含编辑器、视图类型、入口服务或可选的动作实现 {name}")
        pending.extend(spec.get("requires", []))
    require(len(used) == COMPUTE_PACKAGES, f"出厂合成应合计引用 {COMPUTE_PACKAGES} 包，实际 {len(used)} 包")


def released_archives(folder, sdk):
    """Rebuild the factory metadata from the delivered CTIs, without the author's workspace."""
    index = record(folder / "index.json")
    require(len(index) == factory.FACTORY_COUNT and all(repo.NAME.fullmatch(name) for name in index),
            "出厂包数量或名称不符")
    publish.validate_graph(index)
    # Reproduce factory.discover's order using the validated dependency graph.
    ordered = {}

    def visit(name):
        if name not in ordered:
            for dep in index[name]["requires"]:
                visit(dep)
            ordered[name] = index[name]

    for name in sorted(index):
        visit(name)
    require(list(index) == list(ordered), "出厂索引包顺序与依赖顺序不符")
    sources = archive_inputs(folder / "sources.json", sdk, index)
    expected = {"index.json", "sources.json"}
    manifests = {}
    for name, row in index.items():
        file = folder / (name + ".cti")
        expected.add(file.name)
        spec, _ = repo.read_archive(file)
        require(spec["name"] == name, f"{name} 与归档内的包名不符")
        target = "portable64" if row.get("target") == "portable64" else factory.TARGET
        info = factory.inspect(file, spec, target)
        require(factory.encoded(info) == factory.encoded(row), f"{name} 与出厂索引不符")
        prefix = f"plugins/src/{name}/"
        has_code = any(prefix + unit in sources for unit in plugin.UNITS)
        require(prefix + "plugin.json" in sources and bool(info["llvmBytes"]) == has_code
                and (not has_code or prefix + "plugin.zig" in sources),
                f"{name} 来源清单缺少声明或位码与 Zig 入口不符")
        require(isinstance(spec.get("link", []), list), f"{name} 的 link 须为数组")
        for dep in spec.get("link", []):
            require(dep in info["requires"] and index[dep]["llvmBytes"]
                    and not any(manifests[dep].get(k) for k in ("projection", "editors", "player", "actions")),
                    f"{name} 的 link 目标须为直接依赖的函数库 {dep}")
        manifests[name] = spec
        if any(k in spec for k in factory.PUBLIC_TYPES):
            relative = f"Schemas/{name}/plugin.json"
            expected.add(relative)
            public = {k: spec[k] for k in factory.PUBLIC if k in spec}
            # The CTI packer sorts nested keys. Public schemas preserve the author's field order.
            schema = record(folder / relative)
            require(list(schema) == list(public)
                    and json.dumps(schema, sort_keys=True) == json.dumps(public, sort_keys=True),
                    f"{name} 的公开 Schema 与归档不符")
    check_factory_roles(manifests)
    found = {p.relative_to(folder).as_posix() for p in folder.rglob("*")}
    expected |= {p.as_posix() for key in expected for p in Path(key).parents if p != Path(".")}
    require(found == expected, f"出厂归档文件差异 {sorted(found ^ expected)}")
    return index


def check(initial=False, compare_sources=False):
    base = freeze.release
    seal = freeze.verify() if initial or compare_sources else freeze.check_delivery(base)
    sdk, author = base / "SDK", ROOT / "plugins"
    archives, source, offline = base / "Plugins", base / "插件仓库", base / "Packages"
    roots = [archives, source, offline]
    if initial:
        dist, server, home = author / "dist", ROOT / "dev/sources/main", ROOT / "dev/users/main"
        roots.extend([dist, server, home / "Packages"])
    independent_files(roots)
    index = released_archives(archives, seal["sdk"])
    if initial or compare_sources:
        factory.process(sdk, author, archives, True)
    rows = {row["name"]: row for row in repo.load(source)["packages"]}
    publish.validate_graph(rows)
    require(set(index) <= rows.keys(), "公开仓库缺出厂包")
    require(not profile_root.PRIVATE.intersection(rows), "公开发行混入本机私人数据")
    require({p.name for p in studio_user.folders(offline)} == rows.keys(), "离线包清单与发行仓库不一致")
    if initial:
        plan = plugin.Plan(sdk, author, None)
        require(set(plan.names) == index.keys(), "作者与出厂归档的包名不同")
        require({p.name for p in studio_user.folders(dist)} == rows.keys(), "作者产物与源的包名不同")
        require(factory.tree(server) == factory.tree(source), "本地模拟源与发行快照有差异")
        report = studio_user.check(home, initial=True)
        installed = {p.name for p in studio_user.folders(home / "Packages")}
        require(installed == rows.keys() | set(report["private"]), "模拟用户包清单与初始分发不一致")
    objects = {}
    for name, row in rows.items():
        history = repo.releases(source, row)
        for release in history:
            repo.release_manifest(source, name, release, objects)
        versions = list(studio_user.folders(offline / name))
        require(len(versions) == 1, f"{name} 的离线目录应只有当前发行包")
        directory = versions[0]
        note = profile_root.package(directory)
        repo.verify_receipt(directory, note, row)
        require(directory.name == f"{row['release']}-{row['digest'][:8]}" and
                all(note[k] == row[k] for k in ("name", "release", "digest", "requires")),
                f"{name} 安装版本与仓库不符")
        hashes = {f["path"]: f["sha256"] for f in note["files"]}
        require(hashes == {f["path"]: f["sha256"] for f in history[0]["files"]}, f"{name} 文件清单有差异")
        if name in factory.NATIVE_PACKAGES:
            native_inputs(name, directory, hashes, seal["sdk"], initial or compare_sources)
        cti = name + ".cti"
        if name in index:
            require(index[name]["sha256"] == hashes[cti], f"{name} 与已冻结的出厂归档有差异")
            require(index[name]["target"] == row["platform"], f"{name} 出厂归档与发行平台不符")
        if initial:
            if name in index:
                plan.check(name)
            built = dist / name / row["platform"]
            meta = factory.read(built / "build.json")
            actual = plugin.inventory(plan.pack, built, cti)
            require(meta["name"] == name and meta["target"] == row["platform"] and actual == meta["files"]
                    and meta["sha256"] == freeze.sha(built / cti) and {cti: meta["sha256"], **actual} == hashes,
                    f"{name} 作者产物与初次交付有差异")
            user = home / "Packages" / name / directory.name
            require(note == factory.read(user / "package.json"), f"{name} 用户收据与首次安装有差异")
    # A private file placed in the object store but absent from the index must also fail.
    files = {p.relative_to(source).as_posix() for p in source.rglob("*") if p.is_file() and p.name != ".DS_Store"}
    expected = {"index.json"} | {f"packages/{name}.json" for name in rows}
    expected |= {f"objects/{key[:2]}/{key}" for key in objects}
    require(files == expected, f"仓库内有缺失或未登记文件 {sorted(files ^ expected)[:5]}")
    print(seal["version"], "出厂归档", len(index), "公开包", len(rows), "对象", len(objects))
    if initial:
        print("初次交付一致，独立模拟用户收据", report["receipts"], "其中私人包", len(report["private"]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compare-sources", action="store_true", help="同时逐文件复核宿主、SDK 和出厂插件源码")
    parser.add_argument("--compare-initial", action="store_true", help="复核源码，另比对首次交付时的作者产物、模拟源和用户")
    args = parser.parse_args()
    check(args.compare_initial, args.compare_sources)
