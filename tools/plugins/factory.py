#!/usr/bin/env python3
"""Build the macOS factory plugins from an independent public SDK and business sources."""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
ABI = 49
TARGET = "aarch64-macos"
PUBLIC = ("abi", "name", "title", "description", "projection", "schema", "formats", "viewTypes",
          "actions", "implements", "services", "uses")
PUBLIC_TYPES = ("schema", "formats", "viewTypes", "implements", "services", "uses")
FACTORY_COUNT = 123  # Release inventory check. Service discovery follows the manifests.
# Package name → source under plugins/native. Attachments are staged under the package name.
NATIVE_PACKAGES = {"ct.mlx": "ct.mlx", "ct.speech.asr": "ct.speech/qwen.cpp",
                   "ct.speech.gsv5": "ct.speech/voice"}
# Publisher choices live in the catalogue only. The same CTI works with
# another catalogue or a provider installed by the author.
INSTALL_WITH = {"ct.gui": {"schema": "ct.ui.schema", "canvas": "ct.ui.canvas"}}


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def unique(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, f"重复的 JSON 键 {key}")
        result[key] = value
    return result


def read(path):
    try:
        return json.loads(path.read_bytes(), object_pairs_hook=unique)
    except ValueError as exc:
        raise ValueError(f"{path} · {exc}") from exc


def encoded(value):
    return (json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode()


def tree(root):
    """File names and digests shared by source staging and verification."""
    require(root.is_dir() and not root.is_symlink(), f"需要独立的构建输入目录 {root}")
    files = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if path.name == ".DS_Store" or "__pycache__" in relative.parts or path.suffix == ".pyc":
            continue
        require(not path.is_symlink(), f"构建输入不能依赖链接 {path}")
        if not path.is_dir():
            require(path.is_file(), f"需要独立的构建输入文件 {path}")
            files[relative.as_posix()] = sha(path.read_bytes())
    return files


def snapshot(sdk, plugins):
    roots = {"sdk": sdk, "plugins/src": plugins / "src"}
    if (plugins / "shared").exists():
        roots["plugins/shared"] = plugins / "shared"
    return {label + "/" + path: digest for label, root in roots.items() for path, digest in tree(root).items()}


def stage(sdk, plugins, sources, work):
    """Copy exactly the recorded inputs. No checkout, dist or installed packages."""
    for path, digest in sources.items():
        label, relative = path.split("/", 1)
        source = (sdk if label == "sdk" else plugins) / relative
        dest = work / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, dest)
        require(sha(dest.read_bytes()) == digest, f"复制期间输入发生变化 {source}")
    return work / "sdk", work / "plugins"


def discover(sdk, plugins, services_only=False, *, names=None):
    """Follow requires strictly within src. SDK example dependencies are never factory inputs."""
    src = plugins / "src"
    require(src.is_dir() and not src.is_symlink(), f"找不到插件源码目录 {src}")
    ordered, active = {}, []

    def visit(name):
        require(isinstance(name, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9._-]{0,179}", name),
                f"{active[-1] if active else src} 的包名不正确 {name!r}")
        require(name not in active, "循环依赖 " + " → ".join([*active, name]))
        if name in ordered:
            return
        directory = src / name
        path = directory / "plugin.json"
        require(path.is_file() and not path.is_symlink() and not directory.is_symlink(),
                f"{active[-1] if active else src} 缺少包 {name} · {path}")
        spec = read(path)
        require(isinstance(spec, dict) and spec.get("name") == name, f"{path} 的包名须与目录名 {name} 一致")
        require(type(spec.get("abi")) is int and spec["abi"] == ABI, f"{name} 必须使用整数 ABI {ABI}")
        for key in ("requires", "link"):
            require(isinstance(spec.get(key, []), list), f"{name} 的 {key} 须为数组")
        active.append(name)
        for dep in spec.get("requires", []):
            visit(dep)
        for dep in spec.get("link", []):
            require(dep in spec.get("requires", []), f"{name} 未声明对 {dep} 的直接依赖")
            folder, other = ordered[dep]
            require(not any(other.get(k) for k in ("projection", "editors", "player", "actions"))
                    and any((folder / unit).is_file() for unit in ("plugin.c", "plugin.zig", "plugin.m")),
                    f"{name} 的 link 目标 {dep} 需要是函数库")
        active.pop()
        ordered[name] = (directory, spec)

    if names is None:
        names = [path.parent.name for path in src.glob("*/plugin.json")]
    for name in sorted(names):
        if not services_only or read(src / name / "plugin.json").get("services"):
            visit(name)
    require(ordered, f"{src} 没有提供服务的包" if services_only else f"{src} 没有插件包")
    return ordered


def target_for(directory):
    config = directory / "build.json"
    if config.is_file() and read(config).get("target") == "portable64":
        return "portable64"
    return TARGET


def compiler_environment():
    # llvm-link is only used by the developer for packages with an OS adapter.
    env = os.environ.copy()
    linker = ROOT / "vendor/native/llvm22/bin/llvm-link"
    if linker.is_file() and not env.get("CUTRANS_LLVM_LINK"):
        env["CUTRANS_LLVM_LINK"] = str(linker)
        zstd = Path("/opt/homebrew/opt/zstd/lib")
        if zstd.is_dir():
            env.setdefault("DYLD_LIBRARY_PATH", str(zstd))
    return env


def inspect(path, spec, target):
    archive = read(path)
    name = spec["name"]
    require(set(archive) == {"manifest", "bitcode", "sha256"}, f"{name} 包结构无效")
    text = archive["manifest"]
    packaged = json.loads(text, object_pairs_hook=unique)
    require(packaged == spec and type(packaged.get("abi")) is int and packaged["abi"] == ABI, f"{name} 清单不一致")
    bitcode = base64.b64decode(archive["bitcode"], validate=True)
    require(sha(text.encode() + b"\0" + bitcode) == archive["sha256"], f"{name} 包内摘要不一致")
    if target == "portable64":
        require(b"riscv64-unknown-none" in bitcode and b"cutrans.portable64" in bitcode,
                f"{name} 缺少 portable64 标记")
    elif bitcode:
        require(re.search(rb"(aarch64|arm64)-apple-macosx", bitcode), f"{name} 目标平台有误")
    return {
        "sha256": sha(path.read_bytes()), "title": spec["title"], "requires": spec.get("requires", []),
        "projection": spec.get("projection"), "llvmBytes": len(bitcode),
        "target": target if bitcode else "any",
        "services": spec.get("services", []), "uses": spec.get("uses", []),
        "installWith": INSTALL_WITH.get(name, {}),
        "editors": {key: editor["target"] for key, editor in spec.get("editors", {}).items()},
    }


def dependencies(packages):
    closure = {}
    for name, (_, spec) in packages.items():
        closure[name] = set(spec.get("requires", []))
        for dependency in spec.get("requires", []):
            closure[name].update(closure[dependency])

    return closure


def compile_packages(sdk, packages, out, names):
    closure = dependencies(packages)
    env = compiler_environment()

    def pack(name):
        # Give the public compiler the complete set of declared inputs so
        # editor targets, formats and linked libraries are checked together.
        libraries = [arg for dep in packages if dep in closure[name] for arg in ("--lib", packages[dep][0])]
        try:
            subprocess.run([sys.executable, "-B", sdk / "pack.py", packages[name][0], out / (name + ".cti"),
                            "--target", target_for(packages[name][0]), *libraries],
                           cwd=sdk.parent, check=True, env=env, stdout=subprocess.DEVNULL)
        except subprocess.CalledProcessError as exc:
            raise ValueError(f"{name} 打包失败") from exc

    # Every package is compiled from sources alone, never from another
    # package, so the order does not matter.
    out.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(6) as pool:
        list(pool.map(pack, names))


def process(sdk, plugins, out, check, services_only=False):
    packages = discover(sdk, plugins, services_only)
    sources = snapshot(sdk, plugins)
    index, files = {}, {"sources.json": encoded(sources)}
    if not check:
        compile_packages(sdk, packages, out, packages)
    for name, (directory, spec) in packages.items():
        path = out / (name + ".cti")
        index[name] = inspect(path, spec, target_for(directory))
        has_code = any((directory / unit).is_file() for unit in ("plugin.c", "plugin.zig", "plugin.m"))
        require(bool(index[name]["llvmBytes"]) == has_code, f"{name} 位码与源码不符")
        require(not has_code or (directory / "plugin.zig").is_file(), f"{name} 出厂包需要 Zig 主入口")
        for service, provider in index[name]["installWith"].items():
            require(service in index[name]["uses"] and provider in packages
                    and service in packages[provider][1].get("services", []),
                    f"{name} 缺少对应的推荐实现 {service} → {provider}")
        if any(k in spec for k in PUBLIC_TYPES):
            public = {k: spec[k] for k in PUBLIC if k in spec}
            files[f"Schemas/{name}/plugin.json"] = encoded(public)
    files["index.json"] = encoded(index)
    for relative, data in files.items():
        path = out / relative
        if check:
            require(path.read_bytes() == data, f"发布文件与输入不符 {relative}")
        else:
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(data)
    found = {str(path.relative_to(out)) for path in out.rglob("*") if path.is_file()}
    expected = {*files, *(name + ".cti" for name in packages)}
    require(found == expected, f"发布文件差异 {sorted(found ^ expected)}")
    return index


def install_services(host, home, folder, *, env=None, services=None):
    """Use the public SDK installer. Packaging with --sdk is independent of the checkout."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("cutrans_client", ROOT / "sdk" / "client.py")
    sdk = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sdk)
    return sdk.install_services(host, home, folder, env=env, services=services)


def main():
    parser = argparse.ArgumentParser(description=f"用独立 SDK 构建或核对 ABI {ABI} 的 macOS 出厂包")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--sdk", type=Path, help="公开 SDK 目录")
    mode.add_argument("--install-services", type=Path, metavar="HOST", help="通过原生 run 安装已打包的服务")
    parser.add_argument("--home", type=Path, help="指定安装目标 CUTRANS_HOME")
    parser.add_argument("--only", action="append", help="只安装指定服务及依赖，可重复")
    parser.add_argument("--services", action="store_true", help="只构建独立服务及依赖")
    parser.add_argument("--plugins", type=Path, help="插件工作区，使用其中的 src 和 shared")
    parser.add_argument("--out", type=Path, required=True, help="输出 Plugins 目录，首次构建须为空")
    parser.add_argument("--check", action="store_true", help="只核对已打包的文件、清单、依赖和源码摘要")
    args = parser.parse_args()
    try:
        if args.install_services:
            if not args.home or args.services or args.check or args.plugins:
                parser.error("--install-services 需要 --home，不接受 --services、--plugins 或 --check")
            installed = install_services(args.install_services, args.home, args.out, services=args.only)
            print("已安装并核对", *installed)
            return
        if args.home or args.only:
            parser.error("--home 和 --only 用于 --install-services")
        default_source = ROOT / "plugins"
        sdk, plugins, out = (p.resolve() for p in (args.sdk, args.plugins or default_source, args.out))
        if not args.check:
            require(not out.exists() or (out.is_dir() and not any(out.iterdir())), f"拒绝覆盖非空目录 {out}")
            before = snapshot(sdk, plugins)
            with tempfile.TemporaryDirectory(dir=os.getenv("CUTRANS_SCRATCH_DIR")) as folder:
                work = Path(folder).resolve()
                for root in (sdk, plugins):
                    require(root not in work.parents and root not in out.parents and root != out,
                            f"临时目录和发布目录必须在源码外 {root}")
                staged_sdk, staged_plugins = stage(sdk, plugins, before, work / "inputs")
                staged = work / "Plugins"
                process(staged_sdk, staged_plugins, staged, False, args.services)
                require(before == snapshot(sdk, plugins), "构建期间输入发生变化")
                process(sdk, plugins, staged, True, args.services)
                out.parent.mkdir(parents=True, exist_ok=True)
                shutil.copytree(staged, out, dirs_exist_ok=True)
        index = process(sdk, plugins, out, True, args.services)
    except (ValueError, LookupError, TypeError, OSError, subprocess.TimeoutExpired) as exc:
        parser.error(str(exc))
    print(f"{out} · {len(index)} 个出厂包，{sum(bool(x['llvmBytes']) for x in index.values())} 个含位码，"
          f"{sum(x['projection'] is not None for x in index.values())} 个合成，"
          f"索引 SHA-256 {sha((out / 'index.json').read_bytes())}")


if __name__ == "__main__":
    main()
