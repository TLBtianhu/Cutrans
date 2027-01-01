"""Interactive checks against only SDK Client and the signed app."""
import base64
import json
import os
import subprocess
import time

EDITOR = "orbit.editor/perspective"
ENV = "星图"
OBSERVER = "stargazer"


def scope(space, view):
    return dict(space=space, observer=OBSERVER, viewId=view)


def settings(c, k):
    return c.call("state", **k)["view"]["settings"]


def observe(c, k, i, png=None, **request):
    req = dict(width=768, height=456)
    req.update(request)
    shot = c.call("observe", **k, id=i, editor=EDITOR, request=req,
                  delivery=dict(encoding="png" if png else "none"))
    assert shot["pointer"] and shot["observation"] > 0
    assert shot["plot"] == dict(x=0, y=0, w=req["width"], h=req["height"], mapping="pick")
    if png:
        png.write_bytes(base64.b64decode(shot.pop("image")))
    if shot.get("frame"):
        more = c.call("frame.targets", space=k["space"], frame=shot["frame"])
        assert more["plot"] == shot["plot"] and more["targets"] == shot["targets"]
    return shot


def visible(shot):
    return sorted(t["key"] for t in shot["targets"])


def point(shot, key=None):
    p = next(t for t in shot["targets"] if t["key"] == key) if key else shot["plot"]
    return p["x"] + p["w"] / 2, p["y"] + p["h"] / 2


def gesture(c, k, shot, start, end=None, cancel=False):
    stroke = dict(k, observation=shot["observation"])
    c.call("pointer", **stroke, x=start[0], y=start[1], phase="down")
    if end:
        c.call("pointer", **stroke, x=end[0], y=end[1], phase="drag")
    if cancel:
        return c.call("pointer", **stroke, phase="cancel")
    x, y = end or start
    return c.call("pointer", **stroke, x=x, y=y, phase="up")


def pick(c, k, shot, expected, target=None):
    at = point(shot, target)
    gesture(c, k, shot, at)
    result = settings(c, k)
    assert result["selected"] == expected, (result, expected, at)
    assert c.call("view.read", **k)["document"]["focus"] == dict(path="/bodies", keys=[expected])
    return dict(azimuth=result["azimuth"], elevation=result["elevation"],
                rayPixel=at, hit=result["selected"], visible=visible(shot))


def snapshot(c, s, i):
    saved = c.call("env.flush", space=s)
    assert saved["revision"] == saved["savedRevision"]
    data = c.call("read", space=s, id=i)
    projection = c.call("observe", space=s, id=i, stats=True)["value"]
    assert data["value"] == projection
    return saved["revision"], projection


def exercise(c, s, i, proof, report):
    initial = snapshot(c, s, i)
    front, side = (scope(s, name) for name in ("desk", "aux"))
    for k, angle in ((front, 0), (side, 90)):
        c.call("view.create", **k, id=i)
        c.call("view", **k, id=i, editor=EDITOR, settings={"azimuth": angle})
    report["front"] = pick(c, front, observe(c, front, i), "sun")
    assert "sea" not in report["front"]["visible"]
    shot = observe(c, side, i)
    assert visible(shot) == ["dawn", "sea", "sun", "wake"]
    report["side"] = pick(c, side, shot, "sea", "sea")
    assert settings(c, front)["selected"] == "sun"
    first = c.call("view.entries", **front)["active"]
    c.call("view.store", **front, entry="far")
    shot = observe(c, front, i)
    gesture(c, front, shot, (36, 30), (420, 30))
    assert settings(c, front)["azimuth"] == 180, settings(c, front)
    assert settings(c, front)["selected"] == "sun"
    report["far"] = pick(c, front, observe(c, front, i), "sea")
    assert "sun" not in report["far"]["visible"]
    c.call("view.bind", **front, entry="far")
    c.call("view.recall", **front, entry=first)
    assert settings(c, front)["azimuth"] == 0 and settings(c, front)["selected"] == "sun"
    assert settings(c, side)["azimuth"] == 90
    observe(c, front, i, proof / "front.png")
    observe(c, side, i, proof / "side.png")
    assert initial == snapshot(c, s, i)

    # Drag across a second object, cancel, repeat and commit, then undo.
    shot = observe(c, side, i)
    a, b = (point(shot, key) for key in ("sea", "sun"))
    gesture(c, side, shot, a, b, cancel=True)
    assert initial == snapshot(c, s, i)
    shot = observe(c, side, i)
    gesture(c, side, shot, a, b)
    moved = snapshot(c, s, i)
    assert moved[0] == initial[0] + 1
    old = {row["$id"]: row for row in initial[1]["bodies"]}
    new = {row["$id"]: row for row in moved[1]["bodies"]}
    assert [key for key in old if old[key] != new[key]] == ["sea"]
    assert new["sea"]["z"] > old["sun"]["z"]
    assert new["sea"]["x"] == old["sea"]["x"] and new["sea"]["y"] == old["sea"]["y"]
    # The moved body now occludes the original one in the other view.
    assert "sun" not in visible(observe(c, front, i))
    assert settings(c, front)["selected"] == "sun"
    report["drag"] = dict(crossed="sun", changed="sea", before=old["sea"], after=new["sea"],
                          cancelRevision=initial[0], commitRevision=moved[0])
    c.call("undo", space=s)
    final = snapshot(c, s, i)
    assert final[0] == moved[0] + 1 and final[1] == initial[1]
    assert "sea" not in visible(observe(c, front, i))
    report["drag"]["undoRevision"] = final[0]
    for k in (front, side):
        c.call("view.save", **k, name=k["viewId"])
    c.call("view.remember", space=s, items=[dict(observer=OBSERVER, viewId=k["viewId"]) for k in (front, side)])
    c.call("view.flush")
    return first, final


def window(client, desktop, work, home, proof, i, report, baseline):
    controls = work / "layout.json"
    left, right, final = (work / f"{key}.json" for key in ("front", "far", "mcp"))
    prefix = [str(desktop), "--studio", "--silent", "--environment", ENV]
    start = f"resize:1010x680;id:composition/{i};live:0.2"
    env = dict(os.environ, CUTRANS_HOME=str(home))

    def render(steps, name, extra=()):
        return subprocess.Popen([*prefix, *extra, "--nanoui-snapshot=" + str(name),
                                 "--nanoui-script=" + steps], env=env, cwd=work,
                                text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def finish(process):
        try:
            out, err = process.communicate(timeout=40)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
            raise
        assert process.returncode == 0, (out, err)
        return json.loads(out)

    def wait_for(path):
        deadline = time.monotonic() + 10
        while process.poll() is None and time.monotonic() < deadline:
            if path.is_file():
                try:
                    json.loads(path.read_text())
                    return
                except (json.JSONDecodeError, UnicodeDecodeError):
                    pass  # The desktop is still writing the target list.
            time.sleep(0.02)
        raise TimeoutError(str(path))

    def stage(path):
        rows = json.loads(path.read_text())
        r = next(row for row in rows if row["id"] == "image/stage")
        assert r["label"] == EDITOR and r["available"] and r["plot"]["mapping"] == "pick"
        return r

    def inside(box, x, y):
        return box["x"] <= x < box["x"] + box["w"] and box["y"] <= y < box["y"] + box["h"]

    finish(render(f"{start};targets:{controls}", proof / "desk.png"))
    monitor = stage(controls)
    plot = monitor["plot"]
    x, y = (round(plot[a] + plot[b] / 2) for a, b in (("x", "w"), ("y", "h")))
    px, py = (v * monitor["deviceScale"] for v in (x, y))
    assert inside(monitor["visiblePixels"], px, py)
    assert not any(inside(box, px, py) for box in monitor["occludedPixels"])
    steps = (f"{start};at:{x},{y};live:0.2;targets:{left};live:2;"
             f"at:{x},{y};live:0.2;targets:{right};live:2;targets:{final}")
    process = render(steps, proof / "attached.png", ["--nanoui-dark"])
    try:
        wait_for(left)
        with client(desktop.with_name("cutrans-headless"), home=home, mode="attach") as c:
            s = c.call("open", environment=ENV)["space"]
            v, = c.call("view.list", space=s)["views"]
            k = dict(space=s, observer=v["observer"], viewId=v["viewId"])
            c.call("view.attach", **k)
            assert settings(c, k)["selected"] == "sun", settings(c, k)
            assert stage(left)["plot"] == plot
            c.call("view", **k, id=i, editor=EDITOR, settings=dict(azimuth=180, selected="sun"))
            wait_for(right)
            assert settings(c, k)["selected"] == "sea", settings(c, k)
            assert stage(right)["plot"] == plot
            shot = observe(c, k, i, width=monitor["pixels"]["w"], height=monitor["pixels"]["h"],
                           scale=monitor["deviceScale"])
            report["attached"] = dict(scope=k, plot=plot, click=[x, y], hits=["sun", "sea"],
                                      mcp=pick(c, k, shot, "dawn", "dawn"))
            assert snapshot(c, s, i) == baseline
    finally:
        result = finish(process)
    assert result["revision"] == baseline[0] and result["selection"] == ["dawn"]
    assert result["selectionPath"] == "/bodies"
    assert stage(final)["plot"] == plot
    report["attached"]["desktopSelection"] = result["selection"]


def reopen(c, i, first, baseline, angle, proof):
    s = c.call("open", environment=ENV)["space"]
    result = c.call("view.resume", space=s)
    assert result["warnings"] == [], result
    assert [v["viewId"] for v in result["views"]] == ["desk", "aux"]
    front, side = (scope(s, name) for name in ("desk", "aux"))
    assert settings(c, front)["azimuth"] == angle and settings(c, front)["selected"] == "sun"
    assert settings(c, side)["azimuth"] == 90 and settings(c, side)["selected"] == "sea"
    inventory = c.call("view.entries", **front)
    assert inventory["active"] == first and {e["entry"] for e in inventory["entries"]} == {first, "far"}
    assert inventory["bindings"] == [dict(target=i, entry="far")]
    c.call("view.recall", **front, entry="far")
    assert settings(c, front)["azimuth"] == 180 and settings(c, front)["selected"] == "sea"
    assert "sun" not in visible(observe(c, front, i, proof / "far.png"))
    c.call("view.recall", **front, entry=first)
    shot = observe(c, front, i, proof / "partial.png" if angle else None)
    if angle:
        assert visible(shot) == ["dawn", "sea", "sun", "wake"]
        hit = pick(c, front, shot, "sea", "sea")
    else:
        assert "sea" not in visible(shot)
        hit = pick(c, front, shot, "sun")
    assert settings(c, side)["azimuth"] == 90
    assert snapshot(c, s, i) == baseline
    c.call("view.flush")
    return dict(process=c.process.pid, entries=inventory, main=hit, side=settings(c, side))
