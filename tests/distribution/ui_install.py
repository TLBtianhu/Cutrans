"""Install the desktop and EQ through NanoUI's HTTP catalogue, then reopen offline.

python3 -B tools/dev_task.py run TASK -- python3 -B tests/distribution/ui_install.py
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests/system"), str(ROOT / "tests/isolation"), str(ROOT / "tools")]
import clean
import disk
from desktop.geometry import surface
from eq_flow import requests, serve
import freeze
from plugins import repository_cli

GUI = {"ct.gui", "ct.timeline", "ct.ui.schema", "ct.ui.canvas"}
EQ = "ct.fx.equalizer"
EDITOR = EQ + ".editor"
AUDIO = {EQ, "ct.processor", "ct.sound"}


def desktop(stage, label, script, report, *, port=None, light=False):
    """Allow the studio's own local attachment socket in the isolated recipient."""
    exe = stage / "Applications" / freeze.app / freeze.binary
    env = clean.recipient_env(stage)
    command = clean.command(exe, stage, port)
    key = freeze.digest(os.fsencode(env["CUTRANS_HOME"]))[:32]
    socket = f"/private/tmp/cutrans32-{os.geteuid()}-{key}"
    parents = " ".join(f"(literal {json.dumps(str(p))})" for p in stage.parents)
    command[-2] += f"""
(allow file-read-metadata (literal "/tmp") (literal "/private/tmp") {parents})
(allow file-read* file-write* (subpath "{socket}"))
(allow network* (local unix-socket (subpath "{socket}")))"""
    shot, targets = stage / f"{label}.png", stage / f"{label}.json"
    result = subprocess.run([*command, "--silent", "--nanoui-light" if light else "--nanoui-dark",
                             f"--nanoui-snapshot={shot}", f"--nanoui-script={script};targets:{targets}"],
                            cwd=stage, env=env, text=True, capture_output=True, timeout=60)
    assert result.returncode == 0, (label, result.stderr[:2000])
    state = json.loads(result.stdout)
    assert not state["message"] and not state["layoutIssue"], (label, state)
    items = json.loads(targets.read_bytes())
    ui = {row["id"]: row for row in items}
    assert len(ui) == len(items)
    with shot.open("rb") as png:
        assert png.read(8) == b"\x89PNG\r\n\x1a\n"
        png.seek(16)
        size = struct.unpack(">II", png.read(8))
    report["windows"][label] = dict(zone=state["zone"], packages=state["packages"], size=size,
                                    offline=port is None, png=freeze.sha(shot))
    return state, ui


def verify_install(repo, rows, home, installed, added, hits):
    """Check each response path against the exact edition in the user's receipt."""
    packages = disk.packages(home)
    assert packages.keys() == installed, packages.keys() ^ installed
    expected = {"index.json"}
    notes = {}
    for name in sorted(added):
        note, = packages[name]
        release = repository_cli.releases(repo, rows[name])[0]
        folder = home / "Packages" / name / f"{note['release']}-{note['digest'][:8]}"
        repository_cli.verify_receipt(folder, note, release)
        assert all(note[k] == release[k] for k in ("release", "digest", "requires")), name
        assert note["files"] == [{k: f[k] for k in ("path", "size", "sha256")} for f in release["files"]]
        expected.add(f"packages/{name}.json")
        for f in release["files"]:
            for part in f["parts"]:
                key = part["object"]
                expected.add(f"objects/{key[:2]}/{key}")
        notes[name] = note
    assert set(hits) == expected, expected ^ set(hits)
    return notes


def exercise(base, repo, work, proof):
    seal = freeze.check_delivery(base)
    stage = work / "recipient"
    home, apps = stage / "User", stage / "Applications"
    shutil.copytree(base / freeze.app, apps / freeze.app)
    freeze.check_signatures(apps)
    assert list(stage.iterdir()) == [apps] and list(apps.iterdir()) == [apps / freeze.app]
    assert freeze.files(apps / freeze.app) == seal["app"]
    catalog = repo / "index.json"
    rows = {p["name"]: p for p in repository_cli.load(repo)["packages"]}
    report = dict(version=seal["version"], binary=seal["binary"], index=freeze.sha(catalog),
                  catalogueSize=len(rows), windows={}, receipts={}, http={})
    choose = "id:studio/plugins;id:library/available"
    state, ui = desktop(stage, "empty", choose, report)
    assert state["zone"] == "plugins" and state["packages"] == 0 and not disk.packages(home)
    assert not ui["repository/source"]["value"] and not clean.native(home)
    with serve(repo, work) as (port, log):
        url = report["source"] = f"http://127.0.0.1:{port}"
        for label, name, added in (("desktop", "ct.gui", GUI), ("equalizer", EDITOR, AUDIO | {EDITOR})):
            before = requests(log)
            action = "download/" + name
            script = choose
            if label == "desktop":
                script += f";id:repository/source;type:{url};key:enter"
            listing = stage / f"{label}-catalog.json"
            script += f";live:0.7;id:repository/search;type:{name};targets:{listing};id:{action};live:1.5"
            state, ui = desktop(stage, label, script, report, port=port, light=label == "desktop")
            button, = [row for row in json.loads(listing.read_bytes()) if row["id"] == action]
            assert button["action"] == "install" and button["available"] and not button["occludedPixels"]
            assert state["zone"] == "plugins" and state["packages"] == len(report["receipts"]) + len(added)
            assert ui["repository/source"]["value"] == json.loads((home / "Settings/sources.json").read_bytes()) == url
            assert ui["download/status"]["value"] == "ready" and ui[action]["action"] == "locate"
            report["windows"][label].update(button=button["visiblePixels"], status=ui["download/status"]["label"])
            hits = report["http"][label] = requests(log)[len(before):]
            report["receipts"].update(verify_install(repo, rows, home, report["receipts"].keys() | added, added, hits))
    installed = disk.stamp(home / "Packages")
    state, ui = desktop(stage, "enabled", f"id:studio/plugins;click:{EQ}", report, light=True)
    assert state["zone"] == "plugins" and ui["library/disable"]["available"] and "library/enable" not in ui
    environment = home / "Environments/均衡"
    create = f"click:新环境名称;type:均衡;click:新建并打开;id:composition/new;id:plugin/{EQ}"
    for label, script in (("create", create), ("reopen", "id:environment/均衡;id:composition/1")):
        state, ui = desktop(stage, label, script + ";live:0.6", report, light=label == "reopen")
        assert (state["zone"], state["route"], state["id"], state["revision"]) == ("space", "stage", 1, 1)
        calls = {k: state["services"][k]["calls"] for k in ("gui", "schema", "canvas")}
        assert all(calls.values()), calls
        image = surface(ui, "image/stage")
        assert image["label"] == EDITOR + "/main" and image["pixels"] == image["visiblePixels"]
        window = report["windows"][label]
        box = image["pixels"]
        assert 0 <= box["x"] < box["x"] + box["w"] <= window["size"][0]
        assert 0 <= box["y"] < box["y"] + box["h"] <= window["size"][1]
        window.update(editor=image["label"], pixels=box, calls=calls, revision=state["revision"])
        if label == "create":
            saved = disk.stamp(environment)
            content = disk.read(environment)
            assert content["comps"]["1"]["plugin"] == EQ
            assert content["packages"] == {name: rows[name]["digest"] for name in AUDIO}
            report["environment"] = content["packages"]
    assert report["windows"]["create"]["pixels"] == report["windows"]["reopen"]["pixels"]
    assert disk.stamp(environment) == saved and disk.stamp(home / "Packages") == installed
    assert freeze.sha(catalog) == report["index"] and freeze.files(apps / freeze.app) == seal["app"]
    proof.mkdir(exist_ok=True)
    for label in report["windows"]:
        shutil.copyfile(stage / f"{label}.png", proof / f"{label}.png")
    freeze.save(proof / "results.json", report)
    print(f"{report['version']} · NanoUI 从 {url} 下载 {len(report['receipts'])} 包并离线重开均衡，记录见 {proof}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", type=Path, default=freeze.release)
    parser.add_argument("--repo", type=Path, help="默认使用所选发行目录中的插件仓库")
    args = parser.parse_args()
    if not __debug__ or not os.getenv("CUTRANS_SCRATCH_DIR") or not os.getenv("CUTRANS_PROOF_DIR"):
        parser.error("请在托管任务内运行并开启 Python 断言")
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        repo = args.repo or args.dir / "插件仓库"
        exercise(args.dir.resolve(), repo.resolve(), Path(tmp).resolve(), Path(os.environ["CUTRANS_PROOF_DIR"]) / "gui-install")
