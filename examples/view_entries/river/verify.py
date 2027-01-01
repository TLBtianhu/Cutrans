"""Verify with the frozen public SDK and signed binaries. Run via dev_task."""
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
RELEASE = Path(sys.argv[1]).resolve()
SDK = RELEASE / "SDK"
APP = RELEASE / "Cutrans 0.46.app/Contents/MacOS"
HOST = APP / "cutrans-headless"
DESK = APP / "cutrans"
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"])
sys.path.insert(0, str(SDK))
from client import Client, install_services

ENV = "河曲"
SLOT = {"observer": "mapper", "viewId": "chart"}
MAP, BANKS, OVER = ("river.chart/" + x for x in ("map", "banks", "overview"))
PACKAGES = {"river.gauge": [], "river.atlas": ["river.gauge"], "river.extent": [],
            "river.chart": ["river.gauge", "river.extent"]}


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def xy(e, n):
    return {"east": e, "north": n}


def extent(left, width, middle=20):
    return {"type": "river.extent/bounds", "value": dict(left=left, span=width, middle=middle)}


def tile(source, dx, dy):
    return dict(name="汊口", source=source, dx=dx, dy=dy, ratio=2)


def path(row):
    return "/tiles/@" + row["$id"] + "/source"


def package(work):
    for name, deps in PACKAGES.items():
        cmd = [sys.executable, "-B", SDK / "pack.py", HERE / name, work / (name + ".cti")]
        for dep in deps:
            cmd.extend(["--lib", HERE / dep])
        subprocess.run(cmd, check=True, cwd=work)


def build_scene(c, work):
    for name in PACKAGES:
        c.call("install", path=str(work / (name + ".cti")))
    c.call("env.create", environment=ENV)
    s = c.call("open", environment=ENV)["space"]
    gauge = c.call("create", space=s, plugin="river.gauge", title="河心测站")["id"]
    inner = c.call("create", space=s, plugin="river.atlas", title="分图",
                   values={"tiles": [tile(gauge, 0, -20)]})["id"]
    root = c.call("create", space=s, plugin="river.atlas", title="河网",
                  values={"tiles": [tile(inner, 0, 0), tile(inner, 1, -1)]})["id"]
    rows = c.call("read", space=s, id=root, path="/tiles")["value"]
    reach = c.call("read", space=s, id=inner, path="/tiles")["value"][0]
    return s, gauge, inner, root, rows, reach


def image(c, k, gauge, editor):
    shot = c.call("observe", **k, id=gauge, editor=editor, request=dict(width=960, height=528),
                  delivery={"encoding": "none"})
    assert shot["pointer"] and not shot["preview"]
    assert shot["plot"]["mapping"] == "linear"
    assert c.call("frame.targets", space=k["space"], frame=shot["frame"])["plot"] == shot["plot"]
    assert shot["request"]["east"] == shot["request"]["north"] == 0
    return shot


def stroke(c, k, shot, start, end, cancel=False):
    scope = dict(k, observation=shot["observation"])
    c.call("pointer", **scope, phase="down", x=start[0], y=start[1])
    midpoint = [(a+b)/2 for a, b in zip(start, end)]
    c.call("pointer", **scope, phase="drag", x=midpoint[0], y=midpoint[1])
    if cancel:
        assert c.call("pointer", **scope, phase="cancel")["cancelled"]
    else:
        return c.call("pointer", **scope, phase="up", x=end[0], y=end[1])["revision"]


def saved(c, s):
    c.call("env.flush", space=s)
    v = c.call("env.status", space=s)
    assert not v["pending"] and not v["error"] and v["revision"] == v["savedRevision"]
    return v["revision"]


def run_map(c, scene, report):
    s, gauge, inner, root, rows, reach = scene
    first, second = rows
    k = dict(SLOT, space=s)
    base = xy(12, 10)
    pos_a, pos_b = xy(48, 20), xy(50, 18)
    root_range, inner_range = extent(-80, 192), extent(-36, 120)

    def enter(row):
        at = xy(24, 20) if row == first else xy(25, 19)
        step = c.call("nav.enter", **k, id=root, path=path(row))
        assert step["mapped"] and step["linked"] and step["position"] == at and step["id"] == inner
        c.call("view.update", **k, states={"reach": inner_range})
        hit = c.call("nav.enter", **k, id=inner, path=path(reach))
        assert hit["mapped"] and hit["depth"] == 2 and hit["id"] == gauge
        assert hit["position"] == (pos_a if row == first else pos_b)
        v = c.call("view.read", **k)
        assert [p["path"] for p in v["document"]["trail"]] == [path(row), path(reach)]
        return v["entry"]

    def back(row, sync=False):
        a = c.call("nav.back", **k, request={"sync": sync})
        assert a["id"] == inner and a["linked"]
        assert a["position"] == (xy(31, 15) if sync else xy(24, 20) if row == first else xy(25, 19)), a
        assert c.call("view.attach", **k)["states"]["reach"] == inner_range
        b = c.call("nav.back", **k, request={"sync": sync})
        assert b["id"] == root and b["linked"]
        assert b["position"] == (xy(15, 8) if sync else base), b
        assert c.call("view.attach", **k)["states"]["reach"] == root_range
        return [a["position"], b["position"]]

    def sample():
        return c.call("observe", space=s, id=root, request=base)["value"]["metres"]

    c.call("view.create", **k, id=root, position=base, states={"reach": root_range})
    before = saved(c, s)
    assert sample() == 0
    assert c.call("observe", space=s, id=root, request=xy(11.5, 10.5))["value"]["metres"] == 0
    missing = c.call("locate", space=s, id=root, path=path(first), request={"position": {"east": 5}})
    assert missing["positions"] == []
    enter(first)
    c.call("view.store", **k, entry="bankA")
    c.call("view.bind", **k, entry="bankA", via=True)
    c.call("view.update", **k, states={"reach": extent(24, 48), "basin": extent(0, 96)})
    back(first)
    enter(second)
    c.call("view.bind", **k, entry="bankA", via=True)
    back(second)
    assert enter(second) == "bankA"
    assert image(c, k, gauge, BANKS)["view"]["bounds"] == extent(24, 48)["value"]
    # One gesture moves the shared instance using the initial axes throughout.
    assert stroke(c, k, image(c, k, gauge, BANKS), (360, 240), (440, 260)) == before
    expect = extent(20, 48, 21)["value"]
    assert image(c, k, gauge, MAP)["view"]["bounds"] == expect
    report["originalReturn"] = back(second)
    assert enter(first) == "bankA"
    main = image(c, k, gauge, MAP)
    overview = image(c, k, gauge, OVER)
    assert main["view"]["bounds"] == expect
    assert overview["view"]["bounds"] == extent(0, 96)["value"]
    assert saved(c, s) == before
    report["shared"] = dict(binding="bankA", map=main["plot"], overview=overview["plot"],
                            positionA=main["request"]["position"], revision=before)
    # Gauge edits alter the projection. A cancelled stroke and an undo both restore it.
    for cancel in (True, False):
        shot = image(c, k, gauge, MAP)
        grip, = shot["targets"]
        assert grip["key"] == "/station"
        x, y = grip["x"] + grip["w"]/2, grip["y"] + grip["h"]/2
        stroke(c, k, shot, (x, y), (x+80, y+20), cancel)
        if cancel:
            assert sample() == 0 and saved(c, s) == before
        else:
            assert math.isclose(sample(), math.sqrt(5)/4)
            report["mcpDrag"] = {"station": c.call("read", space=s, id=gauge, path="")["value"],
                                 "rootMetres": sample(), "cancelVerified": True}
            assert report["mcpDrag"]["station"] == xy(52, 19)
            c.call("undo", space=s)
            assert sample() == 0
    back(first)
    assert enter(second) == "bankA"
    c.call("view.store", **k, entry="bankB")
    c.call("view.bind", **k, entry="bankB", via=True)
    dormant = c.call("view.read", **k, entry="bankA")
    c.call("view.update", **k, states={"reach": extent(30, 40)})
    doc = c.call("view.read", **k)
    assert doc["entry"] == "bankB" and doc["document"]["position"] == pos_b
    c.call("view.patch", **k, entry="bankA", token=dormant["token"], patches=[
        {"op": "replace", "path": "/states/basin/value/span", "value": 128}])
    assert c.call("view.read", **k)["token"] == doc["token"]
    assert image(c, k, gauge, OVER)["view"]["bounds"]["span"] == 96
    root_doc = c.call("read", space=s, id=root, path="/tiles")
    c.call("write", space=s, id=root, revision=root_doc["revision"], values={"tiles": rows[::-1]})
    assert c.call("read", space=s, id=root, path="/tiles")["value"] == rows[::-1]
    assert sample() == 0
    nav = c.call("nav.state", **k)
    assert all(item["linked"] for item in nav["history"])
    assert [step["path"] for step in nav["history"]] == [path(second), path(reach)]
    frame = image(c, k, gauge, MAP)
    assert frame["plot"]["a"] == 30 and frame["plot"]["b"] == 70
    stroke(c, k, frame, (768, 504), (768, 504))
    # With a span of 40 over 960 pixels, 10 m south is 240 px below centre.
    target = xy(62, 10)
    assert c.call("view.attach", **k)["position"] == target
    report["syncReturn"] = [target] + back(second, sync=True)
    c.call("view.update", **k, position=base)
    assert enter(first) == "bankA"
    assert image(c, k, gauge, MAP)["view"]["bounds"] == expect
    assert image(c, k, gauge, OVER)["view"]["bounds"]["span"] == 128
    back(first)
    assert enter(second) == "bankB"
    assert image(c, k, gauge, MAP)["view"]["bounds"] == extent(30, 40)["value"]
    entries = c.call("view.entries", **k)
    assert len(entries["bindings"]) == 2
    report["independent"] = dict(bindings=entries["bindings"], active=entries["active"],
                                 newOrder=[x["$id"] for x in rows[::-1]], positionB=pos_b,
                                 inactivePatch={"bankA": 128, "bankB": 96})
    c.call("view.save", **k, name=ENV)
    c.call("view.remember", space=s, items=[SLOT])
    c.call("view.flush")
    report["revision"] = saved(c, s)
    assert report["revision"] == before+3
    return c.call("view.read", **k)["document"]


def reopen(c, scene, expected, report):
    _, gauge, _, root, _, _ = scene
    s = c.call("open", environment=ENV)["space"]
    k = dict(SLOT, space=s)
    result = c.call("view.resume", space=s)
    assert not result["warnings"] and len(result["views"]) == 1
    now = c.call("view.read", **k)
    assert now["entry"] == "bankB" and now["document"] == expected, (now, expected)
    assert saved(c, s) == report["revision"]
    assert c.call("observe", space=s, id=root, request=xy(12, 10))["value"]["metres"] == 0
    shot = image(c, k, gauge, MAP)
    assert shot["view"]["bounds"] == expected["states"]["reach"]["value"]
    assert shot["request"]["position"] == expected["position"]
    copy = dict(space=s, observer="peer", viewId="detail")
    c.call("view.open", **copy, name=ENV)
    c.call("view.recall", **copy, entry="bankA")
    assert image(c, copy, gauge, OVER)["view"]["bounds"]["span"] == 128
    c.call("view.update", **copy, states={"reach": extent(33, 30)})
    assert image(c, copy, gauge, MAP)["plot"]["a"] == 33
    assert c.call("view.read", **k)["document"] == expected
    assert c.call("view.read", **k, entry="bankA")["document"]["states"]["reach"] == extent(20, 48, 21)
    assert saved(c, s) == report["revision"]
    return dict(plot=shot["plot"], position=shot["request"]["position"], grid=shot["view"]["grid"])


def desktop(work, label, script, dark=False):
    png = PROOF / (label+".png")
    controls = work / "targets.json"
    cmd = [DESK, "--studio", "--silent", "--environment", ENV,
           "--nanoui-snapshot="+str(png), "--nanoui-script="+script+";targets:"+str(controls)]
    if dark:
        cmd.append("--nanoui-dark")
    done = subprocess.run(cmd, text=True, capture_output=True, timeout=60)
    if done.returncode:
        print(done.stdout[-1000:], done.stderr[-1000:])
    done.check_returncode()
    status = json.loads(done.stdout.splitlines()[-1])
    rows = json.loads(controls.read_text())
    assert not status["layoutIssue"]
    return status, {r["id"]: r for r in rows}


def verify(work):
    home = work / "visitor"
    os.environ.update(TMPDIR=str(work), CUTRANS_HOME=str(home))
    package(work)
    report = dict(host=sha(HOST), desktop=sha(DESK), client=sha(SDK / "client.py"), release=RELEASE.name)
    report["services"] = install_services(HOST, home, RELEASE / "Plugins", services=["gui", "mcp"])
    with Client(HOST, home=home, mode="isolated") as c:
        scene = build_scene(c, work)
        doc = run_map(c, scene, report)
    with Client(HOST, home=home, mode="isolated") as c:
        report["resume"] = reopen(c, scene, doc, report)

    view = home / "Views" / (ENV+".view")
    cuts = {p.name: sha(p) for p in home.glob("**/Compositions/*.cut")}
    assert len(cuts) == 3
    raw = json.loads(view.read_text())
    assert raw["active"] == "bankB"
    for entry in [raw["entries"]["bankB"], doc]:
        entry["states"]["reach"] = extent(20, 56)
        entry["position"] = xy(60, 24)
        entry["editors"][MAP]["grid"] = False
    view.write_text(json.dumps(raw, ensure_ascii=False, indent=2))
    with Client(HOST, home=home, mode="isolated") as c:
        report["offline"] = reopen(c, scene, doc, report)
        assert not report["offline"]["grid"]
    assert cuts == {p.name: sha(p) for p in home.glob("**/Compositions/*.cut")}
    report["unchangedCuts"] = cuts
    script = ("resize:1200x760;id:studio/views;id:menu/mount/files;"
              f"id:viewFiles/files;id:viewFiles/load/{ENV};live:0.2")
    status, controls = desktop(work, "gui-test", script)

    _, gauge, _, root, rows, reach = scene
    stage = controls["image/stage"]
    p = stage["plot"]
    assert status["id"] == gauge and status["depth"] == 2
    assert status["revision"] == report["revision"] and stage["available"] and stage["label"] == MAP
    assert (p["a"], p["b"]) == (20, 76)
    x = round(p["x"] + p["w"]*(48-p["a"])/(p["b"]-p["a"]))
    y = round(p["y"] + p["h"]/2)
    dx, dy = 42, -32
    def contains(rect, x, y):
        return rect["x"] <= x < rect["x"]+rect["w"] and rect["y"] <= y < rect["y"]+rect["h"]
    for a, b in [(x, y), (x+dx, y+dy)]:
        pixel = a*stage["deviceScale"], b*stage["deviceScale"]
        assert contains(stage["visiblePixels"], *pixel)
        assert not any(contains(rect, *pixel) for rect in stage["occludedPixels"])
    moved, new = desktop(work, "gui-drag", script+f";down:{x},{y};move:{x+dx},{y+dy};up;live:0.25", True)
    assert stage["plot"] == new["image/stage"]["plot"] and moved["revision"] == status["revision"]+1, moved
    scale = (p["b"]-p["a"])/p["w"]
    with Client(HOST, home=home, mode="isolated") as c:
        s = c.call("open", environment=ENV)["space"]
        actual = c.call("read", space=s, id=gauge, path="")["value"]
        expected = xy(48+dx*scale, 20-dy*scale)
        for axis in expected:
            assert math.isclose(actual[axis], expected[axis])
        root_distance = c.call("observe", space=s, id=root, request=xy(12, 10))["value"]["metres"]
        expected_distance = min(math.hypot(actual["east"] - a, actual["north"] - b)
                                for a, b in [(48, 20), (50, 18)]) / 4
        assert math.isclose(root_distance, expected_distance)
        assert saved(c, s) == moved["revision"]
    report["gui"] = dict(station=actual, plot=p, deltaPoints=[dx, dy], revision=moved["revision"],
                         rootMetres=root_distance, depth=moved["depth"])
    full, _ = desktop(work, "gui-back", script.replace("viewFiles/load/", "viewFiles/bind/") +
                      ";id:stage/syncBack;id:stage/syncBack;live:0.25")
    assert full["id"] == root and full["depth"] == 0 and full["revision"] == moved["revision"]
    def enter_gui(tile):
        return f";id:row/tiles/@{tile['$id']};id:source{path(tile)}"

    for row, entry, high in [(rows[0], "bankA", 68), (rows[1], "bankB", 76)]:
        route = script + enter_gui(row) + enter_gui(reach) + ";resize:840x600;live:0.2"
        here, widgets = desktop(work, "gui-" + entry, route)
        assert here["depth"] == 2 and here["id"] == gauge and here["revision"] == moved["revision"]
        plot = widgets["image/stage"]["plot"]
        assert plot["a"] == 20 and plot["b"] == high, (entry, plot)
        report["gui"][entry] = plot
    with Client(HOST, home=home, mode="isolated") as c:
        s = c.call("open", environment=ENV)["space"]
        resumed = c.call("view.resume", space=s)
        assert not resumed["warnings"]
        v = c.call("view.read", space=s, **SLOT)
        assert v["document"]["position"] == xy(14.5, 11.5)
        report["gui"]["syncRoot"] = v["document"]["position"]
        c.call("close", space=s)
        for package_name in ("river.chart", "river.extent"):
            c.call("uninstall", plugin=package_name)
    with Client(HOST, home=home, mode="isolated") as c:
        s = c.call("open", environment=ENV)["space"]
        assert c.call("editors", space=s, id=gauge)["editors"] == []
        assert c.call("observe", space=s, id=root, request=xy(12, 10))["value"]["metres"] == root_distance
        assert saved(c, s) == moved["revision"]
        report["withoutEditor"] = dict(revision=moved["revision"], rootMetres=root_distance)
    report["packages"] = {name: sha(work / (name + ".cti")) for name in PACKAGES}
    (PROOF / "river.json").write_text(json.dumps(report, ensure_ascii=False, indent=2)+"\n")
    print("River verified", report["gui"])


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("复验需要打开 Python 断言")
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as temp:
        verify(Path(temp))
