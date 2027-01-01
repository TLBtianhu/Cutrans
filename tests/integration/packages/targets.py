#!/usr/bin/env python3
"""Rebuild the 0.49 factory CTIs in isolation and measure each target's package closure.

    python3 -B tools/dev_task.py run matrix -- python3 -B tests/integration/packages/targets.py
    python3 -B tests/integration/packages/targets.py --check .local/task-records/matrix/proof/targets.json

Only the release SDK and a copy of the plugin sources enter the build directory.
This measures packaging, extraction and declared dependencies, never target execution.
"""
import argparse
import base64
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools"))
from plugins.factory import compiler_environment, discover, process, read, require, sha, snapshot, stage
from freeze import release as current_release

MAC, ARM, LINUX, WIN = TARGETS = (
    "aarch64-macos", "aarch64-linux-gnu", "x86_64-linux-gnu", "x86_64-windows-msvc")
POSIX = {"usleep", "dlopen", "dlsym", "open", "close", "lseek", "mmap", "munmap"}
WORKERS = ("ct.listen", "ct.singing.voice", "ct.picture")


def posix_functions(symbols):
    return sorted(s for s in symbols if s.startswith("pthread_") or s in POSIX)


def check_workers(rows):
    for target in (ARM, LINUX, WIN):
        for name in WORKERS:
            symbols = set(rows[name]["variants"][target]["externalFunctions"])
            if target == WIN:
                expected = {"CreateThread", "WaitForSingleObject", "CloseHandle"}
                if name != "ct.picture":
                    expected.add("Sleep")
                if name == "ct.singing.voice":
                    expected.update({"CreateFileW", "GetFileSizeEx", "CreateFileMappingW",
                                     "MapViewOfFile", "UnmapViewOfFile"})
            else:
                expected = {"pthread_create", "pthread_join"}
                if name != "ct.picture":
                    expected.add("usleep")
                if name == "ct.singing.voice":
                    expected.update({"open", "close", "lseek", "mmap", "munmap"})
            require(expected <= symbols, f"{target} · {name} 缺少系统调用 {sorted(expected - symbols)}")
    for name, row in rows.items():
        found = posix_functions(row["variants"].get(WIN, {}).get("externalFunctions", []))
        require(not found, f"{name} 的 Windows 位码仍引用 {found}")


def symbols(bundle, code):
    """Inspect declarations actually left in the bitcode, including OS imports."""
    if not code:
        return set(), set()
    triple = bundle.TRIPLES.search(code)[1].decode()
    ir = subprocess.check_output([bundle.pack.ZIG, "-cc1", "-triple", triple, "-Werror=override-module",
                                  "-emit-llvm", "-x", "ir", "-", "-o", "-"], input=code).decode()
    names = re.findall(r'^(declare|define) .*?@("[^"]+"|[\w.$-]+)\(', ir, re.M)
    return tuple({s.strip('"') for k, s in names if k == kind and not s.startswith("llvm.")}
                 for kind in ("declare", "define"))


def dependencies(rows, index):
    """The factory index places each dependency before all of its consumers."""
    closure = {}
    for name in index:
        deps = set(rows[name].get("requires", []))
        require(set(rows[name].get("link", [])) <= deps, f"{name} 未声明 link 依赖")
        closure[name] = deps.union(*(closure[d] for d in deps))
    return closure


def build(work, sdk, source, release, index):
    sys.path.insert(0, str(sdk))
    import bundle
    require(Path(bundle.__file__).parent == sdk and bundle.PLATFORMS == TARGETS, "请核对独立 SDK 与目标列表")
    packages = discover(sdk, source)
    rows, jobs = {}, []
    for name, (path, spec) in packages.items():
        kind = "declaration" if not (path / "plugin.zig").is_file() else "native"
        config = read(path / "build.json") if (path / "build.json").exists() else {}
        if config.get("target") == "portable64":
            kind = "portable64"
        fields = {k: spec[k] for k in ("requires", "link", "uses", "services", "frameworks") if k in spec}
        rows[name] = dict(kind=kind, **fields, **{k: config[k] for k in ("bridge", "appleOnlyFrameworks")
                                                   if k in config}, variants={})
        jobs.extend((name, t) for t in (TARGETS if kind == "native" else (kind,)))
    closure = dependencies(rows, index)

    def pack(name, target):
        path, spec = packages[name]
        out = work / target / (name + ".cti")
        libs = [arg for dep in packages if dep in closure[name] for arg in ("--lib", packages[dep][0])]
        # Do not override a portable library's build.json with the caller's target.
        flags = ["--target", target] if target in TARGETS else []
        p = subprocess.run([sys.executable, "-B", sdk / "pack.py", path, out, *flags, *libs],
                           capture_output=True, text=True, timeout=300)
        if p.returncode:
            msg = p.stderr.strip().replace(str(work), ".")
            return dict(error=msg[-1300:]), (set(), set())
        require("MissingDependency" not in p.stderr, p.stderr)
        data = out.read_bytes()
        actual, kind, item = bundle.inspect(data)
        require((actual, kind) == (name, target), f"{name} · {target} 实际得到 {actual} · {kind}")
        if rows[name].get("appleOnlyFrameworks") and target != MAC:
            spec = {k: v for k, v in spec.items() if k != "frameworks"}
        require(item["manifest"] == spec, f"{name} · {target} 清单不一致")
        code = base64.b64decode(json.loads(data)["bitcode"], validate=True)
        result = dict(cti=sha(data), bitcode=sha(code), bytes=len(code))
        if target == MAC or target in bundle.SHARED:
            published = (release / "Plugins" / out.name).read_bytes()
            require(data == published and result["cti"] == index[name]["sha256"],
                    f"{name} 的独立打包与出厂 CTI 不一致")
            require(result["bitcode"] == sha(base64.b64decode(json.loads(published)["bitcode"], validate=True)),
                    f"{name} 的位码与出厂包不一致")
        return result, symbols(bundle, code)

    imports, errors = {}, []
    with ThreadPoolExecutor(3) as pool:
        submitted = {pool.submit(pack, *job): job for job in jobs}
        for i, f in enumerate(as_completed(submitted), 1):
            name, target = submitted[f]
            try:
                result, imports[name, target] = f.result()
            except Exception as exc:
                raise RuntimeError(f"{name} · {target} · {exc}") from exc
            rows[name]["variants"][target] = result
            if "error" in result:
                apple = (target in TARGETS[1:] and rows[name].get("frameworks")
                         and not rows[name].get("appleOnlyFrameworks")
                         and "系统框架需要 macOS" in result["error"])
                if not apple:
                    errors.append(f"{name} · {target} · {result['error']}")
                    print(errors[-1], flush=True)
            if i % 40 == 0 or i == len(jobs):
                print(f"已核对 {i}/{len(jobs)}", flush=True)
    return rows, imports, errors


def variant(row, target):
    return target if row["kind"] == "native" else row["kind"]


def resolve(rows, index):
    """Compute the closure from the exact declared dependencies, in factory order."""
    closure = dependencies(rows, index)
    counts = {}
    for target in TARGETS:
        kinds = {name: variant(row, target) for name, row in rows.items()}
        failed = {n for n in rows if "error" in rows[n]["variants"][kinds[n]]}
        built = rows.keys() - failed
        blocked = {n: sorted(closure[n] & failed) for n in built if closure[n] & failed}
        ready = built - blocked.keys()
        # Apply installWith only for an empty user. It is not a composition dependency.
        for name in ready:
            for service in rows[name].get("uses", []):
                choice = index[name]["installWith"].get(service)
                require(choice in ready and service in rows[choice].get("services", []),
                        f"{target} · {name} 没有推荐实现 {service}")
        counts[target] = dict(packed=len(built), closed=len(ready), failed=sorted(failed),
                              blocked=dict(sorted(blocked.items())), executed=False)
    return counts


def measure(work, rows, imports, index):
    import bundle
    counts = resolve(rows, index)
    selected, files = {}, set()
    for target, status in counts.items():
        kinds = {name: variant(row, target) for name, row in rows.items()}
        built = rows.keys() - set(status["failed"])
        ready = built - status["blocked"].keys()
        for n in built:
            data = rows[n]["variants"][kinds[n]]
            external = imports[n, kinds[n]][0].copy()
            for lib in rows[n].get("link", []):
                if lib in built:
                    external.difference_update(imports[lib, kinds[lib]][1])
            if external:
                data["externalFunctions"] = sorted(external)
        selected[target] = sorted(ready)
        files.update(work / kinds[n] / (n + ".cti") for n in ready)
    # A CTI with an absent dependency cannot enter an installable collection.
    # Keep its successful packaging result and missing edges above.
    store = work / "store"
    summary = bundle.create(store, sorted(files))
    require(summary["objects"] == len(files), "打包对象数量不符")
    catalogue = read(store / "index.json")["packages"]
    for target, names in selected.items():
        outputs = bundle.extract(store, work / ("extracted-" + target), target, names)
        require(sorted(Path(f).stem for f in outputs) == names, f"{target} 提取清单不一致")
        for f in map(Path, outputs):
            row = rows[f.stem]
            key = variant(row, target)
            require(sha(f.read_bytes()) == catalogue[f.stem][key] == row["variants"][key]["cti"],
                    f"{target} · {f.stem} 提取摘要不一致")
        counts[target]["extracted"] = len(outputs)
    return counts, summary


def check(release, report):
    """Recheck the retained evidence against macOS CTIs, catalogue and release receipts."""
    plugins = release / "Plugins"
    index = process(release / "SDK", ROOT / "plugins", plugins, check=True)
    repo = release / "插件仓库"
    catalogue = read(repo / "index.json")
    records = {entry["name"]: entry for entry in catalogue["packages"]}
    require(catalogue["format"] == "cutrans.repository/2" and len(records) == len(catalogue["packages"]),
            "仓库索引无效")
    rows = report["packages"]
    require(rows.keys() == index.keys() and not report["unexpected"], "出厂包清单不全或存在打包错误")
    for key in ("sources", "index"):
        require(report[key] == sha((plugins / (key + ".json")).read_bytes()), f"{key} 快照不符")
    for name, item in index.items():
        row = rows[name]
        data = (plugins / (name + ".cti")).read_bytes()
        archive = json.loads(data)
        spec = json.loads(archive["manifest"])
        for k in ("requires", "link", "services", "uses", "frameworks"):
            require(row.get(k) == spec.get(k), f"{name} · {k} 与报告不符")
        kind = {"any": "declaration", "portable64": "portable64", MAC: "native"}[item["target"]]
        require(kind == row["kind"] and set(row["variants"]) == (set(TARGETS) if kind == "native" else {kind}),
                f"{name} 缺少目标记录")
        result = row["variants"][variant(row, MAC)]
        code = base64.b64decode(archive["bitcode"], validate=True)
        require(result["cti"] == sha(data) and result["bitcode"] == sha(code) and result["bytes"] == len(code),
                f"{name} 原包或位码不符")
        for target, entry in row["variants"].items():
            if "error" in entry:
                require(target in TARGETS[1:] and spec.get("frameworks")
                        and "系统框架需要 macOS" in entry["error"], f"{name} · {target} 意外失败")
            else:
                require(all(re.fullmatch("[0-9a-f]{64}", entry[k]) for k in ("cti", "bitcode"))
                        and (entry["bytes"] > 0) == bool(code), f"{name} · {target} 缺少摘要或记录")
        entry = records[name]
        details = repo / "packages" / (name + ".json")
        require(sha(details.read_bytes()) == entry["details"], f"{name} 发行详情摘要不符")
        published = read(details)["releases"][0]
        require(entry["platform"] == published["platform"] == item["target"], f"{name} 仓库目标错误")
        require(all(entry[k] == published[k] == item[k] for k in ("requires", "uses", "services", "installWith")),
                f"{name} 仓库依赖不符")
        files = {f["path"]: f["sha256"] for f in published["files"]}
        require(files[name + ".cti"] == result["cti"], f"{name} 仓库 CTI 摘要不符")
    counts = resolve(rows, index)
    for target, summary in counts.items():
        require(report["targets"][target] == dict(summary, extracted=summary["closed"]), f"{target} 数量不符")
    check_workers(rows)
    kinds = Counter(row["kind"] for row in rows.values())
    unique = len({row["variants"][variant(row, t)]["cti"] for name, row in rows.items()
                  for t, c in counts.items() if name not in c["failed"] and name not in c["blocked"]})
    require(report["kinds"] == kinds and report["bundle"] == dict(
            objects=unique, packages=len(rows), targets=sorted(TARGETS)), "分发目录数量不符")
    print(f'已复核 {len(rows)} 个 CTI、位码与仓库标记，分发目录共 {unique} 个对象。')


def markdown(report):
    rows = report["packages"]
    lines = [f"# {report['version']} 出厂插件跨平台复核", "",
             "使用发行 SDK 和独立源码副本。macOS 逐包比对发行 CTI 原始字节与其中的位码 SHA-256。"
             "普通入口按平台重编，声明和 portable64 各只打包一次。", "",
             "| 目标 | 含共享包可打包 | 依赖齐备并提取 | 直接失败 | 缺少依赖 |",
             "|---|---:|---:|---:|---:|"]
    for t in TARGETS:
        info = report["targets"][t]
        lines.append(f'| {t} | {info["packed"]} | {info["extracted"]} | '
                     f'{len(info["failed"])} | {len(info["blocked"])} |')
    lines += ["", "每个目标均按 CTI 读取 requires 和 link，并复核空用户所需服务的推荐提供者。"
              f'多目标目录共存放 {report["bundle"]["objects"]} 个不同的 CTI，逐一读回比对 SHA-256。'
              "未在目标机加载或执行，也未验证外部函数能否解析。", ""]
    for k, text in (("declaration", "无代码声明"), ("portable64", "公共位码")):
        lines.append(f"- {text}有 " + "、".join(n for n in sorted(rows) if rows[n]["kind"] == k) + "。")
    lines.append(f'- 另有 {report["kinds"]["native"]} 个平台包。')
    for name in sorted(rows):
        row = rows[name]
        if row.get("frameworks"):
            mode = "仅在 macOS 使用" if row.get("appleOnlyFrameworks") else "依赖"
            bridge = f'，桥接文件为 {row["bridge"]}' if row.get("bridge") else ""
            lines.append(f'- {name} {mode} {"、".join(row["frameworks"])}{bridge}。')
    lines += ["", "## 各端限制", ""]
    restrictions = {}
    for t in TARGETS:
        info = report["targets"][t]
        if info["failed"]:
            cause = "无法打包的有 " + "、".join(info["failed"])
            restrictions.setdefault(cause, []).append(t)
        for n, deps in info["blocked"].items():
            restrictions.setdefault(f'{n} 已打包，尚缺 {"、".join(deps)}', []).append(t)
    for cause, platforms in restrictions.items():
        lines.append(f'- {"、".join(platforms)} 上，{cause}。')
    lines += ["", "## Windows 系统函数复核", ""]
    if "previousWindows" in report:
        lines += ["| 包名 | 上轮 POSIX 引用 | 本轮 POSIX 引用 | 本轮 Windows 接口 |",
                  "|---|---|---|---|"]
        for name in WORKERS:
            before = report["previousWindows"]["packages"][name]["externalFunctions"]
            after = rows[name]["variants"][WIN]["externalFunctions"]
            old = "、".join(posix_functions(before)) or "无"
            new = "、".join(posix_functions(after)) or "无"
            api = "、".join(s for s in after if s[0].isupper()) or "无"
            lines.append(f"| {name} | {old} | {new} | {api} |")
        lines += ["", "两轮都从实际位码读取外部函数声明。Linux 两个目标仍使用 pthread_create、pthread_join，"
                  "声音分析与歌声导入用 usleep，声库映射用 mmap 和 munmap。", ""]
    for name in sorted(rows):
        symbols = rows[name]["variants"].get(WIN, {}).get("externalFunctions", [])
        posix = posix_functions(symbols)
        if posix:
            lines.append(f'- {name} 的 Windows 位码仍引用 {"、".join(posix)}，目标机需核对这些符号。')
    lines.append("- Windows 上仍须解析 Kernel32 的线程和文件接口、C 运行库函数与 ct.png 的 "
                 "NtAllocateVirtualMemory、NtFreeVirtualMemory。")
    lines.append("- ct.edit 在 Linux 使用 PangoCairo，在 Windows 使用 GDI。还需核对本机动态库和字体。")
    lines += ["", "逐包 CTI、位码摘要、打包错误与外部函数声明见同目录 targets.json。"
              "外部函数表排除了 LLVM 内置函数和 link 指定库内的定义，动态查找的符号可能未列出。"]
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, default=current_release)
    parser.add_argument("--check", type=Path, metavar="targets.json", help="只读复核留存证据与发行内容")
    parser.add_argument("--previous", type=Path, help="保留上轮 Windows 线程和文件调用的原始摘要与符号")
    args = parser.parse_args()
    release = args.release.resolve()
    if args.check:
        check(release, read(args.check))
        return
    proof = Path(os.environ["CUTRANS_PROOF_DIR"]).resolve()
    previous = read(args.previous) if args.previous else None
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        work = Path(tmp).resolve()
        inputs = snapshot(release / "SDK", ROOT / "plugins")
        sdk, source = stage(release / "SDK", ROOT / "plugins", inputs, work)
        index = process(sdk, source, release / "Plugins", check=True)
        os.environ.update(compiler_environment(), CUTRANS_SCRATCH_DIR=str(work), TMPDIR=str(work))
        old = Path.cwd()
        try:
            os.chdir(work)
            rows, imports, errors = build(work, sdk, source, release, index)
            targets, summary = measure(work, rows, imports, index)
        finally:
            os.chdir(old)
        report = dict(version=read(release / "frozen.json")["version"],
                      index=sha((release / "Plugins/index.json").read_bytes()),
                      sources=sha((release / "Plugins/sources.json").read_bytes()),
                      kinds=dict(Counter(row["kind"] for row in rows.values())), bundle=summary,
                      targets=targets, packages=rows, unexpected=errors)
        if previous:
            report["previousWindows"] = dict(index=previous["index"], sources=previous["sources"],
                packages={n: previous["packages"][n]["variants"][WIN] for n in WORKERS})
        (proof / "targets.json").write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
        (proof / "targets.md").write_text(markdown(report))
        print(markdown(report))
        require(not errors, "存在预期外的打包错误，见 targets.json")
        check(release, report)


if __name__ == "__main__":
    main()
