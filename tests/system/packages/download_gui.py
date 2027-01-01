"""Exercise the desktop's real installer against a local catalogue and throttled localhost."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "tools"), os.environ.get("CUTRANS_TEST_SDK", str(ROOT / "sdk"))]
from client import Client, ToolError
from freeze import app, binary, release, save, sha
from plugins.repository_cli import serve


def check(work, desktop, runtime, repo, plugins):
    proof = Path(os.environ["CUTRANS_PROOF_DIR"]) / "download"
    proof.mkdir(exist_ok=True)
    home = work / "home"
    env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/",
               CUTRANS_HOME=str(home), CUTRANS_SOURCE=str(repo))
    if runtime is not None:
        env["CUTRANS_RUNTIME"] = str(runtime)
    else:
        env.pop("CUTRANS_RUNTIME", None)
    rows = {p["name"]: p for p in json.loads((repo / "index.json").read_bytes())["packages"]}
    report = dict(desktop=sha(desktop), steps={})
    choose = "id:studio/plugins;id:library/available;live:0.45"
    subject = "ct.ai.image"
    expected = set()

    def include(name):
        if name not in expected:
            expected.add(name)
            for dep in rows[name]["requires"]:
                include(dep)

    include(subject)
    assert len(expected) > 1

    def targets(path):
        entries = json.loads(path.read_bytes())
        index = {item["id"]: item for item in entries}
        assert len(index) == len(entries), list(index)
        return index

    def stage(label, script, *, source=repo, profile=home, dark=True):
        result = work / (label + ".json")
        out = proof / (label + ".png")
        cmd = [desktop, "--silent", "--nanoui-dark" if dark else "--nanoui-light",
               f"--nanoui-snapshot={out}", f"--nanoui-script={script};targets:{result}"]
        task = subprocess.run(cmd, cwd=work, env=dict(env, CUTRANS_HOME=str(profile), CUTRANS_SOURCE=str(source)),
                              text=True, capture_output=True, timeout=60)
        assert task.returncode == 0, (label, task.stderr[:3000])
        state = json.loads(task.stdout)
        assert state["zone"] == "plugins" and not state["message"], (label, state)
        controls = targets(result)
        progress = controls.get("download/status", {})
        report["steps"][label] = dict(packages=state["packages"], status=progress.get("value"), label=progress.get("label"))
        assert out.stat().st_size > 1000
        return state["packages"], controls

    # Verify the very first interaction from the home screen without an
    # existing MCP connection, GUI provider, authoring plugin or environment.
    empty = work / "empty"
    count, ui = stage("empty", choose, profile=empty)
    assert count == 0
    download_gui = choose + ";id:repository/search;type:ct.gui;id:download/ct.gui;live:1"
    count, ui = stage("desktop-only", download_gui, profile=empty)
    installed = {p.parent.parent.name for p in (empty / "Packages").glob("*/*/package.json")}
    assert count == 4 and installed == {"ct.gui", "ct.timeline", "ct.ui.schema", "ct.ui.canvas"}, (report, installed)
    assert ui["download/status"]["value"] == "ready" and ui["download/ct.gui"]["action"] == "locate"
    report["desktopOnly"] = sorted(installed)

    services = prepare_services(desktop.with_name('cutrans-headless'), home, env=env, services="mcp")
    expected.update(services)
    def inspect(enabled):
        client = Client(desktop.with_name("cutrans-headless"), home=home, mode="isolated")
        client.env.update(env)
        with client as c:
            installed = {item["name"]: item for item in c.call("library")["packages"]}
            assert set(installed) == expected
            assert all(installed[p]["digest"] == rows[p]["digest"] for p in expected)
            assert installed[subject]["enabled"] is enabled
            assert subject in [pkg["name"] for pkg in c.call("plugins")["plugins"]]
            if not enabled:
                space = c.call("blank")["space"]
                try:
                    c.call("create", space=space, plugin=subject)
                except ToolError as err:
                    assert err.payload["err"] == "PluginDisabled", err.payload
                else:
                    raise AssertionError("disabled plugin created a new composition")

    # Changing the source in the address field must invalidate the previous list.
    editing = work / "editing-source.json"
    count, ui = stage("invalid-source", choose + f";id:repository/source;type:{work}/missing;targets:{editing};key:enter;live:0.35")
    assert not targets(editing)[f"download/{subject}"]["enabled"]
    assert count == len(services) and ui["download/status"]["value"] == "failed", ui["download/status"]
    assert f"download/{subject}" not in ui
    count, ui = stage("catalog", choose + ";id:repository/source;key:backspace;key:enter;live:0.45")
    assert count == len(services) and ui["download/" + subject]["action"] == "install"
    assert not (home / "Settings/sources.json").exists()
    download = choose + f";id:repository/search;type:{subject};id:download/{subject};live:1"
    count, ui = stage("download", download)
    assert count == len(expected) and ui["download/status"]["value"] == "ready", report
    assert ui["download/" + subject]["action"] == "locate"
    inspect(True)
    count, ui = stage("disabled", "resize:840x600;" + choose + f";id:download/{subject};id:library/disable", dark=False)
    assert "library/enable" in ui and "library/disable" not in ui
    inspect(False)
    count, ui = stage("enabled", f"id:studio/plugins;click:{subject};id:library/enable")
    assert "library/disable" in ui and "library/enable" not in ui
    inspect(True)
    _, ui = stage("shared-library", "id:studio/plugins;click:ct.media")
    assert "library/enable" not in ui and "library/disable" not in ui

    # The transfer starts with MLX. Its status should still name the selected package.
    assert rows["ct.speech.asr"]["requires"] == ["ct.mlx"]
    with serve(repo, port=0, slow=0.75, quiet=True) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        before = work / "running.json"
        try:
            script = (choose + ";id:repository/search;type:ct.speech.asr;id:download/ct.speech.asr;live:0.6;"
                      f"targets:{before};snap:{proof / 'running.png'};id:library/installed;"
                      "id:download/cancel;live:1.4")
            count, ui = stage("cancelled", script, source=f"http://127.0.0.1:{server.server_port}")
        finally:
            server.shutdown()
            worker.join(5)
    progress = targets(before)["download/status"]
    assert progress["value"] == "running" and "/" in progress["label"] and "ct.speech.asr" in progress["label"], progress
    assert count == len(expected) and ui["download/status"]["value"] == "cancelled", report
    report["steps"]["running"] = dict(label=progress["label"])
    inspect(True)

    # Bulk installation keeps valid packages and identifies the broken file.
    mixed = work / "mixed"
    mixed.mkdir()
    (mixed / "damaged.cti").write_bytes(b"broken")
    (mixed / "other.cti").write_bytes((plugins / "ct.ai.video.cti").read_bytes())
    count, ui = stage("partial", f"id:studio/plugins;click:按路径;click:输入 .cti 文件或文件夹的绝对路径;type:{mixed};key:enter;live:0.6")
    assert count == len(expected) + 1 and ui["download/status"]["value"] == "failed", report
    assert "damaged.cti" in ui["download/status"]["label"]
    count, ui = stage("factory", "id:studio/installFactory;live:4", profile=work / "fresh")
    assert count == len(list((plugins.parent / "Packages").glob("*/*/package.json"))) and ui["download/status"]["value"] == "ready", report
    save(proof / "results.json", report)
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--desktop", type=Path, default=release / app / binary)
    parser.add_argument("--runtime", type=Path)
    parser.add_argument("--repo", type=Path, default=release / "插件仓库")
    parser.add_argument("--plugins", type=Path, default=release / "Plugins")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        check(Path(tmp), args.desktop.resolve(), args.runtime and args.runtime.resolve(), args.repo.resolve(), args.plugins.resolve())
