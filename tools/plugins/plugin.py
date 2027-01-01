#!/usr/bin/env python3
"""Build, verify and export independent author workspaces. Never installs or publishes."""
import argparse
import importlib.util
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from plugins import factory

read, require = factory.read, factory.require
ROOT = factory.ROOT
UNITS = ("plugin.zig", "plugin.c", "plugin.m")


def default_sdk(plugins):
    if (plugins / "SDK").is_dir():
        return plugins / "SDK"
    if not (ROOT / "tools/freeze.py").exists():
        return ROOT / "SDK"  # Standalone export, with no host checkout.
    from freeze import kit, release
    return release / "SDK" if (release / "SDK/pack.py").is_file() else kit


def load_packer(sdk):
    require((sdk / "pack.py").is_file(), f"缺少公开打包器 {sdk / 'pack.py'}")
    module = importlib.util.spec_from_file_location("cutrans_pack", sdk / "pack.py")
    pack = importlib.util.module_from_spec(module)
    module.loader.exec_module(pack)
    return pack


def package_inputs(plugins, folder):
    """Each shared module may import further Zig files relative to itself."""
    inputs = {f"src/{folder.name}/{key}": value for key, value in factory.tree(folder).items()}
    config = folder / "build.json"
    if not config.exists():
        return inputs
    options = read(config)
    require(isinstance(options, dict), f"{config} 须为对象")
    modules = options.get("modules", {})
    require(isinstance(modules, dict), f"{config} 的 modules 须为模块名到路径的映射")
    shared = plugins / "shared"

    def include(parent, relative):
        require(isinstance(relative, str) and not Path(relative).is_absolute(),
                f"{config} 需要相对路径 {relative!r}")
        path = Path(os.path.normpath(parent / relative))
        require((shared in path.parents or folder in path.parents)
                and path.resolve() == path and path.is_file(),
                f"{config} 只能引用包内或 shared 下的文件，无法读取 {relative}")
        key = path.relative_to(plugins).as_posix()
        if key in inputs:
            return
        data = path.read_bytes()
        inputs[key] = factory.sha(data)
        if path.suffix == ".zig":
            text = re.sub(r'//[^\n]*', '', data.decode())
            for kind, child in re.findall(r'@(import|embedFile)\s*\(\s*"([^"]+)"\s*\)', text):
                if kind == "embedFile" or child.endswith(".zig"):
                    include(path.parent, child)

    for source in modules.values():
        include(folder, source)
    return inputs


class Plan:
    def __init__(self, sdk, plugins, names):
        self.sdk, self.plugins = sdk, plugins
        self.packages = factory.discover(sdk, plugins, names=names)
        self.names = list(dict.fromkeys(names)) if names else list(self.packages)
        self.closure = factory.dependencies(self.packages)
        self.pack = load_packer(sdk)
        kit = factory.tree(sdk)
        self.sdk_digest = factory.sha(factory.encoded(kit))
        self.inputs = {"sdk/" + key: digest for key, digest in kit.items()}
        self.units = {}
        for name, (folder, _) in self.packages.items():
            self.units[name] = package_inputs(plugins, folder)
            self.inputs.update({"plugins/" + key: digest for key, digest in self.units[name].items()})

    def sources(self, name):
        return {key: value for dep in sorted({name} | self.closure[name])
                for key, value in self.units[dep].items()}

    def stage(self, work):
        sdk, plugins = factory.stage(self.sdk, self.plugins, self.inputs, work)
        packages = factory.discover(sdk, plugins)
        require(set(packages) == set(self.packages), "独立源码缺少依赖包")
        return sdk, plugins, packages

    def location(self, name):
        directory, _ = self.packages[name]
        code = any((directory / unit).is_file() for unit in UNITS)
        target = factory.target_for(directory) if code else "any"
        path = self.plugins / "dist" / name / target
        require(path.resolve() == path, f"作者产物目录不能依赖链接 {path}")
        return path

    def record(self, name, archive, files):
        directory, spec = self.packages[name]
        info = factory.inspect(archive, spec, factory.target_for(directory))
        require(info["target"] == self.location(name).name, f"{name} 的位码目标与源码不符")
        return dict(name=name, **info, sdkSha256=self.sdk_digest, sources=self.sources(name), files=files)

    def check(self, name):
        path = self.location(name)
        index = read(path / "build.json")
        archive = path / (name + ".cti")
        require(isinstance(index, dict), f"{path} 的构建记录须为对象")
        files = inventory(self.pack, path, archive.name)
        current = self.record(name, archive, files)
        if index != current:
            fields = [k for k in sorted(index.keys() | current.keys()) if index.get(k) != current.get(k)]
            raise ValueError(f"{name} 的产物与当前输入不符 · {', '.join(fields)}")
        return current


def attachments(pack, folder):
    require(not folder.is_symlink(), f"附件目录不能是链接 {folder}")
    if not folder.exists():
        return {}
    require(folder.is_dir(), f"附件目录无效 {folder}")
    files = {}
    for path in sorted(folder.rglob("*")):
        require(not path.is_symlink() and (path.is_file() or path.is_dir()), f"附件需要普通文件 {path}")
        if path.is_file() and path.name != ".DS_Store":
            files["files/" + path.relative_to(folder).as_posix()] = pack.file_sha(path)
    return files


def inventory(pack, path, archive):
    for item in path.iterdir():
        require(not item.is_symlink() and (item.name == "files" or
                (item.name in ("build.json", archive, ".DS_Store") and item.is_file())),
                f"含未登记产物或链接，已保留 {item}")
    return attachments(pack, path / "files")


def save(pack, spec, path, archive, record, assets, *, encode=factory.encoded):
    """Prepare and validate a complete replacement before touching the previous build."""
    path.parent.mkdir(parents=True, exist_ok=True)
    pack.check_exports(spec, {key[len("files/"):] for key in record["files"]})
    with tempfile.TemporaryDirectory(dir=path.parent) as stage:
        pending = Path(stage) / "new"
        pending.mkdir()
        shutil.copyfile(archive, pending / archive.name)
        if assets and record["files"]:
            for key in record["files"]:
                dest = pending / key
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(assets / Path(key).relative_to("files"), dest)
        (pending / "build.json").write_bytes(encode(record))
        require(inventory(pack, pending, archive.name) == record["files"]
                and pack.file_sha(pending / archive.name) == record["sha256"]
                and read(pending / "build.json") == record,
                f"写入期间文件发生变化 {path}")
        previous = Path(stage) / "previous"
        if path.exists():
            old_files = inventory(pack, path, archive.name)
            if old_files or (path / "build.json").exists():
                require(read(path / "build.json")["files"] == old_files, f"{path} 的附件已更改，已保留")
            path.rename(previous)
        try:
            pending.rename(path)
        except OSError:
            if previous.exists():
                previous.rename(path)
            raise


def build(plan, names):
    with tempfile.TemporaryDirectory(dir=os.getenv("CUTRANS_SCRATCH_DIR")) as folder:
        work = Path(folder).resolve()
        sdk, plugins, packages = plan.stage(work / "inputs")
        factory.compile_packages(sdk, packages, work / "cti", plan.names)
        require(plan.inputs == Plan(plan.sdk, plan.plugins, names).inputs, "构建期间源码或 SDK 发生变化")
        for name in plan.names:
            path = plan.location(name)
            archive = work / "cti" / (name + ".cti")
            assets = plugins / "src" / name / "files"
            if not assets.exists() and (path / "files").exists():
                old = read(path / "build.json")
                if not any(k.startswith(f"src/{name}/files/") for k in old["sources"]):
                    assets = path / "files"  # External attachments survive code-only rebuilds.
            record = plan.record(name, archive, attachments(plan.pack, assets))
            save(plan.pack, plan.packages[name][1], path, archive, record, assets)


def export(plan, out):
    require(not out.exists() or (out.is_dir() and not any(out.iterdir())), f"拒绝覆盖非空目录 {out}")
    for source in (plan.sdk, plan.plugins / "src", plan.plugins / "shared", plan.plugins / "dist"):
        require(out != source and source not in out.parents, f"请导出到工作目录之外 {out}")
    with tempfile.TemporaryDirectory(dir=os.getenv("CUTRANS_SCRATCH_DIR")) as folder:
        sdk, plugins, _ = plan.stage(Path(folder).resolve())
        shutil.copytree(plugins, out, dirs_exist_ok=True)
        shutil.copytree(sdk, out / "SDK")
        tools = out / "tools/plugins"
        tools.mkdir(parents=True)
        for name in ("__init__.py", "factory.py", "plugin.py"):
            shutil.copy2(Path(__file__).with_name(name), tools / name)
    require(Plan(out / "SDK", out, None).inputs == plan.inputs, f"导出后输入不符 {out}")
    print(f"{out} · 已导出 {len(plan.packages)} 个包及其共用模块、SDK 和构建工具")


def main():
    parser = argparse.ArgumentParser(description="只操作插件作者工作区，不发布、不安装")
    commands = parser.add_subparsers(dest="mode", required=True)
    for mode, help_text in (("build", "构建指定包，依赖只用于校验"), ("check", "核对输入、位码目标和附件"),
                            ("export", "导出可独立编译的作者工作区"), ("attach", "给已编译包配套外置附件")):
        cmd = commands.add_parser(mode, help=help_text)
        cmd.add_argument("--plugins", type=Path, help="含 src、shared、dist 的作者工作区")
        cmd.add_argument("--sdk", type=Path, help="公开 SDK 目录")
        if mode == "attach":
            cmd.add_argument("names", metavar="NAME", nargs=1)
            cmd.add_argument("--files", type=Path, required=True, help="使用该目录内容完整替换外置附件")
        else:
            cmd.add_argument("names", metavar="NAME", nargs="*")
            cmd.add_argument("--all", action="store_true", help="工作区中的所有包")
        if mode == "export":
            cmd.add_argument("--out", type=Path, required=True, help="新建或空目录")
    args = parser.parse_args()
    if args.mode != "attach" and bool(args.names) == args.all:
        parser.error("请给出包名或 --all，二者只选一项")
    plugins = (args.plugins or (ROOT / "plugins" if (ROOT / "plugins" / "src").is_dir() else ROOT)).resolve()
    try:
        sdk = (args.sdk or default_sdk(plugins)).resolve()
        plan = Plan(sdk, plugins, args.names or None)
        if args.mode == "export":
            return export(plan, args.out.resolve())
        if args.mode == "build":
            build(plan, args.names or None)
        if args.mode == "attach":
            name = args.names[0]
            require(not (plugins / "src" / name / "files").exists(), f"{name} 已在源码内提供附件")
            record = plan.check(name)
            path = plan.location(name)
            require(args.files.is_dir(), f"找不到附件目录 {args.files}")
            record["files"] = attachments(plan.pack, args.files)
            save(plan.pack, plan.packages[name][1], path, path / (name + ".cti"), record, args.files)
        for name in plan.names:
            record = plan.check(name)
            print(f"{plan.location(name) / (name + '.cti')} · SHA-256 {record['sha256']} · {len(record['files'])} 个附件")
    except (ValueError, TypeError, LookupError, OSError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
