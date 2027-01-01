#!/usr/bin/env python3
"""Cutrans 的大文件夹。规则见 docs/存储与分发规范.md。
日常模拟用户的首次创建、核对与启动用 tools/plugins/studio_user.py。

  new   大文件夹                         建好空的几层
  plugin 大文件夹 文件.cti [附带目录]    把一个插件文件放进来，可以带上它要的文件
  shelf 目标目录 插件目录 本机库目录 音色   制作独立安装目录 Packages
  local 大文件夹 包名 标题 目录 [子目录 …]  把本机现成的大文件当数据包放进来，用系统克隆
  check 文件夹                           核对大文件夹，或者其中任何一层
  pack  文件夹 文件.tar                  打包任何一层
  open  文件.tar 目标目录                拆开并核对

里面的每个文件只能指向自己所在文件夹以内的东西。跨文件夹靠编号、名字和摘要。"""
import argparse, hashlib, json, os, re, subprocess, sys, tarfile
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
# Prefer the frozen SDK supplied by the distributor, without shadowing it.
sys.path.append(str(Path(__file__).resolve().parents[2] / "sdk"))
from plugins.repository_cli import ABI, NAME, Problem, attached, encode, read_archive, sha, verify_receipt, whole, write

ENV, ROOT = "cutrans.environment/1", "cutrans.root/1"
LAYERS = ("Environments", "Packages", "Settings", "Downloads", "Cache")
PRIVATE = frozenset({"ct.speech.models", "local.adachi-rei", "local.kasane-teto"})
# A value that is an address outside. Prose that merely mentions one is fine.
OUTSIDE = re.compile(r"(?:^|=)\s*(?:/(?:Users|Volumes|home|private|tmp|var|Applications|Library)/|~/|file:|[A-Za-z]:\\|(?:\./)?\.\./)")


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        while block := f.read(8 << 20):
            h.update(block)
    return h.hexdigest()


def clone(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["/bin/cp", "-c", source, target], check=True)


def new(root):
    if (root / "root.json").exists():
        raise Problem("这里已经有一个大文件夹")
    for name in LAYERS:
        (root / name).mkdir(parents=True, exist_ok=True)
    write(root / "root.json", encode(dict(format=ROOT)))


def local(root, name, title, source, only=()):
    """Large files that are already here. Cloned, so they take no extra room."""
    files = [f for f in attached(source) if not only or f.relative_to(source).parts[0] in only]
    if any(f.is_symlink() for f in files):
        raise Problem("来源里有链接文件")
    text = json.dumps(dict(abi=ABI, name=name, title=title, description=""), ensure_ascii=False)
    rows = [dict(path="files/" + f.relative_to(source).as_posix(), size=f.stat().st_size, sha256=digest(f)) for f in files]
    exact = whole(sha(text.encode() + b"\0"), [r["sha256"] for r in rows])
    place = root / "Packages" / name / f"1-{exact[:8]}"
    if place.exists():
        return
    for f, r in zip(files, rows):
        clone(f, place / r["path"])
    body = encode(dict(manifest=text, bitcode="", sha256=sha(text.encode() + b"\0")))
    write(place / (name + ".cti"), body)
    write(place / "package.json", encode(dict(name=name, release=1, digest=exact, requires=[],
                                              files=[dict(path=name + ".cti", size=len(body), sha256=sha(body)), *rows])))


def plugin(root, file, files=None):
    """The same place and receipt that the download manager would leave."""
    body = file.read_bytes()
    m, archive = read_archive(file, raw=body)
    if files:
        # Laid out by the public packer. Its folder name needs the digest first.
        from pack import folder as pack_folder
        stage = root / "Packages" / m["name"] / "incoming"
        exact = pack_folder(body, files, stage)
        stage.rename(stage.with_name(f"1-{exact[:8]}"))
        return
    place = root / "Packages" / m["name"] / f"1-{archive['sha256'][:8]}"
    if place.exists():
        return
    # Only payloads need APFS sharing. Publish the verified CTI independently
    # so removing a temporary clone cannot change the source's inode metadata.
    write(place / (m["name"] + ".cti"), body)
    write(place / "package.json", encode(dict(name=m["name"], release=1, digest=archive["sha256"], requires=m.get("requires", []),
                                              files=[dict(path=m["name"] + ".cti", size=len(body), sha256=sha(body))])))


def shelf(out, plugins, native_assets, samples):
    """Stage a separate installation source. Do not embed it in the host."""
    if out.exists():
        raise Problem("目标已经存在")
    from plugins.factory import NATIVE_PACKAGES
    for file in sorted(plugins.glob("*.cti")):
        plugin(out.parent, file, native_assets / file.stem if file.stem in NATIVE_PACKAGES else None)
    from plugins.speech_resources import samples as make_samples
    make_samples(out.parent, samples)


# ---- 核对 ----

def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield k
            yield from strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from strings(v)


def clean(folder, *, settings=False):
    """No links, and no text that leaves its own folder."""
    bad = []
    for path in sorted(folder.rglob("*")):
        rel = path.relative_to(folder)
        if path.is_symlink():
            bad.append(f"{rel} 是链接")
        elif path.is_dir():
            continue
        elif not path.is_file():
            bad.append(f"{rel} 不是普通文件")
        elif path.name != ".DS_Store":
            try:
                if settings and rel == Path("sources.json"):
                    # A local profile can point at a repository. Portable exports still
                    # follow the normal rule against absolute paths outside the root.
                    if not isinstance(json.loads(path.read_bytes()), str):
                        bad.append(f"{path} 应当是下载源字符串")
                    continue
                if path.suffix == ".view" and path.parent in (folder, folder / "Views"):
                    # A template need not specify an environment or target. The
                    # runtime checks editor schemas when loading a given view.
                    if path.stat().st_nlink != 1:
                        bad.append(f"{path} 是硬链接")
                        continue
                    value = json.loads(path.read_text(encoding="utf-8"))
                    if not isinstance(value, dict):
                        bad.append(f"{path} 需要视图对象")
                elif settings or rel.parts[0] == "Settings" or path.suffix == ".cut" or path.name in ("environment.json", "package.json", "root.json"):
                    value = json.loads(path.read_bytes())
                    if settings and rel == Path("disabled.json"):
                        if (not isinstance(value, list) or not all(isinstance(n, str) and NAME.fullmatch(n) for n in value)
                                or len(set(value)) != len(value)):
                            bad.append(f"{path} 需要不重复的停用包名列表")
                elif path.suffix == ".cti":
                    value = json.loads(json.loads(path.read_bytes())["manifest"])
                else:
                    continue
                bad += [f"{rel} 指向了外面：{s[:60]}" for s in strings(value) if OUTSIDE.search(s)]
            except (ValueError, KeyError, TypeError) as exc:
                bad.append(f"{path} 无法解析 {exc}")
    if bad:
        raise Problem("\n".join(bad[:20]))


def package(folder):
    note = json.loads((folder / "package.json").read_bytes())
    listed = {f["path"]: f for f in note["files"]}
    paths = list(listed)
    if (type(note["release"]) is not int or note["release"] < 1 or not paths
            or paths[0] != note["name"] + ".cti" or paths[1:] != sorted(paths[1:])
            or any(not p.startswith("files/") for p in paths[1:])):
        raise Problem(f"{folder} 的收据不符，请检查发行号、归档名和附件顺序")
    deps = note["requires"]
    if not isinstance(deps, list) or not all(isinstance(n, str) and NAME.fullmatch(n) for n in deps):
        raise Problem(f"{folder} 的依赖与收据不符")
    found = {p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()} - {"package.json"}
    if found != set(listed):
        raise Problem(f"{note['name']} 的文件和收据不符 {sorted(found ^ set(listed))[:3]}")
    for name, f in listed.items():
        if (folder / name).stat().st_size != f["size"] or digest(folder / name) != f["sha256"]:
            raise Problem(f"{note['name']} 内容变了 {name}")
    verify_receipt(folder, note)
    return note


def environment(folder):
    """Returns the plugins it needs, by exact content."""
    d = json.loads((folder / "environment.json").read_bytes())
    if d["format"] != ENV:
        raise Problem("环境格式不符")
    following, used = int((folder / "next").read_text()), set()
    for n in (*d["compositions"], *d["assets"]):
        if not re.fullmatch("[1-9][0-9]*", n):
            raise Problem(f"合成或素材编号无效 {n}")
    for n, want in d["compositions"].items():
        data = (folder / f"Compositions/{n}.cut").read_bytes()
        if sha(data) != want:
            raise Problem(f"合成 {n} 被改过")
        used.add(json.loads(data)["plugin"])
    for n, a in d["assets"].items():
        if not re.fullmatch(rf"Assets/{n}(?:\.[^/\\]+)?", a["file"]):
            raise Problem(f"素材 {n} 的文件路径无效")
        path = folder / a["file"]
        if path.stat().st_size != a["size"] or digest(path) != a["sha256"]:
            raise Problem(f"素材 {n} 内容变了")
    numbers = [int(n) for n in (*d["compositions"], *d["assets"])]
    if len(numbers) != len(set(numbers)) or max(numbers, default=0) >= following:
        raise Problem("编号重复，或超过了发号记录")
    if missing := used - set(d["plugins"]):
        raise Problem(f"对照表里没有 {sorted(missing)}")
    if gone := {m for ids in d["folders"].values() for m in ids} - set(numbers):
        raise Problem(f"分组里有不存在的编号 {sorted(gone)}")
    return d["plugins"]


def check(folder):
    clean(folder)
    # A full root must identify itself. Otherwise env.import interprets it
    # as a single environment and looks for environment.json one level up.
    marker = folder / "root.json"
    if marker.exists() or ((folder / "Environments").is_dir() and (folder / "Packages").is_dir()):
        if not marker.is_file():
            raise Problem("交付目录缺少 root.json，无法识别附有插件的环境")
        meta = json.loads(marker.read_bytes())
        if not isinstance(meta, dict) or meta.get("format") != ROOT:
            raise Problem("root.json 的数据目录格式不符")
    if (folder / "environment.json").exists():
        return f"环境完整，另需 {len(environment(folder))} 个插件"
    if (folder / "package.json").exists():
        return f"{package(folder)['name']} 完整"
    notes = [package(p.parent) for p in sorted(folder.rglob("package.json"))]
    have = {n["name"]: {m["digest"] for m in notes if m["name"] == n["name"]} for n in notes}
    lines = []
    for p in sorted(folder.rglob("environment.json")):
        lacking = [k for k, v in environment(p.parent).items() if v not in have.get(k, ())]
        lines.append(f"环境「{p.parent.name}」完整，" + (f"缺内容 {lacking}" if lacking else "要的插件都在"))
    # Verify the immutable package graph only. The author can choose a
    # different provider per service on every machine that opens the root.
    unmet = sorted({d for n in notes for d in n["requires"] if d not in have})
    return "\n".join([f"{len(notes)} 个包完整" + (f"，缺依赖 {unmet}" if unmet else ""), *lines])


def pack(folder, out):
    clean(folder)
    with tarfile.open(out, "x") as tar:
        whole = (folder / "root.json").exists()

        # Names start at the folder itself. Where it stood is nobody's business.
        def plain(info):
            parts = Path(info.name).parts
            if whole and len(parts) > 2 and parts[1] in ("Downloads", "Cache"):
                return None
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            return None if Path(info.name).name == ".DS_Store" else info
        tar.add(folder, folder.name, filter=plain)


def unpack(file, target):
    target.mkdir(parents=True, exist_ok=True)
    with tarfile.open(file) as tar:
        top = tar.getnames()[0].split("/")[0]
        tar.extractall(target, filter="data")
    return target / top


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    s = p.add_subparsers(dest="op", required=True)
    for op, names in dict(new="root", plugin="root file", shelf="out plugins native_assets samples", local="root name:s title:s dir", check="folder", pack="folder file", open="file target").items():
        q = s.add_parser(op)
        for n in names.split():
            q.add_argument(n.partition(":")[0], type=str if ":" in n else Path)
        if op == "local":
            q.add_argument("only", nargs="*")
        if op == "plugin":
            q.add_argument("files", nargs="?", type=Path)
    o = p.parse_args()
    try:
        if o.op == "new": new(o.root)
        elif o.op == "plugin": plugin(o.root, o.file, o.files)
        elif o.op == "shelf": shelf(o.out, o.plugins, o.native_assets, o.samples)
        elif o.op == "local": local(o.root, o.name, o.title, o.dir, o.only)
        elif o.op == "check": print(check(o.folder))
        elif o.op == "pack": pack(o.folder, o.file)
        else: print(check(unpack(o.file, o.target)))
    except Problem as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main()
