#!/usr/bin/env python3
"""Index factory source declarations without building or reading installed packages."""
import argparse
from collections import defaultdict
from pathlib import Path
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from plugins import factory, plugin


ROOT = factory.ROOT
PLUGINS = ROOT / "plugins"
INDEX = ROOT / "docs/插件索引.md"
GROUPS = {
    "services": "界面和服务",
    "projection": "合成",
    "processor": "音频效果器",
    "editors": "编辑器",
    "processorEditors": "效果器编辑器",
    "player": "独立播放器",
    "formats": "格式和视图类型",
    "implements": "动作实现",
    "library": "函数库",
}


def group(spec, packages):
    if spec.get("projection") == "ct.processor":
        return "processor"
    if spec.get("editors") and all(packages[editor["target"]][1].get("projection") == "ct.processor"
                                   for editor in spec["editors"].values()):
        return "processorEditors"
    for key in ("services", "projection", "editors", "player", "formats", "implements"):
        if spec.get(key):
            return key
    return "formats" if spec.get("viewTypes") else "library"


def capabilities(spec):
    labels = []
    if "projection" in spec:
        labels.append("投影 " + spec["projection"])
    for key, editor in spec.get("editors", {}).items():
        labels.append(f"{key} → {editor['target']}")
    if "player" in spec:
        player = spec["player"]
        labels.append(f"播放器 {player['for']} → {player['as']}")
    for key, label in (("services", "提供"), ("uses", "使用服务"), ("formats", "格式"),
                       ("viewTypes", "视图类型"), ("implements", "实现"), ("data", "可选数据")):
        if spec.get(key):
            labels.append(label + " " + "、".join(spec[key]))
    return " · ".join(labels) or "函数"


def shared_inputs(packages):
    """Use exactly the recursive module inputs recorded by the author build."""
    owners = defaultdict(set)
    for name, (folder, _) in packages.items():
        for path in plugin.package_inputs(PLUGINS, folder):
            if path.startswith("shared/"):
                owners[path].add(name)
    return owners


def bindings(packages):
    users = defaultdict(list)
    for name, (_, spec) in sorted(packages.items()):
        for key, editor in spec.get("editors", {}).items():
            for field, binding in editor.get("bindings", {}).items():
                users[binding["type"], binding["instance"], field].append(f"{name}/{key}")
    return sorted(users.items())


def report(label, names):
    print(f"{label}（{len(names)}）", " ".join(sorted(names)) or "无")


def reverse(packages, name):
    if name not in packages:
        raise ValueError(f"未找到出厂包 {name}")
    direct = {n for n, (_, s) in packages.items() if name in s.get("requires", [])}
    linked = {n for n in direct if name in packages[n][1].get("link", [])}
    indirect = {n for n, deps in factory.dependencies(packages).items() if name in deps} - direct
    report("直接 requires", direct)
    report("其中声明 link", linked)
    report("仅间接依赖", indirect)
    for (kind, instance, field), editors in bindings(packages):
        if kind.startswith(name + "/"):
            report(f"绑定 {kind} · 实例 {instance} · 本地键 {field}", editors)


def shared(packages, path):
    relative = path.removeprefix("plugins/").removeprefix("shared/")
    inputs = shared_inputs(packages)
    key = "shared/" + relative
    if key not in inputs:
        raise ValueError(f"没有包把 plugins/{key} 列入编译输入")
    users = inputs[key]
    downstream = {n for n, deps in factory.dependencies(packages).items() if users & deps} - users
    report("重编这些包，含递归导入", users)
    report("另有这些下游包的构建记录会过期", downstream)


def markdown(packages):
    groups = defaultdict(list)
    modules = defaultdict(list)
    inputs = shared_inputs(packages)
    for name, (folder, spec) in sorted(packages.items()):
        base = f"../plugins/src/{name}"
        title = spec["title"].replace("|", "\\|")
        entry = f"[{name}]({base}/plugin.zig)" if (folder / "plugin.zig").exists() else f"`{name}`"
        if native := factory.NATIVE_PACKAGES.get(name):
            entry += f" [本机库](../plugins/native/{native})"
        config = folder / "build.json"
        if config.exists():
            entry += f" [构建]({base}/build.json)"
            for alias, source in factory.read(config).get("modules", {}).items():
                path = (folder / source).resolve()
                if name in inputs.get(path.relative_to(PLUGINS).as_posix(), ()):
                    modules[path.relative_to(PLUGINS / "shared").as_posix(), alias].append(name)
        required = [f"**{dep}**" if dep in spec.get("link", []) else dep for dep in spec.get("requires", [])]
        groups[group(spec, packages)].append(
            f"| [{title}]({base}/plugin.json) | {entry} | {capabilities(spec)} | {'、'.join(required) or '—'} |")

    editors = sum(len(s.get("editors", {})) for _, s in packages.values())
    projections = sum("projection" in s for _, s in packages.values())
    players = sum("player" in s for _, s in packages.values())
    lines = [
        "# 出厂插件索引", "",
        f"[作者源码](../plugins/src)共 {len(packages)} 个包，提供 {projections} 种合成（含音频效果器）、{editors} 个编辑器和 {players} 个播放器。"
        "一个包可以提供多项能力，每个包只列一次。中文名打开清单，包名打开 Zig 入口，无入口的包只提供声明。",
        "",
        " · ".join(f"[{title}](#{title})" for key, title in GROUPS.items() if groups[key])
        + " · [视图绑定](#视图绑定) · [共享源码](#共享源码)", "",
        "包表的最后一列列出直接依赖 `requires`，其中**粗体**表示还要链接位码的 `link`。"
        "[按名选择服务](../sdk/docs/Availability.md)时，可以更换提供者。", "",
        "在仓库根运行以下命令，依次查混音源码、谁依赖声像库、哪些编辑器绑定时间取景、改真峰值算法后要重编哪些包。", "",
        "```sh",
        "python3 -B tools/plugins/catalog.py --find 混音",
        "python3 -B tools/plugins/catalog.py --reverse ct.pan",
        "python3 -B tools/plugins/catalog.py --reverse ct.timeline",
        "python3 -B tools/plugins/catalog.py --shared sound/true_peak.zig",
        "```", "",
        "由[索引工具](../tools/plugins/catalog.py)生成。改动清单或模块路径后，"
        "在仓库根用 `python3 -B tools/plugins/catalog.py --write` 更新，换成 `--check` 可只读核对。"
        "编译与安装见[出厂插件开发](../plugins/README.md)。",
    ]
    for key, title in GROUPS.items():
        if groups[key]:
            lines.extend(["", "## " + title, "", "| 名称与清单 | 包名与入口 | 能力 | 直接依赖 |",
                          "| --- | --- | --- | --- |", *groups[key]])

    lines.extend(["", "## 视图绑定", "",
                  "在同一具名视图、同一现场和同一层内，使用同一实例的编辑器共享其值。"
                  "只看[视图类型](../sdk/docs/Views.md)无法判断是否共享。下表只列编辑器清单中的显式绑定。", "",
                  "| 类型 | 实例 | 本地键 | 编辑器 |", "| --- | --- | --- | --- |"])
    for (kind, instance, field), users in bindings(packages):
        lines.append(f"| {kind} | {instance} | {field} | {'、'.join(users)} |")
    lines.extend(["", "## 共享源码", "",
                  f"下表按 `build.json` 的 `modules` 列出共享源码入口。算上逐层导入的文件，共有 {len(inputs)} 份编译输入。"
                  "每个包把用到的代码编入自己的 CTI。"
                  "改动入口下面的文件时，用 `--shared` 递归查找引用它的包。"
                  "下游的构建记录也会包含依赖源码的摘要。", "",
                  "| 相对 plugins/shared 的路径 | 模块名 | 直接声明的包 |", "| --- | --- | --- |"])
    for (path, alias), owners in sorted(modules.items()):
        lines.append(f"| [{path}](../plugins/shared/{path}) | `{alias}` | {'、'.join(owners)} |")
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description="查询出厂插件清单和编译输入，默认输出 Markdown")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--find", metavar="关键词", help="查标题、包名或能力")
    mode.add_argument("--reverse", metavar="包名", help="查谁依赖本包、谁链接本包、谁绑定本包提供的视图类型")
    mode.add_argument("--shared", metavar="路径", help="按 plugins/shared 下的文件查重编范围")
    mode.add_argument("--write", action="store_true", help="更新 docs/插件索引.md")
    mode.add_argument("--check", action="store_true", help="检查索引与源码是否一致")
    args = parser.parse_args()
    try:
        packages = factory.discover(ROOT / "sdk", PLUGINS)
        if args.reverse is not None:
            return reverse(packages, args.reverse)
        if args.shared is not None:
            return shared(packages, args.shared)
        if args.find is not None:
            for folder, spec in (packages[n] for n in sorted(packages)):
                row = f"{spec['title']}  {folder.relative_to(ROOT)}  {GROUPS[group(spec, packages)]}  {capabilities(spec)}"
                if args.find.casefold() in row.casefold():
                    print(row)
            return
        text = markdown(packages)
        if args.write:
            INDEX.write_text(text, encoding="utf-8")
        elif args.check:
            if not INDEX.exists() or INDEX.read_bytes() != text.encode():
                raise ValueError("插件索引已过期，请运行 python3 -B tools/plugins/catalog.py --write")
        else:
            print(text, end="")
            return
        print(INDEX.relative_to(ROOT), "·", len(packages), "个包")
    except (OSError, ValueError, LookupError, TypeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
