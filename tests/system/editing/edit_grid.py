"""Exercise ct.edit's beat ruler and exact moves with the signed application."""
import argparse
import base64
from copy import deepcopy
import hashlib
import json
import math
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from desktop.geometry import point, surface

CLIP = "/tracks/@base/clips/@cut"
GRID = dict(bpm=96, beatsPerBar=5, origin=-.125)
START, LENGTH = 1.25025, 1.5
LABEL = "剪辑节拍与转场"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def near(a, b):
    assert math.isclose(a, b, abs_tol=1e-11, rel_tol=0), (a, b)


def make(c, work, packages, edit, editor):
    installed = {}

    def add(name):
        if name in installed:
            return
        path = {"ct.edit": edit, "ct.edit.editor": editor}.get(name, packages / (name + ".cti"))
        data = path.read_bytes()
        spec = json.loads(json.loads(data)["manifest"])
        assert spec["name"] == name
        for dep in spec.get("requires", []):
            add(dep)
        c.call("install", path=str(path))
        installed[name] = sha(data)

    for name in ("ct.edit.editor", "ct.space", "ct.decode.audio"):
        add(name)
    c.call("env.create", environment=LABEL)
    space = c.call("open", environment=LABEL)["space"]

    def new(plugin, **values):
        return c.call("create", space=space, plugin=plugin, values=values)["id"]

    # A deterministic sample pattern exposes one-frame shifts.
    wav = work / "source.wav"
    with wave.open(str(wav), "wb") as f:
        f.setparams((1, 2, 48000, 0, "NONE", ""))
        f.writeframes(b"".join(struct.pack("<H", i * 5711 % 65536) for i in range(48000 * 5)))
    sound = new("ct.decode.audio", asset=c.call("asset.import", space=space, path=str(wav))["id"])
    scene = new("ct.space", camera=dict(keys=[dict(t=0), dict(t=4, yaw=125)]))
    ref = new("ct.edit", tracks=[dict(clips=[dict(source=s, duration=5)]) for s in (sound, scene)])
    cut = {"$id": "cut", "name": "同名片段", "source": ref, "start": START, "duration": LENGTH,
           "speed": 1.8, "in": .35, "enter": "fade", "enterTime": .27, "leave": "wipe",
           "leaveTime": .36, "soundIn": .20, "soundOut": .18}
    # Same display names, source and local clip key. Only the track differs.
    other = dict(cut, start=3.5)
    tiny = {"$id": "tiny", "name": "短片", "start": 2.82, "duration": .06}
    target = new("ct.edit", duration=6, tracks=[{"$id": "base", "name": "镜头", "clips": [cut, tiny]},
                                               {"$id": "other", "name": "镜头", "clips": [other]}])
    return dict(space=space, id=target), installed


def check(c, item, proof):
    from client import ToolError

    space = item["space"]
    def read():
        return c.call("read", **item)

    def undo():
        c.call("undo", space=space)
        assert read()["value"] == initial

    def act(name, request=None, **params):
        return c.call("action", **item, revision=read()["revision"], name=name,
                      args=dict(track="base", clip="cut", **params), request=request or {})

    def reject(name, phrase, **params):
        before = read()
        try:
            act(name, **params)
        except ToolError as e:
            assert phrase in str(e), str(e)
        else:
            raise AssertionError((name, params))
        assert read() == before

    def sample_at(t):
        frame = c.call("observe", **item, observer="A", viewId="stage",
                       request=dict(t=t, signal="both", frames=2048, rate=48000, width=128, height=80))
        wav = base64.b64decode(frame["audio"])
        pcm = wav[wav.index(b"data") + 8:]
        assert len(pcm) == 2048 * 8 and any(pcm)
        return sha(base64.b64decode(frame["image"])), pcm

    def check_move(t):
        expected = deepcopy(initial)
        got = read()["value"]
        actual = got["tracks"][0]["clips"][0]["start"]
        near(actual, t)
        expected["tracks"][0]["clips"][0]["start"] = actual
        assert got == expected
        return actual

    initial = read()["value"]
    sample = sample_at(2.04)
    ticket = c.call("env.flush", space=space)
    report = dict(reference=dict(image=sample[0], pcm=sha(sample[1]), rate=48000, frames=2048), views={}, anchors={})
    settings = dict(**GRID, division=2, showBeats=True, snapBeats=True, tool="移动",
                    snapPoint="enterEnd", range=dict(first=1, span=3))
    for editor in ("main", "timeline"):
        identity = "ct.edit.editor/" + editor
        name = dict(space=space, observer="editor", viewId=editor)
        peer = dict(name, observer="peer")
        for scope in (name, peer):
            c.call("view.create", **scope, id=item["id"])
            c.call("view", **scope, id=item["id"], editor=identity, settings=dict(settings, tool="选择"))
        panel = dict(name, id=item["id"], editor=identity)

        def pick(path, track, clip, cancel=False):
            frame = c.call("observe", **panel, request=dict(width=480, height=310, scale=1.5, t=2.04))
            hit, = [r for r in frame["targets"] if r["key"] == path and r["action"] == "select"]
            stroke = dict(name, observation=frame["observation"])
            pt = dict(x=hit["x"] + hit["w"] / 2, y=hit["y"] + hit["h"] / 2)
            c.call("pointer", **stroke, phase="down", **pt)
            if cancel:
                c.call("pointer", **stroke, phase="cancel")
            else:
                c.call("pointer", **stroke, phase="up", **pt)
            current = c.call("view.attach", **name)
            assert current["focus"] == dict(path="/tracks", keys=[track]), current
            selected = c.call("view", **panel)["settings"]
            assert (selected["track"], selected["clip"]) == (track, clip), selected
            assert not c.call("view.attach", **peer)["focus"]["keys"]
            assert read() == initial_read

        initial_read = read()
        pick("/tracks/@base", "base", "")
        pick(CLIP, "base", "cut")
        other = CLIP.replace("@base", "@other")
        pick(other, "base", "cut", cancel=True)
        pick(other, "other", "cut")
        pick("/tracks/@base", "base", "")
        pick(CLIP, "base", "cut")
        detail = c.call("observe", **panel, request=dict(width=940, height=420, scale=2, t=2.04),
                        appearance="dark" if editor == "timeline" else "light")
        (proof / (editor + "-selected.png")).write_bytes(base64.b64decode(detail["image"]))
        assert sample_at(2.04) == sample

        options = dict(**item, editor="ct.edit.editor/" + editor, viewId="stage")
        ours = dict(**options, observer="A")
        theirs = dict(**options, observer="B")
        b = c.call("view", **theirs)["settings"]
        assert not b["showBeats"] and not b["snapBeats"]
        req = dict(width=940, height=420, t=2.04, scale=2)
        if editor == "main":
            req.update(signal="image")

        def observe(**changes):
            c.call("view", **ours, settings=dict(settings, **changes))
            return c.call("observe", **ours, request=req, appearance="dark" if editor == "timeline" else "light")

        def stroke(frame, action, dx, end="up", back=False, reorder=False, **drag_options):
            hit, = [r for r in frame["targets"] if r["key"] == CLIP and r["action"] == action]
            track, = [r for r in frame["targets"] if r["key"] == "/tracks/@base"]
            # Derive seconds/pixel from this observation, including its actual label area.
            px = (req["width"] - track["w"]) / 3
            x, y = hit["x"] + hit["w"] / 2, hit["y"] + hit["h"] / 2
            stroke = dict(space=space, observer="A", viewId="stage", observation=frame["observation"])
            down = c.call("pointer", **stroke, phase="down", x=x, y=y)
            assert down["preview"]
            drag = c.call("pointer", **stroke, phase="drag", x=x + dx * px, y=y, **drag_options)
            assert read()["value"] == initial
            if reorder:
                c.call("patch", **item, revision=read()["revision"],
                       patches=[dict(op="replace", path="/tracks", value=initial["tracks"][::-1])])
            if end == "cancel":
                assert c.call("pointer", **stroke, phase=end)["cancelled"]
            else:
                c.call("pointer", **stroke, phase=end, x=x if back else x + dx * px, y=y)
            return drag

        ordinary = observe(showBeats=False, snapBeats=False)
        assert observe(snapBeats=False)["image"] != ordinary["image"]
        if editor == "main":
            # A client can click any pixel, even if no target was advertised.
            visible = observe(tool="分割")
            hit, = [r for r in visible["targets"] if r["key"] == CLIP]
            hidden = observe(tool="分割", hidden="base")
            keys = {r["key"] for r in hidden["targets"]}
            assert {"/tracks/@base", other} <= keys and not any(k.startswith("/tracks/@base/clips/") for k in keys)
            point_in_clip = dict(x=hit["x"] + hit["w"] / 2, y=hit["y"] + hit["h"] / 2)
            for phase in ("down", "up"):
                c.call("pointer", space=space, observer="A", viewId="stage", observation=hidden["observation"],
                       phase=phase, **point_in_clip)
            assert read() == initial_read and c.call("view", **ours)["settings"]["hidden"] == "base"
            assert observe(tool="分割", hidden="")["targets"] == visible["targets"]
            (proof / "hidden.png").write_bytes(base64.b64decode(hidden["image"]))
        grid = observe()
        alternate = c.call("observe", **ours, request=req, appearance="light" if editor == "timeline" else "dark")
        assert grid["image"] != alternate["image"] and grid["targets"] == alternate["targets"]
        (proof / (editor + ".png")).write_bytes(base64.b64decode(grid["image"]))
        assert c.call("view", **theirs)["settings"] == b
        assert sample_at(2.04) == sample
        assert read()["revision"] == ticket["revision"]
        for shift, back in [(0, False), (.001, False), (.52, True)]:
            stroke(observe(), "move", shift, back=back)
            assert read()["revision"] == ticket["revision"]
        # 2.04025 s at the end of the incoming fade snaps to 2.0625 s.
        draft = stroke(observe(), "move", .52, end="cancel", includeValues=True)["values"]
        near(draft["tracks"][0]["clips"][0]["start"], 2.0625 - .27)
        assert read()["revision"] == ticket["revision"]
        stroke(observe(), "move", .52)
        aligned = check_move(2.0625 - .27)
        assert sample_at(2.04 + aligned - START) == sample
        undo()
        stroke(observe(showBeats=False, snapPoint="end"), "move", .52)
        check_move(3.3125 - LENGTH)
        undo()
        stroke(observe(snapBeats=False), "move", .52)
        check_move(START + .52)
        undo()
        assert c.call("view", **theirs)["settings"] == b
        frame = observe(tool="分割")
        assert not any(r["key"].endswith("/@tiny") for r in frame["targets"])
        stroke(frame, "split", 0)
        values = read()["value"]
        head, tail, tiny = values["tracks"][0]["clips"]
        assert head["$id"] == "cut" and tail["$id"] != "cut"
        assert tiny == initial["tracks"][0]["clips"][1] and values["tracks"][1] == initial["tracks"][1]
        assert tail["start"] == 2.0625 and head["leave"] == tail["enter"] == "none"
        near(tail["in"], .35 + (tail["start"] - START) * 1.8)
        # PCM straddles the cut. The new source offset is fractional at 48 kHz.
        image, pcm = sample_at(2.04)
        assert image == sample[0]
        errors = [abs(a - b) for a, b in zip(struct.unpack("<4096f", pcm), struct.unpack("<4096f", sample[1]))]
        assert max(errors) < 1e-9
        for clip, positions in ((head, 0), (tail, 1)):
            hit = c.call("locate", **item, path=CLIP.replace("@cut", "@" + clip["$id"]) + "/source",
                         request=dict(position=dict(t=tail["start"])))["positions"]
            assert len(hit) == positions
            if positions:
                near(hit[0]["position"]["t"], tail["in"])
        report["views"][editor] = dict(enterEnd=aligned + .27, split=tail["start"], source=tail["in"],
                                       selection=[CLIP, other, CLIP], selectionRevision=initial_read["revision"],
                                       splitMaxError=max(errors), splitDifferences=sum(e != 0 for e in errors))
        undo()
        ticket = c.call("env.flush", space=space)

    # Submit a track reorder between drag and release in the timeline view.
    # A stale position may be rejected, never retargeted.
    reordered = dict(initial, tracks=initial["tracks"][::-1])
    try:
        stroke(observe(), "move", .52, reorder=True)
    except ToolError as e:
        assert e.payload["err"] == "StaleInput", e.payload
        assert read()["value"] == reordered
        report["reorder"] = e.payload["err"]
    else:
        moved = deepcopy(reordered)
        moved["tracks"][1]["clips"][0]["start"] = 2.0625 - .27
        assert read()["value"] == moved
        c.call("undo", space=space)
        assert read()["value"] == reordered
        report["reorder"] = "base/cut"
    undo()

    for t in (1.25, START + LENGTH, 2.7504):
        reject("key", "片段里", request=dict(t=t))
    act("key", request=dict(t=1.750625))
    key, = read()["value"]["tracks"][0]["clips"][0]["keys"]
    near(key["t"], .500375)
    report["localKey"] = key["t"]
    revision = read()["revision"]
    act("key", request=dict(t=1.750625))
    assert read()["revision"] == revision
    undo()

    for field, offset in (("start", 0), ("end", LENGTH), ("enterEnd", .27),
                          ("leaveStart", LENGTH - .36), ("soundInEnd", .2), ("soundOutStart", LENGTH - .18)):
        act("alignBeat", **GRID, bar=2, beat=1.5, snapPoint=field)
        report["anchors"][field] = check_move(3.3125 - offset)
        undo()
    reject("alignBeat", "下一小节", **GRID, bar=1, beat=6)
    reject("alignBeat", "超出", **GRID, bar=1, beat=1, snapPoint="end")
    reject("alignBeat", "超出", **GRID, bar=3, beat=1)

    # One representable second after the sample timestamp. An unconditional
    # epsilon made the first sample audible too early and the last disappear.
    edge = deepcopy(initial)
    clip = edge["tracks"][0]["clips"][0]
    clip.update(start=math.nextafter(1., math.inf), duration=.5, speed=1, enter="none", leave="none",
                soundIn=0, soundOut=0)
    c.call("write", **item, revision=read()["revision"], values=edge)
    path = CLIP + "/source"
    for t, active in ((1., [False, True]), (1.5, [True, False])):
        req = dict(t=t, frames=2, rate=48000, signal="audio")
        wav = base64.b64decode(c.call("observe", **item, request=req)["audio"])
        frames = list(struct.iter_unpack("<2f", wav[wav.index(b"data") + 8:]))
        assert [any(row) for row in frames] == active, frames
        for i, expected in enumerate(active):
            source = c.call("locate", **item, path=path, request=dict(position=dict(t=t + i / 48000)))["positions"]
            assert bool(source) == expected
    reject("alignBeat", "所选位置", **GRID, bar=2, beat=1, snapPoint="enterEnd")
    undo()

    clip.update(start=1, duration=1.5, speed=4)
    c.call("write", **item, revision=read()["revision"], values=edge)
    def reverse(seconds):
        return c.call("locate", **item, path=path, request=dict(position=dict(t=seconds), reverse=True))["positions"]
    assert not reverse(6.35)
    last, = reverse(math.nextafter(6.35, -math.inf))
    assert last["position"]["t"] == math.nextafter(2.5, -math.inf)
    report.update(reverseBeforeEnd=last["position"]["t"], boundaryStart=math.nextafter(1., math.inf))
    undo()

    act("alignBeat", bpm=137.88, origin=.178, beatsPerBar=3, bar=3, beat=2.25, snapPoint="leaveStart")
    start = check_move(.178 + 7.25 * 60 / 137.88 - (LENGTH - .36))
    for parent in (start, start + .35, start + LENGTH - 1e-9):
        pos, = c.call("locate", **item, path=path, request=dict(position=dict(t=parent)))["positions"]
        near(pos["position"]["t"], .35 + (parent - start) * 1.8)
        back, = c.call("locate", **item, path=path, request=dict(position=pos["position"], branch=pos["branch"], reverse=True))["positions"]
        near(back["position"]["t"], parent)
    assert not c.call("locate", **item, path=path, request=dict(position=dict(t=start + LENGTH)))["positions"]
    report.update(fractional=start, saved=c.call("env.flush", space=space)["savedRevision"])
    return report, read()["value"]


def desktop(gui, env, client, ident, work, proof, revision):
    def stage(name, width, script, dark=False, delta=0):
        targets = work / (name + ".json")
        cmd = [gui, "--studio", "--silent", "--environment", LABEL, "--id", str(ident),
               "--nanoui-dark" if dark else "--nanoui-light", f"--nanoui-snapshot={proof}/{name}.png",
               f"--nanoui-script=resize:{width}x780;{script};live:0.25;targets:{targets}"]
        result = json.loads(subprocess.check_output(cmd, env=env, cwd=work, timeout=60))
        assert not result["message"] and result["revision"] == revision + delta, result
        items = {row["id"]: row for row in json.loads(targets.read_bytes())}
        assert items["view/field/snapPoint"]["value"] == "出场开始"
        assert {"view/reset/showBeats", "view/reset/snapBeats"} <= items.keys()
        return items

    edit = "id:transport/seek;type:2.65;key:enter;id:stage/next"
    select = ";id:view/option/tool/%E7%A7%BB%E5%8A%A8;id:view/field/showBeats;id:view/field/snapBeats"
    anchor = ";id:view/field/snapPoint;id:view/option/snapPoint/leaveStart"
    wide = stage("wide", 1360, edit + select + ";id:view/inspector/more" + anchor)
    for field in ("bpm", "origin", "division", "beatsPerBar"):
        assert "view/field/" + field in wide
    script = edit + ";id:stage/next;id:view/inspector/more" + select + anchor
    slim = stage("narrow", 840, script, True)
    assert "view/field/hidden" in wide and "view/field/hidden" not in slim
    box = surface(slim, "image/stage")
    w, h = box["pixels"]["w"], box["pixels"]["h"]
    with client as c:
        space = c.call("open", environment=LABEL)["space"]
        ctx = dict(space=space, id=ident, editor="ct.edit.editor/timeline")
        c.call("view", **ctx, settings=dict(tool="移动", showBeats=True, snapBeats=True, snapPoint="leaveStart"))
        frame = c.call("observe", **ctx, request=dict(width=w, height=h, scale=box["deviceScale"], t=2.65),
                       delivery=dict(encoding="none"))
    hit, = [r for r in frame["targets"] if r["key"] == CLIP]
    rail, = [r for r in frame["targets"] if r["key"] == "/tracks/@base"]
    x, y = hit["x"] + hit["w"] / 2, hit["y"] + hit["h"] / 2
    down = point(box, x / w, y / h)
    span = frame["view"]["range"]["span"]
    move = point(box, (x + (w - rail["w"]) * .64 / span) / w, y / h)
    stage("drag", 840, script + f";down:{down};move:{move};up", True, 1)
    return dict(press=down, drag=move, leaveStart=4, revision=revision + 1)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--release", type=Path, required=True)
    p.add_argument("--edit", type=Path, help="test an independently built ct.edit.cti")
    p.add_argument("--editor", type=Path, help="test an independently built ct.edit.editor.cti")
    args = p.parse_args()
    release = args.release.resolve()
    packages = release / "Plugins"
    edit = args.edit.resolve() if args.edit else packages / "ct.edit.cti"
    editor = args.editor.resolve() if args.editor else packages / "ct.edit.editor.cti"
    sys.path.insert(0, str(release / "SDK"))
    from client import Client, install_services
    gui = release / "Cutrans 0.49.app/Contents/MacOS/cutrans"
    host = gui.with_name("cutrans-headless")
    proof = Path(os.environ["CUTRANS_PROOF_DIR"]) / "edit-grid"
    proof.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        work = Path(tmp)
        home = work / "profile"
        env = dict(os.environ, HOME=tmp, CFFIXED_USER_HOME=tmp, TMPDIR=tmp + "/", CUTRANS_HOME=str(home))
        env.pop("CUTRANS_RUNTIME", None)
        install_services(host, home, packages, env=env)
        client = Client(host, home=home, mode="isolated")
        client.env = env
        with client as c:
            item, installed = make(c, work, packages, edit, editor)
            report, saved = check(c, item, proof)
        report.update(packages=installed, application=sha(host.read_bytes()))
        with client as c:
            space = c.call("open", environment=LABEL)["space"]
            state = c.call("read", space=space, id=item["id"])
            assert state["revision"] == report["saved"] and state["value"] == saved
        report["desktop"] = desktop(gui, env, client, item["id"], work, proof, report["saved"])
        with client as c:
            space = c.call("open", environment=LABEL)["space"]
            state = c.call("read", space=space, id=item["id"])
            saved["tracks"][0]["clips"][0]["start"] = 4 - (LENGTH - .36)
            assert state["value"] == saved and state["revision"] == report["desktop"]["revision"]
        text = json.dumps(report, indent=2, ensure_ascii=False)
        (proof / "report.json").write_text(text + "\n")
        print(text)


if __name__ == "__main__":
    main()
