"""Exercise actual NanoUI controls, attached MCP, and offline .view edits across process exits."""
import argparse
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from desktop import handover
import disk
from sdk_fixture import copy_sdk

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools"))
from freeze import app, binary, headless, save, sha

PANEL = ["id:studio/views", "id:menu/mount/files"]
RESUME = ["id:resume/" + handover.NAME, "live:0.6"]


def driver(paths, work, proof, *, prepare=handover.prepare):
    sdk = copy_sdk(paths.sdk, work / "sdk")
    sys.path.insert(0, str(sdk))
    from client import Client, install_services

    home = work / "user"
    env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/",
               CUTRANS_HOME=str(home))
    env.pop("CUTRANS_RUNTIME", None)
    if paths.runtime:
        env["CUTRANS_RUNTIME"] = str(paths.runtime)
    install_services(paths.host, home, paths.services, env=env)

    def connect(mode):
        client = Client(paths.host, home=home, mode=mode)
        client.env = env
        return client

    (first, second), revision = prepare(sdk, connect, work, env)
    folder = home / "Environments" / handover.NAME
    before = disk.stamp(folder)
    report = dict(gui=sha(paths.desktop), host=sha(paths.host), revision=revision, windows={}, pids=[])

    def stage(c):
        space = c.call("open", environment=handover.NAME)["space"]
        return dict(space=space, observer="stage-1", viewId="stage")

    def marker(name, delay=1.2):
        return [f"targets:{work}/{name}", f"live:{delay}"]

    def run(name, script, callback=None, theme="dark", size="1280x800", message=""):
        cmd = [paths.desktop, "--studio", "--silent", "--nanoui-" + theme,
               "--nanoui-script=" + ";".join(["resize:" + size, *script, "live:0.25"]),
               "--nanoui-snapshot=" + str(proof / (name + ".png"))]
        with subprocess.Popen(cmd, env=env, cwd=work, stdout=subprocess.PIPE) as process:
            report["pids"].append(process.pid)

            def wait(label):
                path = work / label
                deadline = time.monotonic() + 25
                while not path.exists() or not path.stat().st_size:
                    assert process.poll() is None and time.monotonic() < deadline, (label, process.returncode)
                    time.sleep(.02)
                return {row["id"]: row for row in json.loads(path.read_bytes())}

            try:
                if callback:
                    callback(wait)
                out, _ = process.communicate(timeout=40)
                assert process.returncode == 0, (name, process.returncode)
            finally:
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=15)
        state = report["windows"][name] = json.loads(out)
        assert state["revision"] == revision and not state["layoutIssue"], state
        assert (message in state["message"] if message else not state["message"]), state
        assert disk.stamp(folder) == before, "VIEW editing changed the work folder"
        return state

    return SimpleNamespace(sdk=sdk, home=home, env=env, connect=connect,
                           first=first, second=second, revision=revision, folder=folder, before=before,
                           report=report, stage=stage, marker=marker, run=run)


def exercise(paths, work, proof):
    gui = driver(paths, work, proof)
    home, first, second, revision = gui.home, gui.first, gui.second, gui.revision
    report, connect, stage, marker, run = gui.report, gui.connect, gui.stage, gui.marker, gui.run

    def author(wait):
        assert "transport/seek" in wait("seek")
        with connect("attach") as c:
            original = stage(c)
            view = c.call("view.attach", **original)
            assert view["id"] == first and view["position"]["t"] == 3.125, view
            c.call("view.update", **original, focus=dict(path="/rows", keys=["second"]),
                   states=handover.desk_states(2, 1.125, 8, 4))
            c.call("view", **original, id=first, editor=handover.EDITOR, settings={"guides": False})
            wait("copy")
            other = dict(original, viewId="mix")
            c.call("view.attach", **other)
            copy = c.call("view.read", **other)
            assert "name" not in copy and copy["document"] == c.call("view.read", **original)["document"], copy
            report["copy"] = copy["document"]
            wait("saved")
            c.call("view.flush")
            assert c.call("view.read", **original)["name"] == "overview"
            assert c.call("view.read", **other)["name"] == "mix"
            wait("loaded")
            applied = dict(original, viewId="template")
            c.call("view.attach", **applied)
            loaded = c.call("view.read", **applied)
            assert "name" not in loaded, loaded
            doc = report["fromTemplate"] = loaded["document"]
            assert doc["target"] == second and not doc["focus"]["keys"] and not doc["position"], doc
            assert doc["editors"][handover.EDITOR]["guides"] is False, doc
            assert doc["states"]["custom"] == handover.detail(4)
            assert c.call("state", space=original["space"])["revision"] == revision

    run("created", [
        f"snap:{proof}/home.png", "id:environment/" + handover.NAME, "live:0.5",
        "id:transport/seek", "type:3.125", "key:enter", *marker("seek", 1.8),
        *PANEL, f"snap:{proof}/manage.png",
        "id:viewFiles/name", "type:overview", "id:viewFiles/save",
        "id:viewFiles/name", "chord:cmd+a", "type:snapshot", "id:viewFiles/export",
        "id:viewFiles/name", "chord:cmd+a", "type:shared", "id:viewFiles/template",
        "id:viewFiles/newId", "type:mix", "id:viewFiles/duplicate", *marker("copy"),
        "id:transport/seek", "type:6.75", "key:enter", *PANEL,
        "id:viewFiles/name", "type:mix", "id:viewFiles/save",
        "id:viewFiles/session", "id:viewFiles/include/overview", f"snap:{proof}/remember.png",
        "id:viewFiles/remember", *marker("saved"), "id:viewFiles/close",
        *PANEL, "id:viewFiles/newId", "type:fresh", "id:viewFiles/new",
        "id:composition/" + str(second), *PANEL,
        "id:viewFiles/newId", "type:template", "id:viewFiles/files",
        f"snap:{proof}/files.png", "id:viewFiles/load/shared", *marker("loaded"),
        *PANEL, "id:viewFiles/files", "id:viewFiles/bind/snapshot",
        "id:transport/seek", "type:2.375", "key:enter",
    ], author)
    assert report["windows"]["created"]["viewId"] == "view-1"
    saved = home / "Views"
    overview, mix, template = [saved / (name + ".view") for name in ("overview", "mix", "shared")]
    assert disk.view_entry(json.loads(overview.read_bytes()))["position"] == dict(t=3.125)
    # This last GUI seek had no MCP flush, check the process exit barrier.
    assert disk.view_entry(json.loads((saved / "snapshot.view").read_bytes()))["position"] == dict(t=2.375)
    shared = json.loads(template.read_bytes())
    assert shared["kind"] == "template" and shared["uid"]
    assert not {"environment", "target", "trail", "position", "focus"}.intersection(shared["settings"])
    saved_mix = json.loads(mix.read_bytes())
    entry = saved_mix["entries"][saved_mix["active"]]
    assert entry["position"] == dict(t=6.75) and entry["focus"]["keys"] == ["second"]
    # The process holding all views is gone. Edit only the user's private VIEW.
    entry["position"]["t"] = 7.375
    entry["editors"][handover.EDITOR]["guides"] = True
    save(mix, saved_mix)
    doc = disk.view_entry(saved_mix)
    view_stamps = disk.stamp(saved)
    plain = run("plain", ["id:environment/" + handover.NAME, "live:0.5"], theme="light")
    assert plain["windows"] == 1 and plain["viewId"] == "stage" and plain["time"] == 0, plain
    assert view_stamps == disk.stamp(saved), "ordinary open overwrote a personal view"
    typed = deepcopy(doc)
    typed["position"]["t"] = 8.5
    typed["focus"]["keys"] = ["first"]
    source = json.dumps(typed, ensure_ascii=False, separators=(",", ":")).replace(";", r"\u003b")
    edit = ["id:viewFiles/text", "chord:cmd+a", "type:" + source]

    def review(wait):
        controls = wait("draft")
        assert json.loads(controls["viewFiles/text"]["value"]) == typed
        with connect("attach") as c:
            original = stage(c)
            primary = dict(original, viewId="mix")
            space = original["space"]
            views = c.call("view.list", space=space)["views"]
            assert {(v["observer"], v["viewId"], v["connections"]) for v in views} == {
                ("stage-1", "mix", 1), ("stage-1", "stage", 1)}, views
            c.call("view.attach", **original)
            c.call("view.attach", **primary)
            recovered = c.call("view.read", **primary)
            assert recovered["document"] == doc, recovered
            report["recovered"] = recovered["document"]
            c.call("view.patch", **primary, token=recovered["token"], patches=[
                dict(op="replace", path="/position/t", value=7.875)])
            conflict = wait("stale")
            assert json.loads(conflict["viewFiles/text"]["value"]) == typed, conflict
            remote = c.call("view.read", **primary)["document"]["position"]
            assert remote == dict(t=7.875)
            report["conflict"] = dict(remote=remote, retainedDraft=typed["position"])
            wait("committed")
            visible = c.call("view.read", **primary)["document"]
            assert visible == typed, visible
            assert c.call("view.read", **original)["document"]["position"] == dict(t=3.125)
            c.call("view.flush")
            committed = json.loads(mix.read_bytes())
            assert disk.view_entry(committed) == typed and committed["uid"] == saved_mix["uid"]
            assert c.call("state", space=space)["revision"] == revision
            report["committed"] = visible

    continued = run("continued", [
        *RESUME, f"snap:{proof}/restored.png", *PANEL, "id:viewFiles/edit",
        *edit, *marker("draft", 1.8), "id:viewFiles/commit", f"snap:{proof}/stale.png",
        *marker("stale"), "id:viewFiles/reload", *edit, "id:viewFiles/commit",
        *marker("committed"), "id:studio/home", *RESUME,
    ], review, theme="light", size="840x600")
    assert continued["viewId"] == "mix" and continued["time"] == 8.5
    assert continued["selection"] == ["first"] and continued["windows"] == 2, continued
    final = run("again", RESUME)
    assert final["viewId"] == "mix" and final["time"] == 8.5 and final["windows"] == 2, final
    assert [(w["observer"], w["viewId"], w["id"], w["time"]) for w in final["windowViews"]] == [
        ("stage-1", "mix", first, 8.5), ("stage-1", "stage", first, 3.125)], final
    assert final["selection"] == ["first"] and final["rulerFirst"] == 1.125 and final["rulerSpan"] == 8
    # A missing primary must not strand the remaining window or erase the
    # corresponding file. Changes to the chooser affect only this user.
    mix.rename(work / "missing.view")
    partial = run("partial", RESUME, size="840x600", message="找不到 mix.view")
    assert partial["windows"] == 1 and partial["viewId"] == "stage" and partial["time"] == 3.125, partial
    current = disk.stamp(saved)
    run("forgot", ["id:environment/" + handover.NAME, "live:0.5", *PANEL, "id:viewFiles/session",
                   "id:viewFiles/forget", "id:viewFiles/close"])
    blank = run("cleared", RESUME, theme="light", message="还没有记住视图")
    assert blank["windows"] == 1 and blank["time"] == 0 and current == disk.stamp(saved)
    assert len(set(report["pids"])) == 7
    report["unchangedFiles"] = list(gui.before)
    save(proof / "home41.json", report)
    print("通过首页继续编辑、双窗口恢复、模板、VIEW 文本冲突与 MCP 交接", proof)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("release", "desktop", "host", "sdk", "services", "runtime"):
        parser.add_argument("--" + field, type=lambda p: Path(p).resolve())
    args = parser.parse_args()
    if args.release:
        args.desktop = args.release / app / binary
        args.host = args.release / app / headless
        args.services = args.release / "Plugins"
        args.sdk = args.release / "SDK"
    args.sdk = args.sdk or ROOT / "sdk"
    if not all((args.desktop, args.host, args.services)):
        parser.error("provide --release or --desktop, --host and --services")
    proof = Path(os.environ["CUTRANS_PROOF_DIR"]) / "home41"
    proof.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as scratch:
        exercise(args, Path(scratch), proof)
