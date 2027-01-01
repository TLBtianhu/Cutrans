#!/usr/bin/env python3
"""Read-only replacement review. Rebuild the index from the live entry points each time."""
import argparse
from collections import Counter
import json
import lzma
import os
from pathlib import Path
import plistlib
import re
import sys
from urllib.parse import unquote
from xml.parsers.expat import ExpatError

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from maintenance.version import host_version
from plugins import profile_root, publish, repository_cli as repo, studio_user

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = {".command", ".sh", ".zsh", ".py", ".mjs", ".js"}
DOC = {".md"}
BUILD = re.compile(r"(?:Cutrans\s+(\d+\.\d+)(?:\.\d+)?\s*·?\s*)?构建\s*([0-9]{1,9})(?![0-9])")
APP = re.compile(r"Cutrans (\d+\.\d+)\.app\b")
BUNDLE = re.compile(r"Cutrans \d+\.\d+ · 构建 [0-9]+(?:\.dmg)?")
COMPONENTS = {"SDK", "Plugins", "Packages", "Runtime", "插件仓库"}
# Only the two archives documented in dev/README.md are out of service.
# Neither an unfamiliar ABI nor a broken receipt makes a store historical.
ARCHIVES = {"dev/sources/local", "dev/users/studio"}


def version_key(value):
    return tuple(map(int, value.split(".")))


def info(path):
    if path.resolve() != path or not path.is_file():
        raise ValueError(f"需要普通版本文件 {path}")
    data = plistlib.loads(path.read_bytes())
    if not isinstance(data, dict) or not isinstance(data.get("CFBundleShortVersionString"), str):
        raise ValueError(f"缺少应用版本 {path}")
    full = data["CFBundleShortVersionString"]
    version = full.rsplit(".", 1)[0]
    if not isinstance(data.get("CFBundleVersion"), str) or not data["CFBundleVersion"].isdecimal():
        raise ValueError(f"构建号无效 {path}")
    build = int(data["CFBundleVersion"])
    if not re.fullmatch(r"\d+\.\d+\.\d+", full) or data["CFBundleDisplayName"] != f"Cutrans {version}":
        raise ValueError(f"版本标识不一致 {path}")
    return full, build


def entry_points(out, releases, issues):
    # Only scan work entry points, not each release's copy of the SDK tests.
    todo = [out]
    while todo:
        folder = todo.pop()
        in_bundle = folder.relative_to(out.parent).as_posix() in releases
        with os.scandir(folder) as entries:
            for item in entries:
                name = item.name
                if item.is_symlink():
                    yield Path(item.path), os.readlink(item.path)
                elif item.is_dir():
                    if not (name.endswith(".app") or (in_bundle and name in COMPONENTS)):
                        todo.append(Path(item.path))
                elif os.path.splitext(name)[1].lower() in SCRIPT | DOC:
                    path = Path(item.path)
                    if not item.is_file() or item.stat().st_size > 2**21:
                        issues.append(f"未读取 {path.relative_to(out)}")
                        continue
                    try:
                        yield path, unquote(path.read_text(encoding="utf-8")).replace(r"\ ", " ")
                    except UnicodeError:
                        issues.append(f"非 UTF-8 {path.relative_to(out)}")


def verify_cti(folder, name, row):
    repo.check_links(name, row)
    if not repo.NAME.fullmatch(name):
        raise ValueError(f"包名无效 {name}")
    path = folder / (name + ".cti")
    body = path.read_bytes()
    manifest, _ = repo.read_archive(path, raw=body)
    if (manifest["name"] != name or repo.sha(body) != row["sha256"]
            or any(row[k] != manifest.get(k, []) for k in repo.DECLARATIONS)):
        raise ValueError(f"{path} 名称、摘要或依赖与记录不符")


def author_builds(dist):
    # An author can compile one package without building the rest of the catalogue.
    count = 0
    for group in studio_user.folders(dist):
        for folder in studio_user.folders(group):
            record = json.loads((folder / "build.json").read_bytes())
            if (record["name"] != group.name or record["target"] != folder.name
                    or folder.name not in repo.TARGETS):
                raise ValueError(f"{folder} 的包名或平台与构建记录不符")
            verify_cti(folder, group.name, record)
            files = {p.relative_to(folder).as_posix(): profile_root.digest(p)
                     for p in repo.attached(folder / "files")}
            if files != record["files"]:
                raise ValueError(f"{folder} 的附件与构建记录不符")
            count += 1
    return count


def published(folder):
    if not (folder / "index.json").is_file():
        raise ValueError("缺少仓库索引 index.json")
    rows = {r["name"]: r for r in repo.load(folder)["packages"]}
    publish.validate_graph(rows)
    for name, row in rows.items():
        latest = repo.releases(folder, row)[0]
        repo.release_manifest(folder, name, latest, seen={})
    return len(rows)


def offline_packages(folder):
    installed = {}
    for group in studio_user.folders(folder):
        for path in studio_user.folders(group):
            note = profile_root.package(path)
            if group.name != note["name"] or path.name != f"{note['release']}-{note['digest'][:8]}":
                raise ValueError(f"{path} 目录与收据不符")
            installed[group.name, note["digest"]] = note["requires"]
    names = {name for name, _ in installed}
    for (name, _), requires in installed.items():
        if missing := set(requires) - names:
            raise ValueError(f"{name} 缺少依赖 {sorted(missing)}")
    return len(installed)


def factory_plugins(folder):
    rows = json.loads((folder / "index.json").read_bytes())
    if not isinstance(rows, dict) or set(rows) != {p.stem for p in folder.glob("*.cti")}:
        raise ValueError(f"{folder} 的插件清单与目录不符")
    publish.validate_graph(rows)
    for name, row in rows.items():
        verify_cti(folder, name, row)
    return len(rows)


def check_tree(path):
    # Unreadable directories must be reported even for historical stores.
    pending = [path]
    while pending:
        with os.scandir(pending.pop()) as items:
            for item in items:
                if item.is_dir(follow_symlinks=False):
                    pending.append(item.path)
                elif not item.is_file(follow_symlinks=False) or item.stat(follow_symlinks=False).st_nlink != 1:
                    raise ValueError(f"不跟随链接或特殊文件 {item.path}")


def stores(root, current):
    # Never equate an author's latest build with a release or an installed copy.
    found, archived = {}, {}
    failures = (OSError, ValueError, LookupError, TypeError, RuntimeError, OverflowError,
                AttributeError, repo.Problem, lzma.LZMAError)

    def directory(path):
        # An optional store may be absent. Other stat errors must block review.
        try:
            path.lstat()
        except FileNotFoundError:
            return False
        if path.resolve() != path or not path.is_dir():
            raise ValueError(f"无法确认产物目录 {path}")
        return True

    def record(path, label, check, *, listed=False):
        key = path.relative_to(root).as_posix()
        try:
            if listed and path.name == ".DS_Store" and not path.is_symlink() and path.is_file():
                return
            if not directory(path):
                if listed:
                    raise ValueError("扫描期间目录消失")
                return
            check_tree(path)
            if key in ARCHIVES:
                archived[key] = dict(state="历史" + label, entries=[])
                return
            result = check(path)
            count = result["receipts"] if check == studio_user.check else result
            found[key] = dict(state=label, entries=[], pinned=count)
        except failures as exc:
            found[key] = dict(state=label, entries=[], error=str(exc))

    record(root / "plugins/dist", "作者产物", author_builds)
    for key, label, check in (("dev/sources", "模拟源", published), ("dev/users", "模拟用户", studio_user.check)):
        base = root / key
        try:
            paths = sorted(base.iterdir()) if directory(base) else []
        except failures as exc:
            found[key] = dict(state=label, entries=[], error=str(exc))
            continue
        # A bad entry must not hide its siblings.
        for path in paths:
            record(path, label, check, listed=True)
    if current:
        record(current / "Plugins", "发行插件", factory_plugins)
        record(current / "插件仓库", "发行仓库", published)
        record(current / "Packages", "离线包", offline_packages)
    return found, archived


def deliveries(out, retained, issues):
    """Recognize current releases in out/releases and inventory old siblings in place."""
    for path in sorted(out.iterdir()):
        if path.name not in {"releases", "works"}:
            yield path
        elif path.is_symlink() or not path.is_dir():
            issues.append(f"无法确认交付目录 {path.relative_to(out.parent)}")
        elif path.name == "works":
            retained.extend(p.relative_to(out.parent).as_posix() for p in sorted(path.iterdir()))
        else:
            yield from sorted(path.iterdir())


def review(root=ROOT):
    # The desktop plist is generated from this file during signing.
    host = host_version(root)
    build = host.build
    current = f"out/releases/Cutrans {host.series} · 构建 {build}"
    out = root / "out"
    if out.resolve() != out or not out.is_dir():
        raise ValueError(f"无法确认发行目录 {out}")
    issues, releases, images, retained = [], {}, [], []
    if os.path.lexists(root / "artifacts"):
        retained.append("artifacts")
    for folder in deliveries(out, retained, issues):
        if not BUNDLE.fullmatch(folder.name):
            retained.append(folder.relative_to(root).as_posix())
            continue
        if folder.suffix == ".dmg" and not folder.is_symlink() and folder.is_file():
            images.append(folder)
            continue
        if folder.is_symlink() or not folder.is_dir():
            issues.append(f"无法确认发行目录 {folder.name}")
            continue
        apps = [p for p in folder.iterdir() if p.suffix == ".app"]
        name = folder.relative_to(root).as_posix()
        row = releases[name] = dict(entries=[], hints=[], extra=[], state="待核对")
        try:
            app, = apps
            full, n = info(app / "Contents/Info.plist")
            v = full.rsplit(".", 1)[0]
            if (app.name != f"Cutrans {v}.app" or folder.name != f"Cutrans {v} · 构建 {n}"
                    or (name == current and full != host.full)):
                raise ValueError("目录与应用构建标识不一致")
            binary = app / "Contents/MacOS/cutrans"
            if binary.resolve() != binary or not binary.is_file() or not os.access(binary, os.X_OK):
                raise ValueError("未核实发行程序")
            frozen = folder / "frozen.json"
            if name == current and os.path.lexists(frozen):
                if (frozen.resolve() != frozen or not frozen.is_file()
                        or json.loads(frozen.read_bytes())["version"] != f"Cutrans {full} ({n})"):
                    raise ValueError("冻结记录与应用构建标识不一致")
            row.update(version=v, full=full, build=n)
            # A companion store or an old SDK is a separate reason to retain the bundle.
            row["extra"] = sorted(p.name for p in folder.iterdir()
                                  if p.name not in {app.name, ".DS_Store"} or p.is_symlink())
        except (ValueError, OSError, TypeError, KeyError, ExpatError, plistlib.InvalidFileException) as exc:
            issues.append(f"{name} {exc}")
    for image in images:
        owner = image.with_suffix("").relative_to(root).as_posix()
        if owner not in releases:
            issues.append(f"未核实安装镜像对应的构建 {image.name}")
        else:
            releases[owner]["extra"].append(image.name)
    verified = releases.get(current, {}).get("build") == build
    if not verified:
        issues.append(f"未核实当前正式构建 {current}")
    artifacts, archived = stores(root, root / current if verified else None)
    # Keep the usable part of the inventory but never infer that a historical
    # build is unreferenced from a partial scan.
    issues.extend(f"{key} 核对失败，{row['error']}" for key, row in artifacts.items() if "error" in row)
    known = {(row["version"], row["build"]) for row in releases.values() if "build" in row}
    # Missing references predating every release in out still block all candidates.
    oldest = min((n for _, n in known), default=0)
    earliest = min((version_key(v) for v, _ in known), default=())
    unresolved = {}
    inventory = {**artifacts, **archived}
    references = {key: re.compile(r"(?<![\w.-])" + re.escape(key) + r"(?![\w.-])")
                  for key in sorted(inventory.keys() | ARCHIVES)}
    for path, text in entry_points(out, releases, issues):
        source = path.relative_to(root).as_posix()
        owner = next((parent.as_posix() for parent in path.relative_to(root).parents
                      if parent.as_posix() in releases), None)
        script = path.suffix.lower() in SCRIPT or path.is_symlink()
        for key, pattern in references.items():
            if key not in text or not pattern.search(text):
                continue
            if key not in inventory:
                # A removed archive still leaves an unresolved reference.
                inventory[key] = archived[key] = dict(state="未找到历史目录", entries=[])
            inventory[key]["entries"].append(source)
            if owner == current and script and key in ARCHIVES:
                issues.append(f"{source} 指向历史目录 {key}")
        if not ("Cutrans" in text or "构建" in text):
            continue
        builds = {(v, int(n)) for v, n in BUILD.findall(text)}
        apps = set(APP.findall(text))
        if script:
            for v, n in builds - known:
                if v:
                    name = f"Cutrans {v} · 构建 {n}"
                    target = f"out/releases/{name}" if f"releases/{name}" in text else f"out/{name}"
                    if (owner != current and n < oldest and version_key(v) < earliest
                            and not os.path.lexists(root / target)):
                        unresolved.setdefault(target, []).append(source)
                    else:
                        issues.append(f"{source} 指向未核实的 Cutrans {v} 构建 {n}")
            if path.suffix.lower() == ".command" and "构建" in text and not builds:
                issues.append(f"未确认启动脚本中的构建号 {source}")
        for key, row in releases.items():
            if key == owner or "build" not in row:
                continue
            v, n = row["version"], row["build"]
            explicit = (v, n) in builds or Path(key).name + "/" in text
            if explicit and script:
                row["entries"].append(source)
            elif owner is None and (explicit or ("", n) in builds or
                                            (v in apps and not any(v == value for value, _ in builds))):
                row["hints"].append(source)
    for key, row in releases.items():
        if key == current and row.get("build") == build:
            row["state"] = "现役"
        elif row["entries"]:
            row["state"] = "有引用"
        elif (row.get("build", build) < build and version_key(row["full"]) <= version_key(host.full)
              and not (row["extra"] or row["hints"] or issues or unresolved or archived)):
            row["state"] = "复核候选"
        for field in ("entries", "hints"):
            row[field].sort()
    for row in inventory.values():
        row["entries"].sort()
    return dict(current=current, releases=releases, artifacts=artifacts, archived=archived, retained=retained,
                unresolved={k: sorted(v) for k, v in sorted(unresolved.items())}, issues=sorted(issues))


def main(argv=None):
    parser = argparse.ArgumentParser(description="只读核对发行目录、作品入口与插件依赖，不执行删除")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--json", action="store_true", help="向标准输出写出完整清单")
    group.add_argument("--summary", action="store_true", help="只显示摘要")
    group.add_argument("--check", metavar="PATH", help="重扫后仅对复核候选返回成功，使用清单中的相对路径")
    args = parser.parse_args(argv)
    try:
        report = review()
    except (OSError, ValueError, LookupError, TypeError, RuntimeError, ExpatError, plistlib.InvalidFileException,
            repo.Problem, lzma.LZMAError) as exc:
        print(f"未完成构建核对，请保留全部版本。{exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print("构建依赖核对", report["current"], dict(Counter(x["state"] for x in report["releases"].values())))
        if args.summary and report["artifacts"]:
            checked = sum("pinned" in row for row in report["artifacts"].values())
            print(f"活动目录共 {len(report['artifacts'])} 处，{checked} 处通过包依赖核对。")
        if report["retained"]:
            print("其他输出保留待核对", len(report["retained"]), "项，完整路径见 --json")
        if report["archived"]:
            print("历史目录", "、".join(report["archived"]), "的包依赖未核实。")
        lost = report["unresolved"]
        if lost:
            print("未核实历史引用", sum(map(len, lost.values())), "处，涉及", len(lost),
                  "个缺失构建。完整路径见 --json")
            if not args.summary and not args.check:
                for key, paths in lost.items():
                    print("  ", key, "←", paths[0], f"等 {len(paths)} 处" if len(paths) > 1 else "")
        if report["archived"] or lost:
            print("保留所有版本，不列复核候选。")
        for reason in report["issues"]:
            print("待查", reason)
        if not args.summary:
            for key, row in {**report["releases"], **report["artifacts"], **report["archived"]}.items():
                if args.check and args.check != key:
                    continue
                status = "核对失败" if "error" in row else ""
                if "pinned" in row:
                    status = f"已核对 {row['pinned']} 个包"
                print(row["state"], key, status)
                for field, title in (("entries", "入口"), ("hints", "线索"), ("extra", "附带内容")):
                    for value in row.get(field, ()):
                        print("  ", title, value)
        print("只读核对插件依赖及 out 内的脚本、链接和说明。候选仍须人工核实外部依赖，并用新版打开作品验收。")
    if args.check is not None and report["releases"].get(args.check, {}).get("state") != "复核候选":
        print("未列为复核候选，保留该版本。", file=sys.stderr)
        return 2 if any("error" in row for row in report["artifacts"].values()) else 1
    return 2 if report["issues"] else 0


if __name__ == "__main__":
    sys.exit(main())
