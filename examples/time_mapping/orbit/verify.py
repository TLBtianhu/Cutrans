"""Exercise the installed 0.49 package through MCP and the desktop."""
import base64
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import zlib

HERE = Path(__file__).resolve().parent
SDK = Path(sys.argv[1]).resolve()
BIN = SDK.parent / "Cutrans 0.49.app/Contents/MacOS"
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"])
sys.path.insert(0, str(SDK))
from client import install_services, Client, ToolError

LABELS = ["内圈加速", "中圈定格", "外圈折返"]
BRANCHES = ["core", "steps", "tide"]
SIZE = 81


def rgba(observation, width=SIZE, height=SIZE):
    """Read the unfiltered RGBA8 rows emitted by this build's MCP PNG writer."""
    png = base64.b64decode(observation["image"])
    assert png[:8] == b"\x89PNG\r\n\x1a\n" and png[24:29] == bytes([8, 6, 0, 0, 0])
    data = bytearray()
    i = 8
    while i < len(png):
        length = int.from_bytes(png[i:i+4], "big")
        if png[i+4:i+8] == b"IDAT":
            data += png[i+8:i+8+length]
        i += length + 12
    pixels = bytearray(zlib.decompress(data))
    stride = width * 4 + 1
    assert len(pixels) == height * stride and not any(pixels[::stride])
    del pixels[::stride]
    return pixels


def check_samples(c, s, ids):
    sky, inner, outer = ids
    def observe(node, t):
        return c.call("observe", space=s, id=node, stats=True,
                      request=dict(t=t, width=SIZE, height=SIZE))

    def locate(t, node=outer, *, reverse=False, branch=None, **point):
        query = dict(position=dict(t=t, **point), reverse=reverse)
        if branch is not None:
            query["branch"] = branch
        hit = c.call("locate", space=s, id=node, path="/source", request=query)
        assert hit["mode"] == "custom" and hit["source"] == (inner if node == outer else sky)
        return hit["positions"]

    def expected(t):
        return [1 + t*t/8, int(t) + .25, .5 + (t - 2)**2 / 2]

    rings = []
    for y in range(SIZE):
        for x in range(SIZE):
            radius = math.hypot(x - 40, y - 40) / (SIZE / 2)
            rings.append(0 if radius < .36 else 1 if radius < .66 else 2)
    checks = []
    for t in [0, .25, .999, 1, 1.625, 2, 2.5, 3, 3.999]:
        positions = locate(t)
        assert [p["branch"] for p in positions] == BRANCHES
        assert [p["label"] for p in positions] == LABELS
        times = [p["position"]["t"] for p in positions]
        assert all(math.isclose(a, b) for a, b in zip(times, expected(t)))
        obs = observe(outer, t)
        samples = obs["stats"]["samples"]
        assert not obs["stats"]["truncated"]
        assert sorted(p["request"]["t"] for p in samples if p["id"] == inner) == sorted(times)
        upstream = []
        for i, x in enumerate([50, 61, 73]):
            click = dict(x=x+.1, y=40, width=SIZE, height=SIZE)
            pos, = locate(t, **click)
            assert pos == dict(positions[i], position=dict(positions[i]["position"], **click))
            child, = locate(pos["position"]["t"], node=inner, **click)
            assert child["branch"] == BRANCHES[i] and child["label"] == LABELS[i]
            assert math.isclose(child["position"]["t"], expected(times[i])[i])
            assert any(p["id"] == sky and p["request"]["t"] == child["position"]["t"] for p in samples)
            upstream.append(child["position"]["t"])
        pixels = rgba(obs)
        sources = [rgba(observe(sky, u)) for u in upstream]
        for k, ring in enumerate(rings):
            start = 4*k
            assert pixels[start:start+4] == sources[ring][start:start+4], (t, k, ring)
        checks.append(dict(t=t, times=times, sky=upstream, renders=obs["stats"]["renders"]))
    for t in [-.001, 4, 8]:
        obs = observe(outer, t)
        assert not locate(t) and obs["stats"]["renders"] == 1 and not any(rgba(obs))
    assert not locate(0, signal="audio") and not locate(1, branch="不存在")
    assert not locate(0, branch=BRANCHES[2], x=40, y=40, width=SIZE, height=SIZE)
    assert not locate(3, reverse=True, branch=BRANCHES[0])
    assert locate(1.25, reverse=True, branch=BRANCHES[1]) == [dict(position=dict(t=1, until=2), confirm=True, branch=BRANCHES[1], label=LABELS[1])]
    assert not locate(1.2501, reverse=True, branch=BRANCHES[1])
    for t, expected_parents in [(.499, []), (.5, [2]), (.625, [1.5, 2.5]), (2.5, [0]), (2.501, [])]:
        assert [p["position"]["t"] for p in locate(t, reverse=True, branch=BRANCHES[2])] == expected_parents
    # Two branches can share the same source frame but have different inverses.
    coincident = locate(math.sqrt(2))
    assert [p["position"]["t"] for p in coincident[:2]] == [1.25, 1.25]
    assert coincident[0]["branch"] != coincident[1]["branch"]
    stats = observe(inner, math.sqrt(2))["stats"]
    assert stats["memoHits"] == 1 and stats["renders"] == 3, stats
    tiny = []
    for w, h in [(1, 1), (1, 2), (3, 3), (4, 6), (8, 5)]:
        frame = dict(width=w, height=h)
        obs = c.call("observe", space=s, id=inner, stats=True, request=dict(t=0, **frame))
        pixels = rgba(obs, w, h)
        sources = {}
        for y in range(h):
            for x in range(w):
                hit, = locate(0, node=inner, x=x, y=y, **frame)
                u = hit["position"]["t"]
                if u not in sources:
                    ref = c.call("observe", space=s, id=sky, request=dict(t=u, **frame))
                    sources[u] = rgba(ref, w, h)
                start = 4*(y*w+x)
                assert pixels[start:start+4] == sources[u][start:start+4]
        assert obs["stats"]["renders"] == 1 + len(sources)
        tiny.append(dict(**frame, times=sorted(sources)))
    return dict(frames=checks, pixelComparisons=SIZE*SIZE*len(checks),
                outsideShutter=[-.001, 4, 8], singlePixelQueries=6*len(checks),
                thumbnails=tiny, thumbnailPixels=sum(r["width"]*r["height"] for r in tiny),
                coincident=coincident[:2], memoHits=stats["memoHits"])


def check_nav(c, s, ids, revision):
    sky, inner, outer = ids
    slot = dict(space=s, observer="astronomer", viewId="lens")
    def enter(node, *, t=None, **query):
        if t is not None:
            query["position"] = {"t": t}
        return c.call("nav.enter", **slot, id=node, path="/source", revision=revision, request=query)

    def back(*, t=None, **query):
        if t is not None:
            query["position"] = {"t": t}
        return c.call("nav.back", **slot, revision=revision, request=query)

    def state():
        return c.call("nav.state", **slot)

    trip = []
    def checkpoint(result, node, depth, t):
        assert result["depth"] == depth and result["id"] == node
        assert math.isclose(result["position"]["t"], t) and result["revision"] == revision
        trip.append(dict(id=node, depth=depth, t=result["position"]["t"]))

    assert enter(outer, t=0)["ambiguous"] and state()["depth"] == 0
    checkpoint(enter(outer, t=0, choice=2), inner, 1, 2.5)
    checkpoint(enter(inner, choice=2), sky, 2, .625)
    assert c.call("nav.state", **dict(slot, viewId="other"))["depth"] == 0
    before = state()
    try:
        back(sync=True, t=.3)
    except ToolError as e:
        assert e.payload["err"] == "NoLocation", e
    else:
        raise AssertionError("expected NoLocation")
    query = back(sync=True)
    assert query["ambiguous"] and [x["position"]["t"] for x in query["positions"]] == [1.5, 2.5]
    assert before == state()
    checkpoint(back(sync=True, choice=0), inner, 1, 1.5)
    query = back(sync=True)
    assert query["ambiguous"] and state()["depth"] == 1
    assert [p["position"]["t"] for p in query["positions"]] == [2-math.sqrt(2), 2+math.sqrt(2)]
    checkpoint(back(sync=True, choice=1), outer, 0, 2+math.sqrt(2))
    # Within a frozen second, retain the exact subsecond anchor.
    checkpoint(enter(outer, t=1.625, choice=1), inner, 1, 1.25)
    checkpoint(back(sync=True), outer, 0, 1.625)
    # A moved cursor on the innermost clock must affect both inverse calculations.
    checkpoint(enter(outer, t=0, choice=0), inner, 1, 1)
    checkpoint(enter(inner, choice=0), sky, 2, 1.125)
    checkpoint(back(sync=True, t=1.5), inner, 1, 2)
    checkpoint(back(sync=True), outer, 0, math.sqrt(8))
    # Plain back ignores branch ambiguity.
    checkpoint(enter(outer, t=.25, choice=2), inner, 1, 2.03125)
    checkpoint(back(), outer, 0, .25)
    assert state()["depth"] == 0
    return trip


def gui(tmp, ids, revision):
    sky, inner, outer = ids
    start = ["resize:1100x720", f"id:composition/{outer}", "id:tab/inspector", "id:source/source"]
    enter = ["id:navigation/choice/2", "id:tab/inspector", "id:source/source",
             "id:navigation/choice/2", "id:tab/stage"]
    statuses = []
    def run(script, theme, target, node, t, depth):
        proc = subprocess.run([BIN/"cutrans", "--studio", "--environment", "Orbit", "--silent",
                               "--nanoui-"+theme, f"--nanoui-snapshot={target}",
                               "--nanoui-script="+";".join(script)], text=True, stdout=subprocess.PIPE,
                              check=True, timeout=60)
        result = json.loads(proc.stdout)
        assert target.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
        assert (result["id"], result["depth"], result["revision"]) == (node, depth, revision), result
        assert math.isclose(result["time"], t) and not result["message"], result
        statuses.append({key:result[key] for key in ("id", "time", "depth", "revision")})

    run(start+[f"snap:{PROOF}/orbit.png"]+enter, "dark", PROOF/"sky.png", sky, .625, 2)
    run(start+enter+["id:stage/back", "id:stage/back"], "light", tmp/"back.png", outer, 0, 0)
    sequence = ["id:stage/syncBack", "id:navigation/choice/0", "id:stage/syncBack",
                f"targets:{tmp}/choices.json", f"snap:{PROOF}/return.png",
                "id:navigation/choice/1", "id:tab/stage"]
    run(start+enter+sequence, "light", PROOF/"composite.png", outer, 2+math.sqrt(2), 0)
    choices = [row["label"] for row in json.loads((tmp/"choices.json").read_text())
               if row["available"] and row["id"].startswith("navigation/choice/")]
    assert len(choices) == 2 and all(LABELS[2] in label for label in choices)
    return dict(sessions=statuses, choices=choices)


def verify(tmp):
    home = tmp / "user"
    home.mkdir()
    os.environ.update(CUTRANS_HOME=str(home), TMPDIR=str(tmp), CUTRANS_SCRATCH_DIR=str(tmp),
                      ZIG_LOCAL_CACHE_DIR=str(tmp/"local"), ZIG_GLOBAL_CACHE_DIR=str(tmp/"global"))
    install_services(BIN / 'cutrans-headless', home, SDK.parent / "Plugins")
    with Client(BIN/"cutrans-headless", home=home, mode="isolated") as c:
        assert not c.call("env.list")["environments"]
        packages = {}
        for path in [SDK/"deps/ct.media", HERE]:
            package = tmp/(path.name + ".cti")
            subprocess.run([sys.executable, "-B", SDK/"pack.py", path, package,
                            *([] if path != HERE else ["--lib", SDK/"deps/ct.media"])], check=True)
            c.call("install", path=str(package))
            packages[path.name] = json.loads(package.read_text())["sha256"]
        c.call("env.create", environment="Orbit")
        s = c.call("open", environment="Orbit")["space"]
        ids = []
        for title in ["天球", "第一道光圈", "第二道光圈"]:
            ids.append(c.call("create", space=s, plugin="orbit.iris", title=title,
                              values={"source":ids[-1] if ids else 0})["id"])
        saved = c.call("env.flush", space=s)
        revision = saved["revision"]
        assert revision == saved["savedRevision"] and not saved["pending"]
        report = dict(packages=packages, revision=revision, ids=ids, sampling=check_samples(c, s, ids),
                      navigation=check_nav(c, s, ids, revision))
        assert c.call("env.status", space=s) == saved
    report["desktop"] = gui(tmp, ids, revision)
    (PROOF/"orbit.json").write_text(json.dumps(report, ensure_ascii=False, indent=2)+"\n")
    print("verified", report["sampling"]["pixelComparisons"], "pixels", report["desktop"])


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as scratch:
        verify(Path(scratch))
