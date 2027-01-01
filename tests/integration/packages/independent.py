"""Collect the independent Zig authors' original sources, without editing them.
Validate macOS artifacts and prepare one shared multi-target distribution."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT/"tools"))
from freeze import release, save, sha, verify, files

SOURCE = ROOT/"examples/zig_plugins"
SDK = release/"SDK"
DELIVERY = release/"Zig 独立插件"
TARGETS = ("aarch64-macos", "aarch64-linux-gnu", "x86_64-linux-gnu", "x86_64-windows-msvc")


def run(script,*args):
    subprocess.run([sys.executable, "-B", SDK/script, *args],check=True,stdout=subprocess.DEVNULL)


def write_zip(source, out):
    with zipfile.ZipFile(out,"x") as f:
        for relative in sorted(files(source)):
            info = zipfile.ZipInfo(source.name+"/"+relative)
            info.external_attr = 0o100644 << 16
            f.writestr(info,(source/relative).read_bytes(),zipfile.ZIP_DEFLATED)


def build(root, reports):
    sdk=SDK
    pkg=root/"inputs"
    pkg.mkdir()
    stage=root/DELIVERY.name
    stage.mkdir()
    apps={
        "ember.align":(SOURCE/"ember/ember.align",["--lib",SOURCE/"ember/ember.xcorr"]),
        "orbit.ident":(SOURCE/"orbit/orbit.ident",[]),
        "orbit.desk":(SOURCE/"orbit/orbit.desk",[]),
        "petal.nocturne":(SOURCE/"petal",["--lib",sdk/"deps/ct.media"]),
    }
    run("pack.py",SOURCE/"ember/ember.xcorr",pkg/"ember.xcorr.cti","--target","portable64")
    run("pack.py",sdk/"deps/ct.media",pkg/"ct.media.cti")
    for target in TARGETS:
        for name,(src,libs) in apps.items():
            run("pack.py",src,pkg/(name+"-"+target+".cti"),"--target",target,*libs)
    store=root/"bundle"
    run("bundle.py","create",store,*sorted(pkg.glob("*.cti")))
    assert len(list((store/"objects").glob("*.cti")))==18
    write_zip(store,stage/"多目标.zip")
    hashes={}
    for target in TARGETS:
        out=(stage if target==TARGETS[0] else root)/target
        run("bundle.py","extract",store,out,"--target",target,*apps)
        hashes[target]=files(out)
        assert len(hashes[target])==6
        for name in ("ember.xcorr.cti","ct.media.cti"):
            assert hashes[target][name]==sha(pkg/name)
    mac=hashes[TARGETS[0]]
    a=reports["ember"]
    for target in TARGETS:
        assert hashes[target]["ember.align.cti"]==a["packages"]["ember.align"][target]["cti"]
    assert mac["ember.xcorr.cti"]==a["packages"]["ember.xcorr"]["cti"]
    b=reports["orbit"]
    for name in ("orbit.ident","orbit.desk"):
        assert mac[name+".cti"]==b[name]
    assert mac["petal.nocturne.cti"]==reports["petal"]["cti"]
    assert mac["ct.media.cti"]==sha(release/"Plugins/ct.media.cti")
    (stage/"使用说明.md").write_text("""# 三组 Zig 独立示例

在 Apple Silicon Mac 上打开 Cutrans 0.49。进入首页的插件管理，按用途从 aarch64-macos 安装对应的文件。各组都可在空白编辑空间里新建。

- 双路时差仪先装 ember.xcorr，再装 ember.align。交换两路后延迟由正变负，撤销后恢复。参考样本可直接改，采样率只影响显示的时间单位换算。
- 夜花图先装 ct.media，再装 petal.nocturne。使用出厂工作区时切到编辑器画面再拖花心。切换取景不改花朵位置。
- 星环片头先装 orbit.ident。另装 orbit.desk 可以试独立工作区。它同时提供 GUI、属性和画布，建议用单独的测试配置。换回原来的提供者后，作品仍能打开。

前两项需要可用的编辑界面。出厂编辑界面在插件仓库里，选择 ct.gui 让安装器补齐依赖。需要使用 MCP 时单独安装 ct.mcp。

多目标.zip 供开发者用。解压后用同版公开 SDK 的 bundle.py 从 bundle 目录提取所需目标及其依赖，详见 SDK/docs/Bundles.md。一个公共计算库、一个格式声明与四个按平台生成的包共占 18 个对象。Linux 和 Windows 在这里仅核对交叉打包与按目标提取，实际执行需另测。
""")
    return stage,hashes


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--publish",action="store_true")
    authors = ("ember", "orbit", "petal")
    for author in authors:
        parser.add_argument("--" + author, type=Path, required=True, metavar="report.json",
                            help=f"Report from examples/zig_plugins/{author}/verify.py")
    args=parser.parse_args()
    seal=verify()
    reports = {}
    expected = dict(host=seal["headless"], desktop=seal["binary"], sdk=seal["archive"])
    for author in authors:
        report = json.loads(getattr(args, author).read_bytes())
        for key, digest in expected.items():
            if report[key] != digest:
                parser.error(f"{author} · {key} 与当前发行不符")
        reports[author] = report
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as scratch:
        stage,hashes=build(Path(scratch), reports)
        contents = files(stage)
        if DELIVERY.exists():
            assert contents == files(DELIVERY)
        elif args.publish:
            stage.rename(DELIVERY)
        save(Path(os.environ["CUTRANS_PROOF_DIR"])/"zig-authors.json",
             dict(sdk=seal["archive"],inputs=files(SOURCE),files=contents,targets=hashes,
                  reports={a: sha(getattr(args, a)) for a in authors}, published=DELIVERY.exists()))
        print("三位作者，四目标，六个包，18 个共享对象", DELIVERY if DELIVERY.exists() else "临时目录复验")
