#!/usr/bin/env python3
"""作者选定构建产物，显式发布到独立的本机模拟源。

  python3 -B tools/plugins/publish.py publish ct.fx.equalizer
  python3 -B tools/plugins/publish.py publish --all --repo dev/sources/main
  python3 -B tools/plugins/publish.py check
  python3 -B tools/plugins/publish.py serve --port 8780
  python3 -B tools/plugins/publish.py export --output /目标/Packages --all

只更新点名的包。缺少的固定依赖和推荐实现从 dist 补齐。
策略文件按包名替换安装预设，例如 {"ct.gui":{"schema":"ct.ui.schema","canvas":"example.canvas"}}。
仓库和离线包均不保存作者构建记录、用户设置或本机缓存。
"""
import argparse
import json
import os
from pathlib import Path
import sys
import tempfile

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from plugins import repository_cli as repo
from plugins.repository_cli import Problem

ROOT = Path(__file__).resolve().parents[2]
DEFAULT = ROOT / "dev/sources/main"


def separate(path):
    """Reject a misplaced output, including a Packages folder under a live profile."""
    if path.is_symlink():
        raise Problem(f"目录不能是链接 {path}")
    resolved = path.resolve()
    if any((folder / "root.json").exists() for folder in (resolved, *resolved.parents)):
        raise Problem(f"不能使用用户数据目录 {path}")
    return resolved


def distinct(a, b):
    if a == b or a in b.parents or b in a.parents:
        raise Problem(f"目录必须相互独立 {a} 和 {b}")


def read_build(dist, name, target, policy, pack):
    base = dist / name
    variants = [base / t for t in (target, "portable64", "any") if (base / t).is_dir()]
    if len(variants) != 1:
        raise Problem(f"{name} 需要一份可用于 {target} 的产物，找到 {len(variants)} 份 · {base}")
    folder = variants[0]
    cti, report = folder / (name + ".cti"), folder / "build.json"
    for path in (base, folder, cti, report):
        if path.is_symlink():
            raise Problem(f"{name} 的构建产物不能是链接 {path}")
    meta = json.loads(report.read_bytes(), object_pairs_hook=pack.unique_object)
    repo.check_links(name, meta)
    body = cti.read_bytes()
    manifest, archive = repo.read_archive(cti, raw=body)
    if (meta.get("name") != name or manifest["name"] != name or meta.get("sha256") != repo.sha(body)
            or any(meta[key] != manifest.get(key, []) for key in repo.DECLARATIONS)):
        raise Problem(f"{name} 的名称、依赖声明或 CTI 摘要与构建记录不符")
    platform = repo.archive_target(cti, archive)
    if platform != folder.name or platform != meta.get("target"):
        raise Problem(f"{name} 的实际位码目标 {platform} 与目录或构建记录不符")
    preset = policy.get(name, meta["installWith"])
    repo.check_links(name, dict(meta, installWith=preset))

    # Only the named CTI and the exact attachment inventory are publishable.
    files = {}
    assets = folder / "files"
    if assets.is_symlink() or (assets.exists() and not assets.is_dir()):
        raise Problem(f"{name} 的附件需要独立目录 {assets}")
    for path in sorted(assets.rglob("*")):
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise Problem(f"{name} 的附件不允许链接或特殊文件 {path}")
        if path.is_file() and path.name != ".DS_Store":
            files[path.relative_to(folder).as_posix()] = pack.file_sha(path)
    if files != meta.get("files", {}):
        raise Problem(f"{name} 的附件清单或摘要与构建记录不符")
    pack.check_exports(manifest, {key[len("files/"):] for key in files})
    digest = repo.whole(archive["sha256"], [files[key] for key in sorted(files)])
    entries = [(cti.name, cti), *((key, folder / key) for key in sorted(files))]
    expected = {cti: meta["sha256"], **{folder / key: value for key, value in files.items()}}
    return manifest, digest, platform, preset, entries, expected


def validate_graph(rows):
    repo.check_catalogue(rows)
    visiting, checked = [], set()

    def visit(name):
        if name in checked:
            return
        if name in visiting:
            raise Problem("循环依赖 " + " → ".join([*visiting, name]))
        if name not in rows:
            raise Problem("仓库缺少依赖 " + " → ".join([*visiting, name]))
        visiting.append(name)
        for dep in (*rows[name]["requires"], *rows[name]["installWith"].values()):
            visit(dep)
        visiting.pop()
        checked.add(name)

    for name in rows:
        visit(name)


def publish(o, rows):
    dist = separate(o.dist)
    distinct(dist, o.repo)
    if not all((o.sdk / key).is_file() for key in ("pack.py", "bundle.py")):
        raise Problem(f"找不到公开 SDK 的打包和位码核对工具 {o.sdk}")
    sys.path.insert(0, str(o.sdk.resolve()))
    import pack
    policy = json.loads(o.policy.read_bytes(), object_pairs_hook=pack.unique_object) if o.policy else {}
    if not isinstance(policy, dict):
        raise Problem("安装预设需要按包名列出服务和对应的推荐实现")
    selected = sorted(p.name for p in dist.iterdir() if p.is_dir() and not p.name.startswith(".")) if o.all else o.names
    if not selected:
        raise Problem(f"没有可发布的作者产物 {dist}")
    old = dict(rows)
    builds, manifests, presets, expected = {}, {}, {}, {}
    pending = list(selected)
    while pending:
        name = pending.pop()
        if name in builds:
            continue
        if not repo.NAME.fullmatch(name):
            raise Problem(f"包名无效 {name}")
        manifest, digest, target, preset, files, hashes = read_build(dist, name, o.target, policy, pack)
        manifests[name], presets[name] = manifest, preset
        builds[name] = (digest, target, files)
        expected.update(hashes)
        rows[name] = dict(platform=target, installWith=preset, **{k: manifest.get(k, []) for k in repo.DECLARATIONS})
        for dep in (*rows[name]["requires"], *preset.values()):
            if dep not in rows:
                pending.append(dep)
    if unused := set(policy) - set(builds):
        raise Problem(f"安装预设涉及本次未选中的包 {sorted(unused)}")
    for name, row in old.items():
        history = repo.releases(o.repo, row)
        if name not in builds:
            manifests[name] = repo.release_manifest(o.repo, name, history[0])
            continue
        # The public package identity includes attachment contents in name
        # order, but no path strings. A rename alone can collide with it.
        digest, _, files = builds[name]
        for release in history:
            if release["digest"] == digest and {f["path"] for f in release["files"]} != {p for p, _ in files}:
                raise Problem(f"{name} 与已发布包的摘要相同但附件路径不同，请同步更新插件清单")
    for name, row in rows.items():
        if row["platform"] not in (o.target, "portable64", "any"):
            raise Problem(f"{name} 的平台 {row['platform']} 与目标 {o.target} 不符")
    validate_graph(rows)
    missing = pack.validate_manifests([dict(manifest=manifests[name], code=row["platform"] != "any")
                                       for name, row in rows.items()])
    if missing:
        raise Problem(f"{missing[0]['package']} 缺少依赖 {missing[0]['dependency']}")
    categories = repo.groups(manifests)
    items = [(manifests[name], digest, target, categories[name], files)
             for name, (digest, target, files) in sorted(builds.items())]
    if old:
        changed = repo.publish(o.repo, items, presets, expected=expected)
    else:
        # A failed first attempt must not leave an unusable half-repository.
        o.repo.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=o.repo.parent) as tmp:
            stage = Path(tmp) / "source"
            changed = repo.publish(stage, items, presets, expected=expected)
            stage.replace(o.repo)
    print(f"发布 {len(changed)} 个，未变 {len(items) - len(changed)} 个 · {o.repo}")
    if changed:
        print("、".join(changed))


def export(o, rows):
    from plugins import profile_root
    output = separate(o.output)
    distinct(output, o.repo)
    if output.exists() and (not output.is_dir() or any(output.iterdir())):
        raise Problem(f"离线包目标必须为空或不存在 {output}")
    names = sorted(rows) if o.all else o.names
    for name in names:
        if name not in rows:
            raise Problem(f"仓库里没有 {name}")
    # No developer provider settings, installed files or local machine target
    # take part in the offline snapshot. Stage and verify it before renaming.
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=os.environ.get("CUTRANS_SCRATCH_DIR", output.parent)) as tmp:
        manager = repo.Manager(Path(tmp), [str(o.repo)])
        installed = manager.install(names, pins={}, target=o.target)
        status = profile_root.check(manager.packages)
        if status != f"{len(installed)} 个包完整":
            raise Problem(status)
        for name in installed:
            note = json.loads((manager.place(name, rows[name]) / "package.json").read_bytes())
            if note["digest"] != rows[name]["digest"]:
                raise Problem(f"{name} 的离线收据与仓库摘要不符")
        manager.packages.replace(output)
    print(f"{status} · {output}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="op", required=True)
    for action, desc in (("publish", "从作者产物发布"), ("check", "检查仓库内容"),
                         ("serve", "启动本机 HTTP 服务"), ("export", "从已发布内容导出离线安装包")):
        sub = commands.add_parser(action, help=desc)
        sub.add_argument("--repo", type=Path, default=DEFAULT, help="仓库路径，默认 dev/sources/main")
        if action in ("publish", "export"):
            sub.add_argument("--target", choices=sorted(repo.PLATFORMS), default="aarch64-macos")
            sub.add_argument("--all", action="store_true", help="选择全部包")
            sub.add_argument("names", nargs="*", metavar="包名")
        if action == "publish":
            sub.add_argument("--dist", type=Path, default=ROOT / "plugins/dist", help="作者产物，默认 plugins/dist")
            sub.add_argument("--sdk", type=Path, default=os.environ.get("CUTRANS_TEST_SDK", ROOT / "sdk"))
            sub.add_argument("--policy", type=Path, help="按包名覆盖推荐服务的 JSON 文件")
        elif action == "export":
            sub.add_argument("--output", type=Path, required=True, help="新的离线 Packages 路径")
        elif action == "serve":
            sub.add_argument("--port", type=int, default=8780, help="填 0 自动分配端口")
            sub.add_argument("--slow", type=float, default=0, help="限速 MiB/s")
            sub.add_argument("--drop", type=float, default=0, help="模拟断线概率")
    o = parser.parse_args()
    if o.op in ("publish", "export") and bool(o.names) == o.all:
        parser.error("列出要处理的包名，或用 --all 选择全部")
    try:
        o.repo = separate(o.repo)
        if o.repo.exists() and (not (o.repo / "index.json").exists() and any(o.repo.iterdir())):
            raise Problem(f"目标非空且没有仓库索引 {o.repo}")
        if any(path.is_symlink() for path in o.repo.rglob("*")):
            raise Problem(f"仓库不能包含链接 {o.repo}")
        rows = {r["name"]: r for r in repo.load(o.repo)["packages"]}
        if o.op == "publish":
            publish(o, rows)
        elif not rows:
            raise Problem(f"没有已发布的包 {o.repo}")
        elif o.op == "check":
            validate_graph(rows)
            repo.check(o)
        elif o.op == "export":
            validate_graph(rows)
            export(o, rows)
        else:
            with repo.serve(o.repo, o.port, o.slow, o.drop) as server:
                print(f"http://127.0.0.1:{server.server_port}", flush=True)
                try:
                    server.serve_forever()
                except KeyboardInterrupt:
                    pass
    except (OSError, ValueError, Problem, KeyError, TypeError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
