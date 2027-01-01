#!/usr/bin/env python3
"""Pack one ABI 49 plugin for one target with Zig and its bundled LLVM."""

import argparse
import base64
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile


SDK = Path(__file__).resolve().parent
API = SDK / "api"
TARGETS = ("aarch64-macos", "aarch64-linux-gnu", "x86_64-linux-gnu", "x86_64-windows-msvc",
           "portable64", "native")
ZIG = os.getenv("ZIG", "zig")
if os.path.dirname(ZIG):
    ZIG = str(Path(ZIG).resolve())
ENTRY_ARITY = {"ct_render": 2, "ct_service": 2, "ct_play": 2, "ct_draw": 3, "ct_interact": 5,
               "ct_action": 4, "ct_validate": 2, "ct_locate": 2}
UNITS = ("plugin.zig", "plugin.c", "plugin.m")


def _tool(name):
    # An author can load several SDKs by file path in the same Python process.
    # Never resolve a generic "tools" package from the caller or a different SDK.
    spec = importlib.util.spec_from_file_location(name, SDK / "tools" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


portable = _tool("portable")
native_bridge = _tool("native_bridge")


def native():
    arch = platform.machine().lower()
    arch = {"arm64": "aarch64", "amd64": "x86_64"}.get(arch, arch)
    system = {"Darwin": "macos", "Linux": "linux-gnu", "Windows": "windows-msvc"}.get(platform.system())
    return f"{arch}-{system}"


def check_tools(tmp):
    # Zig 0.17.1 may open a.o for writing even for --version. The version
    # probe must never run in either the caller's or the author's directory.
    version = subprocess.check_output([ZIG, "version"], cwd=tmp, text=True).strip()
    if version != "0.17.1":
        raise ValueError(f"需要 Zig 0.17.1，实际为 {version}")
    clang = subprocess.check_output([ZIG, "cc", "--version"], cwd=tmp, text=True).splitlines()[0]
    if not re.search(r"\bclang version 22\.1\.8\b", clang):
        raise ValueError(f"需要 Zig 内置 LLVM 22.1.8，实际为 {clang}")


def macos_sdk():
    """Only C/Objective-C framework users need platform headers outside Zig."""
    path = os.getenv("SDKROOT")
    if not path:
        try:
            path = subprocess.check_output(["/usr/bin/xcrun", "--sdk", "macosx", "--show-sdk-path"],
                                           text=True).strip()
        except (OSError, subprocess.CalledProcessError) as exc:
            raise ValueError("需要 macOS SDK，请用 SDKROOT 指向它的目录") from exc
    root = Path(path).resolve()
    if not (root / "System/Library/Frameworks").is_dir() or not (root / "usr/include").is_dir():
        raise ValueError(f"找不到 macOS SDK 头文件，检查 SDKROOT {root}")
    return root


def windows_headers(tmp):
    """Use the Win64 C headers shipped with the pinned compiler on all hosts."""
    env = subprocess.check_output([ZIG, "env"], text=True, cwd=tmp)
    match = re.search(r'^    \.lib_dir = (".*"),$', env, re.MULTILINE)
    if not match:
        raise ValueError("无法从 zig env 获取 Zig 的 lib_dir")
    root = Path(json.loads(match[1])) / "libc/include/any-windows-any"
    if not (root / "string.h").is_file():
        raise ValueError(f"找不到 Zig 的 Win64 C 头文件 {root}")
    return root


def exports(ir):
    """Make Zig's public aliases visible to LLVM function enumeration.

    Zig emits an alias to a private function. LLVM may fold identical
    implementations into one, so publish a definition for each public name.
    """
    public = {}
    aliases = re.compile(r'^@(?:[\w.$-]+|"[^"]+") = alias .*\n', re.MULTILINE)
    for line in aliases.findall(ir):
        match = re.fullmatch(r"@([\w.$-]+) = alias (.+ \(.*\)), ptr (@[\w.$-]+)\n", line)
        if not match:
            raise ValueError(f"仅支持带 C 标识符的函数导出，无法处理 {line.strip()}")
        name, signature, implementation = match.groups()
        if name in ENTRY_ARITY:
            expected = "ptr (" + ", ".join(["ptr"] * ENTRY_ARITY[name]) + ")"
            if signature != expected:
                raise ValueError(f"{name} 应为 {expected}，实际为 {signature}")
        public.setdefault(implementation, []).append("@" + name)

    promoted = set()

    def publish(body):
        implementation = body[1]
        if implementation not in public:
            return body[0]
        promoted.add(implementation)
        definition = body[0].replace("define private ", "define ", 1)
        return "\n\n".join(definition.replace(implementation + "(", name + "(", 1)
                           for name in public[implementation])

    ir = aliases.sub("", ir)
    ir = re.sub(r'^define private .+? (@[\w.$-]+)\([\s\S]*?^}', publish, ir, flags=re.MULTILINE)
    if promoted != public.keys():
        raise ValueError("导出别名缺少私有函数定义 " + ", ".join(sorted(public.keys() - promoted)))
    # Redirect references to the original body without editing strings or comments.
    return re.sub(r'"[^"]*"|;.*|@[\w.$-]+', lambda m: public[m[0]][0] if m[0] in public else m[0], ir)


def build_options(directory, target):
    """Author-only build settings, absent from both the archive and its dependency graph."""
    path = directory / "build.json"
    config = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_object) if path.exists() else {}
    if not isinstance(config, dict) or config.keys() - {"target", "modules", "bridge", "appleOnlyFrameworks"}:
        raise ValueError(f"{path} 仅支持 target、modules、bridge、appleOnlyFrameworks")
    if not isinstance(config.get("appleOnlyFrameworks", False), bool):
        raise ValueError(f"{path} 的 appleOnlyFrameworks 需为布尔值")
    if config.get("target", "native") not in ("native", "portable64"):
        raise ValueError(f"{path} 的 target 需为 native 或 portable64")
    if target is None or target == "native":
        target = config.get("target", "native")
        if target == "native":
            target = native()
    if target not in TARGETS:
        raise ValueError("请用 --target 选择 " + "、".join(TARGETS))
    modules = config.get("modules", {})
    if not isinstance(modules, dict):
        raise ValueError(f"{path} 的 modules 需为模块名到 .zig 相对路径的映射")
    for name, source in modules.items():
        if (not re.fullmatch(r"[a-zA-Z_]\w*", name, re.ASCII)
                or name in {"root", "std", "builtin", "cutrans", "cutrans_abi"}):
            raise ValueError(f"{path} 的模块名 {name} 无效或已占用")
        if (not isinstance(source, str) or not source.endswith(".zig") or Path(source).is_absolute()
                or not (directory / source).is_file()):
            raise ValueError(f"{path} 的 modules.{name} 应指向已有的 .zig 文件，使用相对路径")
    if "bridge" in config:
        source = config["bridge"]
        if (not isinstance(source, str) or not source.endswith((".m", ".c")) or Path(source).is_absolute()
                or not (directory / source).is_file() or target == "portable64"):
            raise ValueError(f"{path} 的 bridge 仅支持普通平台包中的 .m 或 .c 文件，请使用相对路径")
    return target, config


def zig_ir(directory, target, tmp, modules):
    portable_target = target == "portable64"
    if portable_target:
        flags = ["-target", portable.FRONTEND, "-mcpu", "baseline"]
        sdk_deps = []
        sdk_args = []
    else:
        flags = ["-target", target, "-fPIC", "-lc"]
        bindings = tmp / "bindings.zig"
        with bindings.open("wb") as stream:
            # Timeline.h includes Canvas.h and Cutrans.h. One translation gives
            # Zig authors a single CT type for every drawing and host callback.
            # Zig 0.17.1's MSVC translator can pick up the build machine's
            # libc (macOS sys/cdefs.h even removes 'const'). Read the fixed
            # Win64 C declarations with Zig's bundled MinGW headers instead.
            # The Zig compiler itself still targets Windows MSVC.
            headers = "x86_64-windows-gnu" if target == "x86_64-windows-msvc" else target
            subprocess.run([ZIG, "translate-c", "--cache-dir", tmp / "translate",
                            "-lc", "-target", headers, API / "Timeline.h"],
                           stdout=stream, check=True)
        sdk_deps = ["--dep", "cutrans"]
        sdk_args = ["--dep", "cutrans_abi", f"-Mcutrans={API / 'Cutrans.zig'}",
                    f"-Mcutrans_abi={bindings}"]
    deps = [arg for name in sorted(modules) for arg in ("--dep", name)]
    shared = [arg for name, path in sorted(modules.items()) for arg in (*sdk_deps, f"-M{name}={path}")]
    ir = tmp / "plugin.ll"
    subprocess.run([
        ZIG, "build-obj", *flags, "-O", "ReleaseFast", "-fstrip",
        "-fllvm", "-fno-emit-bin", f"-femit-llvm-ir={ir}",
        *sdk_deps, *deps, "-Mroot=plugin.zig", *shared, *sdk_args,
    ], cwd=directory, check=True)
    body = exports(ir.read_text(encoding="utf-8"))
    if portable_target:
        source = portable.checked_source(directory / "plugin.zig", modules)
        return portable.normalize(body, portable.signatures(source, ENTRY_ARITY))
    return body


def required_entries(manifest):
    entries = set()
    for key, entry in (("projection", "ct_render"), ("actions", "ct_action"),
                       ("player", "ct_play"), ("editors", "ct_draw"),
                       ("services", "ct_service")):
        if manifest.get(key):
            entries.add(entry)
    def needs_locator(field):
        if field.get("type") == "ref":
            return field.get("locate") == "custom"
        if field.get("type") == "array":
            return needs_locator(field["items"])
        return any(needs_locator(v) for v in field.get("fields", {}).values())
    if needs_locator(manifest.get("schema", {})):
        entries.add("ct_locate")
    editors = manifest.get("editors", {})
    if any(editor.get("pointer") for editor in editors.values()):
        entries.add("ct_interact")
    return entries


def capability_entries(manifest, libraries, *, complete):
    """An implementation imports the entry name from the contract's manifest."""
    pending = set(manifest.get("implements", {}))
    if not pending:
        return set()
    entries = set()
    for package in (manifest, *libraries):
        for fmt, spec in package.get("formats", {}).items():
            if fmt in pending:
                entries.add(spec["entry"])
                pending.remove(fmt)
    if complete and pending:
        raise ValueError(f"{manifest['name']} · implements.{min(pending)} 缺少格式声明，请用 --lib 提供格式包")
    return entries


def functions(ir):
    """Report C exports and the signature shared by selectable implementations.

    LLVM pointer attributes can include parenthesized alignment/size data.
    Retain the full argument list instead of stopping at the first such ')'.
    """
    exports = {}
    header = r"^define ([^@\n]+)@([A-Za-z_]\w*)\(((?:[^()\n]|\([^()\n]*\))*)\)"
    for prefix, name, args in re.findall(header, ir, re.MULTILINE | re.ASCII):
        if re.search(r"\b(internal|private|hidden|protected|available_externally)\b", prefix):
            continue
        # captures(ret: address, provenance) contains a non-separating comma.
        params = re.sub(r"\([^()]*\)", "", args).split(",")
        exports[name] = (prefix.rstrip().endswith("ptr") and len(params) == 3
                         and all(re.match(r"\s*ptr\b", param) for param in params)
                         and not re.search(r"\b(\w+cc|cc)\b", prefix.replace("ccc ", ""))
                         and not re.search(r"\b(byval|sret|inalloca|byref|addrspace)\b", args))
    return exports


def check_capability_entries(name, entries, symbols):
    for entry in sorted(entries):
        if entry not in symbols:
            raise ValueError(f"{name} · implements · MissingSymbol · 缺少入口 {entry}")
        if not symbols[entry]:
            raise ValueError(f"{name} · implements · InvalidCapabilitySignature · "
                             f"{entry} 应为 CTV {entry}(CT *, CTV, CTV)")


def llvm_path(path):
    """LLVM quotes non-ASCII filename bytes with hexadecimal escapes."""
    return "".join(chr(b) if 32 <= b < 127 and b not in (34, 92) else f"\\{b:02X}"
                   for b in os.fsencode(path))


def check_paths(ir, directory, tmp):
    # The bitstream packs string bytes, so inspect the actual IR before assembly.
    for path in (directory, SDK, tmp, Path.home()):
        if path != path.parent and llvm_path(path) in ir:
            raise ValueError("位码含作者或构建目录绝对路径，请检查源码中的路径常量")


def c_ir(directory, unit, target, tmp, frameworks, *, bridge=False):
    source = tmp / ("bridge.ll" if bridge else "plugin.ll")
    objc = Path(unit).suffix == ".m"
    flags = ["-fobjc-arc", "-fobjc-arc-exceptions", "-fblocks"] if objc else ["-std=c11"]
    if target == "x86_64-windows-msvc":
        flags.extend(["-nostdlib", "-isystem", windows_headers(tmp)])
    if frameworks or objc:
        root = macos_sdk()
        flags.extend(["-isysroot", root, "-isystem", root / "usr/include",
                      "-iframework", root / "System/Library/Frameworks",
                      f"-ffile-prefix-map={root}=macos"])
    if not bridge:
        # An absolute -include shifts Clang inline assembly !srcloc offsets.
        # Check the only place that can shadow the stable include name.
        local = directory / "Cutrans.h"
        if local.exists() and local.read_bytes() != (API / "Cutrans.h").read_bytes():
            raise ValueError(f"{local} 遮挡了当前 SDK 的 Cutrans.h，请移除或更名")
        flags.extend(["-include", "Cutrans.h"])
    subprocess.run([
        ZIG, "cc", "-target", target, *flags, "-Wall",
        "-Werror=implicit-function-declaration", "-O2", "-g0", "-fPIC", "-fno-modules",
        "-I", API, f"-ffile-prefix-map={SDK}=sdk",
        f"-ffile-prefix-map={directory}=.", "-Wno-unused-command-line-argument",
        "-emit-llvm", "-S", unit, "-o", source,
    ], cwd=directory, check=True)
    ir = source.read_text(encoding="utf-8")
    check_paths(ir, directory, tmp)
    return ir


def compile_unit(directory, unit, target, tmp, required, frameworks, modules, name, capabilities):
    out = tmp / "plugin.bc"
    if unit == "plugin.zig":
        ir = zig_ir(directory, target, tmp, modules)
        check_paths(ir, directory, tmp)
    else:
        ir = c_ir(directory, unit, target, tmp, frameworks)
    # Zig keeps quad arithmetic in a runtime library that a package cannot
    # carry. The usual source is parsing numbers through std.json.
    if re.search(r"\bfp128\b", ir):
        raise ValueError("用到了 f128，安装时会缺少系统函数。通常来自 std.json 解析数字，请改用 Scanner 加 parseInt")
    defined = set(re.findall(r"^define .*?@(ct_\w+)\(", ir, re.MULTILINE))
    if required - defined:
        raise ValueError("缺少清单声明的入口 " + ", ".join(sorted(required - defined)))
    if capabilities:
        check_capability_entries(name, capabilities, functions(ir))
    triple = re.search(r'^target triple = "([^"]+)"$', ir, re.MULTILINE)
    if not triple:
        raise ValueError("LLVM 模块没有目标平台")
    subprocess.run([ZIG, "-cc1", "-triple", triple[1], "-emit-llvm-bc", "-x", "ir",
                    "-", "-o", out], input=ir.encode(), check=True)
    return out.read_bytes()


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"重复的 JSON 键 {key}")
        result[key] = value
    return result


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


# LLVM 22 places its version and triple together in the module string table.
# This is only a candidate. Require the LLVM reader to confirm the exact triple.
TRIPLES = re.compile(rb"22\.1\.8((?:aarch64|arm64)-apple-macosx[\d.]+(?:-unknown)?"
                     rb"|(?:x86_64|aarch64)-unknown-linux[\d.]*-gnu[\d.]*"
                     rb"|x86_64-unknown-windows-msvc[\d.]*|riscv64-unknown-none)")


def identify(code, *, symbols=None):
    if not code:
        return "declaration"
    matches = set(TRIPLES.findall(code))
    if len(matches) != 1:
        raise ValueError("缺少唯一的 LLVM 22.1.8 目标")
    triple = matches.pop().decode()
    with tempfile.TemporaryDirectory(dir=os.getenv("CUTRANS_SCRATCH_DIR")) as temp:
        result = subprocess.run([ZIG, "-cc1", "-triple", triple, "-Werror=override-module",
                                 "-emit-llvm", "-x", "ir", "-", "-o", "-"],
                                cwd=temp, input=code, capture_output=True)
    if result.returncode:
        raise ValueError("LLVM 无法核对目标 " + result.stderr.decode(errors="replace")[:240])
    ir = result.stdout.decode()
    if symbols is not None:
        symbols.update(functions(ir))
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


def inspect_archive(data):
    """Validate CTI bytes once for both --lib and multi-target collections."""
    archive = json.loads(data, object_pairs_hook=unique_object)
    if (not isinstance(archive, dict) or archive.keys() != {"manifest", "bitcode", "sha256"}
            or not all(isinstance(value, str) for value in archive.values())):
        raise ValueError("CTI 结构无效")
    raw = archive["manifest"]
    code = base64.b64decode(archive["bitcode"], validate=True)
    if hashlib.sha256(raw.encode() + b"\0" + code).hexdigest() != archive["sha256"]:
        raise ValueError("CTI 内容摘要不符")
    manifest = json.loads(raw, object_pairs_hook=unique_object)
    if not isinstance(manifest, dict) or type(manifest.get("abi")) is not int or manifest["abi"] != 49:
        raise ValueError("需要 ABI 49")
    name = manifest.get("name")
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{0,179}", name):
        raise ValueError("包名不合法")
    item = dict(manifest=manifest, code=bool(code))
    if manifest.get("implements"):
        item["symbols"] = {}
    target = identify(code, symbols=item.get("symbols"))
    if target in ("portable64", "declaration") and any(manifest.get(key) for key in ("schema", "player", "editors", "services", "actions", "implements")):
        raise ValueError(f"{name} 的宿主入口需要平台位码")
    if target == "portable64" and (manifest.get("link") or manifest.get("frameworks")):
        raise ValueError(f"{name} 的公共计算库不能含有 link 或 frameworks")
    return name, target, item


def preflight(directory, libraries=(), *, target=None):
    """Run the installer's declaration checks on the exact JSON to be packed."""
    inputs = []
    for index, path in enumerate((directory, *libraries)):
        if index and path.suffix == ".cti" and path.is_file():
            try:
                name, platform, item = inspect_archive(path.read_bytes())
            except ValueError as exc:
                raise ValueError(f"{path} · {exc}") from exc
            if target and platform not in ("declaration", "portable64", target):
                raise ValueError(f"{path} · {name} 的目标为 {platform}，需要 {target}")
            inputs.append(item)
            continue
        source = path / "plugin.json"
        try:
            manifest = json.loads(source.read_text(encoding="utf-8"), object_pairs_hook=unique_object)
        except ValueError as exc:
            raise ValueError(f"{source} · {exc}") from exc
        inputs.append(dict(manifest=manifest, code=any((path / file).is_file() for file in UNITS)))

    missing = validate_manifests(inputs)
    for item in missing:
        indirect = item['package'] != inputs[0]['manifest']['name']
        hint = ("这是间接依赖，无需改本包清单。完整核对时用 --lib 补充其声明或 CTI。"
                if indirect else "完整核对时用 --lib 提供依赖目录或 .cti 文件。")
        print(f'{item["package"]} · requires · MissingDependency · 未提供 {item["dependency"]}。'
              + hint, file=sys.stderr)
    return [item["manifest"] for item in inputs], missing


def validate_manifests(inputs):
    """Shared declaration and link checks for source packages and selected CTIs."""
    # zig run uses Zig's normal source-based cache. Never write a validator
    # executable, a compiler probe or a cache inside the SDK or author tree.
    with tempfile.TemporaryDirectory(dir=os.getenv("CUTRANS_SCRATCH_DIR")) as temp:
        check_tools(temp)
        cmd = [ZIG, "run", SDK / "validator/check.zig", "-fstrip"]
        declarations = [dict(manifest=item["manifest"], code=item["code"]) for item in inputs]
        result = subprocess.run(cmd, input=encode(declarations), cwd=temp, capture_output=True)
        if result.returncode:
            raise ValueError("无法运行 SDK 清单检查器 · " + result.stderr.decode(errors="replace").strip())
        report = json.loads(result.stdout)
    if "err" in report:
        hint = {"WrongAbi": "，当前 SDK 要求整数 49，请使用同一版 SDK 和清单重新打包",
                "EmptyServices": "，请声明至少一个提供的服务名，或省略 services",
                "EmptyUses": "，请声明至少一个使用的服务名，或省略 uses",
                "UsesWithoutServices": "，仅提供服务的包可以声明 uses",
                "SelfServiceDependency": "，请从 uses 中移除本包自己提供的服务",
                "UndeclaredLink": "，link 须直接列入 requires",
                "InvalidSymbol": "，entry 使用 C 函数标识符，以英文字母或下划线开头",
                "MissingCapabilityEntry": "，该格式需在 formats 中声明 entry",
                "ReservedCapabilityField": "，provider 和 options 由宿主按选择的实现补充",
                "InvalidCapabilityField": "，实现参数不能包含 local、member 或 identity 数组",
                "UndeclaredEditorTarget": "，外部编辑器目标须直接列入 requires",
                "InvalidMonitorPresentation": "，启用监听的编辑器须声明 as 为 audio 或 av",
                "UndeclaredViewTypeDependency": "，状态类型提供包须直接列入 requires",
                "UnknownViewType": "，提供包的 viewTypes 中没有这个类型",
                "InvalidViewType": "，类型标识使用 提供包名/类型键",
                "InvalidViewTypeField": "，共享状态仅接受普通值、对象和按位置排列的数组",
                "DuplicateViewField": "，绑定字段与编辑器私有字段重名",
                "DuplicateViewInstance": "，同一编辑器只能为每个共享实例声明一个字段",
                "ReservedRequestField": "，scale 和 position 由自绘编辑请求提供，不能写入投影的请求 Schema",
                "MissingRequestSize": "，图像格式请声明 width、height，音频格式请声明 rate、frames，av 需要这四项",
                "InvalidRequestSize": "，布局字段用 integer 并声明正整数默认值，画幅不得超过 536870911 像素",
                "DuplicatePackage": "，重复的 --lib 包名"}.get(report["err"], "")
        raise ValueError(f'{report["name"]} · {report["location"]} · {report["err"]}{hint}')
    for item in inputs:
        if "symbols" in item:
            manifest = item["manifest"]
            needed = capability_entries(manifest, (other["manifest"] for other in inputs), complete=False)
            check_capability_entries(manifest["name"], needed, item["symbols"])
    return report["missing"]


def build(directory, target=None, libraries=()):
    libraries = tuple(libraries)
    if any(path.suffix == ".cti" and path.is_file() for path in libraries):
        target, _ = build_options(directory, target)
    manifests, _ = preflight(directory, libraries, target=target)
    return _pack(directory, target, manifests[0], manifests[1:])


def target_manifest(manifest, target, config):
    if config.get("appleOnlyFrameworks") and target not in ("aarch64-macos", "portable64"):
        return {key: value for key, value in manifest.items() if key != "frameworks"}
    return manifest


def _pack(directory, target, manifest, libraries=()):
    """Compile a validated snapshot shared by the packer and simulator."""
    directory = directory.resolve()
    target, config = build_options(directory, target)
    modules = config.get("modules", {})
    manifest = target_manifest(manifest, target, config)
    name = manifest["name"]
    frameworks = manifest.get("frameworks", [])
    required = required_entries(manifest)
    capabilities = capability_entries(manifest, libraries, complete=True)
    text = encode(manifest)
    bitcode = b""
    units = [file for file in UNITS if (directory / file).is_file()]
    if len(units) > 1:
        raise ValueError("每包只允许一个编译单元")
    if (modules or "bridge" in config) and "plugin.zig" not in units:
        raise ValueError(f"{name} 只有 plugin.zig 可用 build.json 中的 modules 和 bridge")
    if target == "portable64" and ("plugin.zig" not in units or required or capabilities or manifest.get("link") or frameworks):
        raise ValueError(f"{name} 的 portable64 仅支持独立的 Zig 计算库，不能有宿主入口、link 或 frameworks")
    if ("plugin.m" in units or frameworks) and target != "aarch64-macos":
        raise ValueError(f"{name} 的 Objective-C 或系统框架需要 macOS，无法用于 {target}")
    if units:
        with tempfile.TemporaryDirectory(dir=os.getenv("CUTRANS_SCRATCH_DIR")) as temp:
            bitcode = compile_unit(directory, units[0], target, Path(temp), required, frameworks, modules, name, capabilities)
        if "bridge" in config:
            bitcode = native_bridge.link_bridge(directory, target, frameworks, bitcode,
                                                config["bridge"], c_ir, ENTRY_ARITY)
    elif required or capabilities:
        raise ValueError(f"{name} 声明了可执行入口，缺少 {'、'.join(UNITS)}")
    return encode({
        "manifest": text.decode("utf-8"),
        "bitcode": base64.b64encode(bitcode).decode("ascii"),
        "sha256": hashlib.sha256(text + b"\0" + bitcode).hexdigest(),
    })


def check_exports(manifest, files):
    """Resolve every published path against the exact set of receipt entries."""
    offered = manifest.get("exports", {})
    if not offered:
        return
    dirs = {parent.as_posix() for name in files for parent in Path(name).parents}
    for key, spec in offered.items():
        for field in ("path", "avatar", "preview"):
            if field not in spec:
                continue
            path = spec[field]
            if path not in files and not (field == "path" and path in dirs):
                raise ValueError(f"{manifest['name']}: exports.{key}.{field} 找不到附件 {path}，请检查 --files")


def file_sha(path):
    # Model weights easily exceed RAM. Hash the copied file incrementally.
    digest = hashlib.sha256()
    with path.open("rb") as src:
        for chunk in iter(lambda: src.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def receipt_files(manifest, files):
    attached = [f for f in files.rglob("*") if f.name != ".DS_Store" and (f.is_symlink() or not f.is_dir())]
    attached.sort(key=lambda f: f.relative_to(files).as_posix().encode())
    if files.is_symlink() or not attached or any(f.is_symlink() or not f.is_file() for f in attached):
        raise ValueError(f"{files} 里需要普通文件，不能有链接")
    check_exports(manifest, {f.relative_to(files).as_posix() for f in attached})
    return attached


def package_digest(body_sha, file_hashes):
    # The internal CTI digest followed by the file digests in receipt order.
    return hashlib.sha256((body_sha + "".join(file_hashes)).encode()).hexdigest()


def folder(archive, files, output, release=1):
    """A package with attached files is a folder. The receipt goes in last."""
    if output.exists():
        raise ValueError(f"{output} 已存在")
    body = json.loads(archive)
    manifest = json.loads(body["manifest"])
    name = manifest["name"]
    attached = receipt_files(manifest, files)
    output.mkdir(parents=True)
    (output / (name + ".cti")).write_bytes(archive)
    rows = [dict(path=name + ".cti", size=len(archive), sha256=hashlib.sha256(archive).hexdigest())]
    for source in attached:
        path = "files/" + source.relative_to(files).as_posix()
        (output / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, output / path)
        rows.append(dict(path=path, size=(output / path).stat().st_size, sha256=file_sha(output / path)))
    digest = package_digest(body["sha256"], (r["sha256"] for r in rows[1:]))
    receipt = dict(name=name, release=release, digest=digest,
                   requires=manifest.get("requires", []), files=rows)
    (output / "package.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return digest


def main():
    parser = argparse.ArgumentParser(description="打包 Cutrans 0.49 插件（ABI 49）")
    parser.add_argument("directory", type=Path, help="含 plugin.json 和可选的单个编译单元 " + "、".join(UNITS))
    parser.add_argument("output", nargs="?", type=Path, help="目标 .cti 文件。带 --files 时为新的包文件夹")
    parser.add_argument("--files", type=Path, help="要附带的文件所在目录，插件用 c->file 取得它们的位置")
    parser.add_argument("--release", type=int, default=1, help="第几版，写进包文件夹的收据")
    parser.add_argument("--check", action="store_true", help="只检查清单和布局，不编译插件或写入安装包")
    parser.add_argument("--lib", action="append", type=Path, default=[], help="用于检查的依赖包目录或已编译的 .cti 文件，可重复")
    parser.add_argument("--target", choices=TARGETS, help="native 默认按 build.json 或当前平台，portable64 仅用于 Zig 计算库")
    args = parser.parse_args()
    if args.check and (args.output or args.target):
        parser.error("--check 只检查声明，无需输出路径或目标平台")
    if args.files and (args.check or not args.output or args.output.suffix == ".cti" or args.release < 1):
        parser.error("--files 需要一个新的包文件夹作为输出")
    if not args.check and not args.files and (not args.output or args.output.suffix != ".cti"):
        parser.error("请指定以 .cti 结尾的输出文件，或用 --check 只检查声明")
    try:
        if args.check:
            manifests, missing = preflight(args.directory, args.lib)
            print(json.dumps(dict(name=manifests[0]["name"], status="incomplete" if missing else "checked",
                                  missing=missing), ensure_ascii=False))
            return
        archive = build(args.directory, args.target, args.lib)
        if args.files:
            print(f"{args.output}  {folder(archive, args.files, args.output, args.release)}")
            return
        check_exports(json.loads(json.loads(archive)["manifest"]), set())
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=args.output.parent, delete=False) as temp:
            try:
                temp.write(archive)
                temp.close()
                Path(temp.name).replace(args.output)
            finally:
                Path(temp.name).unlink(missing_ok=True)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.error(f"{args.directory} 打包失败，{error}")
    print(f"{args.output}  {hashlib.sha256(archive).hexdigest()}")


if __name__ == "__main__":
    main()
