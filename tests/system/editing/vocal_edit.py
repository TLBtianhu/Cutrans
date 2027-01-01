"""Exercise ct.singing from two real MCP connections, then reopen in a fresh process.

python3 -B tests/system/editing/vocal_edit.py --release <signed-release> --gui
Use --packages for a standalone author's replacement CTIs, and --sdk for a separate SDK.
"""
import argparse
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
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

EDITOR = "ct.singing.editor/main"
ENVIRONMENT = "发音复核"
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"])
PACKAGES = ("ct.timeline", "ct.media", "ct.listen", "ct.singing.voice", "ct.score.sheet", "ct.singing", "ct.singing.editor")


def digest(blob):
    return sha256(blob).hexdigest()


def note(key, beat, lyric, pitch=60, **extra):
    return {"$id": key, "beat": beat, "pitch": pitch, "lyric": lyric, **extra}


def by_key(values):
    return {r["$id"]: r for r in values["notes"]}


@contextmanager
def runtime(host, env, work):
    proc = subprocess.Popen([host, "serve"], cwd=work, env=env, text=True,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        proc.stdin.write('{"op":"service.list","args":{}}\n')
        proc.stdin.flush()
        assert "providers" in json.loads(proc.stdout.readline())
        yield
    finally:
        proc.stdin.close()
        proc.stdout.close()
        assert proc.wait(timeout=20) == 0


def desktop_test(exe, env, work, connect, song, final):
    """Measure an actual embedded frame before replaying a click at its lyric."""
    front = "/notes/@front/lyric"
    initial = work / "initial.json"
    ready = work / "ready.json"
    before = work / "before-click.json"
    picked = work / "picked.json"
    typed = work / "typed.json"
    rejected = work / "rejected.json"
    narrow = work / "narrow.json"
    choices = work / "choices.json"
    surface = f"surface/{song}/{song}/{EDITOR}/root.2"

    def command(steps, image):
        return [exe, "--studio", "--silent", "--environment", ENVIRONMENT, "--id", str(song),
                "--nanoui-script=" + ";".join(["resize:1280x960", "live:0.25", *steps]),
                "--nanoui-snapshot=" + str(image)]

    def target(path, key):
        return next(t for t in json.loads(path.read_bytes()) if t["id"] == key and t["available"])

    def wait(p, path):
        deadline = time.monotonic() + 30
        while not path.exists() or not path.stat().st_size:
            assert time.monotonic() < deadline and p.poll() is None, path
            time.sleep(.015)

    measure = [f"targets:{ready}", "live:1.5", "id:tab/inspector", "live:0.6", f"targets:{initial}", "live:1.5",
               "id:action/lyrics", "id:argument/lyrics/field/note", "live:0.2",
               f"targets:{choices}", f"snap:{PROOF}/vocal-options.png"]
    with subprocess.Popen(command(measure, work / "first.png"), env=env, cwd=work, stdout=subprocess.PIPE) as p:
        try:
            wait(p, ready)
            with connect() as a:
                space = a.call("open", environment=ENVIRONMENT)["space"]
                a.call("frame.watch", space=space, enabled=True)
                wait(p, initial)
                surface_row = target(initial, surface)
                frames = a.call("frame.list", space=space)["frames"]
                shown = next(f for f in frames if f["desktop"] and f.get("surface") == surface and f["id"] == song)
                assert shown["revision"] == final["revision"]
                snap = a.call("frame.get", space=space, frame=shown["frame"], delivery={"encoding": "none"})
                grip = next(t for t in snap["targets"] if t["key"] == front and t["action"] == "select")
                assert grip["value"] == "い"
                a.call("frame.watch", space=space, enabled=False)
            stdout, _ = p.communicate(timeout=12)
            assert p.returncode == 0 and json.loads(stdout)["revision"] == final["revision"]
        finally:
            if p.poll() is None:
                p.terminate()
                p.wait(timeout=10)
    matching = [target(choices, "argument/lyrics/option/note/" + key)["label"] for key in ("under", "front")]
    assert all("い" in name and key in name for name, key in zip(matching, ("under", "front"))), matching
    pixels = surface_row["pixels"]
    x = pixels["x"] + pixels["w"] * (grip["x"] + .5 * grip["w"]) / snap["sourceWidth"]
    y = pixels["y"] + pixels["h"] * (grip["y"] + .5 * grip["h"]) / snap["sourceHeight"]

    def inside(rect):
        return rect["x"] <= x < rect["x"] + rect["w"] and rect["y"] <= y < rect["y"] + rect["h"]

    assert inside(surface_row["visiblePixels"]) and not any(map(inside, surface_row["occludedPixels"]))
    x, y = x / surface_row["deviceScale"], y / surface_row["deviceScale"]
    batch = ["id:action/lyrics", "id:argument/lyrics/field/note", "id:argument/lyrics/option/note/front",
             "id:argument/lyrics/field/end", "id:argument/lyrics/option/end/middle",
             "id:argument/lyrics/field/skipRests", "id:argument/lyrics/field/lines",
             "id:argument/lyrics/field/text", "type:て", "key:enter", "id:submit/lyrics",
             "live:0.1", f"targets:{rejected}", f"snap:{PROOF}/vocal-rejected.png",
             "id:argument/lyrics/field/text", "chord:cmd+a",
             "type:て\nし", "key:enter", "id:submit/lyrics", "live:0.3"]
    steps = ["id:tab/inspector", "live:0.6", f"targets:{before}", f"at:{x},{y}", "live:0.25",
             f"targets:{picked}", f"snap:{PROOF}/vocal-pick.png", "id:field" + front, "chord:cmd+a",
             "type:き", "key:enter", "live:0.15", f"targets:{typed}", *batch,
             "resize:787x589", "live:0.3", f"targets:{narrow}"]
    result = subprocess.run(command(steps, PROOF / "vocal-desktop.png"), cwd=work, env=env,
                            capture_output=True, timeout=35)
    assert target(before, surface)["pixels"] == pixels
    assert result.returncode == 0, result.stderr[-1000:]
    active = target(picked, "row/notes/@front")
    assert active["selected"] and active["pixels"] == active["visiblePixels"], active
    assert target(picked, "field" + front)["value"] == "い"
    assert target(picked, "field/notes/@front/alias")["value"] == "take-1"
    assert target(typed, "field" + front)["value"] == "き"
    assert target(rejected, "argument/lyrics/field/text")["value"].strip() == "て"
    problem = next(t for t in json.loads(rejected.read_bytes()) if t["id"] == "inspector/problem")
    assert problem["label"], problem
    lyric = target(narrow, "field" + front)
    alias = target(narrow, "field/notes/@front/alias")
    assert lyric["value"] == "て" and alias["value"] != "take-1"
    assert all(t["pixels"] == t["visiblePixels"] for t in (lyric, alias)), (lyric, alias)
    window = json.loads(result.stdout)
    assert not window["message"] and window["revision"] == final["revision"] + 2, window
    with connect("isolated") as c:
        space = c.call("open", environment=ENVIRONMENT)["space"]
        opened = c.call("read", space=space, id=song)
        rows = by_key(final["value"])
        assert by_key(opened["value"]) == dict(rows, front=dict(rows["front"], lyric="て", alias=""))
        assert opened["revision"] == window["revision"]
    return dict(surface=surface, target=grip, point=[x, y], revision=window["revision"], choices=matching,
                selected=active["id"], visible=active["visiblePixels"], row=active["pixels"],
                narrowFields=[lyric["pixels"], alias["pixels"]], mismatch=problem["label"])


def exercise(options, work):
    root = options.release
    folder = root / "Plugins"
    host = (options.bin or root / "Cutrans 0.49.app/Contents/MacOS") / "cutrans-headless"
    sys.path.insert(0, str(options.sdk or root / "SDK"))
    from client import Client, ToolError, install_services
    from packages.music import recording  # Synthetic single-phoneme signal, no prerecorded material.
    home = work / "profile"
    library = options.runtime or root / "Runtime"
    if library.is_dir():
        library /= "libcutrans-llvm.dylib"
    env = dict(os.environ, CUTRANS_HOME=str(home), CUTRANS_RUNTIME=str(library),
               HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/")
    install_services(host, home, folder, env=env)

    def connect(mode="attach"):
        c = Client(host, home=home, mode=mode)
        c.env = env
        return c

    report = dict(packages={}, rejected=[], checks=[], host=digest(host.read_bytes()))
    with runtime(host, env, work), connect() as a, connect() as b:
        for name in PACKAGES:
            archive = (options.packages or folder) / (name + ".cti")
            a.call("install", path=str(archive))
            report["packages"][name] = digest(archive.read_bytes())
        a.call("env.create", environment=ENVIRONMENT)
        space = a.call("open", environment=ENVIRONMENT)["space"]

        def create(values, plugin="ct.singing"):
            return a.call("create", space=space, plugin=plugin, values=values)["id"]

        # The two identical labels at beat 2 deliberately appear in reverse
        # pitch order. The long first note is cut at beat 2, across a tempo change.
        song = create(dict(bpm=120, tempos=[dict(beat=1, bpm=60)], notes=[
            note("tail", 6, "え", alias="end"),
            note("under", 2, "い", 64, alias="hidden"),
            note("head", 0, "あ", duration=3, alias="fixed", bend=[{"$id": "mid", "at": .5, "cents": 100.25}]),
            note("blank", 3, "", 62),
            note("rest", 4, "R", 63),
            note("front", 2, "い", 60, alias="take-1"),
            note("middle", 5, "い", 62, alias="take-2", level=.4),
            note("after", 7, "休", 61),
        ]))
        item = dict(space=space, id=song)
        alice = dict(space=space, observer="alice", viewId="roll")
        bob = dict(space=space, observer="bob", viewId="roll")
        for client, scope in ((a, alice), (b, bob)):
            client.call("view.create", **scope, id=song)
        layout = dict(range=dict(first=0, span=7.5), lowPitch=54, rows=22)
        a.call("view", **alice, editor=EDITOR, id=song, settings=dict(layout, tool="erase", note="head"))
        b.call("view", **bob, editor=EDITOR, id=song, settings=dict(layout, note="under"))

        def read():
            return a.call("read", **item)

        def values():
            return read()["value"]

        def patch(key, field, value, revision, client=a):
            return client.call("patch", **item, revision=revision,
                               patches=[dict(op="replace", path=f"/notes/@{key}/{field}", value=value)])

        def action(revision=None, **args):
            return a.call("action", **item, name="lyrics", args=args,
                          revision=read()["revision"] if revision is None else revision)

        def rejected(part, call, *args, **kwargs):
            before = read()
            try:
                call(*args, **kwargs)
            except ToolError as exc:
                assert part in str(exc), (part, exc)
                report["rejected"].append(str(exc))
            else:
                raise AssertionError(f"expected {part!r} for {kwargs}")
            assert read() == before, "rejection changed the score or revision"

        def view(tool, key="head"):
            a.call("view", **alice, editor=EDITOR, id=song, settings=dict(layout, tool=tool, note=key))

        def selected(client=a, scope=alice):
            return client.call("state", **scope)["view"]["settings"]["note"]

        def observe(scale=1, theme="light", width=840, at=.25):
            request = dict(width=int(width*scale), height=int(482*scale), scale=scale, t=at)
            return a.call("observe", **alice, id=song, editor=EDITOR, appearance=theme, request=request)

        def pointer(shot, phase, x, y):
            return a.call("pointer", **alice, observation=shot["observation"], phase=phase, x=x, y=y)

        def stroke(shot, start, end=None, cancel=False):
            pointer(shot, "down", *start)
            if end:
                pointer(shot, "drag", *end)
            if cancel:
                return a.call("pointer", **alice, observation=shot["observation"], phase="cancel")
            return pointer(shot, "up", *(end or start))

        def targets(shot):
            return {t["key"].split("@")[1].split("/")[0]: t for t in shot["targets"] if t["action"] == "select"}

        def center(rect):
            return (rect["x"] + .5 * rect["w"], rect["y"] + .5 * rect["h"])

        before = read()
        a.call("env.flush", space=space)
        cut = home / "Environments" / ENVIRONMENT / "Compositions"
        saved = {f.name: f.read_bytes() for f in cut.glob("*.cut")}
        assert saved
        shot = observe()
        cells = targets(shot)
        assert set(cells) == set(by_key(values())) - {"under"}
        assert cells["head"]["x"] == 40 and cells["head"]["w"] == 200
        assert cells["front"]["x"] == 240 and cells["front"]["w"] == 100
        assert cells["front"]["key"] == "/notes/@front/lyric"
        assert cells["front"]["value"] == cells["middle"]["value"] == "い"
        stroke(shot, center(cells["front"]), center(cells["tail"]), cancel=True)
        assert selected() == "head"
        # Erase and bend tools cannot turn a lyric click into a score edit.
        shot = observe()
        stroke(shot, (240, 31), (420, 384))
        assert selected() == "front" and selected(b, bob) == "under"
        for scale, theme, width in ((1, "light", 840), (1.5, "dark", 320)):
            shot = observe(scale=scale, theme=theme, width=width, at=3.75)
            (PROOF / f"vocal-{theme}.png").write_bytes(base64.b64decode(shot["image"]))
            rect = targets(shot)["middle"]
            assert abs(rect["x"] - (40 + (width - 40)*5/8)*scale) < 1e-6
            stroke(shot, center(rect))
            assert selected() == "middle" and selected(b, bob) == "under"
        # Identical lyrics at different positions and a covered note must
        # remain distinguishable in the header, even outside the note's row.
        headers = {}
        for key in ("front", "middle", "under"):
            view("move", key)
            shot = observe(width=320)
            assert shot["view"]["note"] == key
            crop = dict(x=0, y=0, width=320, height=20)
            header = a.call("frame.get", space=space, frame=shot["frame"], delivery=dict(encoding="rgba", crop=crop))
            headers[key] = digest(base64.b64decode(header["rgba"]))
            if key == "under":
                assert key not in targets(shot)
                (PROOF / "vocal-covered.png").write_bytes(base64.b64decode(shot["image"]))
        assert len(set(headers.values())) == len(headers)
        report["selectionHeaders"] = headers
        view("bend", "front")
        shot = observe()
        stroke(shot, center(targets(shot)["blank"]))
        assert selected() == "blank"
        a.call("env.flush", space=space)
        assert read() == before and saved == {f.name: f.read_bytes() for f in cut.glob("*.cut")}
        report["checks"].append("歌词格裁切、同拍、重名、空音、两位观察者、深浅主题和取消")

        # A keyed operation based on the old read must follow the intended row
        # even when another editor swaps the two simultaneous notes.
        old = read()
        b.call("write", **item, revision=old["revision"], values=dict(old["value"], notes=old["value"]["notes"][::-1]))
        assert selected() == "blank" and selected(b, bob) == "under"
        shot = observe()
        assert "front" not in targets(shot) and "under" in targets(shot)
        stroke(shot, center(targets(shot)["under"]))
        assert selected() == "under"
        rejected("StaleRevision", action, revision=old["revision"], note="head", end="front", text="かお")
        action(note="front", end="front", text="き")
        assert by_key(values())["front"]["lyric"] == "き"
        assert by_key(values())["under"] == by_key(old["value"])["under"]
        a.call("undo", space=space)
        patch("front", "lyric", "か", old["revision"])
        assert by_key(values())["front"]["lyric"] == "か"
        assert by_key(values())["under"] == by_key(old["value"])["under"]
        rejected("Conflict", patch, "front", "lyric", "き", old["revision"], b)
        a.call("undo", space=space)
        a.call("undo", space=space)
        assert values() == before["value"]
        report["checks"].append("旧修订按键修改、同字段冲突、同拍换序和撤销")

        rejected("结束音符", action, note="tail", end="front", text="き")
        rejected("覆盖", action, note="under", text="き")
        rejected("跳过", action, note="rest", end="tail", skipRests=True, text="き")
        rejected("跳过", action, note="head", end="blank", skipRests=True, text="き")
        rejected("歌词", action, note="head", end="front", text="き")
        rejected("歌词", action, note="head", end="front", text="きくけ")
        rejected("9 个字", action, text="あ" * 9)
        rejected("延长号", action, note="middle", text="、ーき")
        rejected("歌词", action, note="tail", text="")
        rejected("歌词", action, note="head", end="front", lines=True, text="a\n\nb\n")
        rejected("DanglingLocal", action, note="absent", text="え")
        initial = values()
        action(note="under", end="under", lines=True, text="a い")
        wanted = by_key(initial)
        assert by_key(values()) == dict(wanted, under=dict(wanted["under"], lyric="a い", alias=""))
        a.call("undo", space=space)
        action(note="front", end="tail", lines=True, text="きゃ\r\n_\r\n\r\nい\nし\n")
        assert by_key(values()) == dict(wanted, front=dict(wanted["front"], lyric="きゃ", alias=""),
                                        rest=dict(wanted["rest"], lyric="", alias=""),
                                        tail=dict(wanted["tail"], lyric="し", alias=""))
        a.call("undo", space=space)
        assert values() == initial
        action(note="front", end="tail", skipRests=True, lines=True, text="か\n_\n\n")
        assert by_key(values()) == dict(wanted, front=dict(wanted["front"], lyric="か", alias=""),
                                        tail=dict(wanted["tail"], lyric="", alias=""))
        a.call("undo", space=space)
        action(note="front", end="middle", skipRests=True, text="きゃー")
        assert by_key(values()) == dict(wanted, front=dict(wanted["front"], lyric="きゃ", alias=""),
                                        middle=dict(wanted["middle"], lyric="あ", alias=""))
        a.call("undo", space=space)
        snapshot = read()
        action(note="middle", end="middle", text="い")
        action(note="front", end="tail", skipRests=True, lines=True, text="_\n_\n_")
        assert snapshot == read()
        action(text="っし")
        assert by_key(values()) == dict(wanted, head=dict(wanted["head"], lyric="R", alias=""),
                                        front=dict(wanted["front"], lyric="し", alias=""))
        a.call("undo", space=space)
        report["checks"].append("整段校验、逐行粘贴、假名拆分、保留指定录音与逐项跳过")

        # A bend halfway through the *sounding* 1.5 s lies at beat 1.25.
        # The written note is three beats long. Its latter part is covered.
        view("bend")
        xy = (40 + 125, 42 + (75.5 - 61.0025)*20)
        grab = (xy[0] + 4, xy[1] + 3)
        snapshot = read()
        stroke(observe(), grab)
        assert read() == snapshot
        end = (grab[0] + 37.5, grab[1] + 20)
        stroke(observe(), grab, end, cancel=True)
        assert read() == snapshot
        stroke(observe(), grab, end)
        assert by_key(values())["head"]["bend"] == [{"$id": "mid", "at": .75, "cents": 0}]
        a.call("undo", space=space)
        assert values() == initial
        stroke(observe(), (90, 42 + (75.5-62)*20), (90, 42 + (75.5-63)*20))
        added, mid = by_key(values())["head"]["bend"]
        assert added["$id"] and added["at"] == .167 and added["cents"] == 300
        assert mid == wanted["head"]["bend"][0]
        a.call("undo", space=space)
        assert values() == initial
        report["checks"].append("截短、跨变速弯音、点击不量化、保留抓取偏移和新点身份")

        view("move", "tail")
        stroke(observe(), (240, 352))
        assert selected() == "front" and values() == initial
        # A visually identical covered row can be brought to the front
        # explicitly. Moving its body must not change the live lyric.
        patch("under", "pitch", 60, read()["revision"])
        view("move", "under")
        shot = observe()
        assert "under" not in targets(shot) and "front" in targets(shot)
        stroke(shot, (260, 352), (260, 332))
        assert by_key(values()) == dict(wanted, under=dict(wanted["under"], pitch=61))
        a.call("undo", space=space)
        a.call("undo", space=space)
        assert values() == initial
        # Put an adjacent note onto a free beat, move it, then undo all edits.
        view("move")
        stroke(observe(), (470, 152))
        new = selected()
        assert new and by_key(values())[new]["beat"] == 4.25
        stroke(observe(), (480, 152), (530, 172))
        moved = by_key(values())[new]
        assert moved["beat"] == 4.75 and moved["pitch"] == 69
        stroke(observe(), (612, 172), (662, 172))
        stretched = by_key(values())[new]
        assert stretched["beat"] == 4.75 and stretched["duration"] == 1.5
        view("erase", new)
        stroke(observe(), (530, 172))
        assert new not in by_key(values()) and values() == initial
        for _ in range(4):
            a.call("undo", space=space)
        assert values() == initial
        report["checks"].append("合法的写音、移动、右缘拉长和擦除")

        # During a drag, a peer updates an unrelated field. The dragged note
        # keeps its key. Reordering touched positions can invalidate a hit.
        view("move", "front")
        shot = observe()
        pointer(shot, "down", 590, 312)
        pointer(shot, "drag", 640, 312)
        patch("tail", "level", .7, read()["revision"], b)
        pointer(shot, "up", 640, 312)
        assert by_key(values()) == dict(wanted, middle=dict(wanted["middle"], beat=5.5),
                                        tail=dict(wanted["tail"], level=.7))
        a.call("undo", space=space)
        a.call("undo", space=space)
        assert values() == initial
        assert selected() == "middle"
        shot = observe()
        pointer(shot, "down", 590, 312)
        pointer(shot, "drag", 640, 312)
        reversed_notes = initial["notes"][::-1]
        b.call("write", **item, revision=read()["revision"], values=dict(initial, notes=reversed_notes))
        pointer(shot, "up", 640, 312)
        report["dragReorder"] = "merged"
        assert by_key(values()) == dict(wanted, middle=dict(wanted["middle"], beat=5.5))
        assert [n["$id"] for n in values()["notes"]] == [n["$id"] for n in reversed_notes]
        a.call("undo", space=space)
        a.call("undo", space=space)
        assert values() == initial
        view("move", "tail")
        shot = observe()
        pointer(shot, "down", 290, 352)
        b.call("write", **item, revision=read()["revision"], values=dict(initial, notes=reversed_notes))
        rejected("StaleInput", pointer, shot, "up", 340, 352)
        assert values() == dict(initial, notes=reversed_notes)
        assert selected() == "tail"
        a.call("undo", space=space)
        report["checks"].append("拖动期间另一连接改动旁音及重排，核对每行身份、改动和顺序")

        def score(bpm=120, tempos=(), **fields):
            return create(dict(bpm=bpm, tempos=list(tempos), notes=[dict(beat=0, **fields)]), "ct.score.sheet")

        def take(source):
            a.call("action", **item, name="fromScore", args=dict(source=source))

        rejected("初始速度", take, score(bpm=410))
        rejected("变速点", take, score(tempos=[dict(beat=2, bpm=10)]))
        rejected("MIDI", take, score(pitch=22))
        rejected("时值", take, score(duration=.0001))
        take(score(bpm=20, tempos=[dict(beat=2, bpm=400)], pitch=95, duration=.01))
        assert values()["bpm"] == 20 and values()["tempos"][0]["bpm"] == 400
        a.call("undo", space=space)
        assert values() == initial
        report["checks"].append("导入谱面的速度、时值和音高边界")

        # Sorting by effective onset must not change the list itself. Include
        # a repeated explicit skip and a different sentinel on every input row.
        total = 4096
        raw = [note(f"k{i}", i, "え", alias=str(i)) for i in reversed(range(total))]
        long_item = dict(space=space, id=create(dict(notes=raw)))
        prior = a.call("read", **long_item)
        text = "\n".join("_" if i % 7 == 0 else f"音{i}" for i in range(total))
        started = time.monotonic()
        a.call("action", **long_item, revision=prior["revision"], name="lyrics",
               args=dict(note="k0", end=f"k{total-1}", lines=True, text=text))
        report["longPaste"] = dict(notes=total, seconds=time.monotonic() - started)
        result = a.call("read", **long_item)
        assert result["revision"] == prior["revision"] + 1
        expected = [dict(row, lyric=f"音{i}", alias="") if i % 7 else row
                    for row, i in zip(prior["value"]["notes"], reversed(range(total)))]
        assert result["value"] == dict(prior["value"], notes=expected)
        a.call("undo", space=space)
        assert a.call("read", **long_item)["value"] == prior["value"]
        report["checks"].append("倒序长谱逐格核对 4096 行及跳过项，整段一步撤销")

        # Use one isolated synthetic vowel at a constant pitch. Switch its bank,
        # sample real PCM, and ensure selecting a lyric does not change audio.
        probe = create(dict(notes=[note("voice", 0, "あ"), note("pause", 1, "R", 62)]))
        sound_item = dict(space=space, id=probe)

        def sample():
            r = a.call("observe", **sound_item, request=dict(t=.125, rate=48000, frames=2560))
            data = base64.b64decode(r["audio"])
            pcm = data[data.index(b"data") + 8:]
            assert any(pcm)
            return digest(pcm)

        banks, samples = [], []
        for vowel in ("a", "i"):
            zpath = work / (vowel + ".zip")
            with zipfile.ZipFile(zpath, "w") as z:
                z.writestr("voice.wav", recording(vowel, vowel))
                z.writestr("oto.ini", "voice.wav=あ,100,140,-950,80,30".encode("cp932"))
            file = a.call("asset.import", space=space, path=str(zpath))["id"]
            job = a.call("job.start", **sound_item, name="importBank", args={"file": file})["job"]
            deadline = time.monotonic() + 20
            while (status := a.call("job.status", space=space, job=job))["status"] in ("queued", "running"):
                assert time.monotonic() < deadline
                time.sleep(.01)
            assert status["status"] == "ready", status
            a.call("job.commit", space=space, job=job)
            banks.append(a.call("read", **sound_item)["value"]["bank"])
            samples.append(sample())
            query = dict(sound_item, editor=EDITOR, request=dict(width=440, height=260, t=.125))
            s = a.call("observe", **query)
            if len(banks) > 1:
                assert s["view"]["note"] == "pause"
            x, y = center(targets(s)["pause"])
            for phase in ("down", "up"):
                a.call("pointer", space=space, observation=s["observation"], phase=phase, x=x, y=y)
            selected_rest = a.call("observe", **query)
            assert selected_rest["view"]["note"] == "pause"
            if len(banks) == 1:
                assert selected_rest["image"] != s["image"]
                (PROOF / "vocal-playmark.png").write_bytes(base64.b64decode(selected_rest["image"]))
                a.call("view", **sound_item, editor=EDITOR, settings={"note": "voice"})
                a.call("patch", **sound_item, revision=a.call("read", **sound_item)["revision"],
                       patches=[dict(op="replace", path="/notes/@voice/alias", value="missing")])
                invalid = a.call("observe", **sound_item, editor=EDITOR, request=dict(width=168, height=260, t=.125))
                cell = targets(invalid)["voice"]
                assert "缺少指定录音" in cell["label"] and cell["value"] == "あ"
                (PROOF / "vocal-missing.png").write_bytes(base64.b64decode(invalid["image"]))
                a.call("undo", space=space)
                restored = a.call("observe", **sound_item, editor=EDITOR, request=dict(width=168, height=260, t=.125))
                assert targets(restored)["voice"] == dict(cell, label="歌词")
                a.call("view", **sound_item, editor=EDITOR, settings={"note": "pause"})
            assert sample() == samples[-1]
            assert a.call("read", **sound_item)["value"]["notes"][0]["$id"] == "voice"
        assert samples[0] != samples[1] and banks[0] != banks[1]
        a.call("undo", space=space)
        assert sample() == samples[0]
        a.call("redo", space=space)
        assert sample() == samples[1]
        report["audio"] = dict(samples=samples, frames=2560, rate=48000)
        report["checks"].append("两个合成单元音声库更换、歌词选择不改声音、撤销和重做")
        view("move", "middle")
        action(note="middle", end="tail", lines=True, text="し\nて")
        final = read()
        assert selected() == "middle"
        a.call("env.flush", space=space)
    with connect("isolated") as a:
        space = a.call("open", environment=ENVIRONMENT)["space"]
        assert a.call("read", space=space, id=song) == final
        sound_item = dict(space=space, id=probe)
        assert sample() == samples[1]
        assert not a.call("view.list", space=space)["views"]
        report["checks"].append("新进程重开，修订、稳定键、全部字段和采样一致，视图未写入")
        report["revision"] = final["revision"]
    if options.gui:
        report["nanoUI"] = desktop_test(host.with_name("cutrans"), env, work, connect, song, final)
        report["checks"].append("NanoUI 同一歌词格选中、改字、跨休止填词与 MCP 重开")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for name in ("release", "sdk", "runtime", "packages", "bin"):
        parser.add_argument("--" + name, type=lambda p: Path(p).resolve(), required=name == "release")
    parser.add_argument("--gui", action="store_true", help="用签名应用离屏窗口验证卷帘、检查器和动作")
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        result = exercise(parser.parse_args(), Path(tmp))
    proof = PROOF / "vocal-edit.json"
    proof.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print("歌声独立编辑通过", proof)
