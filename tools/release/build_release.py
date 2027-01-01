"""在托管任务中独立构建和签名 Cutrans。--host 试验，--freeze 验收后发布。"""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from freeze import (app, archive, banner, binary, build, check_delivery, check_signatures, command, compare, compiler,
                      compiler_inputs, digest, embedded, files, guide, headless, host_inputs, inputs, kit, nanoui, release, require,
                      root, save, series, sha, sign, verify, version, sdk_sources)

sys.path.insert(0, str(root / "tests/system"))
from frozen import exercise, offline


def runtime_default():
    """Prefer the current task's compiler, then try the latest bundled one."""
    local = Path(os.environ["CUTRANS_SCRATCH_DIR"]) / "compiler.zip"
    if local.is_file():
        return local
    found = {int(m[1]): path / embedded for path in release.parent.glob(f"Cutrans {series} · 构建 *")
             if (m := re.search(r"构建 (\d+)$", path.name)) and (path / embedded).is_dir()}
    require(found, "请先在当前任务运行 tools/build/build_runtime.py，或用 --runtime 指定 compiler.zip")
    return found[max(found)]


def capture(*args, **options):
    return subprocess.check_output(args, text=True, **options).strip()


def inspect(path):
    archs = capture("/usr/bin/lipo", "-archs", path).split()
    require("arm64" in archs, f"缺少 Apple Silicon 目标 {path}")
    lines = capture("/usr/bin/otool", "-L", path).splitlines()[1:]
    libs = [line.strip().partition(" (")[0] for line in lines]
    if path.name == compiler:
        require(libs.pop(0) == "@rpath/" + compiler, "组件安装名无法随目录移动")
    require(libs and all(lib.startswith(("/System/Library/", "/usr/lib/")) for lib in libs),
            f"{path.name} 依赖非系统库 {libs}")
    info = capture("/usr/bin/otool", "-l", path)
    minimum = re.search(r"\bminos\s+([\d.]+)", info)[1]
    return dict(archs=archs, minOS=minimum, libraries=libs, bytes=path.stat().st_size)


def copy_file(source, dest):
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(source, dest)


def compile_host(work, rec):
    tree = work / "host"
    for name in rec["source_tree"]:
        copy_file(root / name, tree / name)
    expected = {name: rec["inputs"][name] for name in rec["source_tree"]}
    compare(files(tree), expected, "独立构建目录")
    home = work / "build-home"
    home.mkdir()
    env = dict(HOME=str(home), TMPDIR=str(work) + "/", PATH=os.environ["PATH"],
               ZIG_LOCAL_CACHE_DIR=str(work / "local"), ZIG_GLOBAL_CACHE_DIR=str(work / "global"),
               CLANG_MODULE_CACHE_PATH=str(work / "clang"))
    rec["tools"] = dict(zig=capture("zig", "version", env=env), macOS=capture("sw_vers", "-productVersion"),
                         sdk=capture("xcrun", "--show-sdk-version"), python=sys.version.split()[0])
    print(f"独立目录共 {len(expected)} 个文件，空缓存编译", *rec["command"], flush=True)
    subprocess.run(rec["command"], cwd=tree, env=env, check=True)
    compare(files(tree), expected, "编译后的独立目录")
    return work / "install/bin"


def runtime(source, stage, rec):
    if source.is_file():
        work = stage.parent / "compiler"
        with zipfile.ZipFile(source) as z:
            for entry in z.infolist():
                parts = Path(entry.filename).parts
                require(entry.filename == "frozen.json" or (len(parts) == 2 and parts[0] == "Runtime" and
                        parts[1] != "..") or entry.filename == "Runtime/", "运行组件压缩包路径无效")
            z.extractall(work)
        source = work / "Runtime"
        # ZipFile.extractall ignores the Unix execute bit.
        (source / compiler).chmod(0o755)
    origin = source.parent / "frozen.json"
    if source.parts[-len(embedded.parts):] == embedded.parts:
        origin = source.parents[len(embedded.parts) - 1] / "frozen.json"
    previous = json.loads(origin.read_bytes())
    for name in compiler_inputs:
        require(previous["inputs"].get(name) == rec["inputs"][name], f"运行组件的构建输入已变化，请重新打包 {name}")
    compare(files(source), previous["runtime"], "来源运行组件")
    require(sha(source / compiler) == previous["compiler"], "运行组件与原始构建不同")
    rec["runtime_source"] = dict(build=previous["version"], manifest=sha(origin))
    for name in previous["runtime"]:
        copy_file(source / name, stage / embedded / name)
    rec["runtime"] = files(stage / embedded)
    compare(rec["runtime"], previous["runtime"], "独立运行组件")
    rec["compiler"] = previous["compiler"]


def bundle(stage, executables, rec):
    contents = stage / app / "Contents"
    resources = contents / "Resources"
    copy_file(root / "src/platform/macos/Cutrans.icns", resources / "Cutrans.icns")
    for name in rec["inputs"]:
        if name.startswith(nanoui + "/third_party/licenses/") or name in (
                nanoui + "/LICENSE", nanoui + "/THIRD_PARTY_NOTICES.md"):
            copy_file(root / name, resources / "NanoUI" / Path(name).relative_to(nanoui))
    for exe in (binary, headless):
        copy_file(executables / exe.name, stage / app / exe)
    targets = (stage / app / binary, stage / app / headless, stage / embedded / compiler)
    rec["dependencies"] = {p.name: inspect(p) for p in targets}
    minimum = max((d["minOS"] for d in rec["dependencies"].values()),
                  key=lambda text: tuple(map(int, text.split("."))))
    template = (root / "src/platform/macos/Info.plist").read_text(encoding="utf-8")
    info = template.replace("@BUILD@", str(build)).replace("@VERSION@", version).replace("@MIN_OS@", minimum)
    (contents / "Info.plist").write_text(info, encoding="utf-8")
    for item in (Path(app) / headless, Path(app)):
        subprocess.run([*sign, item], cwd=stage, check=True)
    rec.update(app=files(stage / app), binary=sha(stage / app / binary), headless=sha(stage / app / headless))
    # Unbundled developer tools get an independent clone. No executable
    # inside the application looks outside its signed bundle for the compiler.
    subprocess.run(["/bin/cp", "-Rc", stage / embedded, stage / "Runtime"], check=True)


def sdk(stage, rec, snapshot):
    # The SDK enters only after compiling and signing both executables.
    with zipfile.ZipFile(stage / archive, "x", zipfile.ZIP_DEFLATED) as public:
        for name in sorted(snapshot):
            path = stage / "SDK" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(snapshot[name])
            path.chmod(0o644)
            # Use stable metadata so two builds of identical SDK files match.
            member = zipfile.ZipInfo("SDK/" + name)
            member.external_attr = (path.stat().st_mode & 0xffff) << 16
            public.writestr(member, snapshot[name], zipfile.ZIP_DEFLATED)
    rec["archive"] = sha(stage / archive)
    copy_file(root / "src/platform/macos/发行说明.md", stage / guide)


def assemble(publish, source, baseline=None):
    scratch = Path(os.environ["CUTRANS_SCRATCH_DIR"])
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    if publish:
        require(not release.exists(), f"保留已有构建，请更新 src/host/version.zig 的 build 后重编 {release}")
    with tempfile.TemporaryDirectory(dir=scratch) as tmp:
        work = Path(tmp)
        stage = work / release.name
        # Hold the public interface in memory so the build tree cannot contain
        # the SDK's business examples, even if an author edits them mid-build.
        snapshot = {name: path.read_bytes() for name, path in sdk_sources().items()}
        rec = dict(version=banner, inputs=inputs(), source_tree=host_inputs(), command=command, sign=sign,
                   sdk={name: digest(data) for name, data in snapshot.items()})
        executables = compile_host(work, rec)
        runtime(source, stage, rec)
        bundle(stage, executables, rec)
        sdk(stage, rec, snapshot)
        check_signatures(stage)
        rec["acceptance"] = exercise(stage, work)
        save(stage / "frozen.json", rec)
        # Exercise this snapshot first, then reject any change to the live tree.
        check_delivery(stage)
        if baseline is not None:
            for key in ("app", "sdk", "runtime"):
                compare(rec[key], baseline[key], f"独立重建 {key}")
            require(rec["archive"] == baseline["archive"], "独立重建的 SDK 压缩包发生变化")
        offline(stage, work)
        verify(stage)
        save(proof / ("freeze.json" if publish else "standalone.json"), rec)
        if publish:
            release.parent.mkdir(parents=True, exist_ok=True)
            require(not release.exists(), f"保留已有构建 {release}")
            stage.rename(release)
            verify()
            print("发布完成", release)
        else:
            print("预检通过，未写入发行目录", proof / "standalone.json")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--host", action="store_true", help="从空目录试打包，全程在任务内验收")
    mode.add_argument("--freeze", action="store_true", help="重新构建，通过全部检查后发布")
    mode.add_argument("--rebuild", action="store_true", help="从空目录重建并逐文件比较已发行版本")
    mode.add_argument("--check", action="store_true", help="只核对现有发行物，不重新编译")
    parser.add_argument("--runtime", type=Path,
                        help="tools/build/build_runtime.py 生成的 compiler.zip 或已冻结的运行组件目录，重建默认使用当前应用")
    args = parser.parse_args()
    if args.check:
        verify()
        return
    if not os.environ.get("CUTRANS_SCRATCH_DIR") or not os.environ.get("CUTRANS_PROOF_DIR"):
        parser.error("请通过 tools/dev_task.py run 执行")
    baseline = verify() if args.rebuild else None
    source = args.runtime or (release / embedded if args.rebuild else runtime_default())
    assemble(args.freeze, source.resolve(), baseline)


if __name__ == "__main__":
    main()
