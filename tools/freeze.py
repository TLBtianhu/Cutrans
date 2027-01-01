"""核对 Cutrans 签名宿主、完整 SDK、运行组件和构建输入。"""
import argparse
import hashlib
import json
from pathlib import Path
import plistlib
import re
import subprocess
import sys
import zipfile

if __package__:
    from .build.build_runtime import DYLIB as compiler, SOURCES as compiler_inputs
else:
    from build.build_runtime import DYLIB as compiler, SOURCES as compiler_inputs


def require(condition, message):
    if not condition:
        raise ValueError(message)


root = Path(__file__).resolve().parents[1]
kit = root / "sdk"
version_source = (root / "src/host/version.zig").read_text(encoding="utf-8")
build = int(re.search(r"pub const build\s*=\s*(\d+);", version_source)[1])
version = re.search(r'pub const version\s*=\s*"(\d+\.\d+\.\d+)";', version_source)[1]
series = version.rsplit(".", 1)[0]
banner = f"Cutrans {version} ({build})"
release = root / f"out/releases/Cutrans {series} · 构建 {build}"
app = f"Cutrans {series}.app"
binary = Path("Contents/MacOS/cutrans")
headless = binary.with_name("cutrans-headless")
embedded = Path(app) / "Contents/Resources/Runtime"
archive = f"Cutrans-SDK-{series}.zip"
guide = "使用说明.md"
command = ["zig", "build", "-Doptimize=ReleaseSafe", "-j2", "--prefix", "../install", "--summary", "all"]
sign = ["/usr/bin/codesign", "--force", "--sign", "-", "--timestamp=none"]
nanoui = "vendor/nanoui"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def sha(path):
    return digest(path.read_bytes())


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def files(base):
    require(base.is_dir() and not base.is_symlink(), f"需要独立目录 {base}")
    result = {}
    for path in sorted(base.rglob("*")):
        require(not path.is_symlink(), f"发行输入不能依赖链接 {path}")
        if path.name == ".DS_Store" or "__pycache__" in path.parts or path.suffix == ".pyc":
            continue
        if not path.is_dir():
            require(path.is_file(), f"目录含非常规文件 {path}")
            result[str(path.relative_to(base))] = sha(path)
    return result


def compare(actual, expected, label):
    changed = [key for key in sorted(set(actual) | set(expected)) if actual.get(key) != expected.get(key)]
    require(not changed, f"{label}发生变化 {changed[:10]}")


def sdk_sources():
    """Only the author kit receives examples of package dependencies.

    The compiler's host input directory never sees these files. Explicit files,
    rather than recursive copies, keep assets and private fixtures out of the SDK.
    """
    paths = {name: kit / name for name in files(kit)}
    require(not any(n.startswith("deps/") for n in paths), "SDK/deps 由发布过程生成")
    selected = json.loads((kit / "dependencies.json").read_bytes())
    require(type(selected) is dict, "SDK 依赖清单需要包名和文件列表")
    for name, members in selected.items():
        require(re.fullmatch(r"[A-Za-z][A-Za-z0-9._-]*", name) and
                type(members) is list and "plugin.json" in members, f"SDK 依赖无效 {name}")
        folder = root / "plugins/src" / name
        for member in members:
            path = folder / member
            rel = f"deps/{name}/{member}"
            require(Path(member).name == member and path.is_file() and path.resolve() == path
                    and rel not in paths, f"检查 SDK 依赖 {name} 的文件 {member}")
            paths[rel] = path
        require(json.loads((folder / "plugin.json").read_bytes())["name"] == name,
                f"SDK 依赖目录与包名不符 {name}")
    return paths


def host_inputs():
    # Only the root build, host and NanoUI module enter the Zig build tree.
    names = ["build.zig", "build.zig.zon"]
    for folder in ("src/host", "src/desktop", "src/ui"):
        for path in (root / folder).rglob("*"):
            if path.suffix in {".zig", ".h", ".m", ".mm", ".c", ".metal", ".inc"}:
                names.append(str(path.relative_to(root)))
    names.extend(f"{nanoui}/{name}" for name in (
        "build.zig", "build.zig.zon", "tools/build_helpers.zig", "tools/web/build.zig",
        "tools/fixtures/startup_alert_build.zig", "tools/android/apk.zig", "tools/android/pack.zig",
        "tools/ios/bundle.zig", "tools/ios/finish.sh"))
    for path in (root / nanoui / "src").rglob("*"):
        if not path.is_dir() and path.name != ".DS_Store":
            names.append(str(path.relative_to(root)))
    return sorted(names)


def inputs():
    subprocess.run([sys.executable, "-B", kit / "protocol.py", "--check", "--zig",
                    root / "src/host/protocol.zig"], check=True)
    compare(files(root / "src/host/validator"), files(kit / "validator"), "SDK 与宿主检查器")
    names = host_inputs() + list(compiler_inputs) + [
        "src/platform/macos/Info.plist", "src/platform/macos/Cutrans.icns", "src/platform/macos/发行说明.md",
        "tools/release/build_release.py", "tools/freeze.py", "tools/plugins/factory.py", "tests/system/frozen.py", "tests/system/disk.py",
        "tests/isolation/clean.py", "tests/isolation/isolation.c",
        f"{nanoui}/LICENSE", f"{nanoui}/THIRD_PARTY_NOTICES.md",
    ]
    licenses = f"{nanoui}/third_party/licenses"
    names.extend(f"{licenses}/{name}" for name in files(root / licenses))
    result = {}
    for name in sorted(names):
        path = root / name
        require(path.resolve(strict=True) == path, f"构建输入不能依赖链接 {name}")
        result[name] = sha(path)
    return result


def check_signatures(base):
    for file in (base / app, base / app / binary, base / app / headless, base / embedded / compiler):
        subprocess.run(["/usr/bin/codesign", "--verify", "--strict", "--deep", file], check=True)


def check_delivery(base):
    """Check the signed payload and its SDK against the build's immutable manifest."""
    rec = json.loads((base / "frozen.json").read_bytes())
    require(rec["version"] == banner and rec["command"] == command and rec["sign"] == sign,
            "版本、独立构建命令或签名命令不符")
    require(all(rec[key] == rec["acceptance"][key] for key in ("version", "binary", "headless", "compiler")),
            "验收记录所用程序不符")
    compare(files(base / "SDK"), rec["sdk"], "发行 SDK")
    require(sha(base / archive) == rec["archive"], "独立 SDK 压缩包变化")
    with zipfile.ZipFile(base / archive) as public:
        require(public.namelist() == ["SDK/" + k for k in sorted(rec["sdk"])], "独立 SDK 清单不符")
        compare({p[4:]: digest(public.read(p)) for p in public.namelist()}, rec["sdk"], "独立 SDK")
    compare(files(base / app), rec["app"], "签名应用")
    require(not any(path.endswith((".cti", ".bc", "/plugin.json", "/package.json"))
                    for path in rec["app"]), "应用内含插件或插件包清单")
    require(not any(path.startswith(("sdk/", "plugins/")) for path in rec["source_tree"]),
            "宿主构建输入混入插件或公开 SDK")
    for key, name in (("binary", binary), ("headless", headless)):
        require(rec[key] == sha(base / app / name), f"签名程序不符 {name}")
    info = plistlib.loads((base / app / "Contents/Info.plist").read_bytes())
    require(info["CFBundleVersion"] == str(build) and info["CFBundleShortVersionString"] == version
            and info["CFBundleDisplayName"] + ".app" == app and info["CFBundleExecutable"] == binary.name,
            "应用版本或入口不符")
    compare(files(base / embedded), rec["runtime"], "应用内运行组件")
    if (base / "Runtime").exists():
        compare(files(base / "Runtime"), rec["runtime"], "裸程序开发用运行组件")
    stamp = (base / embedded / (compiler + ".sha256")).read_text().strip()
    require(rec["compiler"] == stamp == rec["runtime"][compiler], "LLVM 组件与验收摘要不符")
    require(sha(base / guide) == rec["inputs"]["src/platform/macos/发行说明.md"], "发行说明变化")
    check_signatures(base)
    return rec


def verify(base=None):
    rec = check_delivery(release if base is None else Path(base))
    require(rec["source_tree"] == host_inputs(), "独立构建目录清单不符")
    compare(inputs(), rec["inputs"], "宿主构建输入")
    compare({name: sha(path) for name, path in sdk_sources().items()}, rec["sdk"], "公开 SDK 源文件")
    print(banner, "desktop", rec["binary"], "headless", rec["headless"], "LLVM", rec["compiler"], flush=True)
    return rec


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", type=Path, help="核验同一构建的独立副本")
    verify(parser.parse_args().dir)
