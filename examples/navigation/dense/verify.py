"""Check the loom with the public SDK, signed desktop and two MCP connections."""
import base64
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time


release = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(release / "SDK"))
from client import Client, ToolError, install_services

bundle, = release.glob("Cutrans *.app")
app = bundle / "Contents" / "MacOS"
headless = app / "cutrans-headless"
temporary = tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"])
scratch = Path(temporary.name)
proof = Path(os.environ["CUTRANS_PROOF_DIR"])
profile = scratch / "user"
os.environ["CUTRANS_HOME"] = str(profile)
source = Path(__file__).resolve().parent
plugin = "isle.loom"
editor = plugin + "/loom"
title = "潮汐织样"
report = {}
none = {"encoding": "none"}


def digest(data):
    return sha256(data).hexdigest()


def save_status(c, space):
    st = c.call("env.flush", space=space)
    assert not st["pending"] and not st["error"] and st["revision"] == st["savedRevision"], st
    return st["savedRevision"]


def prepare():
    package = scratch / (plugin + ".cti")
    subprocess.run([sys.executable, "-B", release / "SDK" / "pack.py", source, package], check=True)
    report["package"] = digest(package.read_bytes())
    report["providers"] = install_services(headless, profile, release / "Plugins", services=["gui", "mcp"])
    with Client(headless, mode="isolated") as c:
        assert c.call("install", path=str(package))["name"] == plugin
        c.call("env.create", environment=title)
        s = c.call("open", environment=title)["space"]
        first = c.call("create", space=s, plugin=plugin)
        i = first["id"]
        r = c.call("action", space=s, id=i, name="weave", args={}, revision=first["revision"])
        assert save_status(c, s) == r["revision"]
        pattern = c.call("observe", space=s, id=i)["value"]
        assert pattern["columns"] == 48 and len(pattern["knots"]) == 1344
        return i, r["revision"], pattern


def wait_for(fn, timeout=5):
    stop = time.monotonic() + timeout
    while True:
        result = fn()
        if result:
            return result
        if time.monotonic() > stop:
            raise TimeoutError(fn)
        time.sleep(0.02)


def stage(path):
    if not path.exists() or not path.stat().st_size:
        return None
    try:
        targets = json.loads(path.read_bytes())
    except json.JSONDecodeError:
        return None
    assert not any(t["id"].startswith("transport/") for t in targets)
    return next(t for t in targets if t["id"] == "image/stage" and t["action"] == "editSurface"
                and t["available"] and t["label"] == editor)


@contextmanager
def window(i, name, commands, *, dark=False, size="1520x700"):
    target_file = scratch / (name + ".json")
    script = [f"resize:{size}", f"id:composition/{i}", "live:0.25", f"targets:{target_file}", *commands]
    args = [app / "cutrans", "--studio", "--silent", "--environment", title,
            "--nanoui-snapshot=" + str(proof / (name + ".png")), "--nanoui-script=" + ";".join(script)]
    if dark:
        args.append("--nanoui-dark")
    proc = subprocess.Popen(args, stdout=subprocess.PIPE, text=True)
    try:
        canvas = wait_for(lambda: stage(target_file), timeout=30)
        yield canvas
        out, _ = proc.communicate(timeout=40)
        assert proc.returncode == 0, out
        status = json.loads(out.strip().splitlines()[-1])
        assert status["id"] == i and not status["message"], status
        report[name] = {k: status[k] for k in ("observer", "viewId", "revision", "selection", "selectionPath")}
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=10)


def attach(c, i):
    s, = [entry["space"] for entry in c.call("env.list")["spaces"] if entry["environment"] == title]
    v, = [v for v in c.call("view.list", space=s)["views"] if v["id"] == i]
    key = dict(space=s, observer=v["observer"], viewId=v["viewId"])
    assert c.call("view.attach", **key)["connections"] >= 2
    c.call("frame.watch", space=s, enabled=True)
    return key


def desktop_frame(c, scope, i, revision):
    def latest():
        frames = c.call("frame.list", space=scope["space"])["frames"]
        return next((f for f in frames if f["desktop"] and f["surface"] == "image/stage"
                     and f["observer"] == scope["observer"] and f["viewId"] == scope["viewId"]
                     and f["revision"] == revision and f["id"] == i and f["editor"] == editor), None)
    return wait_for(latest)


def center(canvas, frame, target):
    p = canvas["pixels"]
    x = p["x"] + p["w"] * (target["x"] + target["w"] * 0.5) / frame["sourceWidth"]
    y = p["y"] + p["h"] * (target["y"] + target["h"] * 0.5) / frame["sourceHeight"]

    def contains(r):
        return r["x"] <= x < r["x"] + r["w"] and r["y"] <= y < r["y"] + r["h"]

    assert contains(canvas["visiblePixels"]) and not any(map(contains, canvas["occludedPixels"]))
    return x / canvas["deviceScale"], y / canvas["deviceScale"]


def measure(i, rev, key, *, name="light", size="1520x700"):
    # NanoUI scripts are fixed before launch. Measure the exact same layout first.
    with window(i, name, ["live:2"], size=size) as canvas, Client(headless, mode="attach") as c:
        scope = attach(c, i)
        frame = desktop_frame(c, scope, i, rev)
        s = scope["space"]
        response = c.call("frame.targets", space=s, frame=frame["frame"], targetQuery={"key": key})
        target, = response["targets"]
        point = center(canvas, frame, target)
        report[name + "Geometry"] = dict(canvas=canvas, desktop=frame, target=target, press=point)
        c.call("frame.watch", space=s, enabled=False)
        return canvas, point


def read_dye(c, scope, i, key):
    return c.call("read", space=scope["space"], id=i, path=f"/knots/@{key}/dye")["value"]


def focused(c, scope, i):
    focus = c.call("view.attach", **scope)["focus"]
    settings = c.call("view", **scope, id=i, editor=editor)["settings"]
    assert focus == {"path": "/knots", "keys": [settings["knot"]]}, (focus, settings)
    return settings["knot"]


def stroke(c, scope, obs, x, y, delta, *, cancel=False):
    token = dict(scope, observation=obs)
    down = c.call("pointer", **token, phase="down", x=x, y=y)
    assert down["preview"] and "values" not in down
    if delta:
        drag = c.call("pointer", **token, phase="drag", x=x, y=y-delta)
        assert drag["preview"] and "values" not in drag
    if cancel:
        assert c.call("pointer", **token, phase="cancel")["cancelled"]
        return down["revision"]
    return c.call("pointer", **token, phase="up", x=x, y=y-delta)["revision"]


def observe(c, scope, i, query=None):
    args = {} if query is None else {"targetQuery": query}
    r = c.call("observe", **scope, id=i, editor=editor, request=dict(width=980, height=580),
               delivery=none, **args)
    assert r["pointer"] and not r["preview"] and r["observation"] > 0
    assert "t" not in r["request"]
    return r


def page_array(c, s, r, knots):
    frame = r["frame"]
    assert len(r["targets"]) == 64 and r["targetCount"] == len(knots)
    before = c.call("frame.list", space=s)
    targets = list(r["targets"])
    page = r
    sizes = [len(targets)]
    while "nextTargetCursor" in page:
        assert page["nextTargetOffset"] == len(targets)
        page = c.call("frame.targets", space=s, frame=frame, targetQuery=dict(
            cursor=page["nextTargetCursor"], limit=203, count=False))
        assert "targetCount" not in page
        sizes.append(len(page["targets"]))
        targets.extend(page["targets"])
    assert [t["key"] for t in targets] == [k["$id"] for k in knots]
    assert [t["value"] for t in targets] == [k["dye"] for k in knots]
    expected = [{"key": k["$id"], "value": k["dye"]} for k in knots if k["warp"]]
    q = dict(action="dyeWarp", fields=["key", "value"], limit=71)
    filtered = []
    while True:
        page = c.call("frame.targets", space=s, frame=frame, targetQuery=q)
        assert page["targetCount"] == len(expected)
        filtered.extend(page["targets"])
        if "nextTargetCursor" not in page:
            break
        q["cursor"] = page["nextTargetCursor"]
    assert filtered == expected
    count = c.call("frame.targets", space=s, frame=frame, targetQuery=dict(action="dyeWeft", limit=0))
    assert not count["targets"] and count["targetCount"] == len(knots) - len(expected)
    end = c.call("frame.targets", space=s, frame=frame, targetQuery=dict(offset=len(knots)-1))
    assert end["targets"] == targets[-1:]
    try:
        c.call("frame.targets", space=s, frame=frame, targetQuery=dict(action="dyeWeft", cursor=q["cursor"]))
    except ToolError as err:
        assert err.payload["err"] == "InvalidTargetQuery"
    else:
        raise AssertionError("cursor escaped action filter")
    after = c.call("frame.list", space=s)
    stable = lambda catalog: [(f["frame"], f["sourceId"]) for f in catalog["frames"] if not f["desktop"]]
    assert stable(before) == stable(after)
    report["pages"] = dict(frame=frame, pages=sizes, entries=len(targets), warp=len(expected),
                           weft=count["targetCount"], retained=stable(after))
    return targets


def crop_probe(c, s, r, targets):
    frame = r["frame"]
    # Grid pitch is 20 pixels at 980 x 580. These four hit rectangles share 5 x 5 pixels.
    spot = dict(x=350, y=310)
    overlap = [t for t in targets if t["x"] <= spot["x"] < t["x"] + t["w"]
               and t["y"] <= spot["y"] < t["y"] + t["h"]]
    assert len(overlap) == 4
    first = c.call("frame.point", space=s, frame=frame, **spot, targetQuery={"limit": 1})
    assert first["targets"] == overlap[:1] and first["targetCount"] == 4
    rest = c.call("frame.point", space=s, frame=frame, **spot,
                  targetQuery={"cursor": first["nextTargetCursor"]})
    assert rest["targets"] == overlap[1:]
    assert first["observation"] == r["observation"]
    crop = dict(x=320, y=280, width=60, height=60)
    delivery = dict(encoding="rgba", crop=crop, maxWidth=20)
    tile = c.call("frame.get", space=s, frame=frame, delivery=delivery)
    point = c.call("frame.point", space=s, frame=tile["frame"], x=10, y=10)
    assert (point["x"], point["y"]) == (351, 311)
    assert point["targets"] == overlap and point["observation"] == r["observation"]
    intersect = [t for t in targets if t["x"] < 380 and t["x"] + t["w"] > 320
                 and t["y"] < 340 and t["y"] + t["h"] > 280]
    assert tile["targets"] == intersect
    assert c.call("frame.targets", space=s, frame=tile["frame"])["targets"] == intersect
    original = c.call("frame.get", space=s, frame=tile["frame"], delivery={"encoding": "rgba"})
    assert original["targetCount"] == len(targets)
    rgba = base64.b64decode(original["rgba"])
    expected = b"".join(rgba[4*k:4*k+4] for y in range(281, 340, 3) for x in range(321, 380, 3)
                        for k in [y*980+x])
    assert expected == base64.b64decode(tile["rgba"])
    report["point"] = dict(original=spot, hit=overlap, crop=crop, cropPoint=[10, 10],
                           sampled=[point["x"], point["y"]], intersect=len(intersect),
                           rgba=digest(expected))
    return first, point, delivery, tile


def exercise(c, second, scope, i, rev, pattern):
    s = scope["space"]
    knots = pattern["knots"]
    # The other observer uses the same view name and composition but owns a separate selection.
    other = dict(scope, observer="atelier")
    second.call("view.create", **other, id=i, focus=dict(path="/knots", keys=[knots[-1]["$id"]]))
    assert focused(second, other, i) == knots[-1]["$id"]
    r = observe(c, scope, i)
    targets = page_array(c, s, r, knots)
    direct, point, delivery, tile = crop_probe(c, s, r, targets)
    x, y = point["x"], point["y"]
    t = point["targets"][-1]
    key = t["key"]
    old = t["value"]
    assert read_dye(c, scope, i, key) == old
    second.call("view.attach", **scope)
    across = second.call("frame.point", space=s, frame=tile["frame"], x=10, y=10)
    assert across["targets"] == point["targets"]
    try:
        second.call("pointer", **scope, observation=point["observation"], phase="down", x=x, y=y)
    except ToolError as err:
        assert err.payload["err"] == "InvalidObservation", err
        report["foreignPress"] = dict(pointObservation=across.get("observation"), error=err.payload["err"])
    else:
        raise AssertionError("second connection borrowed a gesture")
    second.call("view.detach", **scope)
    assert stroke(c, scope, direct["observation"], direct["x"], direct["y"], 21, cancel=True) == rev
    assert focused(c, scope, i) == knots[gui_index]["$id"]
    assert read_dye(c, scope, i, key) == old
    q = {"key": key, "action": t["action"]}
    pick = observe(c, scope, i, q)
    assert pick["targets"] == [t] and pick["targetCount"] == 1
    hit = c.call("frame.point", space=s, frame=pick["frame"], x=direct["x"], y=direct["y"])
    assert hit["targets"] == point["targets"] and hit["observation"] == pick["observation"]
    assert stroke(c, scope, hit["observation"], hit["x"], hit["y"], 0) == rev
    assert focused(c, scope, i) == key
    assert second.call("observe", **other, id=i)["value"] == pattern
    edit = observe(c, scope, i, q)
    # Hold focus constant when checking that the dye change itself altered pixels.
    selected = c.call("frame.get", space=s, frame=edit["frame"], delivery=delivery, targetQuery=q)
    assert selected["targets"] == [t]
    hit = c.call("frame.point", space=s, frame=selected["frame"], x=10, y=10)
    assert hit["targets"] == point["targets"] and hit["observation"] == edit["observation"]
    new_rev = stroke(c, scope, hit["observation"], hit["x"], hit["y"], 21)
    assert new_rev == rev+1 and focused(c, scope, i) == key
    assert focused(second, other, i) == knots[-1]["$id"]
    assert read_dye(second, other, i, key) == old+21
    # Ask the second connection to review the first one's retained crop.
    review = second.call("frame.get", space=s, frame=tile["frame"], delivery=delivery)
    assert review["rgba"] == tile["rgba"] and review["targets"] == tile["targets"]
    newer = observe(c, scope, i, q)
    assert newer["targets"] == [dict(t, value=old+21)]
    updated = c.call("frame.get", space=s, frame=newer["frame"], delivery=delivery)
    assert updated["rgba"] != selected["rgba"]
    desktop = desktop_frame(c, scope, i, new_rev)
    actual = c.call("frame.targets", space=s, frame=desktop["frame"], targetQuery=q)["targets"]
    assert len(actual) == 1 and actual[0]["value"] == old+21
    report["edit"] = dict(key=key, before=old, after=old+21, selectionOnlyRevision=rev, revision=new_rev,
                          replay=digest(base64.b64decode(review["rgba"])),
                          beforeWithSelection=digest(base64.b64decode(selected["rgba"])),
                          updated=digest(base64.b64decode(updated["rgba"])),
                          desktop=desktop, independent=focused(second, other, i))
    undo = c.call("undo", space=s, revision=new_rev)
    assert second.call("observe", **other, id=i)["value"] == pattern
    redo = c.call("redo", space=s, revision=undo["revision"])
    next(k for k in knots if k["$id"] == key)["dye"] += 21
    assert second.call("observe", **other, id=i)["value"] == pattern
    assert save_status(c, s) == redo["revision"]
    c.call("frame.watch", space=s, enabled=False)
    return redo["revision"]


gui_index = 48 * 8 + 14


def main():
    i, rev, pattern = prepare()
    knot = pattern["knots"][gui_index]
    key = knot["$id"]
    geometry, (x, y) = measure(i, rev, key)
    done = scratch / "after.json"
    commands = ["live:2", f"down:{x},{y}", f"move:{x},{y-12}", "up", "live:0.3",
                f"snap:{proof}/gui.png", f"targets:{done}", "live:7"]
    with window(i, "handoff", commands, dark=True) as canvas, Client(headless, mode="attach") as c, \
            Client(headless, mode="attach") as second:
        scope = attach(c, i)
        s = scope["space"]
        frame = desktop_frame(c, scope, i, rev)
        assert canvas["pixels"] == geometry["pixels"]
        target, = c.call("frame.targets", space=s, frame=frame["frame"], targetQuery={"key": key})["targets"]
        assert center(canvas, frame, target) == (x, y)
        wait_for(lambda: stage(done))
        c.wait_view_ready(**scope)
        assert focused(c, scope, i) == key
        assert read_dye(c, scope, i, key) == knot["dye"] + 12
        assert save_status(c, s) == rev + 1
        report["guiEdit"] = dict(key=key, before=knot["dye"], after=knot["dye"]+12, revision=rev+1)
        knot["dye"] += 12
        saved = exercise(c, second, scope, i, rev+1, pattern)
    assert report["handoff"]["revision"] == saved
    assert report["handoff"]["selection"] == [report["edit"]["key"]]
    with Client(headless, mode="isolated") as c:
        s = c.call("open", environment=title)["space"]
        result = c.call("observe", space=s, id=i)
        assert result["revision"] == saved and result["value"] == pattern
        report["reopened"] = dict(revision=saved, projection=digest(json.dumps(pattern, sort_keys=True).encode()))
    geometry, (x, y) = measure(i, saved, key, name="reopen", size="840x600")
    assert not report["reopen"]["selection"]
    with window(i, "narrow", [f"at:{x},{y}", "live:0.5"], size="840x600") as canvas:
        assert canvas["pixels"] == geometry["pixels"]
    assert report["narrow"]["revision"] == saved
    assert report["narrow"]["selection"] == [key]
    (proof / "dense.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    print(proof / "dense.json")


if __name__ == "__main__":
    with temporary:
        main()
