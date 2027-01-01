"""Build disposable repository cases from the exact files created by each test."""
import json
import os
from pathlib import Path


def scratch_only(path):
    if not path.resolve().is_relative_to(Path(os.environ["CUTRANS_SCRATCH_DIR"]).resolve()):
        raise ValueError(f"测试数据必须放在任务临时目录内 {path}")


def publish_archives(destination, archives, *, attachments=None, catalogue=None):
    from plugins import repository_cli as repo

    scratch_only(destination)
    items, presets = [], {}
    for path in sorted(archives):
        scratch_only(path)
        spec, archive = repo.read_archive(path)
        name = spec["name"]
        assert path.stem == name
        target = repo.archive_target(path, archive)
        if catalogue is not None:
            row = catalogue[name]
            repo.check_links(name, row)
            assert row["target"] == target and row["sha256"] == repo.sha(path.read_bytes()), name
            assert all(row[key] == spec.get(key, []) for key in repo.DECLARATIONS), name
            presets[name] = row["installWith"]
        files = [(path.name, path)]
        root = (attachments or {}).get(name)
        if root:
            scratch_only(root)
            files.extend((f"files/{f.relative_to(root).as_posix()}", f) for f in repo.attached(root))
        digest = repo.whole(archive["sha256"], [repo.sha(f.read_bytes()) for _, f in files[1:]])
        items.append((spec, digest, target, "", files))
    if catalogue is not None:
        assert set(catalogue) == set(presets)
    return repo.publish(destination, items, presets)


def publish_weights(destination, source, note=""):
    from plugins import repository_cli as repo

    name = "dev.weights"
    spec = json.dumps(dict(abi=repo.ABI, name=name, title="样本", description=note), ensure_ascii=False)
    archive = source.with_name(name + ".cti")
    scratch_only(archive)
    repo.write(archive, repo.encode(dict(manifest=spec, bitcode="", sha256=repo.sha(spec.encode() + b"\0"))))
    published = publish_archives(destination, [archive], attachments={name: source})
    assert published == [name]
    return name
