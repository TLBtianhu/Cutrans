"""Integration test using the external SDK, released services and signed applications."""
from concurrent.futures import ThreadPoolExecutor
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time


release = Path(sys.argv[1]).resolve()
sdk = release / "SDK"
sys.path.insert(0, str(sdk))
from client import Client, ToolError, install_services

scratch = Path(os.environ["CUTRANS_SCRATCH_DIR"]).resolve()
proof = Path(os.environ["CUTRANS_PROOF_DIR"]).resolve()
temp = tempfile.TemporaryDirectory(prefix="echo-", dir=scratch)
folder = Path(temp.name)
profile = folder / "home"
os.environ.update(CUTRANS_HOME=str(profile), TMPDIR=str(folder))
mac = release / "Cutrans 0.46.app/Contents/MacOS"
host = mac / "cutrans-headless"
plugin = "echo.survey"
editor = plugin + "/chart"
env = "回声测绘"
center = dict(east=0, north=0)
changed = dict(east=0.25, north=0.4)
report = {}


def prepare():
    package = folder / (plugin + ".cti")
    subprocess.run([sys.executable, "-B", sdk / "pack.py", Path(__file__).resolve().parent,
                    package], check=True)
    report["services"] = install_services(host, profile, release / "Plugins", services=["gui", "mcp"])
    with Client(host, mode="isolated") as c:
        assert c.call("install", path=str(package))["name"] == plugin
        c.call("env.create", environment=env)
        space = c.call("open", environment=env)["space"]

        def create(title, **values):
            return c.call("create", space=space, plugin=plugin, title=title, values=values)["id"]

        leaf = create("海床", gain=0.5)
        mid = create("中继阵列", short=leaf, long=leaf, gain=0.8)
        root = create("地面站", short=mid, long=mid, gain=0.75)
        saved = c.call("env.flush", space=space)
        assert saved["revision"] == saved["savedRevision"] and not saved["pending"]
        return root, mid, leaf


def gui(label, actions, *, dark=False):
    cmd = [mac / "cutrans", "--studio", "--silent", "--environment", env,
           "--nanoui-script=" + ";".join(actions),
           "--nanoui-snapshot=" + str(folder / (label + ".png"))]
    if dark:
        cmd.append("--nanoui-dark")
    r = subprocess.run(cmd, text=True, capture_output=True, timeout=90)
    (folder / (label + ".log")).write_text(r.stdout + r.stderr)
    assert r.returncode == 0, (label, r.stdout[-1500:], r.stderr[-1500:])
    return json.loads(r.stdout.splitlines()[-1])


def close_position(result, expected, tol=1e-10):
    assert result.keys() == expected.keys() == {"east", "north"}, (result, expected)
    assert all(abs(result[k] - v) <= tol for k, v in expected.items()), (result, expected)


def reverse(point, half=0.45):
    def distance(x):
        return 2 * math.hypot(point["east"] - x, point["north"]) - 1.5
    return dict(east=distance(-half), north=distance(half))


def rejected(c, op, **args):
    try:
        c.call(op, **args)
    except ToolError as exc:
        assert exc.payload["err"] == "NoLocation", exc
        return exc.payload["err"]
    raise AssertionError(f"{op} unexpectedly succeeded")


def pointer(c, slot, target, position, *, cancel=False):
    frame = c.call("observe", **slot, id=target, editor=editor, delivery={"encoding": "none"},
                   request=dict(width=800, height=450))
    rect, = [t for t in frame["targets"] if t["key"] == "/chart"]
    xy = dict(x=rect["x"] + (position["east"] + 1) * rect["w"] / 2,
              y=rect["y"] + (1 - position["north"]) * rect["h"] / 2)
    stroke = dict(**slot, observation=frame["observation"])
    c.call("pointer", **stroke, phase="down", **xy)
    if cancel:
        c.call("pointer", **stroke, phase="cancel")
    else:
        c.call("pointer", **stroke, phase="up", **xy)


def mcp(c, root, mid, leaf):
    space = c.call("open", environment=env)["space"]
    revision = c.call("read", space=space, id=root)["revision"]
    slot = dict(space=space, observer="pilot", viewId="chart")
    other = dict(space=space, observer="pilot", viewId="reference")
    c.call("view.create", **slot, id=root, position=center)
    c.call("view", **slot, id=root, editor=editor, settings={"grid": False})
    c.call("view.create", **other, id=root, position=changed)

    def state():
        return c.call("nav.state", **slot)

    def locate(pos, path="/short", **kw):
        return c.call("locate", space=space, id=root, path=path, request=dict(position=pos, **kw))

    def enter(target, path, branch, depth):
        before = state()
        query = dict(**slot, id=target, path=path)
        answer = c.call("nav.enter", **query)
        assert answer["ambiguous"] and state() == before
        idx, = [n for n, hit in enumerate(answer["positions"]) if hit["branch"] == branch]
        hit = c.call("nav.enter", **query, revision=answer["revision"], request={"choice": idx})
        assert hit["depth"] == depth and hit["branch"] == branch and hit["mapped"]
        return hit

    # Same ref target, different baselines. Geometric and type failures get no candidates.
    repeated = {}
    for path, y in (("/short", .6), ("/long", .45)):
        a = locate(center, path)
        assert a["source"] == mid and a["revision"] == revision
        assert [h["branch"] for h in a["positions"]] == ["north", "south"]
        for h, sign in zip(a["positions"], [1, -1]):
            p = h["position"]
            close_position(p, dict(east=0, north=sign * y))
            back, = locate(p, path, reverse=True, branch=h["branch"])["positions"]
            close_position(back["position"], center)
        hit = enter(root, path, "north", 1)
        assert state()["history"][0]["path"] == path
        assert hit["id"] == mid
        repeated[path] = hit["position"]
        c.call("nav.back", **slot)
    report["sameSource"] = dict(id=mid, paths=repeated)
    for bad in ({}, dict(east=True, north=0), dict(east=1.01, north=0),
                dict(east=-1, north=-1), dict(east=1, north=1)):
        assert not locate(bad)["positions"]
    assert not locate(center, branch="elsewhere")["positions"]
    no_hit = dict(east=-1, north=-1)
    assert state()["depth"] == 0
    report["noLocation"] = rejected(c, "nav.enter", **slot, id=root, path="/short",
                                    request={"position": no_hit})
    assert state()["depth"] == 0
    c.call("view.update", **slot, position=no_hit)
    opened = c.call("nav.enter", **slot, id=root, path="/short", request={"openOnly": True})
    assert opened["position"] == {} and not opened["mapped"]
    rejected(c, "nav.back", **slot, request={"sync": True})
    assert state()["depth"] == 1 and c.call("nav.back", **slot)["position"] == no_hit

    # A single tangent needs explicit confirmation.
    tangent = dict(east=-.6, north=-.6)
    c.call("view.update", **slot, position=tangent)
    single, = locate(tangent)["positions"]
    assert single["confirm"] and single["branch"] == "tangent"
    hit = enter(root, "/short", "tangent", 1)
    close_position(hit["position"], center)
    close_position(c.call("nav.back", **slot, request={"sync": True})["position"], tangent)
    report["confirmed"] = single

    c.call("view.update", **slot, position=center)
    sample = c.call("observe", space=space, id=root, request=dict(trace="aA", **center), stats=True)
    expected = [center, dict(east=0, north=-0.6), dict(east=0.2, north=math.sqrt(0.14))]
    chain = sorted(sample["stats"]["samples"], key=lambda row: row["depth"])
    assert [row["id"] for row in chain] == [root, mid, leaf]
    for step, point in zip(chain, expected):
        assert "t" not in step["request"] and "position" not in step["request"]
        close_position({k: step["request"][k] for k in point}, point)
    result = 0.75 * 0.8 * 0.5 / (1 + 0.05 ** 2 + (math.sqrt(0.14) - 0.4) ** 2)
    assert math.isclose(sample["value"]["echo"], result, abs_tol=1e-12)
    report["echo"] = sample["value"]["echo"]
    report["samples"] = [dict(id=s["id"], **{k: s["request"][k] for k in ("east", "north", "trace")})
                         for s in chain]
    for sync in (False, True):
        via = enter(root, "/short", "south", 1)
        bottom = enter(mid, "/short", "north", 2)
        close_position(via["position"], expected[1])
        close_position(bottom["position"], expected[2])
        path = state()["history"]
        assert [(h["source"], h["hit"]["branch"]) for h in path] == [(mid, "south"), (leaf, "north")]
        pointer(c, slot, leaf, changed, cancel=True)
        close_position(c.call("view.attach", **slot)["position"], expected[2])
        pointer(c, slot, leaf, dict(east=.25, north=-.4))
        report["crossing"] = rejected(c, "nav.back", **slot, request={"sync": True})
        assert state()["depth"] == 2
        pointer(c, slot, leaf, changed)
        close_position(c.call("view.attach", **slot)["position"], changed)
        returned = []
        for i, orig in ((mid, 1), (root, 0)):
            back = c.call("nav.back", **slot, request={"sync": sync})
            p = reverse(returned[-1] if returned else changed) if sync else expected[orig]
            assert back["depth"] == orig and back["id"] == i
            close_position(back["position"], p)
            close_position(c.call("view.attach", **slot)["position"], p)
            returned.append(back["position"])
        assert not c.call("view", **slot, id=root)["settings"]["grid"]
        assert c.call("view.attach", **other)["position"] == changed
        assert c.call("nav.state", **other)["depth"] == 0
        report["sync" if sync else "original"] = dict(
            entry=[via["position"], bottom["position"]], move=changed, back=returned)

    # Change only the first path. Reversing the same move must now use B's baseline.
    c.call("view.update", **slot, position=center)
    via = enter(root, "/long", "south", 1)
    bottom = enter(mid, "/short", "north", 2)
    mixed = c.call("observe", space=space, id=root, request=dict(trace="bA", **center), stats=True)
    nodes = {n["id"]: n["request"] for n in mixed["stats"]["samples"]}
    for hit in (via, bottom):
        close_position({k: nodes[hit["id"]][k] for k in center}, hit["position"])
    pointer(c, slot, leaf, changed)
    back1 = c.call("nav.back", **slot, request={"sync": True})["position"]
    back2 = c.call("nav.back", **slot, request={"sync": True})["position"]
    close_position(back1, reverse(changed))
    close_position(back2, reverse(back1, half=.6))
    assert back2 != report["sync"]["back"][-1]
    report["longThenShort"] = dict(entry=[via["position"], bottom["position"]], back=[back1, back2])

    after = c.call("observe", space=space, id=root, request=dict(trace="aA", **center))
    assert after["value"] == sample["value"] and after["revision"] == revision
    report["unchangedRevision"] = revision


def targets(name):
    return {row["id"]: row for row in json.loads((folder / (name + ".json")).read_text())}


def click(rows, position):
    stage = rows["image/stage"]
    assert stage["available"] and stage["label"] == editor
    assert "transport/ruler" not in rows and "transport/play" not in rows
    frame = stage["pixels"]
    radius = min(frame["w"] / 3.8, frame["h"] / 2.32)
    x = frame["x"] + frame["w"] / 2 + (position["east"] - .65) * radius
    y = frame["y"] + frame["h"] / 2 - position["north"] * radius

    def inside(r):
        return r["x"] <= x < r["x"] + r["w"] and r["y"] <= y < r["y"] + r["h"]

    assert inside(stage["visiblePixels"]) and not any(map(inside, stage["occludedPixels"]))
    s = stage["deviceScale"]
    return f"at:{x / s:.6f},{y / s:.6f}"


def follow(label, actions, ids, dark):
    # Every control is actuated by NanoUI. A separate read-only MCP attachment
    # takes the coordinates from the desktop view while this exact window is alive.
    def wait(key):
        end = time.monotonic() + 30
        while not (folder / f"{label}-{key}.json").exists():
            if runner.done():
                raise AssertionError((key, runner.result()))
            assert time.monotonic() < end, key
            time.sleep(.01)

    with ThreadPoolExecutor(1) as pool:
        runner = pool.submit(gui, label, actions, dark=dark)
        wait(0)
        with Client(host, mode="attach") as c:
            space, = [e["space"] for e in c.call("env.list")["spaces"] if e["environment"] == env]
            stage, = [v for v in c.call("view.list", space=space)["views"] if v["viewId"] == "stage"]
            slot = dict(space=space, observer=stage["observer"], viewId=stage["viewId"])
            points = []
            for idx, (target, depth) in enumerate(ids):
                wait(idx)
                current = c.call("view.attach", **slot)
                nav = c.call("nav.state", **slot)
                assert nav["depth"] == depth and current["id"] == target, (idx, current, nav)
                assert nav["revision"] == report["unchangedRevision"]
                if depth:
                    assert current["position"] == nav["position"], (idx, current, nav)
                    assert [h["hit"]["branch"] for h in nav["history"]] == ["south", "north"][:depth]
                    assert all(h["path"] == "/short" for h in nav["history"])
                points.append(current["position"])
        exit_state = runner.result()
    assert exit_state["depth"] == 0 and exit_state["id"] == ids[0][0]
    assert not exit_state["message"] and not exit_state["layoutIssue"], exit_state
    assert exit_state["revision"] == report["unchangedRevision"]
    (proof / (label + ".png")).write_bytes((folder / (label + ".png")).read_bytes())
    return points


def desktop(root, mid, leaf):
    start = ["resize:1150x760", f"id:composition/{root}", "live:0.15"]
    gui("layout", start + [f"targets:{folder}/start.json"])
    rows = targets("start")
    assert rows["source/short"]["available"] and rows["source/long"]["available"]
    unresolved = gui("disjoint", start + [
        click(rows, dict(east=-.9, north=-.9)), "live:0.12", "id:source/short",
        f"targets:{folder}/empty.json", f"snap:{proof}/disjoint-menu.png",
        "id:navigation/openOnly", "id:stage/back"])
    assert unresolved["depth"] == 0 and unresolved["id"] == root
    empty = targets("empty")
    assert empty["navigation/openOnly"]["available"] and "navigation/choice/0" not in empty
    source = "id:source/short"
    south, north = "id:navigation/choice/1", "id:navigation/choice/0"
    arrived = gui("probe", start + [click(rows, center), "live:0.12", source, south,
                                    "live:0.12", source, north, "live:0.12", f"targets:{folder}/leaf.json"])
    assert arrived["depth"] == 2 and arrived["id"] == leaf
    bottom = targets("leaf")
    assert bottom["stage/back"]["available"] and bottom["stage/syncBack"]["available"]
    ids = [(root, 0), (mid, 1), (leaf, 2), (leaf, 2), (mid, 1), (root, 0)]
    for sync in (False, True):
        label = "desk-sync" if sync else "desk-original"
        back = "id:stage/syncBack" if sync else "id:stage/back"

        def stop(i):
            return [f"targets:{folder}/{label}-{i}.json", "live:0.7" if not i else "live:0.38"]

        actions = start + [click(rows, center)] + stop(0)
        if not sync:
            actions += [f"snap:{proof}/readings.png", "id:source/long", "id:navigation/cancel"]
        actions += [source, f"targets:{folder}/branches.json", f"snap:{proof}/{label}-choices.png",
                    south] + stop(1) + [source, north] + stop(2)
        actions += [click(bottom, changed)] + stop(3)
        actions += [back] + stop(4) + [back] + stop(5)
        points = follow(label, actions, ids, dark=sync)
        choices = targets("branches")
        assert "北侧交点" in choices["navigation/choice/0"]["label"]
        assert "南侧交点" in choices["navigation/choice/1"]["label"]
        close_position(points[0], center, 1e-5)
        close_position(points[1], dict(east=0, north=-.6), 1e-5)
        close_position(points[2], dict(east=.2, north=math.sqrt(.14)), 1e-5)
        close_position(points[3], changed, 1e-5)
        close_position(points[4], reverse(points[3]) if sync else points[1])
        close_position(points[5], reverse(points[4]) if sync else points[0])
        report[label] = dict(initial=points[0], entry=points[1:3], move=points[3], back=points[4:])


if __name__ == "__main__":
    try:
        ids = prepare()
        with Client(host, mode="isolated") as client:
            mcp(client, *ids)
        desktop(*ids)
        with Client(host, mode="isolated") as client:
            space = client.call("open", environment=env)["space"]
            saved = client.call("env.status", space=space)
            assert saved["revision"] == saved["savedRevision"] == report["unchangedRevision"]
            assert not saved["pending"] and not saved["error"]
            sample = client.call("observe", space=space, id=ids[0], request=dict(trace="aA", **center))
            assert sample["value"]["echo"] == report["echo"]
            report["reopened"] = saved["revision"]
        report["release"] = release.name
        summary = json.dumps(report, indent=2, ensure_ascii=False)
        (proof / "survey.json").write_text(summary + "\n")
        print(summary)
    finally:
        temp.cleanup()
