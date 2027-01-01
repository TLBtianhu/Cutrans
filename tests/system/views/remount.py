"""Follow one named view through GUI remounts and MCP navigation.

Run under dev_task.py run. Pass desktop, headless, runtime and Plugins for
a trial, or no arguments to check the frozen build.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import disk
from navigation import navigation_concurrency as slow
from navigation.navigation_matrix import ENV, FIRST, INNER, MIX, OUTER, ROOT, START, START_GUI, build, digest, install, seek
from frontends.runtime import Peer


def isolated(c, s, ids):
    """The isolated owner has no worker fork. Check that it parks the same data."""
    key = dict(space=s, observer="solo", viewId="mixer")
    parent = c.call("view.create", **key, id=ids["mix"], position={"t": 6.5}, focus=dict(path="/tracks", keys=["channel"]),
                    states={"detail": dict(type="ct.timeline/range", value=dict(first=4, span=12.5))})
    parent_entry = c.call("view.entries", **key)["active"]
    c.call("nav.enter", **key, id=ids["mix"], path=MIX, request=dict(position=dict(t=6.5, signal="audio")))
    c.call("view.detach", **key)
    member = c.call("view.attach", **key)
    assert (member["id"], member["focus"]["path"], member["focus"]["keys"]) == (ids["tracks"], "/tracks", ["solo"]), member
    c.call("view.update", **key, generation=member["generation"], position={"t": 7.5}, focus=dict(path="/tracks", keys=["other"]))
    c.call("nav.back", **key)
    restored = c.call("view.attach", **key)
    assert restored == dict(parent, generation=restored["generation"], entry=parent_entry), (parent, restored)
    assert restored["generation"] > member["generation"] and member["entry"] != parent_entry
    return dict(child=member, restored=restored)


def check_race(work, env, host, connect, sdk):
    """Move the peer's cursor while the locator is still running."""
    from client import ToolError

    name = "慢速交接"
    with connect("isolated") as c:
        slow.install(sdk, c, work)
        c.call("env.create", environment=name)
        s = c.call("open", environment=name)["space"]
        rows = [{"$id": "item", "level": 1}, {"$id": "second", "level": 2}]
        child = c.call("create", space=s, plugin=slow.PACKAGE, values=dict(entries=rows))["id"]
        parent = c.call("create", space=s, plugin=slow.PACKAGE, values=dict(entries=rows, source=child, offset=1))["id"]
        c.call("env.flush", space=s)
    with Peer(dict(exe=host, settings=dict(cwd=work, env=env)), "serve") as owner:
        s = owner.call("open", environment=name)["space"]
        key = dict(space=s, observer="alice", viewId="race")
        with connect("attach") as a, connect("attach") as b, ThreadPoolExecutor(1) as pool:
            initial = a.call("view.create", **key, id=parent, position={"t": 1}, focus=dict(path="/entries", keys=["second"]))
            b.call("view.attach", **key)
            future = pool.submit(a.call, "nav.enter", **key, id=parent, path="/source", request=dict(position=dict(t=1)))
            deadline = time.monotonic() + 5
            while b.call("view.attach", **key)["busy"] != "writing":
                assert not future.done() and time.monotonic() < deadline
                time.sleep(.005)
            moved = b.call("view.update", **key, generation=initial["generation"], position={"t": 17})
            assert not future.done()
            try:
                future.result(timeout=5)
            except ToolError as exc:
                assert exc.payload["err"] == "StaleView", exc
            else:
                raise AssertionError("late navigation overwrote the shared cursor")
            assert a.call("nav.state", **key)["depth"] == 0
            current = a.call("view.attach", **key)
            assert current == dict(moved, busy="", ready=True) and current["id"] == parent
            assert current["focus"]["keys"] == ["second"] and current["position"]["t"] == 17
            return dict(rejected="StaleView", surviving=current)


def exercise(work, proof, gui, host, runtime, packages, sdk):
    sys.path.insert(0, str(sdk))
    from client import Client, install_services

    profile = work / "profile"
    env = dict(os.environ, HOME=str(work), TMPDIR=str(work) + "/", CFFIXED_USER_HOME=str(work),
               CUTRANS_HOME=str(profile), CUTRANS_RUNTIME=str(runtime))
    install_services(host, profile, Path(env.get("CUTRANS_SERVICES", packages)), env=env)

    def connect(mode):
        c = Client(host, home=profile, mode=mode)
        c.env.update(env)
        return c

    with connect("isolated") as c:
        install(c, packages)
        s, ids = build(c, work)
        rev = c.call("state", space=s)["revision"]
        direct = isolated(c, s, ids)

    root, child, leaf = [ids[k] for k in ("cut3", "nested", "scene")]
    folder = profile / "Environments" / ENV
    stamp = disk.stamp(folder)
    report = dict(desktop=digest(gui.read_bytes()), headless=digest(host.read_bytes()),
                  root=root, child=child, leaf=leaf, revision=rev, isolated=direct)

    def mark(label, delay=1):
        return f"targets:{work}/{label};live:{delay}"

    away = "id:studio/views;id:menu/mount/5-alice-mix"
    mount = "id:studio/views;id:menu/mount/7-stage-1-stage"
    script = ";".join([
        START_GUI, mark("root", 2.5),
        "id:source" + OUTER, mark("entered"), away, mark("away"),
        mount, f"snap:{proof}/restored.png", mark("restored"),
        seek(7.5), "id:stage/back", mark("original", 1.5),
        # MCP takes the same path, then the window synchronizes back.
        mark("remote"), seek(7.5), "id:stage/syncBack", mark("sync", 1.5),
        # A remote clear at the same target must remove both buttons.
        mark("beforeClear"), mark("cleared", 1.5),
        # Remount a two-level path. Replace the target via the sidebar
        # and immediately take the other occurrence of the same source.
        away, mount, mark("nested"),
        f"id:composition/{root}", seek(2.25), "id:row" + FIRST.rsplit("/", 1)[0],
        mark("changed"), "id:source" + FIRST, mark("other", 1.5),
        mark("remoteBack"), "live:0.3",
    ])
    command = [gui, "--studio", "--silent", "--environment", ENV, "--id", str(root),
               "--nanoui-dark", "--nanoui-script=" + script, f"--nanoui-snapshot={proof}/end.png"]
    app = subprocess.Popen(command, cwd=work, env=env, stdout=subprocess.PIPE, text=True)

    def targets(label):
        path = work / label
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            assert app.poll() is None, (label, app.returncode)
            if path.is_file():
                try:
                    return {v["id"]: v for v in json.loads(path.read_bytes())}
                except json.JSONDecodeError:
                    pass
            time.sleep(.015)
        raise AssertionError("missing marker " + label)

    try:
        assert "studio/views" in targets("root")
        with connect("attach") as c:
            space = c.call("open", environment=ENV)["space"]
            stage = dict(space=space, observer="stage-1", viewId="stage")
            alice = dict(space=space, observer="alice", viewId="mix")

            def view(key=stage):
                return c.call("view.attach", **key)

            def history(key=stage):
                return c.call("nav.state", **key)

            def enter(key=stage, path=OUTER, t=START):
                return c.call("nav.enter", **key, id=root, path=path, request=dict(position=dict(t=t, signal="image")))

            def inspect(label, target, t, paths, key=stage):
                rows = targets(label)
                state = view(key)
                nav = history(key)
                back = [k for k in ("stage/back", "stage/syncBack") if k in rows and rows[k]["available"]]
                seen = [row["path"] for row in nav["history"]]
                report[label] = dict(view=state, depth=nav["depth"], paths=seen, buttons=back)
                assert nav["revision"] == rev and nav["depth"] == len(paths) and seen == paths, report[label]
                if paths:
                    assert (nav["id"], nav["position"]["t"]) == (target, t), nav
                # The two edit compositions bind their embedded timeline to
                # this same view. The scene canvas has private settings.
                count = 2 if target == leaf else 3
                assert (state["id"], state["position"]["t"], state["connections"]) == (target, t, count), report[label]
                assert len(back) == (2 if paths else 0), report[label]
                return state

            saved = report["rootView"] = view()
            assert saved["focus"]["keys"] == ["second"] and saved["position"]["t"] == START, saved
            c.call("view.create", **alice, id=root, position={"t": 2.25}, states={"detail": dict(type="ct.timeline/range", value=dict(first=1, span=12.5))})
            enter(alice, FIRST, 2.25)
            report["mcpBeforeMount"] = dict(view=view(alice), history=history(alice))
            entered = inspect("entered", child, 6.5, [OUTER])
            away_view = inspect("away", child, 6.5, [FIRST], alice)
            assert view()["connections"] == 1 and history()["depth"] == 1
            restored = inspect("restored", child, 6.5, [OUTER])
            assert restored == entered, (restored, entered)
            assert view(alice)["connections"] == 1 and history(alice)["depth"] == 1
            original = inspect("original", root, START, [])
            for field in ("focus", "states"):
                assert original[field] == saved[field], (field, original, saved)
            enter()
            inspect("remote", child, 6.5, [OUTER])
            synced = inspect("sync", root, 12.75, [])
            for field in ("focus", "states"):
                assert synced[field] == saved[field], (field, synced, saved)
            enter()
            before = inspect("beforeClear", child, 6.5, [OUTER])
            c.call("nav.clear", **stage)
            assert inspect("cleared", child, 6.5, []) == before
            c.call("view.update", **stage, id=root, position={"t": START})
            enter()
            c.call("nav.enter", **stage, id=child, path=INNER)
            inspect("nested", leaf, 1.25, [OUTER, INNER])
            inspect("changed", root, 2.25, [])
            inspect("other", child, 6.5, [FIRST])
            assert c.call("nav.back", **stage)["position"]["t"] == 2.25
            inspect("remoteBack", root, 2.25, [])
            assert view(alice) == dict(away_view, connections=1) and history(alice)["depth"] == 1
            c.call("view.update", **alice, id=leaf, position={"t": 33})
            assert history(alice)["depth"] == 0 and view(alice)["position"]["t"] == 33
        stdout, _ = app.communicate(timeout=15)
        assert not app.returncode, app.returncode
        result = json.loads(stdout)
        assert (result["id"], result["time"], result["depth"]) == (root, 2.25, 0), result
        assert result["revision"] == rev and not result["message"] and result["selection"] == ["first"], result
        report["race"] = check_race(work, env, host, connect, sdk)
        assert disk.stamp(folder) == stamp
        report["unchangedFiles"] = len(stamp)
    finally:
        if app.poll() is None:
            app.terminate()
            app.wait(timeout=10)
        (proof / "remount.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print("PASS 具名视图重挂、MCP 交接、原位与同步返回、跨视图隔离、切换目标、作品未写盘", proof)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trial", type=Path, nargs="*", metavar="path")
    args = parser.parse_args()
    if args.trial:
        if len(args.trial) != 4:
            parser.error("supply desktop, headless, runtime, plugins (or omit all four for the frozen release)")
        gui, host, runtime, plugins = [p.resolve() for p in args.trial]
        sdk = ROOT / "sdk"
    else:
        sys.path.insert(0, str(ROOT / "tools"))
        from freeze import app, binary, compiler, embedded, headless, release, verify
        verify()
        gui, host = release / app / binary, release / app / headless
        runtime, plugins, sdk = release / embedded / compiler, release / "Plugins", release / "SDK"
    proof = Path(os.environ["CUTRANS_PROOF_DIR"]) / "remount92"
    proof.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        exercise(Path(tmp), proof, gui, host, runtime, plugins, sdk)
