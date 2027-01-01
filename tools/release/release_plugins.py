#!/usr/bin/env python3
"""从本次冻结的 SDK 生成出厂归档、全新仓库与离线安装包。

在托管任务运行 python3 -B tools/release/release_plugins.py。默认保留原作者
dist，传 --keep-dist 才把通过验收的各个目标另存为作者当前产物。
脚本不安装插件，不覆盖旧的发行目录、其他模拟仓库或用户配置。
"""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import freeze
from plugins import factory, plugin, repository_cli as repo

ROOT = freeze.root
OUTPUTS = ("Plugins", "插件仓库", "Packages")


def run(tool, *args, sdk):
    subprocess.run([sys.executable, "-B", ROOT / tool, *args], check=True,
                   env=dict(os.environ, CUTRANS_TEST_SDK=str(sdk)), cwd=ROOT)


def make_dist(sdk, author, archives, assets):
    """Only attach the native engine and sample voices chosen for release."""
    plan = plugin.Plan(sdk, author, None)
    for name, (folder, spec) in plan.packages.items():
        archive = archives / (name + ".cti")
        native = name in factory.NATIVE_PACKAGES
        files = assets / name if native else folder / "files"
        record = plan.record(name, archive, plugin.attachments(plan.pack, files))
        if native:
            factory.require(record["files"], f"缺少 {name} 本机库附件")
        plugin.save(plan.pack, spec, plan.location(name), archive, record, files)
        plan.check(name)
    run("tools/plugins/speech_resources.py", "--sdk", sdk, "--dist", author / "dist",
        "--samples", assets / "ct.speech.samples", "--speech-api",
        archives / "Schemas/ct.speech.assets", sdk=sdk)
    return plan


def keep(plan):
    """The standard author writer preserves other packages and target directories."""
    for path in sorted((plan.plugins / "dist").glob("*/*/build.json")):
        folder = path.parent
        record = factory.read(path)
        cti = folder / (record["name"] + ".cti")
        spec, _ = repo.read_archive(cti)
        dest = ROOT / "plugins/dist" / record["name"] / record["target"]
        plugin.save(plan.pack, spec, dest, cti, record, folder / "files",
                    encode=repo.encode if record["name"] == "ct.speech.samples" else factory.encoded)
        factory.require(factory.tree(dest) == factory.tree(folder), f"作者构建记录不符 {dest}")


def assemble(work, keep_dist):
    base = freeze.release
    for name in OUTPUTS:
        factory.require(not os.path.lexists(base / name), f"已有交付，不能覆盖 {base / name}")
    seal = freeze.verify()
    sources = factory.snapshot(base / "SDK", ROOT / "plugins")
    sdk, author = factory.stage(base / "SDK", ROOT / "plugins", sources, work / "inputs")
    sys.path.insert(0, str(sdk))
    archives, server, offline = (work / name for name in OUTPUTS)
    index = factory.process(sdk, author, archives, False)
    factory.require(len(index) == factory.FACTORY_COUNT, "出厂包数量和清单不符")
    plan = make_dist(sdk, author, archives, ROOT / "plugins/assets")
    run("tools/plugins/publish.py", "publish", "--sdk", sdk, "--dist", author / "dist",
        "--repo", server, "--all", sdk=sdk)
    run("tools/plugins/publish.py", "check", "--repo", server, sdk=sdk)
    run("tools/plugins/publish.py", "export", "--repo", server, "--output", offline, "--all", sdk=sdk)
    factory.process(base / "SDK", ROOT / "plugins", archives, True)
    freeze.verify()
    moved = []
    try:
        for name in OUTPUTS:
            dest = base / name
            factory.require(not os.path.lexists(dest), f"已存在 {dest}")
            (work / name).rename(dest)
            moved.append(dest)
        run("tests/release_layout.py", "--compare-sources", sdk=sdk)
    except BaseException:
        for dest in reversed(moved):
            dest.rename(work / dest.name)
        raise
    if keep_dist:
        keep(plan)
    report = dict(version=seal["version"], sdk=seal["archive"], packages=len(index),
                  sources=freeze.sha(base / "Plugins/sources.json"),
                  factory=freeze.sha(base / "Plugins/index.json"),
                  repository=freeze.sha(base / "插件仓库/index.json"), keptDist=keep_dist)
    freeze.save(Path(os.environ["CUTRANS_PROOF_DIR"]) / "release-plugins.json", report)
    print(report)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--keep-dist", action="store_true", help="同时更新 plugins/dist 对应目标")
    args = parser.parse_args()
    if not os.environ.get("CUTRANS_SCRATCH_DIR") or not os.environ.get("CUTRANS_PROOF_DIR"):
        parser.error("请通过 tools/dev_task.py run 执行")
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as temp:
        assemble(Path(temp).resolve(), args.keep_dist)
