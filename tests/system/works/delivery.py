"""Reopen a delivered environment from an empty profile using the actual signed programs."""
import argparse
import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import only_services, prepare_services
import disk

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools"))
from freeze import app, binary, build, digest, headless, release, require, save, sha, verify
from delivery.signal_av import pcm


def open_copy(folder, work, directory, proof):
    sys.path.insert(0, str(directory / "SDK"))
    from client import Client
    host, gui = (directory / app / name for name in (headless, binary))
    home = work / "profile"
    label = "空配置接手"
    env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work)+"/", CUTRANS_HOME=str(home))
    env.pop("CUTRANS_RUNTIME", None)
    inner, = (folder / "Environments").iterdir()
    before = disk.files(folder)
    doc = disk.read(inner)
    require(doc["comps"]["1"]["plugin"] == "ct.edit", "需要以 ct.edit 作为 1 号合成的全片环境")
    require(set(disk.packages(folder)) == set(doc["packages"]), "随附的插件和对照表不符")
    for archive in folder.glob("Packages/*/*/*.cti"):
        require(sha(archive) == sha(directory / "Plugins" / archive.name), "环境含非本次插件 " + archive.name)
    prepare_services(host, home, env=env)
    c = Client(host, home=home, mode="isolated")
    c.env = env
    with c:
        require(only_services(c), "安装配置非空")
        c.call("env.import", environment=label, path=str(folder))
        space = c.call("open", environment=label)["space"]
        state = c.call("state", space=space)
        require(state["revision"] == doc["revision"], "导入丢失修订")
        def observe(signal):
            return c.call("observe", space=space, id=1, request=dict(t=36, rate=48000, frames=4096,
                                                                           width=320, height=180, signal=signal))
        full, audio, image = (observe(s) for s in ("both", "audio", "image"))
        require("image" not in audio and "audio" not in image, "单信号仍求值了另一端")
        require(audio["audio"] == full["audio"] and any(pcm(audio)), "音频不同或全静音")
        png = base64.b64decode(image["image"], validate=True)
        require(image["image"] == full["image"] and png.startswith(b"\x89PNG"), "选择画面改变了结果")
        require(c.call("env.flush", space=space)["savedRevision"] == doc["revision"], "保存修订不一致")
    profile = home / "Environments" / label
    stamp = disk.stamp(profile)
    shot = proof / "交接桌面.png"
    run = subprocess.check_output([gui, "--silent", "--studio", "--environment", label, "--id", "1",
                                   "--nanoui-dark", f"--nanoui-snapshot={shot}"],
                                  env=env, cwd=work, timeout=80)
    view = json.loads(run)
    require(not view["message"] and view["revision"] == doc["revision"] and view["id"] == 1, "打开全片失败")
    require(stamp == disk.stamp(profile), "预览重写了环境")
    require(disk.files(folder) == before and disk.files(profile) == disk.files(inner), "导入重开改写了内容")
    return dict(environment=sha(inner / "environment.json"), revision=doc["revision"], compositions=len(doc["comps"]),
                materials=len(doc["assets"]), seconds=36, image=digest(png), audio=digest(pcm(audio)),
                screenshot=sha(shot), desktop=view)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--environment", type=Path, default=ROOT / f"out/works/急性恋愛中毒 · 构建 {build}/作品环境")
    args = p.parse_args()
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    rec = verify()
    subprocess.run([sys.executable, "-B", ROOT / "tools/plugins/factory.py", "--sdk", release / "SDK",
                    "--out", release / "Plugins", "--check"], check=True)
    packages = {p.stem: sha(p) for p in (release / "Plugins").glob("*.cti")}
    summary = dict(version=rec["version"], archive=rec["archive"], packages=packages)
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        summary["handoff"] = open_copy(args.environment.resolve(), Path(tmp).resolve(), release, proof)
    save(proof / "delivery.json", summary)
    print("交付复验通过", summary["version"], len(packages), "包，空配置 MCP 导入与桌面重开通过")


if __name__ == "__main__":
    main()
