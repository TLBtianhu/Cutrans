"""Run with a frozen distribution path in a managed development task."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

SOURCE = Path(__file__).resolve().parent
RELEASE = Path(sys.argv[1]).resolve()
SDK = RELEASE / "SDK"
BIN = RELEASE / "Cutrans 0.49.app" / "Contents" / "MacOS"
HOST, DESKTOP = BIN / "cutrans-headless", BIN / "cutrans"
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"])
sys.path.insert(0, str(SDK))
from client import Client, ToolError, install_services

PLUGINS = ("loom.tie", "loom.station", "loom.console")
EDITOR = "loom.console/board"
ENVIRONMENT = "山纹"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def pack(folder):
    for name in PLUGINS:
        libs = ["--lib", SOURCE / "loom.tie", "--lib", SOURCE / "loom.station"] if name == PLUGINS[-1] else []
        subprocess.run([sys.executable, "-B", SDK / "pack.py", SOURCE / name,
                        folder / (name + ".cti"), *libs], cwd=folder, check=True)


PRIMARY = dict(observer="weaver", viewId="rig")
PEER = dict(observer="fitter", viewId="rig")
FILE = "山纹结综"
BASE = [[1, 2], [2, 3], [3, 4], [1, 4], [3, 4], [2, 3]]


def position(pedal, shaft):
    return dict(treadle=pedal, shaft=shaft)


def state(rear):
    return dict(loom=dict(type="loom.station/side", value=dict(rear=rear)))


def drawing(c, key, item, width=780, height=480):
    shot = c.call("observe", **key, id=item, editor=EDITOR,
                  request=dict(width=width, height=height, scale=1.5),
                  delivery=dict(encoding="none"))
    assert set(shot["plot"]) == {"x", "y", "w", "h", "mapping"}
    assert shot["plot"]["mapping"] == "pick" and len(shot["targets"]) == 24
    assert "t" not in shot["request"] and "t" not in shot["request"].get("position", {})
    return shot


def tap(c, key, item, pedal, shaft, edit=False, cancel=False):
    shot = drawing(c, key, item)
    target = next(row for row in shot["targets"] if row["key"] == f"/ties/{pedal-1}/{shaft-1}")
    assert target["action"] == ("toggle" if edit else "locate")
    gesture = dict(key, observation=shot["observation"])
    point = dict(x=target["x"] + target["w"]/2, y=target["y"] + target["h"]/2)
    c.call("pointer", **gesture, **point, phase="down")
    if cancel:
        return c.call("pointer", **gesture, phase="cancel")
    return c.call("pointer", **gesture, **point, phase="up")


def projection(c, space, item):
    result = c.call("observe", space=space, id=item, stats=True)
    assert result["request"] == {} and result["stats"]["samples"][0]["request"] == {}
    return result["value"]


def flush(c, key, cut, previous):
    st = c.call("env.flush", space=key["space"])
    assert st["error"] is None and not st["pending"]
    assert st["revision"] == st["savedRevision"] == previous["revision"]
    assert projection(c, key["space"], previous["id"]) == BASE
    assert digest(cut) == previous["cut"]
    c.call("view.flush")


def await_targets(path, proc):
    end = time.monotonic() + 60
    while time.monotonic() < end:
        try:
            rows = json.loads(path.read_bytes())
            break
        except (FileNotFoundError, json.JSONDecodeError):
            if proc.poll() is not None:
                raise
            time.sleep(.02)
    else:
        raise TimeoutError(path)
    ids = {t["id"]: t for t in rows}
    assert not any(name.startswith("transport/") for name in ids)
    stage = ids["image/stage"]
    assert stage["plot"]["mapping"] == "pick"
    return ids


def inside(box, x, y):
    return box["x"] <= x < box["x"] + box["w"] and box["y"] <= y < box["y"] + box["h"]


def window_point(stage):
    region = stage["plot"]
    x = region["x"] + region["w"] * 2.5 / 6
    y = region["y"] + region["h"] * 1.5 / 4
    s = stage["deviceScale"]
    assert inside(stage["visiblePixels"], x * s, y * s)
    assert not any(inside(box, x * s, y * s) for box in stage["occludedPixels"])
    return f"at:{x:.3f},{y:.3f}"


def prepare(home, folder, info):
    info["services"] = install_services(HOST, home, RELEASE / "Plugins", services=["mcp", "gui"])
    with Client(HOST, home=home, mode="isolated") as c:
        for package in PLUGINS:
            assert c.call("install", path=str(folder / (package + ".cti")))["name"] == package
        c.call("env.create", environment=ENVIRONMENT)
        space = c.call("open", environment=ENVIRONMENT)["space"]
        item = c.call("create", space=space, plugin="loom.tie", title="四综山纹")["id"]
        st = c.call("env.flush", space=space)
        cut = home / "Environments" / ENVIRONMENT / "Compositions" / f"{item}.cut"
        info.update(id=item, revision=st["revision"], cut=digest(cut), lifts=projection(c, space, item))
        assert info["lifts"] == BASE
        try:
            c.call("observe", space=space, id=item, request={"t": 1})
        except ToolError as e:
            assert e.payload["err"] == "UnknownRequestField", e.payload
            info["undeclared_t"] = e.payload["err"]
        else:
            raise AssertionError("undeclared time accepted")
        key, peer = dict(space=space, **PRIMARY), dict(space=space, **PEER)
        for scope, name, pos in ((peer, "修机", position(6, 3)), (key, FILE, position(2, 4))):
            c.call("view.create", **scope, id=item, position=pos, states=state(False))
            c.call("view", **scope, id=item, editor=EDITOR)
            c.call("view.save", **scope, name=name)
        front = c.call("view.entries", **key)["active"]
        c.call("view.store", **key, entry="back")
        c.call("view.update", **key, states=state(True))
        c.call("view", **key, id=item, editor=EDITOR, settings=dict(columns="shafts", tool="inspect"))
        tap(c, key, item, 5, 1)
        c.call("view.bind", **key, entry="back")
        c.call("view.recall", **key, entry=front)
        assert c.call("view.read", **key)["document"]["position"] == position(2, 4)
        assert c.call("view.read", **key, entry="back")["document"]["position"] == position(5, 1)
        c.call("view.remember", space=space, items=[PRIMARY, PEER])
        flush(c, key, cut, info)
        info["entries"] = c.call("view.entries", **key)
    return cut


def desktop(home, png, script, dark=False, environment=ENVIRONMENT):
    return subprocess.Popen([DESKTOP, "--studio", "--silent", "--environment", environment,
                             *(["--nanoui-dark"] if dark else []), f"--nanoui-snapshot={png}",
                             "--nanoui-script=" + ";".join(script)],
                            env=dict(os.environ, CUTRANS_HOME=str(home)), text=True, stdout=subprocess.PIPE)


def finish(proc):
    try:
        output, _ = proc.communicate(timeout=60)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        raise
    assert proc.returncode == 0, output[-1024:]
    report = json.loads(output)
    assert report["layoutIssue"] == "" and not report["message"], report
    return report


def gui_test(home, folder, info, cut, offline):
    item = info["id"]
    prefix = "offline" if offline else "live"
    ready = folder / (prefix + "-ready")
    mounted = folder / (prefix + "-mounted")
    last = folder / (prefix + "-last")
    script = ["resize:1160x680", "live:0.3", f"targets:{ready}", "live:2",
              "id:studio/views", "click:weaver · rig", "live:0.3", f"targets:{mounted}"]
    if not offline:
        script += [info["tap"], "live:0.3", "id:view/option/columns/shafts", "live:0.3"]
    script += [f"targets:{last}", "live:3"]
    png = PROOF / ("untimed-offline.png" if offline else "untimed.png")
    proc = desktop(home, png, script, dark=offline)
    try:
        await_targets(ready, proc)
        with Client(HOST, home=home, mode="attach") as a, Client(HOST, home=home, mode="attach") as b:
            space = a.call("open", environment=ENVIRONMENT)["space"]
            key, peer = dict(space=space, **PRIMARY), dict(space=space, **PEER)
            restored = a.call("view.resume", space=space)
            assert not restored["warnings"], restored
            assert [v["observer"] for v in restored["views"]] == ["weaver", "fitter"]
            b.call("view.attach", **key)
            before = a.call("view.read", **peer)["document"]
            first = await_targets(mounted, proc)
            end = await_targets(last, proc)
            current = b.call("view.attach", **key)
            assert current["connections"] == 3, current
            shot = drawing(b, key, item)
            assert end["view/option/columns/shafts"]["selected"], end["view/option/columns/shafts"]
            assert shot["view"]["columns"] == "shafts"
            doc = a.call("view.read", **key)["document"]
            assert doc["position"] == (position(1, 4) if offline else position(3, 2)), doc
            if offline:
                assert doc["states"]["loom"] == state(False)["loom"]
                assert shot["view"]["side"] == dict(rear=False)
                assert a.call("view.entries", **key)["active"] == "back"
                assert shot["view"]["tool"] == "tie"
                tap(a, key, item, 3, 2, edit=True, cancel=True)
                assert a.call("view.read", **key)["document"] == doc
            else:
                assert window_point(first["image/stage"]) == info["tap"]
                assert first["view/option/columns/treadles"]["selected"]
                a.call("view.recall", **key, entry="back")
                other = drawing(b, key, item)
                assert other["view"]["side"] == dict(rear=True), other["view"]
                assert b.call("view.read", **key)["document"]["position"] == position(5, 1)
                tap(b, key, item, 4, 3)
                assert a.call("view.read", **key)["document"]["position"] == position(4, 3)
            assert a.call("view.read", **peer)["document"] == before
            assert before["position"] == position(6, 3)
            flush(a, key, cut, info)
            final = b.call("view.read", **key)
            info[prefix] = dict(active=final["entry"], finalPosition=final["document"]["position"],
                                finalRear=final["document"]["states"]["loom"]["value"]["rear"],
                                revision=a.call("env.status", space=space)["revision"], cut=digest(cut),
                                connections=current["connections"], peer=before["position"],
                                guiPlot=end["image/stage"]["plot"], request=shot["request"],
                                position=doc["position"], settings=shot["view"], screenshot=png.name)
    finally:
        report = finish(proc)
    assert report["observer"] == PRIMARY["observer"] and report["viewId"] == PRIMARY["viewId"], report
    assert report["revision"] == info["revision"]
    info[prefix]["screenSha256"] = digest(png)


def edit_test(home, folder, info):
    # Work in a second environment so the view-only checks keep their original CUT.
    test_env = "系绳试验"
    with Client(HOST, home=home, mode="isolated") as c:
        space = c.call("open", environment=ENVIRONMENT)["space"]
        c.call("env.save", space=space, environment=test_env)
    before, after = folder / "before-tie", folder / "after-tie"
    proc = desktop(home, folder / "tie.png",
                   ["resize:1160x680", "live:0.3", "id:view/option/tool/tie", "live:0.3",
                    f"targets:{before}", info["tap"], "live:0.3", f"targets:{after}", "live:3"],
                   environment=test_env)
    try:
        ids = await_targets(before, proc)
        assert ids["view/option/tool/tie"]["selected"]
        assert window_point(ids["image/stage"]) == info["tap"]
        await_targets(after, proc)
        with Client(HOST, home=home, mode="attach") as c:
            space = c.call("open", environment=test_env)["space"]
            item = info["id"]
            views = c.call("view.list", space=space)["views"]
            assert len(views) == 1
            key = dict(space=space, observer=views[0]["observer"], viewId=views[0]["viewId"])
            assert c.call("view.attach", **key)["position"] == position(3, 2)
            gui = c.call("read", space=space, id=item)
            assert gui["value"]["ties"][2][1] is True
            changed = [*BASE[:2], [2, 3, 4], *BASE[3:]]
            assert projection(c, space, item) == changed
            tap(c, key, item, 5, 3, edit=True)
            combined = c.call("read", space=space, id=item)
            assert combined["revision"] == gui["revision"] + 1
            assert combined["value"]["ties"][4][2] is False
            assert projection(c, space, item) == [*changed[:4], [4], changed[5]]
            c.call("undo", space=space, revision=combined["revision"])
            assert projection(c, space, item) == changed
            c.call("undo", space=space, revision=c.call("env.status", space=space)["revision"])
            assert projection(c, space, item) == BASE
            assert c.call("view.attach", **key)["position"] == position(5, 3)
            info["editCopy"] = dict(gui=gui["revision"], mcp=combined["revision"],
                                    afterUndo=c.call("env.flush", space=space)["savedRevision"])
    finally:
        finish(proc)
    with Client(HOST, home=home, mode="isolated") as c:
        space = c.call("open", environment=test_env)["space"]
        assert projection(c, space, item) == BASE
        info["editCopy"]["reopened"] = c.call("env.status", space=space)["revision"]
        assert info["editCopy"]["reopened"] == info["editCopy"]["afterUndo"]


def main(folder):
    os.environ.update(CUTRANS_SCRATCH_DIR=str(folder), TMPDIR=str(folder),
                      ZIG_LOCAL_CACHE_DIR=str(folder / "local"),
                      ZIG_GLOBAL_CACHE_DIR=str(folder / "global"))
    pack(folder)
    home = folder / "user"
    info = dict(release=RELEASE.name, host=digest(HOST), desktop=digest(DESKTOP), client=digest(SDK / "client.py"))
    cut = prepare(home, folder, info)
    probe = folder / "stage"
    proc = desktop(home, folder / "probe.png", ["resize:1160x680", "live:0.3", f"targets:{probe}"])
    finish(proc)
    info["tap"] = window_point(await_targets(probe, proc)["image/stage"])
    gui_test(home, folder, info, cut, False)
    path = home / "Views" / (FILE + ".view")
    document = json.loads(path.read_bytes())
    assert document["active"] == "back"
    side = document["entries"]["back"]
    assert side["position"] == position(4, 3) and side["states"]["loom"]["value"]["rear"]
    side["position"] = position(1, 4)
    side["states"]["loom"]["value"]["rear"] = False
    side["editors"][EDITOR]["tool"] = "tie"
    path.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf8")
    gui_test(home, folder, info, cut, True)
    edit_test(home, folder, info)
    with Client(HOST, home=home, mode="isolated") as c:
        for package in ("loom.console", "loom.station"):
            c.call("uninstall", plugin=package)
        space = c.call("open", environment=ENVIRONMENT)["space"]
        flush(c, dict(space=space), cut, info)
        info["withoutEditor"] = dict(revision=c.call("env.status", space=space)["revision"],
                                     cut=digest(cut), lifts=projection(c, space, info["id"]))
    (PROOF / "untimed.json").write_text(json.dumps(info, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    print(json.dumps(info, ensure_ascii=False))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        main(Path(tmp))

