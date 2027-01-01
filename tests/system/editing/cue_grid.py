"""Signed MCP and NanoUI subtitle editing. Use a fresh profile in dev_task.run."""
import argparse
from base64 import b64decode
from hashlib import sha256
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

EDITOR = "ct.subtitle.editor/main"
LABEL = "对齐校对"
ME = dict(observer="editor", viewId="left")
PEER = dict(observer="reader", viewId="right")
FRAME = dict(width=1000, height=500, t=1.35)
METER = dict(bpm=96, origin=-.125, beatsPerBar=3)
GRID = dict(**METER, division=2, showBeats=True, snapBeats=True)
RANGE = dict(cue="b", through="d")
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"])


def status_widths(image, box):
    """Measure the two turquoise strings in the rendered preview and beat rows."""
    width, height = struct.unpack_from(">II", image, 16)
    raw = subprocess.check_output(["ffmpeg", "-nostdin", "-v", "error", "-i", "pipe:0",
                                   "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"],
                                  input=image)
    assert len(raw) == width * height * 3
    x, y, w, h = (box[k] for k in ("x", "y", "w", "h"))
    result = {}
    for name, top, bottom in (("preview", .025, .12), ("grid", .12, .20)):
        columns = []
        for row in range(y + round(h * top), y + round(h * bottom)):
            start = 3 * (row * width + x)
            for i in range(start, start + 3 * w, 3):
                red, green, blue = raw[i:i + 3]
                if green > 130 and green - red > 60 and green > blue:
                    columns.append((i - start) // 3)
        assert columns and min(columns) > 0 and max(columns) < w - 1, (name, box)
        result[name] = max(columns) - min(columns) + 1
    return result


def check_headers(c):
    """Changing a caption's line count must leave both status rows intact."""
    space = c.call("blank")["space"]

    def example(text):
        cue = {"$id": "test", "start": 359998, "end": 359999, "text": text}
        suggestion = dict(cue="test", text=text, start=359998, end=359999, oldStart=359998, oldEnd=359999)
        values = dict(cues=[cue], suggestions=[suggestion], size=90)
        item = c.call("create", space=space, plugin="ct.subtitle", values=values)["id"]
        scope = dict(space=space, id=item, editor=EDITOR, observer="preview", viewId=f"test{item}")
        c.call("view", **scope, settings=dict(cue="test", range=dict(first=359997.125, span=3.75),
               showBeats=True, snapBeats=True, snapPoint="end", bpm=137.88, division=16))
        return scope

    single = example("落")
    multi = example("跨语言 e\u0301 👩‍🎨 正常\n双行\n第三行\n第四行")
    results = []
    for scale in (1, 1.5, 2):
        for points in (500, 260, 200, 160, 100):
            w, h = round(points * scale), round(302 * scale)
            request = dict(width=w, height=h, scale=scale, t=359998.125)
            a, b = (c.call("observe", **scope, request=request, appearance="dark") for scope in (single, multi))
            delivery = dict(encoding="rgba", crop=dict(x=0, y=0, width=w, height=round(h * .2)))
            headers = [c.call("frame.get", space=space, frame=r["frame"], delivery=delivery)["rgba"] for r in (a, b)]
            assert a["image"] != b["image"] and headers[0] == headers[1], request
            image = b64decode(b["image"])
            if scale == 2:
                (PROOF / f"long-{points}.png").write_bytes(image)
            widths = status_widths(image, dict(x=0, y=0, w=w, h=h))
            if points == 500:
                full = widths
            elif points >= 200:
                assert all(abs(full[k] - widths[k]) <= 2 for k in full), (full, widths)
            else:
                assert widths["grid"] < full["grid"], widths
            results.append(dict(scale=scale, width=w, height=h, text=widths, headerSame=True))
    return results


def sample():
    rows = []
    for key, start, end, text in [
        ("a", 0, .8, "开场"), ("b", 1.1375, 1.8, "同一句"), ("c", 1.8, 2.2, "同一句"),
        ("d", 2.45, 2.9, "稍停"), ("e", 3.6, 4, "接上"), ("f", 4.1, 4.9, "收尾")
    ]:
        rows.append({"$id": key, "start": start, "end": end, "text": text})
    rows[1].update(unsure=True, words=[dict(start=.01, end=.15, text="同")])
    suggestions = [dict(cue=r["$id"], start=r["start"], end=r["end"], text=r["text"],
                        oldStart=r["start"], oldEnd=r["end"]) for r in rows]
    return dict(cues=rows, suggestions=suggestions, fill="word")


def shifted(before, after, ids, delta):
    assert after["suggestions"] == [r for r in before["suggestions"] if r["cue"] not in ids]
    assert dict(after, cues=before["cues"], suggestions=before["suggestions"]) == before
    assert len(before["cues"]) == len(after["cues"])
    for a, b in zip(before["cues"], after["cues"]):
        if a["$id"] not in ids:
            assert a == b
            continue
        assert a == dict(b, start=a["start"], end=a["end"])
        for field in ("start", "end"):
            assert math.isclose(b[field] - a[field], delta, rel_tol=0, abs_tol=1e-10), (field, a, b, delta)


def exercise(release, plugin, editor, work):
    sys.path.insert(0, str(release / "SDK"))
    from client import Client, ToolError, install_services

    home = work / "profile"
    host = release / "Cutrans 0.49.app/Contents/MacOS/cutrans-headless"
    shelf = release / "Plugins"
    env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/",
               CUTRANS_HOME=str(home), CUTRANS_PROVIDERS="{}")
    env.pop("CUTRANS_RUNTIME", None)
    install_services(host, home, shelf, env=env)

    def connect():
        c = Client(host, home=home, mode="isolated")
        c.env = env
        return c

    report = dict(host=sha256(host.read_bytes()).hexdigest(), desktopHost=sha256(host.with_name("cutrans").read_bytes()).hexdigest(),
                  gui=sha256((shelf / "ct.gui.cti").read_bytes()).hexdigest(),
                  subtitle=sha256(plugin.read_bytes()).hexdigest(), editor=sha256(editor.read_bytes()).hexdigest())
    with connect() as c:
        for path in (shelf / "ct.timeline.cti", shelf / "ct.media.cti", shelf / "ct.mlx.cti", shelf / "ct.speech.asr.cti", plugin, editor):
            assert c.call("install", path=str(path))["name"] == path.stem
        c.call("env.create", environment=LABEL)
        space = c.call("open", environment=LABEL)["space"]
        identifier = c.call("create", space=space, plugin="ct.subtitle", values=sample())["id"]

        def call(op, **args):
            return c.call(op, space=space, id=identifier, **args)

        def undo():
            c.call("undo", space=space)
            assert call("read")["value"] == original

        def settings(**fields):
            fields.setdefault("range", dict(first=0, span=6))
            return call("view", **ME, editor=EDITOR, settings=fields)["settings"]

        def view(observer=ME):
            return c.call("state", **observer, space=space)["view"]["settings"]

        def frame(observer=ME, theme="light", request=FRAME):
            return call("observe", **observer, editor=EDITOR, request=request, appearance=theme)

        def pixels():
            return sha256(b64decode(call("observe", request=FRAME)["image"])).hexdigest()

        def pointer(at, proposal=False, request=FRAME):
            seen = frame(request=request)
            axis = seen["view"]["range"]
            def send(phase, t, **options):
                x = request["width"] * (.125 + .84 * (t - axis["first"]) / axis["span"])
                y = request["height"] * (.915 if proposal else .81)
                return c.call("pointer", **ME, space=space, phase=phase,
                              observation=seen["observation"], x=x, y=y, **options)
            send("down", at)
            return send

        def edit(name, **args):
            call("action", name=name, args=args)
            return call("read")["value"]

        state = call("read")
        original = state["value"]
        report["projection"] = pixels()
        c.call("env.flush", space=space)
        disk = home / "Environments" / LABEL
        def stamp():
            return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in disk.rglob("*.cut")}
        initial = stamp()
        assert initial
        call("view", **PEER, editor=EDITOR, settings=dict(range=dict(first=0, span=6)))
        settings()
        baseline = frame(PEER)["image"]
        assert frame()["image"] == baseline
        settings(**GRID)
        assert frame()["image"] != baseline
        assert not view(PEER)["showBeats"] and frame(PEER)["image"] == baseline
        for click in (.9, 1.4, 1.8, 1.81):
            pointer(click)("up", click)
            assert call("read") == state, click
        assert view()["cue"] == "c"
        settings(**GRID, **RANGE)
        for theme in ("light", "dark"):
            image = b64decode(frame(theme=theme)["image"])
            (PROOF / f"cue-grid-{theme}.png").write_bytes(image)
        def handle(key, action, dx=0, request=FRAME, commit=True):
            seen = call("observe", **ME, editor=EDITOR, request=request, delivery={"encoding": "none"})
            target, = [r for r in seen["targets"] if r["key"] == key and r["action"] == action]
            x = target["x"] + target["w"] / 2
            y = target["y"] + target["h"] / 2
            scope = dict(ME, space=space, observation=seen["observation"])
            c.call("pointer", **scope, x=x, y=y, phase="down")
            x += request["width"] * .84 * dx / seen["view"]["range"]["span"]
            result = c.call("pointer", **scope, x=x, y=y, phase="drag")
            c.call("pointer", **scope, x=x, y=y, phase="up" if commit else "cancel")
            return result

        # Use reported handles, not a duplicated estimate of their hit boxes.
        all_targets = frame()["targets"]
        assert all_targets == frame(theme="dark")["targets"]
        assert len(all_targets) == 36
        assert next(r for r in all_targets if r["key"] == "/cues/@c")["label"] == "平移整段"
        request = dict(width=720, height=330, t=2.3, scale=2)
        settings(range=dict(first=1.5, span=2))
        clipped = {r["key"] for r in frame(request=request)["targets"]}
        assert "/cues/@b" in clipped and "/cues/@b/start" not in clipped and "/cues/@b/end" in clipped
        handle("/cues/@b", "move", request=request)
        assert view()["cue"] == "b"
        proposal_key = original["suggestions"][2]["$id"]
        handle(f"/suggestions/@{proposal_key}", "select")
        assert view()["cue"] == "c" and call("read") == state
        settings(**GRID, **RANGE)
        report["targetCount"] = len(all_targets)
        stroke = pointer(2.65)
        draft = stroke("drag", 2.88, includeValues=True)["values"]
        assert math.isclose(draft["cues"][1]["start"], 1.4375)
        assert call("read") == state
        stroke("cancel", 2.88)
        stroke = pointer(2.65)
        stroke("drag", 2.88)
        stroke("up", 2.65)
        c.call("env.flush", space=space)
        assert call("read") == state and view(PEER)["cue"] == ""
        assert pixels() == report["projection"] and stamp() == initial
        report["viewOnlyRevision"] = state["revision"]

        stroke = pointer(2.65)
        for x in (2.77, 2.8, 2.76, 2.88):
            stroke("drag", x)
        stroke("up", 2.88)
        snapped = call("read")
        assert snapped["revision"] == state["revision"] + 1
        shifted(original, snapped["value"], "bcd", .3)
        assert snapped["value"]["cues"][1]["end"] == snapped["value"]["cues"][2]["start"]
        report["snapped"] = [r["start"] for r in snapped["value"]["cues"]]
        assert [r["cue"] for r in snapped["value"]["suggestions"]] == ["a", "e", "f"]
        edit("accept")
        assert call("read")["value"] == dict(snapped["value"], suggestions=[])
        c.call("undo", space=space)
        assert call("read")["value"] == snapped["value"]
        undo()
        settings(**GRID, **RANGE, snapPoint="end")
        handle("/cues/@c", "move", .25)
        tail = call("read")["value"]
        shifted(original, tail, "bcd", .1)
        assert tail["cues"][3]["end"] == 3.0
        report["tailAligned"] = tail["cues"][3]["end"]
        undo()
        settings()
        handle(f"/suggestions/@{proposal_key}/end", "trim", .05)
        manually_edited = call("read")["value"]
        assert manually_edited["suggestions"][2]["end"] == 2.25
        handle("/cues/@d/start", "trim", .05)
        kept = call("read")["value"]
        assert kept["suggestions"] == [r for r in manually_edited["suggestions"] if r["cue"] != "d"]
        adopted = edit("accept")
        assert adopted["cues"][2]["end"] == 2.25 and adopted["cues"][3]["start"] == 2.50
        assert not adopted["suggestions"]
        report["preservedManualProposal"] = True
        c.call("undo", space=space)
        c.call("undo", space=space)
        undo()
        # A proposal may conflict with an already edited neighbour. Never
        # partially apply it, or erase the reviewer's remaining adjustments.
        handle(f"/suggestions/@{proposal_key}/end", "trim", .2)
        handle("/cues/@d/start", "trim", -.15)
        conflict = call("read")
        try:
            edit("accept")
        except ToolError as err:
            assert "重叠" in err.payload["message"], err.payload
        else:
            raise AssertionError("conflicting review crossed a manual cut")
        assert call("read") == conflict
        c.call("undo", space=space)
        undo()
        # Structural edits must not retire proposals belonging to other cues.
        for name, args, touched in (("split", dict(cue="b", at=1.6, offset=1), "b"),
                                     ("merge", dict(cue="b"), "bc")):
            changed = edit(name, **args)
            assert changed["suggestions"] == [r for r in original["suggestions"] if r["cue"] not in touched]
            undo()
        handle("/cues/@d/start", "trim", .05)
        stale = call("read")
        call("patch", revision=stale["revision"], patches=[dict(op="replace", path="/cues/@c/text", value="校订")])
        stale = call("read")
        try:
            edit("accept")
        except ToolError as err:
            assert "复核" in err.payload["message"], err.payload
        else:
            raise AssertionError("accepted stale review")
        assert call("read") == stale
        c.call("undo", space=space)
        undo()

        settings(showBeats=True)
        pointer(1.79)("up", 1.69)
        trimmed = call("read")["value"]["cues"]
        assert trimmed[1]["end"] == 1.7 and trimmed[2:] == original["cues"][2:]
        undo()
        settings(joinEdges=True, **GRID)
        pointer(1.81)("up", 1.68)
        trimmed = call("read")["value"]["cues"]
        assert trimmed[1]["end"] == trimmed[2]["start"] == 1.75
        assert [r["cue"] for r in call("read")["value"]["suggestions"]] == ["a","d","e","f"]
        undo()
        pointer(1.81, proposal=True)("up", 1.68)
        change = call("read")["value"]
        assert change["cues"] == original["cues"]
        assert change["suggestions"][1]["end"] == change["suggestions"][2]["start"] == 1.75
        undo()

        settings(**RANGE)
        pointer(1.45)("up", 5)
        shifted(original, call("read")["value"], "bcd", .7)
        undo()
        pointer(1.45)("up", .1)
        shifted(original, call("read")["value"], "bcd", -.3375)
        undo()
        settings(range=dict(first=3.5, span=2), snapBeats=True)
        pointer(4.5, request=dict(width=800, height=480, t=4.3, scale=2))("up", 4.83)
        shifted(original, call("read")["value"], "f", .4)
        undo()

        for name, args, ids, offset in [
            ("move", dict(cue="f", delta=-.1), "f", -.1),
            ("move", dict(**RANGE, delta=.7), "bcd", .7),
            ("align", dict(**RANGE, at=.8), "bcd", -.3375),
            ("alignBeat", dict(**RANGE, **METER, bar=1, beat=3.5), "bcd", .3),
            ("alignBeat", dict(**RANGE, **METER, bar=2, beat=3, snapPoint="end"), "bcd", .1),
            ("alignBeat", dict(**RANGE, bpm=137.88, bar=2, beat=1), "bcd", 4*60/137.88 - 1.1375),
        ]:
            shifted(original, edit(name, **args), ids, offset)
            undo()

        unchanged = call("read")
        edit("move", **RANGE, delta=0)
        edit("align", **RANGE, at=1.1375)
        failures = report["reject"] = []
        for name, args in [
            ("move", dict(cue="a", delta=-.001)),
            ("move", dict(cue="f", delta=360000)),
            ("move", dict(**RANGE, delta=.701)),
            ("move", dict(cue="b", delta=.001)),
            ("move", dict(cue="d", through="b", delta=.1)),
            ("align", dict(**RANGE, at=.799)),
            ("alignBeat", dict(**RANGE, **METER, bar=1, beat=4)),
            ("alignBeat", dict(cue="a", **METER, bar=1, beat=1)),
        ]:
            try:
                edit(name, **args)
            except ToolError as e:
                failures.append(e.payload["message"])
            else:
                raise AssertionError((name, args))
            assert call("read") == unchanged

        settings(**GRID, **RANGE)
        stroke = pointer(1.4)
        stroke("drag", 1.65)
        # A different editor swaps two equally named rows, retaining chronological slots.
        rows = original["cues"].copy()
        rows[1], rows[2] = (dict(rows[j], start=rows[i]["start"], end=rows[i]["end"])
                            for i, j in ((1, 2), (2, 1)))
        call("patch", revision=unchanged["revision"], patches=[dict(op="replace", path="/cues", value=rows)])
        try:
            stroke("up", 1.65)
        except ToolError as e:
            report["concurrentSwap"] = e.payload["err"]
        else:
            raise AssertionError("stale range applied after a reordering")
        assert call("read")["value"]["cues"] == rows
        undo()

        settings(**GRID, **RANGE)
        stroke = pointer(1.4)
        stroke("drag", 1.65)
        call("patch", revision=call("read")["revision"], patches=[
            dict(op="replace", path="/cues/@e/text", value="校订")])
        peer_change = call("read")["value"]
        stroke("up", 1.65)
        combined = call("read")["value"]
        shifted(peer_change, combined, "bcd", .3)
        assert combined["cues"][4]["text"] == "校订"
        report["unrelatedEditMerged"] = True
        c.call("undo", space=space)
        assert call("read")["value"] == peer_change
        undo()

        def replace_lines(cues):
            call("patch", revision=call("read")["revision"], patches=[
                dict(op="replace", path="/suggestions", value=[]),
                dict(op="replace", path="/cues", value=cues),
            ])
            return call("read")["value"]

        # Decimal addition alone can create a tiny gap that prevents a linked trim.
        replace_lines([{"$id": "m", "start": .4, "end": 1.2, "text": "前"},
                       {"$id": "n", "start": 1.3, "end": 1.6, "text": "后"}])
        pair = edit("move", cue="m", delta=.1)["cues"]
        assert pair[0]["end"] == pair[1]["start"] == 1.3
        settings(joinEdges=True)
        pointer(1.31)("up", 1.41)
        pair = call("read")["value"]["cues"]
        assert pair[0]["end"] == pair[1]["start"] and math.isclose(pair[0]["end"], 1.4)
        report["sharedCut"] = [pair[0]["end"], pair[1]["start"]]
        c.call("undo", space=space)
        c.call("undo", space=space)
        undo()

        # The full supported length must fit in a single gesture, including
        # a last cue outside the visible window.
        long = replace_lines([{"$id": f"k{i}", "text": "重复", "start": .5 + .25*i, "end": .75 + .25*i}
                              for i in range(2048)])
        settings(cue="k0", through="k2047")
        stroke = pointer(.6)
        stroke("drag", .7)
        stroke("up", .8)
        after = call("read")["value"]
        shifted(long, after, {row["$id"] for row in long["cues"]}, .2)
        report["maxRows"] = len(after["cues"])
        c.call("undo", space=space)
        undo()
        saved = c.call("env.flush", space=space)["savedRevision"]
        assert saved == call("read")["revision"]

    with connect() as c:
        space = c.call("open", environment=LABEL)["space"]
        assert call("read")["value"] == original and pixels() == report["projection"]
        assert call("read")["revision"] == saved
        report["reopen"] = saved

    setup = (f"resize:1280x800;id:composition/{identifier};id:tab/stage;id:canvas/{EDITOR};"
             "id:view/field/showBeats;id:view/field/snapBeats;"
             "id:view/field/cue;id:view/option/cue/b;id:view/field/through;id:view/option/through/d;live:0.3")

    def desktop(theme, extra=""):
        wide = work / "wide.json"
        targets = work / "targets.json"
        screenshot = PROOF / f"cue-grid-gui-{theme}.png"
        # Toolbar settings collapse at this width. Read those while visible,
        # then obtain the actual stage and send every pointer after the resize.
        steps = [setup, f"targets:{wide}", "resize:720x570", "live:0.3", f"targets:{targets}",
                 extra, "move:-5,-5", "live:0.3"]
        command = [host.with_name("cutrans"), "--studio", "--silent", "--environment", LABEL,
                   f"--nanoui-{theme}", f"--nanoui-snapshot={screenshot}",
                   "--nanoui-script=" + ";".join(filter(None, steps))]
        p = subprocess.run(command, env=env, capture_output=True, text=True, timeout=45)
        assert p.returncode == 0, (p.stdout[-500:], p.stderr[-1000:])
        status = json.loads(p.stdout)
        assert not status["layoutIssue"] and status["id"] == identifier
        controls = {item["id"]: item for item in json.loads(wide.read_bytes())}
        assert all(controls["view/field/" + k]["selected"] for k in ("showBeats", "snapBeats"))
        items = {item["id"]: item for item in json.loads(targets.read_bytes())}
        stage = surface(items, "image/stage")
        assert stage["label"] == EDITOR and stage["pixels"]["w"] < surface(controls, "image/stage")["pixels"]["w"]
        png = screenshot.read_bytes()
        assert struct.unpack_from(">II", png, 16) == tuple(round(k * stage["deviceScale"]) for k in (720, 570))
        return stage, status["revision"], (status["rulerFirst"], status["rulerSpan"]), status_widths(png, stage["pixels"])

    stage, before, axis, light = desktop("light")
    assert before == saved
    first, span = axis
    pixels_box = stage["pixels"]
    scale = stage["deviceScale"]
    w, h = pixels_box["w"], pixels_box["h"]
    with connect() as c:
        space = c.call("open", environment=LABEL)["space"]
        settings(**RANGE, showBeats=True, snapBeats=True, range=dict(first=first, span=span))
        request = dict(width=w, height=h, scale=scale, t=0)
        narrow = frame(request=request)
        plot = narrow["plot"]
        for field in ("x", "y", "w", "h"):
            offset = pixels_box[field] if field in ("x", "y") else 0
            assert abs((offset + plot[field]) / scale - stage["plot"][field]) < .01
        grip, = [r for r in narrow["targets"] if r["key"] == "/cues/@d" and r["action"] == "move"]
        assert grip["label"] == "平移整段"
        x, y = grip["x"] + grip["w"] / 2, grip["y"] + grip["h"] / 2
        src = point(stage, x / w, y / h)
        dest = point(stage, (x + .33 * plot["w"] / span) / w, y / h)
        # A wider frame at the same font size leaves ample room for both
        # complete labels. A partial final digit or omitted unit shortens one.
        ref_w = round(500 * scale)
        reference = frame(request=dict(request, width=ref_w))
        widths = status_widths(b64decode(reference["image"]), dict(x=0, y=0, w=ref_w, h=h))
    second, after, repeated, dark = desktop("dark", f"down:{src};move:{dest};up")
    assert repeated == axis
    assert stage["pixels"] == second["pixels"] and stage["plot"] == second["plot"] and after == before + 1
    for seen in (light, dark):
        assert all(abs(seen[k] - widths[k]) <= 2 for k in widths), (seen, widths)
    with connect() as c:
        space = c.call("open", environment=LABEL)["space"]
        moved = call("read")
        assert moved["revision"] == after
        shifted(original, moved["value"], "bcd", 1.5 - 1.1375)
        report["desktop"] = dict(before=before, reopened=after, first=moved["value"]["cues"][1]["start"],
                                 stage=pixels_box, scale=scale, down=src, drag=dest,
                                 widths=dict(reference=widths, light=light, dark=dark))
    with connect() as c:
        report["headers"] = check_headers(c)
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--release", type=Path, required=True)
    parser.add_argument("--plugin", type=Path, help="Independent ct.subtitle.cti, defaults to the release archive")
    parser.add_argument("--editor", type=Path, help="Independent ct.subtitle.editor.cti")
    args = parser.parse_args()
    release = args.release.resolve()
    plugin = args.plugin.resolve() if args.plugin else release / "Plugins/ct.subtitle.cti"
    editor = args.editor.resolve() if args.editor else release / "Plugins/ct.subtitle.editor.cti"
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        result = exercise(release, plugin, editor, Path(tmp))
    dest = PROOF / "cue-grid.json"
    dest.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(dest)


if __name__ == "__main__":
    main()
