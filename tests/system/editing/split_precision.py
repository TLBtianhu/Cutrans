"""Check adjacent clip edges, including the two doubles next to each cut."""
import argparse
import base64
import json
import math
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from desktop.geometry import point, surface
from editing.edit_grid import CLIP, LABEL, make, sha


def around(t):
    return math.nextafter(t, -math.inf), t, math.nextafter(t, math.inf)


class Edit:
    def __init__(self, c, item):
        self.c, self.item = c, item
        self.space = item["space"]
        self.ref = self.clips()[0]["source"]

    def read(self):
        return self.c.call("read", **self.item)

    def clips(self):
        return self.read()["value"]["tracks"][0]["clips"]

    def reset(self, start=.06, length=1., project=2, **changes):
        clip = {"$id": "cut", "start": start, "duration": length, "source": self.ref,
                "opacity": .5, **changes}
        values = dict(duration=project, tracks=[{"$id": "base", "clips": [clip]}])
        self.c.call("write", **self.item, revision=self.read()["revision"], values=values)
        return self.read()["value"]

    def action(self, name, key="cut", t=0, **args):
        self.c.call("action", **self.item, revision=self.read()["revision"], name=name,
                    request=dict(t=t), args=dict(track="base", clip=key, **args))

    def reject(self, name, phrase, **args):
        from client import ToolError

        before = self.read()
        try:
            self.action(name, **args)
        except ToolError as error:
            assert phrase in str(error), error
        else:
            raise AssertionError((name, args))
        assert self.read() == before

    def undo(self, before):
        self.c.call("undo", space=self.space)
        assert self.read()["value"] == before

    def locate(self, clip, t, reverse=False):
        path = CLIP.replace("@cut", "@" + clip["$id"]) + "/source"
        return self.c.call("locate", **self.item, path=path, request=dict(position=dict(t=t), reverse=reverse))["positions"]

    def image(self, t):
        obs = self.c.call("observe", **self.item, request=dict(t=t, width=64, height=36, signal="image"),
                          delivery=dict(encoding="rgba"))
        return base64.b64decode(obs["rgba"])

    def audio(self, first, frames, rate=48000):
        req = dict(t=first / rate, signal="audio", rate=rate, frames=frames)
        wav = base64.b64decode(self.c.call("observe", **self.item, request=req)["audio"])
        data = wav[wav.index(b"data") + 8:]
        assert len(data) == frames * 8
        return data

    def stroke(self, x0, x1, tool, **options):
        view = dict(**self.item, editor="ct.edit.editor/timeline", observer="A", viewId="story")
        duration = self.read()["value"]["duration"]
        self.c.call("view", **view, settings=dict(tool=tool, showBeats=True, snapBeats=True,
                                                 range=dict(first=0, span=duration),
                                                 division=1, origin=0, beatsPerBar=4, **options))
        frame = self.c.call("observe", **view, request=dict(width=1200, height=250, t=0),
                            delivery=dict(encoding="none"))
        rail, = [hit for hit in frame["targets"] if hit["key"] == "/tracks/@base"]
        target, = [hit for hit in frame["targets"] if hit["key"] == CLIP]
        unit = (1200 - rail["w"]) / duration
        for phase, sec in (("down", x0), ("drag", x1), ("up", x1)):
            x = rail["w"] + unit * sec
            if phase == "down":
                assert target["x"] <= x < target["x"] + target["w"]
            self.c.call("pointer", space=self.space, observer="A", viewId="story", phase=phase,
                        observation=frame["observation"], x=x, y=target["y"] + target["h"] / 2)


def align(edit):
    report = {}
    for anchor, length, project, start, bpm, beat, grab, expected, outside in (
        ("start", .08, .58, 0, 120, 2, .04, .5, around(.5)[2]),
        ("end", 1.8, 2, .1, 100, 4, .7, 0, around(1.8)[0]),
    ):
        initial = edit.reset(start, length, project)
        edit.action("alignBeat", snapPoint=anchor, bpm=bpm, beat=beat, bar=1)
        moved = edit.read()["value"]
        assert edit.clips()[0]["start"] == expected
        edit.undo(initial)
        edit.stroke(grab, grab + expected - start, "移动", bpm=bpm, snapPoint=anchor)
        assert edit.read()["value"] == moved
        edit.undo(initial)
        edit.reject("alignBeat", "超出", snapPoint=anchor, bpm=bpm, beat=1, bar=1, origin=outside)
        report[anchor] = dict(actionAndPointer=expected, rejected=outside)
    # An exact upper limit stays exact even if adding the duration would
    # round a later start back to the project end.
    edit.reset(0, 1.5, 2)
    edit.reject("alignBeat", "超出", snapPoint="start", bar=1, beat=1, origin=around(.5)[2])
    return report


def check_cut(edit, t, left, right):
    hits = [[bool(edit.locate(p, second)) for p in (left, right)] for second in around(t)]
    assert hits == [[True, False], [False, True], [False, True]], hits
    assert edit.locate(right, t) == [dict(position=dict(t=right["in"]), branch=right["$id"])]
    return hits


def check_source_cut(edit, left, right):
    boundary = right["in"]
    clips = left, right
    found = [[edit.locate(clip, s, reverse=True) for clip in clips] for s in around(boundary)]
    hits = [[bool(row) for row in pair] for pair in found]
    assert hits == [[True, False], [False, True], [False, True]], (clips, hits)
    assert found[0][0][0]["position"]["t"] < right["start"] == found[1][1][0]["position"]["t"] <= found[2][1][0]["position"]["t"]
    # Even when a high source offset rounds the last instant to the
    # next clip's in point, navigation must stay on the original branch.
    last, = edit.locate(left, around(right["start"])[0])
    assert last["position"]["t"] < boundary
    back, = edit.locate(left, last["position"]["t"], reverse=True)
    assert left["start"] <= back["position"]["t"] < right["start"]
    return hits


def split(edit, start, t, second, length, speed):
    initial = edit.reset(start, length, speed=speed)
    # Frame 18 at 30 fps coincides with sample frame 28800 at 48 kHz.
    frame = round(t * 48000)
    before = edit.audio(frame - 1, 3)
    original = [edit.image(x) for x in around(t)]
    assert all(struct.unpack("<6f", before)) and max(original[1][3::4]) == 128
    reference = {r: edit.audio(round(t * r) - 1024, 2048, r) for r in (44100, 48000, 96000)}
    edit.stroke(t, t, "分割", bpm=100)
    left, right = edit.clips()
    assert left["$id"] == "cut" and right["$id"] != "cut"
    assert right["start"] == t and right["in"] == (t - start) * speed
    assert not edit.locate(left, right["in"], reverse=True)
    assert edit.locate(right, right["in"], reverse=True)[0]["position"]["t"] == t
    hits = check_cut(edit, t, left, right)
    after = edit.audio(frame - 1, 3)
    actual = [edit.image(x) for x in around(t)]
    assert before == after and original == actual
    report = dict(frame=frame, picture=round(t * 30), speed=speed, cut=t,
                  samplesBefore=struct.unpack("<6f", before)[::2], samplesAfter=struct.unpack("<6f", after)[::2],
                  alphaBefore=max(original[1][3::4]), alphaAfter=max(actual[1][3::4]), hits=hits)
    edit.undo(initial)
    edit.action("split", at=t)
    first_cut = edit.read()["value"]
    left, right = edit.clips()
    check_cut(edit, t, left, right)
    for edge in around(t):
        edit.reject("split", "片段内部", at=edge)
        edit.reject("split", "片段内部", key=right["$id"], at=edge)
    edit.reject("key", "片段里", t=t)
    edit.action("key", key=right["$id"], t=t)
    assert edit.clips()[1]["keys"][0]["t"] == 0
    edit.undo(first_cut)
    # Splitting the left clip again must not disturb the existing cut.
    edit.action("split", at=second)
    head, middle, tail = edit.clips()
    assert tail == right and middle["duration"] == t - second
    check_cut(edit, second, head, middle)
    check_cut(edit, t, middle, tail)
    assert [edit.image(x) for x in around(t)] == original
    for rate, block in reference.items():
        first = round(t * rate)
        late = edit.audio(first, 1024, rate)
        early = edit.audio(first - 1024, 1024, rate)
        assert early + late == block, rate
    # The direct, independent calculation below can exceed the cut. It
    # serves as a counterexample, not the clock used by either clip.
    local_end = middle["in"] + (t - second) * speed
    check_source_cut(edit, head, middle)
    reverse = check_source_cut(edit, middle, tail)
    report.update(second=second, independentSourceEnd=local_end, sourceStart=tail["in"],
                  reverseHits=reverse[1], reverseAround=reverse,
                  pcm={r: sha(block) for r, block in reference.items()})
    return report


def independent(edit):
    # A real gap, a real overlap, and a non-adjacent clip at the apparent
    # rounding tie are not split edges.
    initial = edit.reset(.06, .54)
    clips = initial["tracks"][0]["clips"]
    report = []
    for start, unrelated, expected in ((.60001, False, [True, False]),
                                       (around(.6)[0], False, [True, True]),
                                       (.6, True, [True, True])):
        clips[1:] = ([{"$id": "other", "start": 1.5, "duration": .1}] if unrelated else [])
        clips.append(dict(clips[0], start=start, **{"$id": "right"}))
        edit.c.call("write", **edit.item, revision=edit.read()["revision"], values=initial)
        hits = [bool(edit.locate(p, .6)) for p in (clips[0], clips[-1])]
        alpha = max(edit.image(.6)[3::4])
        assert hits == expected and alpha == (192 if expected[1] else 128)
        report.append(dict(start=start, adjacent=not unrelated, hits=hits, alpha=alpha))
        if start > .6:
            assert not any(edit.image(around(.6)[2]))
            assert not any(edit.locate(p, around(.6)[2]) for p in clips)
    return report


def repeat(edit):
    """A shuffled sequence of cuts must reproduce the unsplit clock exactly."""
    from client import ToolError

    scope = dict(space=edit.space, observer="clock", viewId="handoff")
    result = []
    for speed, offset in ((.125, 604790), (1.8, .35), (4, .2734), (1, 0)):
        edit.reset(.13, 1.5, speed=speed, **{"in": offset})
        first, = edit.clips()
        cuts = [1.2, .14, .73, .36, 1.13, .44]
        sources = {t: edit.locate(first, t)[0]["position"]["t"] for t in cuts}
        reference = {t: edit.audio(round(t * 48000) - 16, 32) for t in cuts} if offset < 1 else {}
        for cut in cuts:
            target = next(r for r in reversed(edit.clips()) if r["start"] < cut)
            edit.action("split", key=target["$id"], at=cut)
        rows = edit.clips()
        for left, right in zip(rows, rows[1:]):
            t = right["start"]
            assert right["in"] == sources[t]
            check_cut(edit, t, left, right)
            check_source_cut(edit, left, right)
            if reference:
                assert reference[t] == edit.audio(round(t * 48000) - 16, 32)
        left, right = rows[-2:]
        end = right["start"]
        # Entered via the left clip, a sync at its exclusive out point must
        # keep the navigation history usable rather than pick another path.
        returned = []
        for row, at in ((left, around(end)[0]), (right, end)):
            path = CLIP.replace("@cut", "@" + row["$id"]) + "/source"
            child = edit.c.call("nav.enter", **scope, id=edit.item["id"], path=path, request=dict(position=dict(t=at)))
            if at < end:
                try:
                    edit.c.call("nav.back", **scope, request=dict(sync=True, position=dict(t=right["in"])))
                except ToolError as error:
                    assert "NoLocation" in str(error)
                else:
                    raise AssertionError("accepted an exclusive out point")
                assert edit.c.call("nav.state", **scope)["depth"] == 1
            back = edit.c.call("nav.back", **scope, request=dict(sync=True, position=child["position"]))
            assert back["position"]["t"] == at, (speed, offset, at, child["position"]["t"], back["position"]["t"])
            returned.append(back["position"]["t"])
        edit.c.call("nav.enter", **scope, id=edit.item["id"], path=path, request=dict(position=dict(t=end)))
        later, = edit.locate(right, 1.5)
        shifted = edit.c.call("nav.back", **scope, request=dict(sync=True, position=later["position"]))
        assert shifted["position"]["t"] > end and edit.locate(right, shifted["position"]["t"])[0]["position"]["t"] == later["position"]["t"]
        result.append(dict(speed=speed, offset=offset, cuts=cuts, exactSamples=len(reference) * 32,
                           source=right["in"], sync=returned, shifted=shifted["position"]["t"]))

    # The two author-written offsets adjacent to a mathematically continuous
    # cut are real source overlaps and gaps. Do not snap either one away.
    edge = right["in"]
    for earlier in (True, False):
        altered = around(edge)[0 if earlier else 2]
        query = min(edge, altered)
        original = edit.read()
        edit.c.call("patch", **edit.item, revision=original["revision"], patches=[
            dict(op="replace", path=CLIP.replace("@cut", "@" + right["$id"]) + "/in", value=altered)])
        hits = [bool(edit.locate(row, query, reverse=True)) for row in (left, right)]
        assert hits == [earlier, earlier], (hits, query, altered)
        assert edit.locate(right, end)[0]["position"]["t"] == altered
        edit.undo(original["value"])
        check_source_cut(edit, left, right)
    return result


def desktop(gui, work, client, ident, revision):
    targets = work / "targets.json"
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    script = ("resize:1360x780;id:transport/seek;type:0.6;key:enter;id:stage/next;"
              "id:view/field/showBeats;id:view/field/snapBeats;id:view/inspector/more;"
              "id:view/field/bpm;type:100;key:enter;live:0.25")

    def stage(name, command, delta):
        args = [gui, "--studio", "--silent", "--environment", LABEL, "--id", str(ident),
                "--nanoui-light", f"--nanoui-snapshot={proof}/split-{name}.png",
                f"--nanoui-script={script};{command}targets:{targets}"]
        result = json.loads(subprocess.check_output(args, cwd=work, env=client.env, timeout=45))
        assert not result["message"] and result["revision"] == revision + delta, result
        return {row["id"]: row for row in json.loads(targets.read_bytes())}

    box = surface(stage("before", "", 0), "image/stage")
    w, h = box["pixels"]["w"], box["pixels"]["h"]

    def reopen(c):
        space = c.call("open", environment=LABEL)["space"]
        return Edit(c, dict(space=space, id=ident))

    with client as c:
        edit = reopen(c)
        ctx = dict(**edit.item, editor="ct.edit.editor/main")
        c.call("view", **ctx, settings=dict(tool="分割", showBeats=True, snapBeats=True, bpm=100))
        req = dict(width=w, height=h, scale=box["deviceScale"], t=.6, signal="image")
        frame = c.call("observe", **ctx, request=req, delivery=dict(encoding="none"))
        hit, = [r for r in frame["targets"] if r["key"] == CLIP]
        xy = point(box, (hit["x"] + hit["w"] / 2) / w, (hit["y"] + hit["h"] / 2) / h)
        pcm, rgba = edit.audio(28799, 3), edit.image(.6)
    stage("after", f"at:{xy};live:0.25;", 1)
    with client as c:
        edit = reopen(c)
        left, right = edit.clips()
        assert right["start"] == .6 and right["in"] == .54
        check_cut(edit, .6, left, right)
        assert edit.audio(28799, 3) == pcm and edit.image(.6) == rgba
        return dict(point=xy, cut=right["start"], source=right["in"], reopened=edit.read()["revision"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", required=True, type=Path)
    parser.add_argument("--edit", type=Path)
    parser.add_argument("--editor", type=Path)
    parser.add_argument("--gui", action="store_true")
    args = parser.parse_args()
    release = args.release.resolve()
    packages = release / "Plugins"
    package = args.edit.resolve() if args.edit else packages / "ct.edit.cti"
    editor = args.editor.resolve() if args.editor else packages / "ct.edit.editor.cti"
    host = release / "Cutrans 0.49.app/Contents/MacOS/cutrans-headless"
    sys.path.insert(0, str(release / "SDK"))
    from client import Client, install_services

    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        work = Path(tmp)
        home = work / "profile"
        env = dict(os.environ, HOME=tmp, CFFIXED_USER_HOME=tmp, TMPDIR=tmp + "/", CUTRANS_HOME=str(home))
        env.pop("CUTRANS_RUNTIME", None)
        install_services(host, home, packages, env=env)
        client = Client(host, home=home, mode="isolated")
        client.env = env
        with client as c:
            item, installed = make(c, work, packages, package, editor)
            edit = Edit(c, item)
            report = dict(packages=installed, host=sha(host.read_bytes()), align=align(edit),
                          cuts=[split(edit, .06, .6, .11, 1, 1), split(edit, .13, 1.2, .14, 1.5, 1),
                                split(edit, .06, .6, .11, 1, 2)])
            report["independent"] = independent(edit)
            report["repeat"] = repeat(edit)
            sequence = edit.read()
            assert c.call("env.flush", space=edit.space)["savedRevision"] == sequence["revision"]
        with client as c:
            space = c.call("open", environment=LABEL)["space"]
            edit = Edit(c, dict(space=space, id=item["id"]))
            assert edit.read()["value"] == sequence["value"]
            rows = edit.clips()
            report["reopenedCuts"] = [check_source_cut(edit, a, b) for a, b in zip(rows, rows[1:])]
            assert len(report["reopenedCuts"]) == len(report["repeat"][-1]["cuts"])
            saved = edit.reset()
            if not args.gui:
                edit.action("split", at=.6)
                saved = edit.read()["value"]
            report["saved"] = c.call("env.flush", space=edit.space)["savedRevision"]
        with client as c:
            space = c.call("open", environment=LABEL)["space"]
            state = c.call("read", space=space, id=item["id"])
            assert state["revision"] == report["saved"] and state["value"] == saved
        if args.gui:
            report["desktop"] = desktop(host.with_name("cutrans"), work, client, item["id"], report["saved"])
        path = Path(os.environ["CUTRANS_PROOF_DIR"]) / "split-precision.json"
        path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
        print(path, report["align"], report.get("desktop"))


if __name__ == "__main__":
    main()
