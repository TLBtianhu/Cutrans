"""Follow *one occurrence* through the real scene, puppet and audio packages.

Run inside a managed task. With no arguments use the frozen release; for a
trial build supply desktop, headless, runtime library and the CTI directory.
Real NanoUI windows are rendered offscreen and all output devices stay muted.
"""
import argparse
import base64
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services
import disk

ROOT = Path(__file__).resolve().parents[3]
ENV = "多层回访"
OUTER = "/tracks/@picture/clips/@second/source"
FIRST = "/tracks/@picture/clips/@first/source"
INNER = "/tracks/@picture/clips/@inner/source"
MIX = "/tracks/@channel/source"
TRACK = "/tracks/@solo/source"
START = 12.25
# A 2x cut maps 12.25 to 6.5. B maps 6.5 to 1.25, at 1/4 speed.
# A different placement of the *same* source at 2.25 gives the same local time.
# A sync from 1.50 must land at 12.75 on the second occurrence, not 2.75.
SCENES = {
    "space": (("cut3", OUTER, START), ("nested", INNER, 6.5), ("scene", None, 1.25)),
    "puppet": (("cut2", OUTER, START), ("video", "/source", 6.5),
               ("puppet", "/source", 6.5), ("canvas", None, 6.5)),
    "audio": (("sound", OUTER, START), ("mix", MIX, 6.5),
              ("tracks", TRACK, 6.5), ("wave", None, 0.5)),
}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def close(actual, expected):
    assert math.isclose(actual, expected, rel_tol=0, abs_tol=1e-8), (actual, expected)


def install(c, packages):
    """Install just the declared dependency closure, no sample packs."""
    wanted = {"ct.space.editor", "ct.edit.editor", "ct.canvas.editor", "ct.puppet.editor", "ct.puppet.video",
              "ct.decode.audio", "ct.tracks.editor", "ct.mixer.faders"}
    done = {}

    def add(name):
        if name in done:
            return
        path = packages / (name + ".cti")
        blob = path.read_bytes()
        spec = json.loads(json.loads(blob)["manifest"])
        assert spec["name"] == name
        for dep in spec.get("requires", []):
            add(dep)
        c.call("install", path=str(path))
        done[name] = digest(blob)

    for name in sorted(wanted):
        add(name)
    return done


def build(c, tmp):
    c.call("env.create", environment=ENV)
    s = c.call("open", environment=ENV)["space"]
    ids = {}

    def make(key, plugin, **values):
        ids[key] = c.call("create", space=s, plugin="ct." + plugin, title=key, values=values)["id"]

    def cut(key, source, nested=False):
        def clip(tag, start, offset, speed):
            return {"$id": tag, "name": "片段", "source": ids[source], "start": start,
                    "in": offset, "duration": 8, "speed": speed}
        clips = ([clip("inner", 2.5, 0.25, 0.25)] if nested else
                 [clip("first", 0, 2, 2), clip("second", 10, 2, 2)])
        make(key, "edit", duration=20, tracks=[{"$id": "picture", "name": "镜头", "clips": clips}])

    make("scene", "space", sky="solid", meshes=[
        {"$id": "orb", "name": "移动的球", "shape": "sphere", "color": "#36BDA2",
         "keys": [{"t": 0, "x": -2}, {"t": 2.5, "x": 2}]}])
    cut("nested", "scene", nested=True)
    cut("cut3", "nested")
    stroke = {"color": "#2DA997", "size": .1, "points": [{"x": .2, "y": .7},
              {"x": .54, "y": .32}, {"x": .84, "y": .7}]}
    make("canvas", "canvas", layers=[{"$id": "art", "name": "山峰", "strokes": [stroke]}])
    make("puppet", "puppet", source=ids["canvas"], pins=[
         {"$id": "top", "layer": "art", "x": .54, "y": .32, "radius": .6,
          "keys": [{"t": 0, "x": .54, "y": .32}, {"t": 7, "x": .46, "y": .5}]}])
    make("video", "puppet.video", source=ids["puppet"])
    cut("cut2", "video")
    # Single non-musical timing impulse to check alignment after 2x resampling.
    pulse = tmp / "impulse.wav"
    with wave.open(str(pulse), "wb") as wav:
        wav.setparams((1, 2, 48000, 0, "NONE", ""))
        wav.writeframes(bytes(24000 * 2) + struct.pack("<h", 12000) + bytes(24000 * 2))
    asset = c.call("asset.import", space=s, path=str(pulse))["id"]
    make("wave", "decode.audio", asset=asset)
    make("tracks", "tracks", tracks=[
        {"$id": "other", "name": "脉冲", "start": 5, "source": ids["wave"]},
        {"$id": "solo", "name": "脉冲", "start": 6, "source": ids["wave"]}])
    make("mix", "mixer", tracks=[{"$id": "channel", "name": "监听", "source": ids["tracks"],
                                 "member": "solo", "db": -3}])
    cut("sound", "mix")
    c.call("env.flush", space=s)
    return s, ids


def sample(c, s, ids, key, t, audio=False):
    request = dict(t=t, width=128, height=72, rate=48000, frames=128)
    if key in ("cut3", "cut2", "nested", "sound"):
        request["signal"] = "audio" if audio else "image"
    reply = c.call("observe", space=s, id=ids[key], request=request)
    return base64.b64decode(reply["audio" if audio else "image"], validate=True)


def stereo(wav):
    return struct.unpack("<256f", wav[wav.index(b"data") + 8:])


def check_render(c, s, ids):
    """Cross-check with independent expected times and actual rendered output."""
    signatures = {}
    for outer, source, src in (("cut3", "scene", 1.25), ("cut2", "video", 6.5)):
        full = sample(c, s, ids, outer, START)
        assert full == sample(c, s, ids, source, src), (outer, "wrong source position")
        assert full == sample(c, s, ids, outer, 2.25), (outer, "first placement")
        assert full != sample(c, s, ids, source, src - 1), (outer, "motion required")
        signatures[outer] = digest(full)
    sound = sample(c, s, ids, "sound", START, True)
    frames = stereo(sound)
    assert max(abs(x) for x in frames[:2]) > .01 and not any(frames[2:]), frames[:8]
    # A second channel with the same source pulses earlier, at 11.75 s.
    # It must stay silent in the selected member's mix.
    other = sample(c, s, ids, "sound", START - .5, True)
    assert not any(stereo(other))
    assert sound != sample(c, s, ids, "sound", START + .01, True)
    signatures["sound"] = digest(sound)
    return signatures

CHANGE = {
    "space": ("/meshes/@orb/shape", "box", "id:field/meshes/@orb/shape;id:option/meshes/@orb/shape/box"),
    "puppet": ("/layers/@art/visible", False, "id:field/layers/@art/visible"),
    "audio": ("/offset", .125, "id:field/offset;type:0.125;key:enter"),
}


def set_field(c, s, target, path, value):
    before = c.call("read", space=s, id=target, path=path)
    assert before["stablePath"] == path and before["value"] != value, before
    revision = c.call("patch", space=s, id=target, revision=before["revision"],
                      patches=[dict(op="replace", path=path, value=value)])["revision"]
    assert revision == before["revision"] + 1
    return before["value"]


def changed(c, s, ids, scenario, expected, before):
    root, leaf = SCENES[scenario][0][0], SCENES[scenario][-1][0]
    assert c.call("read", space=s, id=ids[leaf], path=CHANGE[scenario][0])["value"] == expected
    after = sample(c, s, ids, root, START, audio=scenario == "audio")
    observed = digest(after)
    assert before[root] != observed, (root, "edit did not change the output")
    if scenario == "audio":
        assert not any(stereo(after))
    return observed


def check_focus(c, scope, target, expected):
    view = c.call("state", **scope)["view"]
    assert view == dict(id=target, editor="ct.tracks.editor/main", settings=expected), view
    reply = c.call("observe", **scope, id=target, editor=view["editor"],
                   request=dict(t=6.5, width=512, height=200, rate=48000, frames=128))
    frames = stereo(base64.b64decode(reply["audio"], validate=True))
    pulse = 12000 / 32768 if expected["track"] == "solo" else 0
    assert frames[:2] == (pulse, pulse) and not any(frames[2:]), frames[:8]
    return dict(settings=expected, firstSample=frames[0])


def check_mcp(c, s, ids, before):
    left = dict(space=s, observer="author", viewId="A")
    right = dict(space=s, observer="author", viewId="B")
    peer = dict(space=s, observer="listener", viewId="A")
    report = {}
    for kind, chain in SCENES.items():
        root, leaf = ids[chain[0][0]], ids[chain[-1][0]]
        signal = "audio" if kind == "audio" else "image"
        if kind == "audio":
            # Both editors start on the *other* row, with local solo enabled.
            # Visiting the chosen member changes only this listener's focus.
            listening = dict(track="other", solo=True, range=dict(first=0, span=2.5), first=1)
            focused = dict(listening, track="solo")
            for scope in (left, peer):
                c.call("view", **scope, id=ids["tracks"], editor="ct.tracks.editor/main", settings=listening)
                check_focus(c, scope, ids["tracks"], listening)
        view = dict(range=dict(first=6, span=5), track="", clip="", hidden="", tool="移动", showBeats=True, snapBeats=True,
                    bpm=96, origin=-.125, beatsPerBar=5, division=3, snapPoint="end")
        c.call("view", **left, id=root, editor="ct.edit.editor/main", settings=view)
        c.call("view", **right, id=root, editor="ct.edit.editor/main", settings=dict(range=dict(first=0, span=10)))
        initial = c.call("state", **left)["view"]
        isolated = c.call("state", **right)["view"]
        assert initial["settings"] == view and isolated["settings"]["range"] == dict(first=0, span=10), (initial, isolated)
        assert not isolated["settings"]["showBeats"] and not isolated["settings"]["snapBeats"]
        first = c.call("locate", space=s, id=root, path=FIRST, request=dict(position=dict(t=2.25, signal=signal)))
        close(first["positions"][0]["position"]["t"], 6.5)
        assert not c.call("locate", space=s, id=root, path=FIRST,
                          request=dict(position=dict(t=START, signal=signal)))["positions"]

        walks = []
        for sync in (False, True):
            rev = c.call("state", space=s)["revision"]
            positions = []
            for i, (name, path, t) in enumerate(chain[:-1]):
                target, _, when = chain[i + 1]
                args = dict(id=ids[name], path=path, revision=rev, request=dict(position=dict(t=t, signal=signal)))
                if path == TRACK:
                    args["path"] = positions[-1]["selectionPath"] + "/source"
                    args["request"]["member"] = positions[-1]["position"]["member"]
                hit = c.call("locate", space=s, **args)
                assert hit["path"] == path and hit["source"] == ids[target] and len(hit["positions"]) == 1, hit
                pos = hit["positions"][0]
                close(pos["position"]["t"], when)
                if path == MIX:
                    assert pos["member"] == dict(collection="tracks",key="solo"), pos
                if i:
                    # Pass only a member; the previous navigation owns the clock.
                    args["request"] = {"member": args["request"]["member"]} if path == TRACK else {}
                child = c.call("nav.enter", **left, **args)
                assert child["id"] == ids[target] and child["depth"] == i+1, child
                assert child["path"] == path and child["linked"] and child["mapped"], child
                close(child["position"]["t"], when)
                positions.append(dict(path=path, source=child["id"], position=pos))
                if path == MIX:
                    assert child["member"] == dict(collection="tracks",key="solo") and child["selectionPath"] == "/tracks/@solo", child
                    assert not child.get("selectionAmbiguous"), child
                    positions[-1]["selectionPath"] = child["selectionPath"]
                    positions[-1]["own"] = check_focus(c, left, ids["tracks"], focused)
                    positions[-1]["peer"] = check_focus(c, peer, ids["tracks"], listening)
                elif path == TRACK:
                    assert "selectionPath" not in child and "selectionAmbiguous" not in child, child
            assert c.call("state", space=s)["revision"] == rev
            assert c.call("nav.state", **right)["depth"] == 0
            assert c.call("state", **right)["view"] == isolated
            if not sync:
                path, value, _ = CHANGE[kind]
                old = set_field(c, s, leaf, path, value)
            else:
                # Reordering two identically titled occurrences must not invalidate
                # the second occurrence. Name, source id and list index all fail.
                clips = "/tracks/@picture/clips"
                rows = c.call("read", space=s, id=root, path=clips)["value"]
                set_field(c, s, root, clips, rows[::-1])
            history = c.call("nav.state", **left)["history"]
            assert [entry["path"] for entry in history] == [item[1] for item in chain[:-1]]
            assert all(entry["linked"] for entry in history), history
            t = chain[-1][2]+.25
            returns = []
            for i in reversed(range(len(chain)-1)):
                args = dict(request=dict(sync=True)) if sync else {}
                if sync and not returns:
                    args["request"]["position"] = dict(t=t)
                back = c.call("nav.back", **left, **args)
                assert back["id"] == ids[chain[i][0]] and back["depth"] == i, back
                assert back["path"] == chain[i][1] and back["linked"], back
                delta = ((.5, 1) if kind == "space" else (.125, .25, .25))[i] if sync else 0
                close(back["position"]["t"], chain[i][2]+delta)
                if back["id"] == ids["tracks"]:
                    assert c.call("state", **left)["view"]["settings"] == focused
                t = back["position"]["t"]
                returns.append(dict(id=back["id"], t=t))
            assert c.call("state", **left)["view"] == initial
            assert c.call("state", **right)["view"] == isolated
            assert c.call("state", space=s)["revision"] == rev + 1
            if not sync:
                after = changed(c, s, ids, kind, value, before)
            c.call("undo", space=s)
            if not sync:
                assert c.call("read", space=s, id=leaf, path=path)["value"] == old
            else:
                assert c.call("read", space=s, id=root, path=clips)["value"] == rows
            assert before == check_render(c, s, ids)
            walks.append(dict(sync=sync, steps=positions, back=returns))
        report[kind] = dict(walks=walks, changed=after)
        print("PASS MCP", kind, "both ways, isolated views, live edit and undo", flush=True)
    saved = c.call("env.flush", space=s)
    assert saved["savedRevision"] == saved["revision"]
    return report


def seek(t):
    return f"id:transport/seek;type:{t};key:enter"


MOVE = "view/option/tool/%E7%A7%BB%E5%8A%A8"
START_GUI = ";".join(["resize:1240x940", seek(START), "id:transport/closer", "id:stage/aspect",
                      "id:stage/next", "id:"+MOVE, "id:row"+OUTER.rsplit("/", 1)[0]])


def check_gui(work, gui, env, connect, ids, before, mcp):
    report = {}
    folder = Path(env["CUTRANS_HOME"]) / "Environments" / ENV
    marker = work / "leaf-ready.json"
    clips = "/tracks/@picture/clips"

    def reorder(proc, root):
        """Both clients enter the same source by different occurrences."""
        until = time.monotonic() + 40
        while not marker.exists():
            assert proc.poll() is None and time.monotonic() < until, "never reached the 3D leaf"
            time.sleep(.02)
        with connect("attach") as c:
            s = c.call("open", environment=ENV)["space"]
            scope = dict(space=s, observer="peer", viewId="stage")
            source = c.call("nav.enter", **scope, id=root, path=FIRST, request=dict(position=dict(t=2.25)))
            assert source["id"] == ids["nested"] and source["depth"] == 1
            close(source["position"]["t"], 6.5)
            rows = c.call("read", space=s, id=root, path=clips)["value"]
            set_field(c, s, root, clips, rows[::-1])
            back = c.call("nav.back", **scope, request=dict(sync=True, position=dict(t=7.5)))
            close(back["position"]["t"], 2.75)
            assert back["path"] == FIRST and back["linked"]
            report["peer"] = back

    def stage(label, root, script, current, t, depth, edit=False, mapped=True, peer=False):
        old = disk.stamp(folder)
        rev = disk.read(folder)["revision"]
        shot = work / (label + ".png")
        targets = work / (label + ".json")
        if current == ids["tracks"]:
            # The waveform reads one quarter-second per UI tick. Allow it to
            # render both pulses, not just the one underneath the playhead.
            script += ";live:0.6"
        command = [gui, "--studio", "--silent", "--environment", ENV, "--id", str(root),
                   "--nanoui-light" if label.startswith("audio") else "--nanoui-dark",
                   f"--nanoui-snapshot={shot}", f"--nanoui-script={script};targets:{targets}"]
        with subprocess.Popen(command, cwd=work, env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True) as proc:
            try:
                if peer:
                    reorder(proc, root)
                stdout, stderr = proc.communicate(timeout=90)
            finally:
                if proc.poll() is None:
                    proc.kill()
        assert not proc.returncode, (label, script, stderr[:2400])
        state = json.loads(stdout)
        assert not state["message"] and state["zone"] == "space", (label, state)
        assert (state["id"], state["depth"]) == (current, depth), (label, state)
        close(state["time"], t)
        assert state["revision"] == rev + int(edit or peer), (label, state)
        if not (edit or peer):
            assert old == disk.stamp(folder), (label, "navigation touched disk")
        rows = {r["id"]: r for r in json.loads(targets.read_bytes())}
        assert ("stage/back" in rows) == bool(depth)
        assert ("stage/syncBack" in rows) == (bool(depth) and mapped)
        if current == ids["canvas"]:
            assert "transport/seek" not in rows, "static editor must not grow a playhead"
        assert shot.stat().st_size > 1000
        if not depth:
            assert rows[MOVE]["selected"] and rows["row"+OUTER.rsplit("/", 1)[0]]["selected"]
            assert not rows["row"+FIRST.rsplit("/", 1)[0]]["selected"]
        if current == ids["tracks"]:
            # Entering from a mixer should select the published member, never
            # the first row, even though they share both title and source.
            assert state["selectionPath"] == "/tracks" and state["selection"] == ["solo"], state
            assert rows["row/tracks/@solo"]["selected"] and not rows["row/tracks/@other"]["selected"]
            assert "source"+TRACK in rows
            if label in ("audio-focus", "audio-resume"):
                assert state["view"] == "ct.tracks.editor/main" and rows["view/field/solo"]["selected"]
        report[label] = {k: v for k, v in state.items() if k != "audio"}
        return state

    for kind, chain in SCENES.items():
        script = START_GUI
        root, leaf = ids[chain[0][0]], ids[chain[-1][0]]
        saved = stage(kind+"-initial", root, script, root, START, 0)
        if kind == "space":
            # The end of the second clip belongs to neither occurrence.
            # The two explicit actions must leave the return point intact.
            miss = script + ";" + seek(18) + ";id:source" + OUTER
            stage("missing-cancel", root, miss+";id:navigation/cancel", root, 18, 0)
            opened = miss + ";id:navigation/openOnly"
            stage("missing-open", root, opened, ids["nested"], 0, 1, mapped=False)
            stage("missing-back", root, opened+";id:stage/back", root, 18, 0)
        for i, (_, path, _) in enumerate(chain[:-1]):
            if path == INNER:
                script += ";id:row"+INNER.rsplit("/", 1)[0]
            if path == TRACK:
                focus = script + ";id:stage/next;id:view/field/solo"
                stage("audio-focus", root, focus, ids["tracks"], 6.5, i)
                stage("audio-resume", root, focus+";id:source"+path+";id:stage/back", ids["tracks"], 6.5, i)
            script += ";id:source"+path
            target, _, t = chain[i+1]
            label = kind + ("-leaf" if i == len(chain)-2 else "-step"+str(i+1))
            stage(label, root, script, ids[target], t, i+1)
        length = len(chain)-1
        def leave(action):
            # A static canvas inherits the caller's position, but has no ruler.
            # End that visit first, then move the parent puppet's playhead.
            static = kind == "puppet"
            move = ";" + seek(chain[-2 if static else -1][2] + .25)
            return action * int(static) + move + action * (length - int(static))

        synced = stage(kind+"-sync", root, script+leave(";id:stage/syncBack"),
                       root, START+(.5 if kind == "space" else .125), 0)
        if kind == "space":
            together = stage("space-together", root, script+f";targets:{marker};live:3"+
                             leave(";id:stage/syncBack"), root, START+.5, 0, peer=True)
            assert together["selection"] == saved["selection"] and together["view"] == saved["view"]
            with connect() as c:
                s = c.call("open", environment=ENV)["space"]
                rows = c.call("read", space=s, id=root, path=clips)["value"]
                assert [row["$id"] for row in rows] == ["second", "first"]
                set_field(c, s, root, clips, rows[::-1])
            print("PASS concurrent NanoUI second, MCP first, reorder during visit", flush=True)
        path, value, edit = CHANGE[kind]
        old = disk.read(folder)["comps"][str(leaf)]["values"]
        returned = stage(kind+"-return", root, script+";"+edit+leave(";id:stage/back"),
                         root, START, 0, edit=True)
        for field in ("view", "framing", "rulerFirst", "rulerSpan", "selection", "selectionPath", "route"):
            assert saved[field] == returned[field] == synced[field], (kind, field, saved, returned, synced)
        with connect() as c:
            s = c.call("open", environment=ENV)["space"]
            assert changed(c, s, ids, kind, value, before) == mcp[kind]["changed"]
            c.call("write", space=s, id=leaf, values=old, revision=returned["revision"])
            assert check_render(c, s, ids) == before
        print("PASS NanoUI", kind, "source, sync, edit, origin, MCP readback", flush=True)
    return report


def check(work, proof, gui, host, runtime, packages, sdk):
    sys.path.insert(0, str(sdk))
    from client import Client
    env = dict(os.environ, HOME=str(work), TMPDIR=str(work)+"/", CFFIXED_USER_HOME=str(work),
               CUTRANS_HOME=str(work/"profile"), CUTRANS_RUNTIME=str(runtime))

    prepare_services(host, env['CUTRANS_HOME'], env=env)
    def connect(mode="isolated"):
        c = Client(host, home=env["CUTRANS_HOME"], mode=mode)
        c.env.update(env)
        return c

    with connect() as c:
        used = install(c, packages)
        s, ids = build(c, work)
        before = check_render(c, s, ids)
        mcp = check_mcp(c, s, ids, before)
    runs = check_gui(work, gui, env, connect, ids, before, mcp)
    report = dict(desktop=digest(gui.read_bytes()), headless=digest(host.read_bytes()),
                  runtime=digest(runtime.read_bytes()), packages=used, ids=ids,
                  initial=before, mcp=mcp, gui=runs)
    for name in runs:
        if name.endswith(("-leaf", "-return")) or name in ("audio-step2", "audio-focus"):
            shutil.copyfile(work/(name + ".png"), proof/(name + ".png"))
    (proof/"matrix.json").write_text(json.dumps(report, ensure_ascii=False, indent=2)+"\n")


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
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])/"navigation-matrix"
    proof.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        check(Path(tmp), proof, gui, host, runtime, plugins, sdk)
