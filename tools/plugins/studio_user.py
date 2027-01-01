#!/usr/bin/env python3
"""管理开发用的持久模拟用户。默认 dev/users/main，换用户在子命令前加 --home 目录。

  init                                      新建空用户
  init --packages 离线包目录 [--private-from 旧用户根]
  clone 旧用户根                            完整迁移包、设置、视图和作品
  check                                     只读核对本地文件与收据
  run [--source dev/sources/main] -- 程序 [参数…]

仅在第一次建用户时使用 init。以后通过应用或 download.start 安装更新。
--packages 指向离线 Packages。--private-from 只取两套本机声库和语音模型，
模板有作品、设置或视图时请用 clone。克隆前请保存作品并关闭运行时。两种操作均不覆盖。

run 强制设置 CUTRANS_HOME。下载源依次取该用户 Settings/sources.json、
--source、环境中的 CUTRANS_SOURCE。三者都未指定时，默认用户使用 dev/sources/main，
其他用户使用应用旁的「插件仓库」。run 不改保存的设置。
"""
import argparse
from contextlib import ExitStack
import ctypes
import errno
import fcntl
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from plugins import profile_root as profile
from plugins.profile_root import PRIVATE, Problem
from plugins.publish import DEFAULT as DEFAULT_SOURCE

ROOT = Path(__file__).resolve().parents[2]
DEFAULT = ROOT / "dev/users/main"


def optional_layers(home):
    # A profile acquires this directory only when its first view is saved.
    return ("Views",) if os.path.lexists(home / "Views") else ()


def layout(home):
    marker = home / "root.json"
    if (home.is_symlink() or not marker.is_file() or marker.is_symlink()
            or json.loads(marker.read_bytes()) != {"format": profile.ROOT}):
        raise Problem(f"需要独立的模拟用户根，检查 {marker}")
    layers = profile.LAYERS + optional_layers(home)
    for layer in layers:
        path = home / layer
        if path.is_symlink() or not path.is_dir():
            raise Problem(f"缺少独立目录 {path}")
    for path in home.iterdir():
        if path.name not in layers and (
                path.name not in {"root.json", ".DS_Store", ".desktop.lock"} or path.is_symlink() or not path.is_file()):
            raise Problem(f"模拟用户根混入其他内容 {path}")


def folders(path):
    for item in sorted(path.iterdir()):
        if item.name == ".DS_Store" and item.is_file() and not item.is_symlink():
            continue
        if item.is_symlink() or not item.is_dir():
            raise Problem(f"需要独立目录 {item}")
        yield item


def check(home, *, initial=False):
    """Validate installed data, including exact versions pinned by each environment."""
    layout(home)
    packages, works = home / "Packages", home / "Environments"
    profile.clean(packages)
    profile.clean(works)
    profile.clean(home / "Settings", settings=True)
    for layer in optional_layers(home):
        profile.clean(home / layer)
    installed = {}
    for group in folders(packages):
        versions = list(folders(group))
        if initial and len(versions) != 1:
            raise Problem(f"首次安装需要每个包恰好一份收据 {group}")
        for version in versions:
            try:
                note = profile.package(version)
            except (ValueError, KeyError, TypeError, Problem) as exc:
                raise Problem(f"{version} 核对失败，{exc}") from exc
            name, stamp = note["name"], note["digest"]
            if group.name != name or version.name != f"{note['release']}-{stamp[:8]}":
                raise Problem(f"包目录名与收据不符 {version}")
            if (name, stamp) in installed:
                raise Problem(f"重复安装 {version}")
            installed[name, stamp] = note["requires"]
    names = {name for name, _ in installed}
    for (name, stamp), dependencies in installed.items():
        if missing := set(dependencies) - names:
            raise Problem(f"{name} {stamp[:8]} 缺少依赖 {sorted(missing)}")
    environments = []
    for folder in folders(works):
        if (folder / ".save").exists():
            raise Problem(f"{folder} 有未完成的保存，请在原用户重开并保存")
        try:
            pins = profile.environment(folder)
        except (ValueError, KeyError, TypeError, Problem) as exc:
            raise Problem(f"环境 {folder} 核对失败，{exc}") from exc
        for key in pins.items():
            if key not in installed:
                raise Problem(f"环境 {folder} 缺少 {key[0]} 的指定版本 {key[1]}")
        environments.append(folder.name)
    return dict(receipts=len(installed), private=sorted(PRIVATE & names), environments=environments)


def copy_tree(src, dst):
    if src.is_symlink() or not src.is_dir():
        raise Problem(f"需要独立目录 {src}")
    if sys.platform == "darwin":
        # clonefile copies the tree on APFS, never replacing an existing destination.
        if not ctypes.CDLL(None, use_errno=True).clonefile(os.fsencode(src), os.fsencode(dst), 1):
            return
        err = ctypes.get_errno()
        if err not in (errno.ENOTSUP, errno.EXDEV):
            raise OSError(err, f"{os.strerror(err)}，无法克隆 {src}", dst)
    shutil.copytree(src, dst, symlinks=True)


def publish(stage, home):
    # A competing creator may have made even an empty directory during check().
    lib = ctypes.CDLL(None, use_errno=True)
    src, dst = os.fsencode(stage), os.fsencode(home)
    if sys.platform == "darwin":
        result = lib.renamex_np(src, dst, 4)  # RENAME_EXCL
    else:
        result = lib.renameat2(-100, src, -100, dst, 1)  # AT_FDCWD, RENAME_NOREPLACE
    if result:
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err), home)


def lock_template(stack, source):
    layout(source)
    paths = [source / "Settings", *folders(source / "Environments")]
    paths.extend(source / layer for layer in optional_layers(source))
    if (source / ".desktop.lock").exists():
        paths.append(source / ".desktop.lock")
    for path in paths:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        stack.callback(os.close, fd)
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise Problem(f"模拟用户仍在使用，请先保存并退出 {source}") from exc
    for layer in optional_layers(source):
        profile.clean(source / layer)


def create(home, *, template=None, packages=None, private=None):
    if os.path.lexists(home):
        raise Problem(f"拒绝覆盖 {home}")
    if private and not packages:
        raise Problem("--private-from 需要同时提供 --packages")
    for src in (template, packages, private):
        if src and (src.resolve() == home or src.resolve() in home.parents):
            raise Problem(f"用户目录与来源重叠 {src}")
    with ExitStack() as stack:
        if template or private:
            lock_template(stack, template or private)
        if private and any(p.name != ".DS_Store" or not p.is_file() or p.is_symlink()
                           for layer in ("Settings", "Environments") + optional_layers(private)
                           for p in (private / layer).iterdir()):
            raise Problem("模板已有作品、设置或视图，请改用 clone 完整迁移")
        if packages:
            if (packages.parent / "root.json").exists():
                raise Problem("请使用独立离线 Packages，不能把已安装目录用作公共来源")
            names = {group.name for group in folders(packages)}
            if not names or PRIVATE & names:
                raise Problem(f"离线目录为空或含有私人资源 {sorted(PRIVATE & names)}")
        home.parent.mkdir(parents=True, exist_ok=True)
        tmp = stack.enter_context(tempfile.TemporaryDirectory(prefix=".studio-", dir=home.parent))
        stage = Path(tmp) / "user"
        stage.mkdir(mode=0o700)
        if template:
            for layer in ("Environments", "Packages", "Settings") + optional_layers(template):
                copy_tree(template / layer, stage / layer)
        if packages:
            copy_tree(packages, stage / "Packages")
        if private:
            for name in sorted(PRIVATE):
                copy_tree(private / "Packages" / name, stage / "Packages" / name)
        profile.new(stage)
        result = check(stage, initial=bool(packages))
        if packages and result["private"] != (sorted(PRIVATE) if private else []):
            raise Problem("私人资源与指定来源不符")
        publish(stage, home)
        return result


def run(home, source, command):
    layout(home)
    if command[:1] == ["--"]:
        command = command[1:]
    if not command:
        raise Problem("请在 run -- 后指定要启动的程序")
    env = dict(os.environ, CUTRANS_HOME=str(home))
    if source is not None:
        if source and not source.startswith(("http:", "https:", "hf:", "hf-mirror:", "ms:")):
            source = str(Path(source).expanduser().resolve())
        env["CUTRANS_SOURCE"] = source
    origin = "应用旁的插件仓库（如有）"
    if "CUTRANS_SOURCE" in env:
        origin = "--source" if source is not None else "CUTRANS_SOURCE"
    saved = home / "Settings/sources.json"
    if saved.exists():
        if saved.is_symlink() or not isinstance(json.loads(saved.read_bytes()), str):
            raise Problem(f"下载源设置无效 {saved}")
        origin = "Settings/sources.json（优先于 --source 和 CUTRANS_SOURCE）"
    elif home == DEFAULT and "CUTRANS_SOURCE" not in env:
        env["CUTRANS_SOURCE"] = str(DEFAULT_SOURCE)
        origin = str(DEFAULT_SOURCE)
    print(f"CUTRANS_HOME={home}，下载源取自 {origin}", file=sys.stderr, flush=True)
    os.execvpe(command[0], command, env)


def user_path(home):
    home = home.expanduser().absolute()
    if home.resolve() != home or home in (Path.home() / f"Library/Application Support/Cutrans-{profile.ABI}",
                                         Path.home() / f".local/share/cutrans{profile.ABI}"):
        raise Problem(f"请指定独立的模拟用户目录 {home}")
    if ROOT in home.parents and home.parent != DEFAULT.parent:
        scratch = os.getenv("CUTRANS_SCRATCH_DIR")
        if not scratch or Path(scratch).resolve() not in home.parents:
            raise Problem("仓库内的模拟用户请放在 dev/users/名称，临时测试用托管任务目录")
    if any((p / "root.json").exists() for p in home.parents):
        raise Problem(f"用户根不能嵌套 {home}")
    return home


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--home", type=Path, default=DEFAULT)
    commands = parser.add_subparsers(dest="operation", required=True)
    init = commands.add_parser("init")
    init.add_argument("--packages", type=Path)
    init.add_argument("--private-from", type=Path)
    commands.add_parser("clone").add_argument("template", type=Path)
    commands.add_parser("check")
    launch = commands.add_parser("run")
    launch.add_argument("--source")
    launch.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    try:
        home = args.home.expanduser().absolute() if args.operation == "check" else user_path(args.home)
        if args.operation == "run":
            run(home, args.source, args.command)
        elif args.operation == "check":
            result = check(home)
        elif args.operation == "clone":
            result = create(home, template=args.template)
        else:
            result = create(home, packages=args.packages, private=args.private_from)
        print(json.dumps(dict(home=str(home), **result), ensure_ascii=False))
    except (OSError, Problem, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
