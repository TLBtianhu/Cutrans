#!/usr/bin/env python3
"""构建语音资源。公开示范音色先写作者 dist，再通过 publish.py 发布。

--samples 指向含 AISHELL-3 的作者素材目录。
--dist 只构建 ct.speech.samples，须用 --speech-api 提供 Plugins/Schemas/ct.speech.assets。
--root 安装本机资源，尚未安装 ct.speech.assets 时也需 --speech-api。
--models 指向含 Frontend 和 Models 的目录。
--adapter 指向 cutrans.gsv5.lora/1 的 .safetensors 文件，按音色指定独立包名和标题。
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
from plugins.profile_root import clone, digest


def declaration(name, title, items):
    return dict(abi=repo.ABI, name=name, title=title, icon="voice", requires=["ct.speech.assets"], exports=items)


def emit(root, name, title, items, sources, api):
    """Use the public packer for declaration validation and archive building.
    Keep the large local data files as APFS clones rather than writing them twice.
    """
    import pack
    spec = declaration(name, title, items)
    with tempfile.TemporaryDirectory(dir=os.getenv("CUTRANS_SCRATCH_DIR")) as tmp:
        base = Path(tmp)
        (base / "plugin.json").write_bytes(repo.encode(spec))
        # Resource authors need only the published contract from their target package.
        if api is None:
            from plugins.factory import PUBLIC
            archives = list((root / "Packages/ct.speech.assets").glob("*/ct.speech.assets.cti"))
            if len(archives) != 1:
                raise ValueError("请用 --speech-api 指定发行目录下 Plugins/Schemas/ct.speech.assets")
            api = base / "speech-api"
            api.mkdir()
            contract = json.loads(json.loads(archives[0].read_bytes())["manifest"])
            (api / "plugin.json").write_bytes(repo.encode({k: contract[k] for k in PUBLIC if k in contract}))
        blob = pack.build(base, None, [api])
    pack.check_exports(spec, set(sources))
    rows = []
    for rel, src in sorted(sources.items()):
        if isinstance(src, bytes):
            size, sha = len(src), repo.sha(src)
        else:
            if not src.is_file() or src.is_symlink():
                raise ValueError(f"需要普通文件 {src}")
            size, sha = src.stat().st_size, digest(src)
        rows.append(dict(path="files/" + rel, size=size, sha256=sha))
    stamp = repo.whole(json.loads(blob)["sha256"], [r["sha256"] for r in rows])
    parent = root / "Packages" / name
    dst = parent / f"1-{stamp[:8]}"
    if not (dst / "package.json").is_file():
        parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=parent) as tmp:
            stage = Path(tmp) / "package"
            for rel, src in sources.items():
                target = stage / "files" / rel
                if isinstance(src, bytes):
                    repo.write(target, src)
                else:
                    clone(src, target)
            repo.write(stage / (name + ".cti"), blob)
            rows.insert(0, dict(path=name + ".cti", size=len(blob), sha256=repo.sha(blob)))
            repo.write(stage / "package.json", repo.encode(dict(
                name=name, release=1, digest=stamp, requires=spec["requires"], files=rows)))
            stage.rename(dst)
    return dst


def sample_inputs(src):
    entries = {}
    for profile in sorted((src / "AISHELL-3").glob("*/voice.json")):
        info = json.loads(profile.read_bytes())
        name = profile.parent.name
        if info["format"] != "cutrans.gsv5.voice/1" or info["voice"] != name:
            raise ValueError(f"音色清单不符 {profile}")
        path = profile.parent.relative_to(src).as_posix()
        entries[name] = dict(title=info["name"], format="ct.speech.sample", path=path,
                             preview=path + "/" + info["samples"][0]["path"])
    if not entries:
        raise ValueError(f"没有示范音色 {src}")
    return entries, {f.relative_to(src).as_posix(): f for f in repo.attached(src / "AISHELL-3")}


def samples(root, src, api=None):
    return emit(root, "ct.speech.samples", "示范音色", *sample_inputs(src), api)


def models(root, src, api=None):
    import pack
    modes = dict(turbo="turbo", dev="dev")
    entries = {k: dict(format="ct.speech.gsv5", title=f"GPT-SoVITS V5 {k.title()}", path="speech")
               for k in modes}
    sources = {"speech/" + f.relative_to(src).as_posix(): f for section in ("Frontend", "Models")
               for f in repo.attached(src / section)}
    # Both variants share the same dictionaries and encoders. The recipe binds
    # a variant and a fingerprint of the actual model files, not a machine path.
    selected = {k: digest(v) for k, v in sorted(sources.items())
                if k.startswith(("speech/Frontend/", "speech/Models/GSV5/"))}
    if not any("/Frontend/" in k for k in selected) or not all(
            any(k.endswith("/s2Gv5" + mode + ".pth") for k in selected) for mode in modes):
        raise ValueError("需要完整 Frontend 及 GSV5 Turbo、Dev 权重")
    sources["speech/gsv5.json"] = repo.encode(dict(
        format="cutrans.gsv5.model/1", modes=modes, sha256=repo.sha(pack.encode(selected))))
    return emit(root, "ct.speech.models", "语音模型", entries, sources, api)


def adapter(root, src, name, title, api=None):
    if not repo.NAME.fullmatch(name) or name.startswith("ct."):
        raise ValueError("请选择自己的微调包名")
    return emit(root, name, title, dict(main=dict(
        format="ct.speech.lora", title=title, path="voice.safetensors")), {"voice.safetensors": src}, api)


def build_samples(dist, src, api, sdk=None):
    """Create the author's resource package directly from the licensed recordings."""
    from plugins import factory, plugin
    from plugins.publish import distinct, separate

    dist, src, api = separate(dist), separate(src), separate(api)
    sdk = separate(sdk or plugin.default_sdk(dist.parent))
    for item in (src, api, sdk):
        distinct(dist, item)
    if any((p / "package.json").is_file() and (p / "files").is_dir() for p in src.parents):
        raise ValueError(f"示范音色需要作者的原始素材目录，不能读取安装包 {src}")
    api_file = api / "plugin.json"
    if api_file.is_symlink() or factory.read(api_file).get("name") != "ct.speech.assets":
        raise ValueError(f"需要 ct.speech.assets 的公开声明 {api}")
    packer = plugin.load_packer(sdk)
    collection = src / "AISHELL-3"
    if collection.is_symlink() or any(p.is_symlink() for p in collection.rglob("*")):
        raise ValueError(f"示范音色目录不能含链接 {collection}")
    entries, sources = sample_inputs(src)
    name = "ct.speech.samples"
    spec = declaration(name, "示范音色", entries)
    target = dist / name / "any"
    if target.resolve() != target:
        raise ValueError(f"作者产物目录不能依赖链接 {target}")
    with tempfile.TemporaryDirectory(dir=os.getenv("CUTRANS_SCRATCH_DIR")) as tmp:
        base = Path(tmp)
        (base / "plugin.json").write_bytes(repo.encode(spec))
        archive = base / (name + ".cti")
        archive.write_bytes(packer.build(base, None, [api]))
        info = factory.inspect(archive, spec, "any")
        files = {"files/" + key: packer.file_sha(path) for key, path in sources.items()}
        record = dict(services=info["services"], requires=info["requires"], uses=info["uses"],
                      name=name, title=info["title"], sha256=info["sha256"], target=info["target"],
                      files=files, installWith=info["installWith"])
        plugin.save(packer, spec, target, archive, record, src, encode=repo.encode)
    return target


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    destination = p.add_mutually_exclusive_group(required=True)
    destination.add_argument("--root", type=Path, help="安装到本机用户目录")
    destination.add_argument("--dist", type=Path, help="生成作者的 ct.speech.samples 产物，不安装或发布")
    p.add_argument("--sdk", type=Path, help="--dist 使用的公开 SDK 目录")
    p.add_argument("--speech-api", type=Path, help="发行目录中的 Plugins/Schemas/ct.speech.assets")
    p.add_argument("--samples", type=Path)
    p.add_argument("--models", type=Path)
    p.add_argument("--adapter", type=Path)
    p.add_argument("--name")
    p.add_argument("--title")
    args = p.parse_args()
    try:
        if args.dist:
            if not (args.samples and args.speech_api) or args.models or args.adapter or args.name or args.title:
                p.error("--dist 只能配合 --samples、--speech-api 和可选的 --sdk 构建示范音色")
            print(build_samples(args.dist, args.samples, args.speech_api, args.sdk))
            return
        if args.sdk:
            p.error("--sdk 只用于 --dist")
        if args.adapter and not (args.name and args.title):
            p.error("--adapter 还需 --name 和 --title")
        if not (args.models or args.adapter or args.samples):
            p.error("--root 需要 --samples、--models 或 --adapter")
        if args.models:
            print(models(args.root, args.models, args.speech_api))
        if args.adapter:
            print(adapter(args.root, args.adapter, args.name, args.title, args.speech_api))
        if args.samples:
            print(samples(args.root, args.samples, args.speech_api))
    except (OSError, ValueError, LookupError, TypeError, repo.Problem) as exc:
        p.error(str(exc))


if __name__ == "__main__":
    main()
