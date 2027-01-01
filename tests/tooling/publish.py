#!/usr/bin/env python3
"""Exercise isolated author builds, selective publication, HTTP and independent offline copies."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from plugins import profile_root, repository_cli as repo


def main(work, sdk):
    author, source, home = work / "author", work / "source", work / "user"
    dist, offline = author / "dist", work / "offline/Packages"
    profile_root.new(home)
    private = home / "Settings/private.json"
    repo.write(private, b'{"sample":"private"}')
    env = dict(os.environ, CUTRANS_HOME=str(home), CUTRANS_PROVIDERS='{"canvas":"not.for.publication"}')
    python = [sys.executable, "-B"]
    build = [*python, ROOT / "tools/plugins/plugin.py", "build", "--plugins", author, "--sdk", sdk]
    tool = [*python, ROOT / "tools/plugins/publish.py"]
    publish = [*tool, "publish", "--dist", dist, "--repo", source, "--sdk", sdk]
    export = [*tool, "export", "--repo", source, "--output", offline]

    def run(*cmd, error=None):
        out = subprocess.run(cmd, env=env, cwd=work, capture_output=True, text=True)
        if error is not None:
            assert out.returncode and error in out.stderr, (cmd, out.stdout, out.stderr)
        elif out.returncode:
            raise AssertionError((cmd, out.stdout, out.stderr))
        return out.stdout

    def rows():
        return {r["name"]: r for r in repo.load(source)["packages"]}

    def tree(folder):
        return {f.relative_to(folder).as_posix(): repo.sha(f.read_bytes()) for f in folder.rglob("*") if f.is_file()}

    profile_before = tree(home)
    for name in ("ct.gui", "ct.timeline", "ct.ui.canvas", "ct.ui.schema", "ct.pan"):
        shutil.copytree(ROOT / "plugins/src" / name, author / "src" / name)
    data = author / "src/demo.data/files/nested/a.txt"
    for name in ("demo.data", "demo.consumer"):
        spec = dict(name=name, title=name, abi=repo.ABI)
        if name == "demo.consumer":
            spec["requires"] = ["demo.data"]
        repo.write(author / "src" / name / "plugin.json", repo.encode(spec))
    repo.write(data, b"one")
    repo.write(data.with_name("empty"), b"")
    repo.write(data.with_name("fixed"), b"unchanged")
    run(*build, "--all")
    run(*publish, error="包名")
    run(*publish, "--repo", home / "source", "--all", error="用户数据目录")
    run(*publish, "--repo", dist / "source", "--all", error="独立")
    assert not source.exists() and tree(home) == profile_before
    author_before = tree(dist)
    run(*publish, "demo.consumer", "ct.gui")
    first = rows()
    assert set(first) == {"demo.consumer", "demo.data", "ct.timeline", "ct.ui.canvas", "ct.ui.schema", "ct.gui"}
    assert first["ct.gui"]["installWith"] == {"schema": "ct.ui.schema", "canvas": "ct.ui.canvas"}
    assert tree(dist) == author_before and tree(home) == profile_before
    before = tree(source)
    run(*publish, "ct.gui")
    assert tree(source) == before

    # Fault injection after the first replacement must preserve the previous release.
    original = Path.replace
    def fail_index(path, destination):
        if destination == source / "index.json":
            raise OSError("index write interrupted")
        return original(path, destination)

    with patch.object(Path, "replace", fail_index):
        try:
            repo.commit(source, {source / "packages/demo.data.json": b"new", source / "index.json": b"index"})
        except OSError as exc:
            assert str(exc) == "index write interrupted"
        else:
            raise AssertionError("未触发写入失败")
    assert tree(source) == before

    # An explicit publication of a consumer must not release a newer local dependency.
    repo.write(data, b"two")
    run(*build, "demo.data")
    assert tree(source) == before
    run(*publish, "demo.consumer")
    assert tree(source) == before
    asset = dist / "demo.data/any/files/nested/a.txt"
    asset.write_bytes(b"wrong")
    run(*publish, "demo.data", error="附件")
    asset.unlink()
    asset.symlink_to(private)
    run(*publish, "demo.data", error="链接")
    asset.unlink()
    asset.write_bytes(b"two")
    assert tree(source) == before
    run(*publish, "demo.data")
    second = rows()
    assert first["demo.data"]["release"] == 1 and second["demo.data"]["release"] == 2
    assert all(second[n] == v for n, v in first.items() if n != "demo.data")
    after = tree(source)
    assert {k for k in before if before[k] != after[k]} == {"index.json", "packages/demo.data.json"}
    asset.rename(asset.with_name("b.txt"))
    record_path = dist / "demo.data/any/build.json"
    record = json.loads(record_path.read_bytes())
    record["files"]["files/nested/b.txt"] = record["files"].pop("files/nested/a.txt")
    repo.write(record_path, repo.encode(record))
    run(*publish, "demo.data", error="附件路径")
    assert tree(source) == after
    run(*build, "demo.data")
    run(*publish, "--all")
    assert rows()["ct.pan"]["platform"] == "portable64"
    policy = work / "policy.json"
    repo.write(policy, repo.encode({"ct.gui": {"canvas": "ct.ui.schema"}}))
    unchanged = tree(source)
    run(*publish, "ct.gui", "--policy", policy, error="推荐实现")
    assert tree(source) == unchanged
    run(*tool, "check", "--repo", source)

    # An independent offline Packages tree is materialized only from published parts.
    dist.rename(work / "author-away")
    run(*export, "--all")
    assert tree(home) == profile_before
    assert profile_root.check(offline) == f"{len(rows())} 个包完整"
    assert next(offline.glob("demo.data/*/files/nested/a.txt")).read_bytes() == b"two"
    run(*export, "--all", error="离线包目标")
    run(*export, "--output", work / "subset", "demo.consumer")
    assert {p.name for p in (work / "subset").iterdir()} == {"demo.consumer", "demo.data"}

    log = work / "requests.log"
    with log.open("w") as requests:
        server = subprocess.Popen([*tool, "serve", "--repo", source, "--port", "0"],
                                  cwd=work, env=env, stdout=subprocess.PIPE, stderr=requests, text=True)
        try:
            address = server.stdout.readline().strip()
            assert address.startswith("http://127.0.0.1:"), address
            manager = repo.Manager(home, [address])
            assert manager.install(["demo.consumer"]) == ["demo.data", "demo.consumer"]
            current = next(home.glob("Packages/demo.data/2-*/files/nested/fixed"))
            current.write_bytes(b"corrupted")
            assert manager.install(["demo.data@" + first["demo.data"]["digest"]]) == ["demo.data"]
            assert next(home.glob("Packages/demo.data/1-*/files/nested/fixed")).read_bytes() == b"unchanged"
            current.write_bytes(b"unchanged")
            assert sorted(f.read_bytes() for f in home.glob("Packages/demo.data/*/files/nested/a.txt")) == [b"one", b"two"]
            repo.write(source / "unpublished.txt", b"unpublished")
            for method in ("GET", "HEAD"):
                try:
                    urllib.request.urlopen(urllib.request.Request(address + "/unpublished.txt", method=method))
                except urllib.error.HTTPError as exc:
                    assert exc.code == 404
                else:
                    raise AssertionError("HTTP 暴露了未发布的文件")
            (source / "unpublished.txt").unlink()
        finally:
            server.terminate()
            server.wait(timeout=10)
    requests = log.read_text()
    assert "GET /index.json HTTP/1.1" in requests and "GET /objects/" in requests and "GET /packages/demo.data.json" in requests
    source.rename(work / "source-away")
    assert profile_root.check(offline) == f"{len(second) + 1} 个包完整"
    assert profile_root.check(home) == "3 个包完整"
    report = dict(packages=len(second) + 1, dependencyUpdate=[first["demo.data"]["digest"], second["demo.data"]["digest"]],
                  unchangedPackages=sorted(set(first) - {"demo.data"}), offline=profile_root.check(offline),
                  httpGet=requests.count('"GET /'), receipts=profile_root.check(home))
    repo.write(Path(os.environ["CUTRANS_PROOF_DIR"]) / "publication.json", repo.encode(report))
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk", type=Path, default=ROOT / "sdk")
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        main(Path(tmp).resolve(), parser.parse_args().sdk.resolve())
