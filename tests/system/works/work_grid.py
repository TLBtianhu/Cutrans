"""Verify the reference cut's beat overlay against the supplied tracks in an isolated profile."""
import argparse
import base64
from copy import deepcopy
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import shutil
from statistics import median
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import disk
from desktop.geometry import surface
from delivery.signal_av import pcm
from freeze import app, binary, build, headless


TITLE = "急性恋愛中毒"
SOURCE = Path(__file__).resolve().parents[3] / "out/works" / (TITLE + f" · 构建 {build}") / "作品环境"
EDITOR = "ct.edit.editor/timeline"
GRID = dict(bpm=138, origin=.016, beatsPerBar=4)
RANGE = dict(first=33, span=15.799)
FRAMING = dict(division=2, range=RANGE)
CONTROLS = dict(GRID, division=FRAMING["division"])
RATE, FPS = 48000, 24


def read(path):
    return json.loads(path.read_bytes())


def install(client, packages, profile, edit, bundle):
    """Create fresh receipts. Only a closed scratch copy may acquire the test package pins."""
    original = bundle / "Environments" / TITLE
    doc = read(original / "environment.json")
    installed = {}
    visiting = set()
    with client as c:
        def add(name):
            if name in installed:
                return
            assert name not in visiting, (name, visiting)
            visiting.add(name)
            file = edit if name == "ct.edit" else packages / (name + ".cti")
            spec = json.loads(read(file)["manifest"])
            assert spec["name"] == name and spec["abi"] == 49
            for dependency in spec.get("requires", []):
                add(dependency)
            visiting.remove(name)
            if not (profile / "Packages" / name).exists():
                assert c.call("install", path=str(file))["name"] == name
            receipt, = (profile / "Packages" / name).glob("*/package.json")
            content = read(receipt)
            assert content["files"][0]["sha256"] == sha256(file.read_bytes()).hexdigest()
            installed[name] = content["digest"]

        # Only the contents of the actual compositions determine the root packages.
        for number in doc["compositions"]:
            add(read(original / f"Compositions/{number}.cut")["plugin"])
        pins = installed.copy()
        add(EDITOR.split("/")[0])
        assert installed.keys() - pins.keys() == {"ct.timeline", "ct.edit.editor"}
    changed = {name: digest for name, digest in pins.items() if digest != doc["plugins"].get(name)}
    if edit == packages / "ct.edit.cti":
        assert pins == doc["plugins"], (pins, doc["plugins"])
    target = profile / "Environments" / TITLE
    shutil.copytree(original, target)
    if doc["plugins"] != pins:
        doc["plugins"] = pins
        (target / "environment.json").write_text(json.dumps(doc, ensure_ascii=False, indent=1))
    return target, doc, changed


def boundaries(c, space):
    """At each cut, test the previous frame and the first frame of the next clip."""
    root = dict(space=space, id=1)
    picture, sound = c.call("read", **root)["value"]["tracks"]
    master, = sound["clips"]
    clips = picture["clips"]
    assert len(clips) == 21 and master["source"] == 6
    checks = []

    def pos(track, clip, t):
        path = "/tracks/@{}/clips/@{}/source".format(track["$id"], clip["$id"])
        return c.call("locate", **root, path=path, request=dict(position={"t": t}))["positions"]

    for before, after in zip(clips, clips[1:]):
        cut = round(after["start"] * FPS)
        assert cut / FPS == after["start"] == before["start"] + before["duration"]
        assert not pos(picture, before, cut / FPS)
        assert not pos(picture, after, (cut - 1) / FPS)
        for frame, clip in ((cut - 1, before), (cut, after)):
            t = frame / FPS
            assert clip["source"] == 8
            for track, row in ((picture, clip), (sound, master)):
                source, = pos(track, row, t)
                assert math.isclose(source["position"]["t"], t, abs_tol=1e-12, rel_tol=0)
            checks.append(frame)
    return checks


def samples(c, space, frames, compare=False, composition=1, delay=0):
    """Keep only hashes of raw pixels and stereo samples. No media in the proof directory."""
    result = {}
    for frame in frames:
        request = dict(width=160, height=90, t=frame/FPS + delay, rate=RATE, frames=RATE//FPS)

        def take(ident, signal):
            if ident == composition:
                query = dict(request, signal=signal)
            elif signal == "audio":
                query = dict(rate=RATE, frames=request["frames"], t=request["t"])
            else:
                query = dict(width=160, height=90, t=request["t"])
            reply = c.call("observe", space=space, id=ident, request=query,
                           **(dict(delivery=dict(encoding="rgba")) if signal == "image" else {}))
            if signal == "audio":
                raw = pcm(reply)
                assert len(raw) == request["frames"] * 8
            else:
                raw = base64.b64decode(reply["rgba"], validate=True)
                assert len(raw) == 160 * 90 * 4
            return sha256(raw).hexdigest()

        row = {}
        for signal, upstream in (("image", 8), ("audio", 6)):
            row[signal] = take(composition, signal)
            if compare:
                assert row[signal] == take(upstream, signal), (frame, signal)
        result[frame] = row
    assert len({r["audio"] for r in result.values()}) > 1
    assert len({r["image"] for r in result.values()}) > 1
    return result


def stage_plot(item, extent):
    """Convert the desktop's window points back to original image pixels."""
    scale, rect, plot = item["deviceScale"], item["pixels"], item["plot"]
    assert plot["mapping"] == "linear"
    assert (plot["a"], plot["b"]) == (extent["first"], extent["first"] + extent["span"])
    measured = {key: plot[key] * scale - (rect[key] if key in ("x", "y") else 0) for key in ("x", "y", "w", "h")}
    assert measured["x"] > 0 and abs(measured["x"] + measured["w"] - rect["w"]) < .01, measured
    assert abs(measured["y"]) < .01 and abs(measured["h"] - rect["h"]) < .01, measured
    return dict(measured, mapping=plot["mapping"], a=plot["a"], b=plot["b"])


def same_plot(desktop, original):
    for k in ("mapping", "a", "b"):
        assert desktop[k] == original[k], (desktop, original)
    for k in ("x", "y", "w", "h"):
        assert abs(desktop[k] - original[k]) < .01, (desktop, original)


def check_guides(size, targets, origin, plain, rendered):
    """Measure actual vertical lines independently of either rendering entry point."""
    width = size["width"]
    rail, = [r for r in targets if r["key"] == "/tracks/@stereo"]
    x0, y = rail["x"] + rail["w"], int(rail["y"] + rail["h"] * .25)
    changed = []
    for x in range(math.ceil(x0), width):
        offset = (y * width + x) * 4
        if plain[offset:offset+4] != rendered[offset:offset+4]:
            if not changed or changed[-1][1] + 1 < x:
                changed.append([x, x])
            else:
                changed[-1][1] = x
    # At narrow scales subdivisions may be omitted. Every displayed line must
    # still match a subdivision, and all visible bar lines at this zoom must appear.
    first = RANGE["first"]
    px = (width - x0) / RANGE["span"]
    step = 60 / GRID["bpm"] / FRAMING["division"]
    beat = GRID["beatsPerBar"] * FRAMING["division"]
    expected = {i: x0 + (origin + i*step - first)*px
                for i in range(math.ceil((first-origin)/step),
                               math.ceil((first + RANGE["span"] - origin)/step))}
    matched = {}
    for left, right in changed:
        x = (left + right + 1 - size["scale"]) / 2
        i = min(expected, key=lambda k: abs(expected[k] - x))
        assert i not in matched and abs(expected[i]-x) <= 1.5, (i, expected[i], x)
        matched[i] = x
    bars = [i for i in expected if i % beat == 0]
    assert len(bars) > 5 and set(bars) <= matched.keys()
    return dict(visible=len(matched), bars=len(bars),
                maxErrorPx=max(abs(expected[i]-x) for i, x in matched.items()))


def compare_views(c, space, t, bench):
    opts = dict(space=space, observer="editor", viewId="left")
    other = dict(opts, viewId="right")
    reader = dict(opts, observer="reviewer")
    names = (opts, other, reader)

    def layer(view):
        result = c.call("observe", **view, id=1, editor=EDITOR, appearance="dark",
                        request=dict(**bench["size"], t=t), delivery=dict(encoding="rgba"))
        same_plot(bench["plot"], result["plot"])
        rail, = (r for r in result["targets"] if r["key"] == "/tracks/@stereo")
        assert result["plot"]["x"] == rail["x"] + rail["w"]
        return base64.b64decode(result["rgba"], validate=True), result["targets"]

    # The track header highlights the primary selection. Match it as well as the range.
    track, = bench["focus"]["keys"]
    framing = dict(FRAMING, track=track)
    for view in names:
        c.call("view.create", **view, id=1, position={"t": t})
        c.call("view", **view, id=1, editor=EDITOR, settings=framing)
        assert c.call("view.attach", **view)["focus"] == bench["focus"]
    initial, targets = layer(opts)
    assert layer(other) == layer(reader) == (initial, targets)
    hashes, lines = {}, {}
    for origin in (0, GRID["origin"]):
        settings = dict(GRID, origin=origin, showBeats=True, **framing)
        saved = c.call("view", **opts, id=1, editor=EDITOR, settings=settings)["settings"]
        assert not saved["snapBeats"] and all(saved[k] == v for k, v in settings.items())
        rendered, current = layer(opts)
        assert current == targets
        hashes[origin] = sha256(rendered).hexdigest()
        lines[origin] = check_guides(bench["size"], targets, origin, initial, rendered)
        assert layer(other) == layer(reader) == (initial, targets)
    off = sha256(initial).hexdigest()
    assert len(set(hashes.values()) | {off}) == 3
    assert hashes[GRID["origin"]] == bench["stage"]
    return dict(off=off, origin=hashes, ticks=lines)


def trial(c, space, revision):
    root = dict(space=space, id=1)
    original = c.call("read", **root)["value"]
    expected = deepcopy(original)
    clip = expected["tracks"][0]["clips"][1]
    index = round((clip["start"] - GRID["origin"]) * GRID["bpm"] / 60)
    bar, beat = divmod(index, GRID["beatsPerBar"])
    args = dict(GRID, bar=bar+1, beat=beat+1, track="picture", clip=clip["$id"], snapPoint="start")
    c.call("action", **root, revision=revision, name="alignBeat", args=args)
    moved = c.call("read", **root)
    new = moved["value"]["tracks"][0]["clips"][1]["start"]
    assert new != clip["start"] and abs(new - GRID["origin"] - index * 60/GRID["bpm"]) < 1e-12
    delta = new - clip["start"]
    clip["start"] = new
    assert moved["value"] == expected and moved["revision"] == revision+1
    c.call("undo", space=space)
    assert c.call("read", **root)["value"] == original
    saved = c.call("env.flush", space=space)["savedRevision"]
    assert saved == revision+2
    following = moved["value"]["tracks"][0]["clips"][2]
    gap = following["start"] - (new + clip["duration"])
    assert gap > 0 and math.isclose(gap, -delta, abs_tol=1e-12)
    return dict(key=clip["$id"], bar=bar+1, beat=beat+1, delta=delta, gap=gap, undoneAt=saved)


BRANCHES = {8: "/tracks/@picture/clips/@c05_f0708/source", 6: "/tracks/@stereo/clips/@master/source"}
OUTER = "/tracks/@parent/clips/@full/source"


def wrap(c, space, duration, delay):
    track = {"$id": "parent", "clips": [{"$id": "full", "source": 1, "start": delay, "duration": duration}]}
    return c.call("create", space=space, plugin="ct.edit", values=dict(duration=duration+delay, tracks=[track]))["id"]


def enter(c, key, wrapper, delay, source):
    """The same editor can use different local origins at two levels of a reference."""
    settings = dict(GRID, **FRAMING, showBeats=True, tool="分割" if source == 8 else "移动")
    c.call("view.create", **key, id=wrapper, position={"t": 36+delay})
    parent = c.call("view", **key, id=wrapper, editor=EDITOR, settings=settings)["settings"]
    inner = c.call("nav.enter", **key, id=wrapper, path=OUTER, request={})
    assert inner["id"] == 1 and inner["position"]["t"] == 36
    inner_range = dict(first=35, span=2.875) if source == 8 else dict(first=34.875, span=3.75)
    local = c.call("view", **key, id=1, editor=EDITOR, settings=dict(
        settings, origin=0, range=inner_range))["settings"]
    assert local["range"] == inner_range and parent["range"] == RANGE
    assert local["tool"] == parent["tool"] == settings["tool"]
    point = c.call("nav.enter", **key, id=1, path=BRANCHES[source], request={})
    assert "timeline" not in c.call("view.attach", **key)["states"]
    assert point["id"] == source and point["position"]["t"] == 36 and point["depth"] == 2
    return dict(parent=parent, local=local, path=BRANCHES[source],
                times=[36+delay, inner["position"]["t"], point["position"]["t"]])


def back(c, key, wrapper, delay, start, *, position=None):
    sync = dict(sync=True)
    if position is not None:
        sync["position"] = position
    up = c.call("nav.back", **key, request=sync)
    assert up["id"] == 1 and up["position"]["t"] == 36.5 and up["depth"] == 1
    assert up["path"] == start["path"] and up["linked"], up
    assert c.call("state", **key)["view"]["settings"] == start["local"]
    assert c.call("view.attach", **key)["states"]["timeline"]["value"] == start["local"]["range"]
    outer = c.call("nav.back", **key, request=dict(sync=True))
    assert outer["id"] == wrapper and outer["position"]["t"] == 36.5 + delay and outer["depth"] == 0
    assert outer["path"] == OUTER and outer["linked"], outer
    assert c.call("state", **key)["view"]["settings"] == start["parent"]
    assert c.call("view.attach", **key)["states"]["timeline"]["value"] == start["parent"]["range"]
    return [*start["times"], up["position"]["t"], outer["position"]["t"]]


def follow(c, space, wrapper, delay):
    trace = {}
    for source in BRANCHES:
        key = dict(space=space, observer="editor", viewId="parent")
        start = enter(c, key, wrapper, delay, source)
        trace[source] = back(c, key, wrapper, delay, start, position={"t": 36.5})
        c.call("view.close", **key)
    return trace


def restart_navigation(client, profile, bundle, frames, baseline, revision):
    """Close the runtime while both views are two layers deep. Resume without an explicit back position."""
    label = "引用往返"
    delay = GRID["origin"]
    items = {n: dict(observer="editor", viewId=f"path-{n}") for n in BRANCHES}
    starts, saved, trace, bindings = {}, {}, {}, {}
    with client as c:
        first = c.process
        c.call("env.import", environment=label, path=str(bundle))
        space = c.call("open", environment=label)["space"]
        duration = c.call("read", space=space, id=1, path="/duration")["value"]
        wrapper = wrap(c, space, duration, delay)
        status = c.call("env.flush", space=space)
        assert wrapper == 13 and status["revision"] == status["savedRevision"] == revision + 1
        for source, item in items.items():
            key = dict(space=space, **item)
            starts[source] = enter(c, key, wrapper, delay, source)
            entry = c.call("view.entries", **key)["active"]
            c.call("view.bind", **key, entry=entry, via=True)
            bindings[source] = dict(entry=entry, target=source, via=[
                dict(target=wrapper, path=OUTER, source=1), dict(target=1, path=BRANCHES[source], source=source)])
            c.call("view.save", **key, name=item["viewId"])
            c.call("view.update", **key, position={"t": 36.5})
            saved[source] = doc = c.call("view.read", **key)["document"]
            assert doc["target"] == source and doc["position"] == {"t": 36.5}
            assert [(step["path"], step["source"]) for step in doc["trail"]] == [(OUTER, 1), (BRANCHES[source], source)]
        c.call("view.remember", space=space, items=list(items.values()))
        c.call("view.flush")
    assert first.returncode == 0
    target = profile / "Environments" / label
    before = disk.stamp(target)
    for source, item in items.items():
        file = read(profile / "Views" / (item["viewId"] + ".view"))
        assert disk.view_entry(file) == saved[source] and bindings[source] in file["bindings"]
    with client as c:
        second = c.process
        space = c.call("open", environment=label)["space"]
        assert not c.call("view.list", space=space)["views"]
        result = c.call("view.resume", space=space)
        assert not result["warnings"] and [v["viewId"] for v in result["views"]] == [i["viewId"] for i in items.values()], result
        for source, item in items.items():
            key = dict(space=space, **item)
            assert c.call("view.read", **key)["document"] == saved[source]
            assert bindings[source] in c.call("view.entries", **key)["bindings"]
            nav = c.call("nav.state", **key)
            assert nav["id"] == source and nav["depth"] == 2 and all(row["linked"] for row in nav["history"])
            assert [row["path"] for row in nav["history"]] == [OUTER, BRANCHES[source]]
            trace[source] = back(c, key, wrapper, delay, starts[source])
        assert samples(c, space, frames, composition=wrapper, delay=delay) == baseline
        assert c.call("env.status", space=space)["revision"] == revision + 1
        c.call("view.flush")
    assert second.returncode == 0 and second.pid != first.pid
    for item in items.values():
        doc = disk.view_entry(read(profile / "Views" / (item["viewId"] + ".view")))
        assert doc["target"] == wrapper and doc["position"] == {"t": 36.5 + delay} and not doc["trail"]
    assert disk.stamp(target) == before
    return dict(id=wrapper, revision=revision+1, processes=[first.pid, second.pid], navigation=trace,
                saved=saved, bindings=bindings, delay=delay, samples=len(frames))


def offset_trials(c, space, frames, reference):
    """Compare a batch of local offsets with moving a single reference in a parent."""
    root = dict(space=space, id=1)
    initial = c.call("read", **root)["value"]
    delay = GRID["origin"]
    total = initial["duration"] + delay
    trials = {}
    for keep_edges in (False, True):
        patches = [dict(op="replace", path="/duration", value=total)]
        for track in initial["tracks"]:
            for item in track["clips"]:
                path = "/tracks/@{}/clips/@{}".format(track["$id"], item["$id"])
                start = item["start"] + delay
                patches.append(dict(op="replace", path=path + "/start", value=start))
                if keep_edges:
                    # One calculation per shared edge prevents two roundings of the same cut.
                    length = item["start"] + item["duration"] + delay - start
                    if length != item["duration"]:
                        patches.append(dict(op="replace", path=path + "/duration", value=length))
        rev = c.call("read", **root)["revision"]
        c.call("patch", **root, revision=rev, patches=patches)
        picture = c.call("read", **root)["value"]["tracks"][0]["clips"]
        overlap = {}
        for prev, current in zip(picture, picture[1:]):
            path = "/tracks/@picture/clips/@{}/source".format(prev["$id"])
            resolved = c.call("locate", **root, path=path, request=dict(position={"t": current["start"]}))["positions"]
            error = prev["start"] + prev["duration"] - current["start"]
            if resolved:
                overlap[prev["$id"]] = error
            if keep_edges:
                assert not resolved and error == 0
        assert samples(c, space, frames, delay=delay) == reference
        c.call("undo", space=space)
        assert c.call("read", **root)["value"] == initial
        trials["sharedEdges" if keep_edges else "startsOnly"] = dict(fields=len(patches), overlapSeconds=overlap)

    wrapper = wrap(c, space, initial["duration"], delay)
    for frame in frames:
        point, = c.call("locate", space=space, id=wrapper, path=OUTER,
                        request=dict(position={"t": frame/FPS + delay}))["positions"]
        assert abs(point["position"]["t"] - frame/FPS) < 1e-12
    assert samples(c, space, frames, composition=wrapper, delay=delay) == reference
    navigation = follow(c, space, wrapper, delay)
    assert c.call("read", **root)["value"] == initial
    c.call("undo", space=space)
    trials["parent"] = dict(id=wrapper, source=1, delay=delay, samples=len(reference), navigation=navigation)
    return trials


def set_range(c, scope):
    """The desktop and the editor reference a single instance, even at non-preset spans."""
    before = c.call("view.attach", **scope)
    assert before["id"] == 1 and before["position"]["t"] == 36
    updated = c.call("view.update", **scope, generation=before["generation"],
                     states={"timeline": dict(type="ct.timeline/range", value=RANGE)})
    assert updated["position"] == before["position"] and updated["focus"] == before["focus"]
    for name, instance in before["states"].items():
        if name != "timeline":
            assert updated["states"][name] == instance
    assert updated["states"]["timeline"]["value"] == RANGE
    assert c.call("state", **scope)["view"]["settings"]["range"] == RANGE
    return updated


def wait_targets(proc, targets):
    deadline = time.monotonic() + 60
    while not targets.exists() or not targets.stat().st_size:
        assert proc.poll() is None and time.monotonic() < deadline, targets
        time.sleep(.02)


def desktop(exe, work, env, revision):
    from client import Client
    targets = work / "targets.json"
    ready = work / "ready.json"
    manual = dict(first=31.125, span=12.375)
    shot = work / "desktop.png"
    script = ["resize:1360x820", "id:transport/seek", "type:36", "key:enter",
              "id:stage/next", "id:stage/next", "id:view/inspector/more", "id:view/field/showBeats"]
    for key, value in CONTROLS.items():
        script.extend(["id:view/field/" + key, "chord:cmd+a", "type:" + str(value), "key:enter"])
    for key, value in manual.items():
        script.extend(["id:view/field/range/" + key, "chord:cmd+a", "type:" + str(value), "key:enter"])
    script.extend(["move:-5,-5", "live:0.5", f"targets:{ready}", "live:2", f"targets:{targets}"])
    cmd = [exe, "--studio", "--silent", "--environment", TITLE, "--id", "1", "--nanoui-dark",
           "--nanoui-snapshot=" + str(shot), "--nanoui-script=" + ";".join(script)]
    with subprocess.Popen(cmd, env=env, cwd=work, stdout=subprocess.PIPE) as proc:
        try:
            wait_targets(proc, ready)
            link = Client(exe.with_name("cutrans-headless"), mode="attach")
            link.env = env
            with link as c:
                space, = [v["space"] for v in c.call("env.list")["spaces"] if v["environment"] == TITLE]
                view, = c.call("view.list", space=space)["views"]
                assert view["states"]["timeline"]["value"] == manual, view
                updated = set_range(c, dict(space=space, observer=view["observer"], viewId=view["viewId"]))
                assert updated["focus"] == dict(path="/tracks", keys=["picture"])
            state = json.loads(proc.communicate(timeout=30)[0])
            assert proc.returncode == 0
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=10)
    assert (state["rulerFirst"], state["rulerSpan"]) == (RANGE["first"], RANGE["span"]), state
    listed = {r["id"]: r for r in read(targets)}
    assert "transport/ruler" not in listed and "transport/seek" in listed
    values = {key: r.get("value") for key, r in listed.items() if key.startswith("view/")}
    assert state["view"] == EDITOR and "view/reset/showBeats" in values and "view/reset/snapBeats" not in values
    for key, value in CONTROLS.items():
        assert float(values["view/field/" + key].split()[0]) == value
    for key, value in RANGE.items():
        assert float(values["view/field/range/" + key].split()[0]) == value
    assert not state["message"] and state["revision"] == revision and state["id"] == 1
    assert state["time"] == 36 and state["route"] == "stage" and not state["layoutIssue"]
    item = surface(listed, "image/stage")
    x, y, w, h = (item["pixels"][k] for k in ("x", "y", "w", "h"))
    pixels = subprocess.check_output(["ffmpeg", "-nostdin", "-v", "error", "-i", shot,
                                      "-vf", f"crop={w}:{h}:{x}:{y}", "-frames:v", "1",
                                      "-pix_fmt", "rgba", "-f", "rawvideo", "pipe:1"], timeout=15)
    assert len(pixels) == w * h * 4
    return dict(sha=sha256(shot.read_bytes()).hexdigest(), values=values, guiFirstRange=manual, focus=updated["focus"],
                stage=sha256(pixels).hexdigest(), plot=stage_plot(item, RANGE),
                size=dict(width=w, height=h, scale=item["deviceScale"]))


def check(work, release, edit, bundle):
    sys.path.insert(0, str(release / "SDK"))
    from client import Client, install_services
    exe = release / app / binary
    host = release / app / headless
    profile = work / "temporary"
    env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work)+"/",
               CUTRANS_HOME=str(profile))
    for key in ("CUTRANS_RUNTIME", "CUTRANS_PROVIDERS"):
        env.pop(key, None)
    packages = release / "Plugins"
    install_services(host, profile, packages, env=env)
    client = Client(host, home=profile, mode="isolated")
    client.env = env
    target, doc, changed = install(client, packages, profile, edit, bundle)
    before = disk.stamp(target)
    initial = disk.read(target)
    rev = doc["revision"]
    report = dict(host=sha256(host.read_bytes()).hexdigest(), gui=sha256(exe.read_bytes()).hexdigest(),
                  edit=sha256(edit.read_bytes()).hexdigest(), changed=changed, revision=rev)
    report["desktop"] = desktop(exe, work, env, rev)
    assert disk.stamp(target) == before
    with client as c:
        space = c.call("open", environment=TITLE)["space"]
        frames = boundaries(c, space)
        print("checked", len(frames) // 2, "cut boundaries", flush=True)
        baseline = samples(c, space, frames, compare=True)
        report["layers"] = compare_views(c, space, 36, report["desktop"])
        assert samples(c, space, frames) == baseline
        assert c.call("state", space=space)["revision"] == rev
        assert c.call("env.status", space=space)["savedRevision"] == rev
        assert disk.stamp(target) == before
        report["trial"] = trial(c, space, rev)
    with client as c:
        space = c.call("open", environment=TITLE)["space"]
        assert c.call("env.status", space=space)["savedRevision"] == rev+2
        assert not c.call("view.list", space=space)["views"]
        assert boundaries(c, space) == frames and samples(c, space, frames) == baseline
    assert read(target / "environment.json") == dict(doc, revision=rev+2)
    assert disk.read(target) == dict(initial, revision=rev+2)
    with client as c:
        space = c.call("open", environment=TITLE)["space"]
        report["offset"] = offset_trials(c, space, frames, baseline)
        report["finalRevision"] = c.call("env.flush", space=space)["savedRevision"]
    assert report["finalRevision"] == rev+8
    assert read(target / "environment.json") == dict(doc, revision=rev+8)
    # The transient wrapper consumed an ID. Undo must not reissue it.
    assert disk.read(target) == dict(initial, revision=rev+8, next=initial["next"]+1)
    after = disk.stamp(target)
    assert before.keys() == after.keys()
    assert {f for f in before if before[f][2] != after[f][2]} == {"environment.json", "next"}
    report["next"] = [initial["next"], initial["next"]+1]
    with client as c:
        space = c.call("open", environment=TITLE)["space"]
        assert c.call("env.status", space=space)["savedRevision"] == report["finalRevision"]
        assert boundaries(c, space) == frames and samples(c, space, frames) == baseline
    if not changed:
        report["restored"] = restart_navigation(client, profile, bundle, frames, baseline, rev)
        assert report["restored"]["navigation"] == report["offset"]["parent"]["navigation"]
        assert disk.stamp(target) == after
    report["frames"] = baseline
    span = 60 / GRID["bpm"] * GRID["beatsPerBar"]
    report["medianBarDistanceMs"] = {
        origin: round(1000 * median(abs(math.remainder(frame / FPS - origin, span)) for frame in frames[1::2]), 3)
        for origin in (0, GRID["origin"])}
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", required=True, type=Path)
    parser.add_argument("--edit", type=Path, help="optional new CTI for a preliminary signed-host check")
    parser.add_argument("--bundle", type=Path, default=SOURCE)
    args = parser.parse_args()
    release = args.release.resolve()
    bundle = args.bundle.resolve(strict=True)
    original = disk.stamp(bundle)
    try:
        with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
            result = check(Path(tmp), release, (args.edit or release / "Plugins/ct.edit.cti").resolve(), bundle)
            if not args.edit:
                # Only the metadata timeline is on stage. No source frame or audio is exported.
                shutil.copyfile(Path(tmp) / "desktop.png", Path(os.environ["CUTRANS_PROOF_DIR"]) / "timeline.png")
    finally:
        assert original == disk.stamp(bundle)
    result["originalFilesUnchanged"] = len(original)
    path = Path(os.environ["CUTRANS_PROOF_DIR"]) / ("preliminary.json" if args.edit else "work-grid.json")
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(path, result["medianBarDistanceMs"])
