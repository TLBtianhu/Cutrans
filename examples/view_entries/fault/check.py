"""Reproduce in a managed task with python3 -B check.py <frozen release>."""
from contextlib import contextmanager
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile

release = Path(sys.argv[1]).resolve()
sdk = release / "SDK"
app = release / "Cutrans 0.49.app/Contents/MacOS"
desktop = app / "cutrans"
host = app / "cutrans-headless"
source = Path(__file__).resolve().parent
proof = Path(os.environ["CUTRANS_PROOF_DIR"])
sys.path.insert(0, str(sdk))
from client import Client, ToolError, install_services

plugin = "fault.section"
paper = "fault.paper"
editor = paper + "/section"
env_name = "Field"
scope = dict(observer="surveyor", viewId="map")


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


result = dict(host=digest(host), desktop=digest(desktop), client=digest(sdk / "client.py"))


def setup(tmp):
    # Even commands launched by the packer use the same disposable storage.
    for key, name in [("TMPDIR", "tmp"), ("ZIG_GLOBAL_CACHE_DIR", "zig"),
                      ("ZIG_LOCAL_CACHE_DIR", "local"), ("XDG_CACHE_HOME", "cache")]:
        d = tmp / name
        d.mkdir()
        os.environ[key] = str(d)
    tempfile.tempdir = os.environ["TMPDIR"]
    for name, deps in ((plugin, []), (paper, ["--lib", source / plugin])):
        subprocess.run([sys.executable, "-B", sdk / "pack.py", source / name, tmp / (name + ".cti"), *deps],
                       check=True, timeout=180, cwd=tmp)
    result["packages"] = {name: digest(tmp / (name + ".cti")) for name in (plugin, paper)}
    home = tmp / "user"
    os.environ["CUTRANS_HOME"] = str(home)
    result["services"] = install_services(host, home, release / "Plugins", services=["gui", "mcp", "encode.png"])
    with Client(host, mode="isolated") as c:
        for name in (plugin, paper):
            assert c.call("install", path=str(tmp / (name + ".cti")))["name"] == name
        c.call("env.create", environment=env_name)
        s = c.call("open", environment=env_name)["space"]

        def make(title, slip, base=0):
            return c.call("create", space=s, plugin=plugin, title=title,
                          values=dict(base=base, slip=slip, memo=""))["id"]

        west = make("探井", 8)
        east = make("探井", -6)
        parent = make("断层", 3, west)
        flush(c, s)
        return home, west, east, parent


def flush(c, s):
    c.call("env.flush", space=s)
    st = c.call("env.status", space=s)
    assert not st["pending"] and st["revision"] == st["savedRevision"] and not st["error"], st
    c.call("view.flush")
    return st["revision"]


@contextmanager
def server():
    # This handle exclusively owns a test process under the temporary profile.
    with subprocess.Popen([host, "serve"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          encoding="utf-8") as owner:
        try:
            owner.stdin.write('{"op":"service.list","args":{}}\n')
            owner.stdin.flush()
            assert json.loads(owner.stdout.readline())["services"]
            with Client(host, mode="attach") as a, Client(host, mode="attach") as b:
                s = a.call("open", environment=env_name)["space"]
                assert b.call("open", environment=env_name)["space"] == s
                yield owner, a, b, s
        finally:
            owner.stdin.close()
            if owner.poll() is None:
                assert owner.wait(timeout=20) == 0


def draw(c, k, i):
    return c.call("observe", **k, id=i, editor=editor, request=dict(width=640, height=360),
                  delivery=dict(encoding="none"))


def gui(tmp, label, steps, dark=False):
    targets = tmp / f"{label}.json"
    shot = proof / f"{label}.png"
    acts = [*steps, "live:0.25", f"targets:{targets}"]
    args = [desktop, "--studio", "--silent", "--environment", env_name,
            f"--nanoui-snapshot={shot}", "--nanoui-script=" + ";".join(acts)]
    if dark:
        args.append("--nanoui-dark")
    done = subprocess.run(args, text=True, capture_output=True, timeout=60)
    assert done.returncode == 0, (done.stderr, done.stdout)
    rows = json.loads(targets.read_text())
    report = json.loads(done.stdout)
    assert not report["layoutIssue"] and not report["message"], report
    assert shot.stat().st_size > 1000
    return report, {row["id"]: row for row in rows}


def click_west(tmp, west):
    steps = ["resize:1040x680", f"id:composition/{west}"]
    before, rows = gui(tmp, "day", steps)
    image = rows["image/stage"]
    assert image["available"]
    p = image["plot"]
    assert (p["a"], p["b"]) == (-40, 40) and image["label"] == editor
    x = round(p["x"] + 0.75 * p["w"])
    y = round(p["y"] + p["h"] / 2)

    def contains(rect):
        px, py = x * image["deviceScale"], y * image["deviceScale"]
        return rect["x"] <= px < rect["x"] + rect["w"] and rect["y"] <= py < rect["y"] + rect["h"]

    assert contains(image["visiblePixels"]) and not any(map(contains, image["occludedPixels"]))
    steps += [f"at:{x},{y}", "live:0.2", "id:view/field/grid"]
    report, after = gui(tmp, "night", steps, dark=True)
    assert after["image/stage"]["plot"] == p
    assert report["id"] == west and report["revision"] == before["revision"] + 1
    expected = p["a"] + (x - p["x"]) / p["w"] * (p["b"] - p["a"])
    result["desktopClick"] = dict(plot=p, point=[x, y], expected=expected, revision=report["revision"])
    return expected


def read(c, s, i):
    return c.call("read", space=s, id=i)


def meters(c, s, i):
    return c.call("observe", space=s, id=i)["value"]["meters"]


def replacement(path, value):
    return [dict(op="replace", path=path, value=value)]


def reject(c, op, cause=None, **args):
    try:
        c.call(op, **args)
    except ToolError as e:
        if cause:
            assert e.payload["err"] == cause, e.payload
        return e.payload["err"]
    raise AssertionError((op, args))


def race(a, b, op, args):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    start = Barrier(2)

    def send(c, data):
        start.wait(timeout=10)
        try:
            return c.call(op, **data)
        except ToolError as ex:
            return ex.payload["err"]

    with ThreadPoolExecutor(2) as pool:
        return list(pool.map(send, [a, b], args))


def collide(a, b, s, west, parent, gui_value):
    initial = read(a, s, west)
    actual = initial["value"]["slip"]
    assert math.isclose(actual, gui_value, abs_tol=1e-8), (actual, gui_value)
    result["desktopClick"]["readBack"] = actual
    key = dict(space=s, id=west, revision=initial["revision"])
    conflicts = race(a, b, "patch", [dict(key, patches=replacement("/slip", x)) for x in [7, -8]])
    winners = [i for i, item in enumerate(conflicts) if isinstance(item, dict)]
    assert len(winners) == 1, conflicts
    winner = [7, -8][winners[0]]
    loser = conflicts[1 - winners[0]]
    assert loser == "Conflict", conflicts
    updated = read(b, s, west)
    assert updated["value"]["slip"] == winner and updated["revision"] == key["revision"] + 1
    a.call("undo", space=s, revision=updated["revision"])
    baseline = read(b, s, west)
    assert baseline["value"] == initial["value"]
    key["revision"] = baseline["revision"]
    merged = race(a, b, "patch", [dict(key, patches=replacement(path, x)) for path, x in
                                   [("/slip", 12), ("/memo", "西侧")]])
    assert all(isinstance(v, dict) for v in merged), merged
    final = read(b, s, west)
    assert final["value"] == dict(base=0, memo="西侧", slip=12)
    assert final["revision"] == key["revision"] + 2
    assert meters(a, s, parent) == 15
    refused = reject(b, "delete", space=s, id=west, revision=final["revision"])
    assert read(a, s, west) == final
    result["concurrentCut"] = dict(winner=winner, loser=loser, merged=final["value"],
                                   parentMeters=15, deleteReferenced=refused)
    return final["revision"]


def entry_patch(entry, token, station):
    return dict(entry=entry, token=token, patches=replacement("/position", dict(station=station)))


def scenes(a, b, s, west):
    k = dict(scope, space=s)
    a.call("view.create", **k, id=west, position=dict(station="W"))
    a.call("view", **k, id=west, editor=editor, settings=dict(grid=True, scale=dict(limit=36)))
    old = a.call("view.read", **k)
    original = old["entry"]
    a.call("view.store", **k, entry="zoom")
    a.call("view", **k, id=west, editor=editor, settings=dict(grid=False, scale=dict(limit=24)))
    b.call("view.attach", **k)
    zoom = b.call("view.read", **k)
    assert zoom["entry"] == "zoom"
    both = race(a, b, "view.patch", [dict(k, **entry_patch(original, old["token"], "W1")),
                                     dict(k, **entry_patch("zoom", zoom["token"], "W2"))])
    assert all(isinstance(x, dict) for x in both), both
    wide = a.call("view.read", **k, entry=original)
    close = b.call("view.read", **k)
    assert wide["document"]["position"]["station"] == "W1"
    assert close["document"]["position"]["station"] == "W2"
    same = race(a, b, "view.patch", [dict(k, **entry_patch("zoom", close["token"], x)) for x in ("W3", "W4")])
    assert same.count("StaleView") == 1 and any(isinstance(x, dict) for x in same), same
    changes = [dict(scope, **entry_patch(original, wide["token"], "A")),
               dict(scope, **entry_patch("zoom", close["token"], "B"))]
    latest = b.call("view.read", **k)
    assert latest["document"]["position"]["station"] in ("W3", "W4")
    reject(a, "view.batch", "StaleView", space=s, changes=changes)
    assert a.call("view.read", **k, entry=original) == wide
    assert b.call("view.read", **k) == latest
    changes[1]["token"] = latest["token"]
    a.call("view.batch", space=s, changes=changes, preview=True)
    assert b.call("view.read", **k) == latest
    a.call("view.batch", space=s, changes=changes)
    assert b.call("view.read", **k, entry=original)["document"]["position"] == dict(station="A")
    assert b.call("view.read", **k)["document"]["position"] == dict(station="B")
    a.call("view.bind", **k, entry="zoom")
    a.call("view.save", **k, name="paper")
    a.call("view.remember", space=s, items=[scope])
    result["concurrentView"] = dict(independent=[original, "zoom"], conflict="StaleView",
                                    staleBatch="StaleView", stations=["A", "B"])
    return k, original


def documents(path):
    return {p.name: digest(p) for p in path.glob("*.cut")}


def crash(tmp):
    home, west, east, parent = setup(tmp)
    value = click_west(tmp, west)
    cuts = home / "Environments" / env_name / "Compositions"
    view = home / "Views/paper.view"
    with server() as (owner, a, b, s):
        rev = collide(a, b, s, west, parent, value)
        k, original = scenes(a, b, s, west)
        assert flush(a, s) == rev
        before = documents(cuts)
        saved = digest(view)
        assert len(before) == 3
        r = draw(a, k, west)
        assert r["view"] == dict(grid=False, scale=dict(limit=24)) and r["targets"][0]["value"] == 12
        assert (r["plot"]["a"], r["plot"]["b"]) == (-24, 24)
        p = r["plot"]
        stroke = dict(k, observation=r["observation"], y=p["y"] + p["h"] * 0.5)
        a.call("pointer", **stroke, phase="down", x=p["x"] + p["w"] * .5)
        draft = a.call("pointer", **stroke, phase="drag", x=p["x"] + p["w"] * .25, includeValues=True)
        assert draft["values"]["slip"] == -12, draft
        assert read(b, s, west)["value"]["slip"] == 12
        active = b.call("view.read", **k)
        reject(b, "view.patch", "GestureInProgress", **k, **entry_patch("zoom", active["token"], "X"))
        assert flush(b, s) == rev
        owner.kill()
        assert owner.wait(timeout=10) == -9
        result["forcedExit"] = dict(signal=9, draft=-12, committed=12, revision=rev,
                                    viewsHash=saved, cutHashes=before)
    assert digest(view) == saved and documents(cuts) == before
    with server() as (_, a, b, s):
        resume = a.call("view.resume", space=s)
        assert not resume["warnings"] and len(resume["views"]) == 1
        k = dict(scope, space=s)
        b.call("view.attach", **k)
        assert a.call("view.read", **k)["entry"] == "zoom"
        assert b.call("view.read", **k, entry=original)["document"]["position"] == dict(station="A")
        now = draw(b, k, west)
        assert not now["preview"] and now["view"] == r["view"] and now["targets"] == r["targets"]
        assert read(b, s, west)["value"]["slip"] == 12 and meters(a, s, parent) == 15
        assert flush(a, s) == rev
    assert digest(view) == saved and documents(cuts) == before
    return home, cuts, view, west, east, parent, original, rev


def manual(cuts, view, west, parent, original, rev):
    # No process has this environment open.
    disk = json.loads(view.read_bytes())
    target = cuts / f"{west}.cut"
    rock = json.loads(target.read_bytes())
    rock["values"]["slip"] = -10
    disk["entries"]["zoom"]["states"]["paper"]["value"]["limit"] = 18
    disk["entries"]["zoom"]["editors"][editor]["grid"] = True
    disk["entries"][original]["position"] = dict(station="A2")
    for path, data in ((view, disk), (target, rock)):
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    before = documents(cuts)
    with server() as (_, a, b, s):
        resumed = a.call("view.resume", space=s)
        assert not resumed["warnings"] and resumed["views"][0]["entry"] == "zoom", resumed
        k = dict(scope, space=s)
        b.call("view.attach", **k)
        shot = draw(b, k, west)
        assert shot["view"] == dict(grid=True, scale=dict(limit=18))
        assert shot["plot"]["b"] == 18 and shot["targets"][0]["value"] == -10
        assert meters(a, s, parent) == -7
        assert a.call("view.read", **k, entry=original)["document"]["position"] == dict(station="A2")
        prior = rev
        rev = flush(b, s)
        assert rev == prior + 1
    assert documents(cuts) == before
    result["offline"] = dict(slip=-10, meters=-7, scale=18, station="A2", revision=rev)
    return rev


def remove_editor(tmp, cuts, view, west, parent, original, rev):
    before = documents(cuts)
    prior = json.loads(view.read_bytes())
    with Client(host, mode="isolated") as c:
        c.call("uninstall", plugin=paper)
    with server() as (_, a, b, s):
        assert not a.call("editors", space=s, id=west)["editors"]
        resumed = a.call("view.resume", space=s)
        warnings = resumed["warnings"]
        assert {w["subject"] for w in warnings} == {editor, "fault.paper/scale"}
        assert all(w["preserved"] and w["code"] == "MissingPackage" for w in warnings)
        result["missing"] = dict(warnings=warnings, recovered=True, revision=rev, meters=-7)
        k = dict(scope, space=s)
        b.call("view.attach", **k)
        assert meters(a, s, parent) == -7
        b.call("view.update", **k, position=dict(station="B2"))
        assert flush(a, s) == rev
    after = json.loads(view.read_bytes())
    assert after["entries"][original] == prior["entries"][original]
    prior["entries"]["zoom"]["position"] = dict(station="B2")
    assert after == prior, after
    with Client(host, mode="isolated") as c:
        c.call("install", path=str(tmp / (paper + ".cti")))
    with server() as (_, a, b, s):
        resumed = a.call("view.resume", space=s)
        assert not resumed["warnings"]
        k = dict(scope, space=s)
        b.call("view.attach", **k)
        assert draw(b, k, west)["view"] == dict(grid=True, scale=dict(limit=18))
        assert b.call("view.read", **k)["document"]["position"] == dict(station="B2")
        assert meters(a, s, parent) == -7
        assert flush(a, s) == rev
    assert documents(cuts) == before


def redirect(home, cuts, view, west, east, parent, rev):
    untouched = digest(view)
    original = home / "Views/route.view"
    route = dict(observer="surveyor", viewId="route")
    with server() as (_, a, b, s):
        k = dict(route, space=s)
        a.call("view.create", **k, id=parent, position=dict(station="base"))
        root = a.call("view.read", **k)["entry"]
        a.call("nav.enter", **k, id=parent, path="/base")
        assert a.call("view.read", **k)["document"]["target"] == west
        a.call("view.store", **k, entry="detail")
        a.call("view.update", **k, position=dict(station="west"))
        a.call("view.bind", **k, entry="detail", via=True)
        b.call("view.attach", **k)
        prior = b.call("view.read", **k, entry=root)
        b.call("view.patch", **k, **entry_patch(root, prior["token"], "kept"))
        a.call("view.save", **k, name="route", autosave=False)
        assert flush(a, s) == rev
        before = digest(original)
        start = read(b, s, parent)
        b.call("patch", space=s, id=parent, revision=start["revision"], patches=replacement("/base", east))
        assert meters(a, s, parent) == -3
        reject(a, "nav.back", "StaleReference", **k, request=dict(sync=True))
        back = a.call("nav.back", **k)
        assert not back["linked"] and back["id"] == parent
        assert a.call("view.read", **k)["document"]["position"] == dict(station="base")
        assert b.call("view.read", **k, entry=root)["document"]["position"] == dict(station="kept")
        new = a.call("nav.enter", **k, id=parent, path="/base")
        assert new["id"] == east
        other = a.call("view.read", **k)
        assert other["entry"] != "detail" and other["document"]["position"] != dict(station="west")
        assert flush(b, s) == rev + 1
    expected = documents(cuts)
    with server() as (_, a, b, s):
        k = dict(route, space=s)
        opened = a.call("view.open", **k, name="route", autosave=True)
        now = a.call("view.read", **k)
        assert {w["code"] for w in opened["warnings"]} == {"StaleReference"} and not now.get("name")
        assert now["document"]["position"] == dict(station="base")
        assert now["entry"] != root and a.call("view.read", **k, entry=root)["document"]["position"] == dict(station="kept")
        assert now["document"]["target"] == parent and not now["document"]["trail"]
        a.call("view.update", **k, position=dict(station="temporary"))
        assert flush(b, s) == rev + 1
        assert meters(a, s, parent) == -3
        result["redirect"] = dict(old=west, new=east, oldMeters=-7, newMeters=-3,
                                  warnings=opened["warnings"], parentRetained=root,
                                  fallback=now["entry"], fileHash=before, revision=rev + 1)
    assert digest(original) == before and digest(view) == untouched and documents(cuts) == expected


def test(tmp):
    home, cuts, view, west, east, parent, original, rev = crash(tmp)
    rev = manual(cuts, view, west, parent, original, rev)
    report, rows = gui(tmp, "resume", ["resize:840x600", "id:studio/views", "click:管理视图…",
                                        "id:viewFiles/files", "id:viewFiles/load/paper"])
    p = rows["image/stage"]["plot"]
    assert report["id"] == west and report["revision"] == rev and (p["a"], p["b"]) == (-18, 18)
    result["desktopReopen"] = dict(plot=p, revision=rev, id=west)
    remove_editor(tmp, cuts, view, west, parent, original, rev)
    redirect(home, cuts, view, west, east, parent, rev)
    result["release"] = release.name
    result["screenshots"] = {f: digest(proof / f) for f in ("day.png", "night.png", "resume.png")}
    (proof / "fault.json").write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print("PASS", release.name)


with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as scratch:
    test(Path(scratch))
