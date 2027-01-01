#!/usr/bin/env python3
"""Make a multi-target CTI collection. Extract one installable dependency closure."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

if __package__:
    from . import pack
else:
    import pack

portable = pack.portable


FORMAT = "cutrans.bundle/1"
PLATFORMS = tuple(t for t in pack.TARGETS if t not in ("native", "portable64"))
SHARED = {"portable64", "declaration"}
# LLVM 22 places its version and triple together in the module string table.
# This is only a candidate. Require the LLVM reader to confirm the exact triple.
TRIPLES = re.compile(rb"22\.1\.8((?:aarch64|arm64)-apple-macosx[\d.]+(?:-unknown)?"
                     rb"|(?:x86_64|aarch64)-unknown-linux[\d.]*-gnu[\d.]*"
                     rb"|x86_64-unknown-windows-msvc[\d.]*|riscv64-unknown-none)")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def identify(code):
    if not code:
        return "declaration"
    matches = set(TRIPLES.findall(code))
    if len(matches) != 1:
        raise ValueError("缺少唯一的 LLVM 22.1.8 目标")
    triple = matches.pop().decode()
    result = subprocess.run([pack.ZIG, "-cc1", "-triple", triple, "-Werror=override-module",
                             "-emit-llvm", "-x", "ir", "-", "-o", "-"], input=code, capture_output=True)
    if result.returncode:
        raise ValueError("LLVM 无法核对目标 " + result.stderr.decode(errors="replace")[:240])
    ir = result.stdout.decode()
    if triple == portable.TRIPLE:
        flags = re.findall(r"^!llvm.module.flags = !\{!(\d+)\}$", ir, re.MULTILINE)
        if (len(flags) != 1 or f"!{flags[0]} = {portable.FLAG}" not in ir.splitlines()
                or f'target datalayout = "{portable.LAYOUT}"' not in ir.splitlines()):
            raise ValueError("portable64 模块标志或布局不符")
        return "portable64"
    if '!"cutrans.portable64"' in ir:
        raise ValueError("平台位码不能携带 portable64 标志")
    if "-apple-" in triple:
        return "aarch64-macos"
    if "-windows-" in triple:
        return "x86_64-windows-msvc"
    return triple.split("-")[0] + "-linux-gnu"


def inspect(data):
    archive = json.loads(data, object_pairs_hook=pack.unique_object)
    if (not isinstance(archive, dict) or archive.keys() != {"manifest", "bitcode", "sha256"}
            or not all(isinstance(value, str) for value in archive.values())):
        raise ValueError("CTI 结构无效")
    raw = archive["manifest"]
    code = base64.b64decode(archive["bitcode"], validate=True)
    if digest(raw.encode() + b"\0" + code) != archive["sha256"]:
        raise ValueError("CTI 内容摘要不符")
    manifest = json.loads(raw, object_pairs_hook=pack.unique_object)
    if not isinstance(manifest, dict) or type(manifest.get("abi")) is not int or manifest["abi"] != 46:
        raise ValueError("需要 ABI 46")
    name = manifest.get("name")
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{0,179}", name):
        raise ValueError("包名不合法")
    if manifest.get("exports"):
        raise ValueError(f"{name} 需要配套附件，不能只分发 CTI")
    target = identify(code)
    if target in SHARED and any(manifest.get(key) for key in ("schema", "player", "editors", "services", "actions")):
        raise ValueError(f"{name} 的宿主入口需要平台位码")
    if target == "portable64" and (manifest.get("link") or manifest.get("frameworks")):
        raise ValueError(f"{name} 的公共计算库不能含有 link 或 frameworks")
    return name, target, dict(manifest=manifest, code=bool(code))


def confirm(inputs, target):
    missing = pack.validate_manifests(inputs)
    if missing:
        entry = missing[0]
        raise ValueError(f"{target} · {entry['package']} 缺少 {entry['dependency']}")


def create(output, sources):
    if output.exists():
        raise ValueError(f"{output} 已存在")
    packages, inputs = {}, {}
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        root = Path(temp)
        (root / "objects").mkdir()
        targets = set()
        for source in sources:
            data = source.read_bytes()
            try:
                name, target, item = inspect(data)
            except ValueError as exc:
                raise ValueError(f"{source} · {exc}") from exc
            versions = packages.setdefault(name, {})
            sha = digest(data)
            if versions.get(target) == sha:
                continue
            if target in versions or (versions and (target in SHARED or versions.keys() & SHARED)):
                raise ValueError(f"{name} · {target} 与同名包冲突")
            versions[target] = sha
            inputs[sha] = item
            if target in PLATFORMS:
                targets.add(target)
            (root / "objects" / (sha + ".cti")).write_bytes(data)
        # Validate actual platform views separately, never combine unrelated
        # implementations of the same package in the SDK's declaration graph.
        for target in sorted(targets or {"portable64"}):
            confirm([inputs[sha] for variants in packages.values() for key, sha in variants.items()
                     if key == target or key in SHARED], target)
        index = dict(format=FORMAT, abi=46, packages=packages)
        (root / "index.json").write_bytes(pack.encode(index) + b"\n")
        root.rename(output)
    return dict(packages=len(packages), objects=len(inputs), targets=sorted(targets))


def extract(root, output, target, names):
    if output.exists():
        raise ValueError(f"{output} 已存在")
    if target not in PLATFORMS:
        raise ValueError(f"未知目标 {target}")
    index = json.loads((root / "index.json").read_bytes(), object_pairs_hook=pack.unique_object)
    if (not isinstance(index, dict) or index.keys() != {"format", "abi", "packages"}
            or index["format"] != FORMAT or type(index["abi"]) is not int or index["abi"] != 46
            or not isinstance(index["packages"], dict)):
        raise ValueError("分发目录格式错误")
    ordered, visiting = {}, set()
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        def visit(name):
            if name in ordered:
                return
            if name in visiting:
                raise ValueError(f"{name} 形成依赖环")
            visiting.add(name)
            variants = index["packages"].get(name, {})
            if not isinstance(variants, dict) or variants.keys() - SHARED - set(PLATFORMS):
                raise ValueError(f"{name} 目标列表无效")
            candidates = variants.keys() & (SHARED | {target})
            if not candidates:
                raise ValueError(f"{name} 缺少 {target} 实现")
            if len(candidates) != 1 or (variants.keys() & SHARED and len(variants) != 1):
                raise ValueError(f"{name} · {target} 存在冲突")
            kind = candidates.pop()
            sha = variants[kind]
            if not isinstance(sha, str) or not re.fullmatch("[0-9a-f]{64}", sha):
                raise ValueError(f"{name} 对象摘要无效")
            try:
                source = root / "objects" / (sha + ".cti")
                if source.is_symlink() or not source.is_file():
                    raise ValueError(f"缺少普通内容文件 {sha}")
                data = source.read_bytes()
                if digest(data) != sha:
                    raise ValueError(f"内容文件 {sha} 摘要不符")
                actual, actual_kind, item = inspect(data)
                if (actual, actual_kind) != (name, kind):
                    raise ValueError(f"内容与索引不一致，读到 {actual} · {actual_kind}")
            except (OSError, ValueError) as exc:
                raise ValueError(f"{name} · {kind} · {exc}") from exc
            # Read dependencies from the CTI itself. No duplicated edge list in the index.
            manifest = item["manifest"]
            for key in ("requires", "link"):
                deps = manifest.get(key, [])
                if not isinstance(deps, list) or any(not isinstance(dep, str) for dep in deps):
                    raise ValueError(f"{name} · {key} 需要包名列表")
                for dep in deps:
                    visit(dep)
            visiting.remove(name)
            dest = Path(temp) / (name + ".cti")
            with dest.open("xb") as stream:
                stream.write(data)
            ordered[name] = item

        for name in names:
            visit(name)
        confirm(list(ordered.values()), target)
        Path(temp).rename(output)
    return [str(output / (name + ".cti")) for name in ordered]


def main():
    parser = argparse.ArgumentParser(description="建立多目标 CTI 目录，按需提取安装包和依赖")
    modes = parser.add_subparsers(dest="mode", required=True)
    make = modes.add_parser("create", help="从多个 CTI 自动识别目标并构建目录")
    make.add_argument("output", type=Path)
    make.add_argument("sources", nargs="+", type=Path)
    select = modes.add_parser("extract", help="只提取一个目标下的指定包及其依赖，依赖在前")
    select.add_argument("bundle", type=Path)
    select.add_argument("output", type=Path)
    select.add_argument("--target", choices=PLATFORMS, required=True)
    select.add_argument("names", nargs="+")
    args = parser.parse_args()
    try:
        if args.mode == "create":
            result = create(args.output, args.sources)
        else:
            result = extract(args.bundle, args.output, args.target, args.names)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
