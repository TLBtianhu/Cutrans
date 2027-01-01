#!/usr/bin/env python3
"""在托管任务内验证模拟用户，--host 指向已冻结的 cutrans-headless。"""
import argparse
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from plugins import profile_root as r


def command(home, *args, reject=None, data=None):
    env = dict(os.environ, CUTRANS_HOME=str(home.parent / "其他用户"), CUTRANS_SOURCE="http://127.0.0.1:1")
    p = subprocess.run([sys.executable, "-B", ROOT / "tools/plugins/studio_user.py", "--home", home, *args],
                       input=data, env=env, capture_output=True, text=True, timeout=120)
    if reject is not None:
        assert p.returncode and reject in p.stderr and "Traceback" not in p.stderr, p
        return
    assert p.returncode == 0, p.stderr
    return json.loads(p.stdout)


def emit(folder, name, title, requires=()):
    body = json.dumps(dict(abi=r.ABI, name=name, title=title, requires=requires))
    archive = folder / (name + ".cti")
    r.write(archive, r.encode(dict(manifest=body, bitcode="", sha256=r.sha(body.encode() + b"\0"))))
    r.plugin(folder, archive)
    archive.unlink()


def state(folder):
    return {p.relative_to(folder): (p.stat().st_ino, p.stat().st_mtime_ns, r.digest(p))
            for p in folder.rglob("*") if p.is_file()}


def default_source(tmp):
    """Exercise the CLI without --home in a separate, disposable checkout."""
    tools = tmp / "tools/plugins"
    tools.mkdir(parents=True)
    for name in ("__init__.py", "studio_user.py", "profile_root.py", "repository_cli.py", "publish.py"):
        shutil.copyfile(ROOT / "tools/plugins" / name, tools / name)
    env = dict(os.environ, HOME=str(tmp))
    env.pop("CUTRANS_SOURCE", None)
    cli = [sys.executable, "-B", tools / "studio_user.py"]
    probe = ["--", sys.executable, "-B", "-c",
             "import os,json; print(json.dumps([os.environ['CUTRANS_HOME'], os.getenv('CUTRANS_SOURCE')]))"]

    def run(*args):
        return json.loads(subprocess.check_output([*cli, *args], env=env, cwd=tmp))

    home, other = tmp / "dev/users/main", tmp / "dev/users/other"
    source = tmp / "dev/sources/main"
    for default in (tmp / f"Library/Application Support/Cutrans-{r.ABI}", tmp / f".local/share/cutrans{r.ABI}"):
        rejected = subprocess.run([*cli, "--home", default, "init"], env=env, cwd=tmp,
                                  text=True, capture_output=True)
        assert rejected.returncode == 2 and "独立的模拟用户目录" in rejected.stderr, rejected
        assert not default.exists()
    assert run("init")["home"] == str(home)
    assert run("--home", other, "init")["home"] == str(other)
    assert run("run", *probe) == [str(home), str(source)]
    assert run("--home", other, "run", *probe) == [str(other), None]
    env["CUTRANS_SOURCE"] = "http://127.0.0.1:1"
    assert run("run", *probe) == [str(home), env["CUTRANS_SOURCE"]]
    assert run("run", "--source", "dev/sources/other", *probe) == [str(home), str(tmp / "dev/sources/other")]
    assert not (tmp / "dev/sources").exists() and not (home / "Settings/sources.json").exists()


def exercise(tmp, host):
    default_source(tmp)
    home, public, donor = tmp / "初装", tmp / "离线/Packages", tmp / "模板"
    empty = command(home, "init")
    assert empty == dict(home=str(home), receipts=0, private=[], environments=[])
    assert command(home, "check") == empty
    assert not (home / "Views").exists()
    command(home, "init", reject="拒绝覆盖")
    command(home / "内部", "init", reject="嵌套")
    command(tmp / "未建", "run", "--", sys.executable, "-V", reject="root.json")
    assert not (tmp / "未建").exists()
    probe = "import os,json; print(json.dumps([os.environ['CUTRANS_HOME'], os.environ['CUTRANS_SOURCE']]))"
    assert command(home, "run", "--", sys.executable, "-c", probe) == [str(home), "http://127.0.0.1:1"]
    source_path = tmp / "dev/sources/main"
    source_arg = os.path.relpath(source_path)
    assert command(home, "run", "--source", source_arg, "--", sys.executable, "-c", probe) == [
        str(home), str(source_path)]
    assert not (tmp / "其他用户").exists()
    # Deliberately give the public source and the old user different package bytes.
    r.new(donor)
    emit(public.parent, "test.player", "新")
    emit(donor, "test.player", "旧")
    for name in r.PRIVATE:
        emit(donor, name, "本机", ["test.player"])
    fresh = tmp / "私人资源"
    inputs = ["init", "--packages", public, "--private-from", donor]
    before = state(donor)
    assert command(fresh, *inputs)["private"] == sorted(r.PRIVATE)
    assert state(donor) == before and set(p.name for p in public.iterdir()) == {"test.player"}
    for group in (fresh / "Packages").iterdir():
        source = (public if group.name == "test.player" else donor / "Packages") / group.name
        assert state(group).keys() == state(source).keys()
        for rel, (inode, _, stamp) in state(group).items():
            assert inode != (source / rel).stat().st_ino and stamp == r.digest(source / rel)
    assert command(tmp / "公开", "init", "--packages", public)["private"] == []
    failed = tmp / "不能留下"
    command(failed, "init", "--packages", donor / "Packages", reject="已安装目录")
    command(failed, "init", "--private-from", donor, reject="--packages")
    # A view template is private profile data, even without an environment or target.
    timeline = dict(type="ct.timeline/range", value=dict(first=1.125, span=15.799))
    template = dict(kind="template", uid="34567890-0000-4567-8123-000000000000",
                    settings=dict(states=dict(timeline=timeline)))
    (fresh / "Views").mkdir()
    (fresh / "Views/取景.view").write_bytes(r.encode(template))
    command(failed, "init", "--packages", public, "--private-from", fresh, reject="clone")
    # A running desktop or environment writer owns its lock until close.
    with (donor / ".desktop.lock").open("wb") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        command(failed, "clone", donor, reject="仍在使用")
    for layer in ("Cache", "Downloads"):
        (donor / layer / "large.dat").write_bytes(b"local")
    saved = donor / "Settings/sources.json"
    saved.write_bytes(r.encode(str(tmp / "保留的下载源")))
    command(failed, *inputs, reject="clone")
    if host:
        def invoke(root, op, **args):
            return command(root, "run", "--source", source_arg, "--", host, "run", "--isolated",
                           data=json.dumps(dict(op=op, args=args)) + "\n")
        assert invoke(donor, "repository.list")["source"] == json.loads(saved.read_bytes())
        assert invoke(home, "repository.list")["source"] == str(source_path)
        invoke(donor, "env.create", environment="现场")
    else:
        folder = donor / "Environments/现场"
        folder.mkdir()
        (folder / "next").write_text("1\n")
        (folder / "environment.json").write_bytes(r.encode(dict(format=r.ENV, id="12345678-0000-0000-0000-000000000000",
            revision=0, compositions={}, assets={}, folders={}, plugins={})))
    work = donor / "Environments/现场"
    assert (work / "environment.json").is_file()
    saved.unlink()
    command(failed, *inputs, reject="clone")
    saved.write_bytes(r.encode(str(tmp / "保留的下载源")))
    views = donor / "Views"
    views.symlink_to(fresh / "Views")
    command(donor, "check", reject="独立目录")
    views.unlink()
    views.mkdir()
    (views / "取景.view").write_bytes(r.encode(template))
    entry = dict(target=0, position={"station": "A3"}, states={}, editors={}, trail=[])
    view = dict(kind="view", uid="67890123-0000-4567-8123-000000000000",
                environment=json.loads((work / "environment.json").read_bytes())["id"],
                active="map", entries=dict(map=entry), bindings=[])
    (views / "工作.view").write_bytes(r.encode(view))
    fd = os.open(views, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        command(failed, "clone", donor, reject="仍在使用")
    finally:
        os.close(fd)
    os.link(views / "工作.view", tmp / "外部.view")
    command(failed, "clone", donor, reject="硬链接")
    (tmp / "外部.view").unlink()
    before = state(donor)
    clone = tmp / "克隆"
    report = command(clone, "clone", donor)
    assert report["environments"] == ["现场"] and report["receipts"] == 4
    assert command(clone, "check") == report
    assert state(donor) == before
    for layer in ("Downloads", "Cache"):
        assert not any((clone / layer).iterdir())
    assert not (clone / ".desktop.lock").exists()
    assert json.loads((clone / "Settings/sources.json").read_bytes()) == str(tmp / "保留的下载源")
    for source in views.iterdir():
        replica = clone / "Views" / source.name
        assert replica.read_bytes() == source.read_bytes() and not replica.samefile(source)
    broken = clone / "Views/取景.view"
    for data, reason in [(b"[", "无法解析"), (b"[]", "视图对象"), (b'{"path":"/Users/demo/file"}', "指向了外面")]:
        broken.write_bytes(data)
        command(clone, "check", reject=reason)
    broken.unlink()
    broken.symlink_to(views / "取景.view")
    command(clone, "check", reject="链接")
    broken.unlink()
    broken.write_bytes(r.encode(template))
    assert command(clone, "check") == report and state(donor) == before
    if host:
        assert invoke(clone, "env.list")["environments"] == ["现场"]
    (clone / "Environments/现场/next").write_text("0\n")
    command(clone, "check", reject="发号")
    assert state(donor) == before
    # Verification failure never installs a partial tree.
    extra = donor / "index.json"
    extra.write_text("{}")
    command(failed, "clone", donor, reject="混入")
    extra.unlink()
    link = donor / "Packages/bad"
    link.symlink_to(public)
    command(failed, "clone", donor, reject="链接")
    link.unlink()
    plugin = next(public.glob("*/*/*.cti"))
    with plugin.open("ab") as out:
        out.write(b" ")
    command(failed, "init", "--packages", public, reject="test.player")
    emit(public.parent, "local.adachi-rei", "意外混入的个人包")
    command(failed, "init", "--packages", public, reject="私人资源")
    assert not failed.exists() and not list(tmp.glob(".studio-*"))
    return dict(empty=True, private=report["private"], preserved=report["environments"],
                views=sorted(p.name for p in views.iterdir()), host=str(host) if host else None)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--host", type=Path)
    opts = p.parse_args()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as folder:
        result = exercise(Path(folder), opts.host)
    (Path(os.environ["CUTRANS_PROOF_DIR"]) / "studio-user.json").write_bytes(r.encode(result))
    print("模拟用户创建、隔离、克隆、核对与启动通过", result)
