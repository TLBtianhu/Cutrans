"""Check editor focus against the registered selection, NanoUI and a second MCP connection.

Run under dev_task.py run. Defaults to the current release. Use --release for
another frozen directory, --desktop and --plugins for a trial with that SDK.
"""
import argparse
import base64
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import disk
from desktop.geometry import point, surface

ENV = "共享选择"
EDITOR = "ct.tracks.editor/main"
REQUEST = dict(width=640, height=320, scale=1, t=.1, frames=128, rate=48000)
# The track editor's header is 64 px at 1x, each row is 56 px.
SECOND = dict(x=48, y=64 + 56 + 28)


def prepare(c, plugins, installed):
    index = json.loads((plugins / "index.json").read_bytes())

    def install(name):
        if name in installed:
            return
        for dep in index[name]["requires"]:
            install(dep)
        file = plugins / (name + ".cti")
        assert sha256(file.read_bytes()).hexdigest() == index[name]["sha256"], file
        assert c.call("install", path=str(file))["name"] == name
        installed.add(name)

    for name in ("ct.tracks.editor", "ct.score", "ct.score.sheet.editor", "ct.rig.editor",
                 "ct.canvas.editor", "ct.singing.editor"):
        install(name)
    c.call("env.create", environment=ENV)
    space = c.call("open", environment=ENV)["space"]

    def make(plugin, **values):
        return c.call("create", space=space, plugin=plugin, values=values)["id"]

    # Reuse the same keys and labels across distinct arrays and targets.
    rows = [{"$id": key, "name": "同名"} for key in ("a", "b")]
    notes = [{"$id": key, "beat": i, "pitch": 60, "duration": 1} for i, key in enumerate(("a", "b"))]
    sheet = make("ct.score.sheet", notes=notes)
    instrument = make("ct.score", source=sheet)
    tracks = make("ct.tracks", tracks=[dict(row, source=instrument, db=-6 * i) for i, row in enumerate(rows)])
    rig = make("ct.rig", source=make("ct.canvas", layers=rows), parts=rows, controls=rows)
    singing = make("ct.singing", notes=[dict(note, lyric="啊") for note in notes])
    c.call("env.flush", space=space)
    return space, tracks, rig, sheet, singing


def selected(c, key, path, keys):
    v = c.call("view.attach", **key)
    assert (v["focus"]["path"], v["focus"]["keys"]) == (path, keys), (key, path, keys, v)
    return v


def settings(c, key):
    return c.call("state", **key)["view"]["settings"]


def rejected(c, op, reason, **args):
    from client import ToolError

    try:
        c.call(op, **args)
    except ToolError as exc:
        assert exc.payload["err"] == reason, exc
        return
    raise AssertionError(f"{op} should fail with {reason}")


def check_tracks(c, space, tracks, rig):
    key = dict(space=space, observer="alice", viewId="main")
    draw = dict(key, id=tracks, editor=EDITOR)
    report = {}

    def inspect(label, track):
        v = selected(c, key, "/tracks", [track])
        local = settings(c, key)
        assert local["track"] == track and local["range"] == dict(first=0, span=5), local
        assert v["position"] == {"t": .1}
        assert v["states"]["timeline"]["value"] == local["range"], v
        assert v["states"]["overview"]["value"] == dict(first=0, span=300), v
        report[label] = dict(generation=v["generation"], selection=v["focus"]["keys"], track=local["track"])
        return v

    def observe(**kwargs):
        return c.call("observe", **dict(draw, **kwargs), request=REQUEST, delivery={"encoding": "none"})

    siblings = []
    for other in (dict(key, observer="bob"), dict(key, viewId="other")):
        c.call("view.create", **other, id=tracks)
        c.call("view", **other, id=tracks, editor=EDITOR, settings=dict(track="b", range=dict(first=0, span=7)))
        siblings.append((other, c.call("view.attach", **other), settings(c, other)))

    initial = c.call("view.create", **key, id=tracks, position={"t": .1},
                     states={"overview": dict(type="ct.timeline/range", value=dict(first=0, span=300))})
    c.call("view", **draw)
    c.call("view", **draw, settings=dict(track="a", range=dict(first=0, span=5)))
    first = inspect("settings", "a")
    assert first["generation"] > initial["generation"]
    # A stale writer must not put back the selection it saw before the editor change.
    rejected(c, "view.update", "StaleView", **key, generation=initial["generation"], focus=dict(path="/tracks", keys=["b"]))
    rejected(c, "view.update", "PathNotFound", **key, focus=dict(path="/tracks", keys=["deleted"]))
    assert inspect("rejected", "a") == first
    for end in ("cancel", "up"):
        shot = observe()
        assert shot["pointer"] and not shot["preview"] and shot["view"]["track"] == "a"
        stroke = dict(key, observation=shot["observation"])
        c.call("pointer", **stroke, phase="down", **SECOND)
        draft = observe()
        assert draft["preview"] and draft["view"]["track"] == "b"
        held = inspect("down", "a")
        assert held["busy"] == "gesture" and held["generation"] == first["generation"]
        rejected(c, "view.update", "GestureInProgress", **key, focus=dict(path="/tracks", keys=["b"]))
        if end == "cancel":
            assert c.call("pointer", **stroke, phase=end)["cancelled"]
            assert inspect(end, "a") == first
        else:
            c.call("view.update", **key, position={"t": .25})
            assert selected(c, key, "/tracks", ["a"])["position"]["t"] == .25
            c.call("view.update", **key, position={"t": .1})
            c.call("pointer", **stroke, phase=end, **SECOND)
            picked = inspect(end, "b")
            assert picked["generation"] > first["generation"]

    old = observe()
    c.call("view.update", **key, generation=picked["generation"], focus=dict(path="/tracks", keys=["a"]))
    assert inspect("update", "a")["generation"] > picked["generation"]
    rejected(c, "pointer", "InvalidObservation", **key, observation=old["observation"], phase="down", **SECOND)
    # A single local cannot represent two rows. Neither reading this editor
    # nor inspecting another target may collapse the shared multi-selection.
    multiple = c.call("view.update", **key, focus=dict(path="/tracks", keys=["b", "a"]))
    assert observe()["view"]["track"] == "a"
    observe(id=rig, editor="ct.rig.editor/main")
    c.call("view", **draw, settings=dict(track="a", range=dict(first=0, span=6)))
    changed = selected(c, key, "/tracks", ["b", "a"])
    assert changed["generation"] > multiple["generation"]
    assert changed["states"]["timeline"]["value"] == dict(first=0, span=6)
    assert changed["states"]["overview"] == multiple["states"]["overview"]
    assert settings(c, key)["track"] == "a"
    report["multi"] = multiple["focus"]["keys"]
    for other, before, local in siblings:
        assert selected(c, other, "/tracks", ["b"]) == before
        assert settings(c, other) == local and local["track"] == "b"

    # Same key spelling, different targets. Read the reactivated editor
    # before any view() call could mask an out-of-date selection.
    # The new target starts independently. On return only the explicit focus changes.
    fresh = c.call("view.update", **key, id=rig)
    assert fresh["states"] == {} and not fresh["focus"]["keys"], fresh
    c.call("view", **key, id=rig, editor="ct.rig.editor/main", settings=dict(part="a"))
    back = c.call("view.update", **key, id=tracks, focus=dict(path="/tracks", keys=["b"]))
    assert back["states"] == changed["states"] and back["position"] == changed["position"], back
    restored = c.call("state", **key)["view"]
    assert restored["id"] == tracks and restored["editor"] == EDITOR, restored
    assert restored["settings"]["track"] == "b" and restored["settings"]["range"] == dict(first=0, span=6), restored
    report["restored"] = restored["settings"]
    c.call("view.update", **key, focus=dict(path="/tracks", keys=[]))
    assert not settings(c, key)["track"]
    c.call("view", **draw, settings={"track": "a"})
    selected(c, key, "/tracks", ["a"])
    c.call("view", **draw, settings={"track": ""})
    selected(c, key, "/tracks", [])
    return report


def check_activation(c, space, tracks, rig):
    initial = dict(space=space, observer="alice", viewId="existing")
    record = c.call("view.create", **initial, id=tracks, focus=dict(path="/tracks", keys=["b"]))
    assert c.call("view", **initial, id=tracks, editor=EDITOR)["settings"]["track"] == "b"
    assert selected(c, initial, "/tracks", ["b"]) == record

    # An observed editor becomes active only when the user commits a pick.
    key = dict(space=space, observer="alice", viewId="peek")
    draw = dict(key, id=tracks, editor=EDITOR, request=REQUEST, delivery={"encoding": "none"})
    c.call("view.create", **key, id=tracks)
    assert not c.call("observe", **draw)["view"]["track"]
    c.call("view.update", **key, focus=dict(path="/tracks", keys=["a"]))
    for end in ("cancel", "up"):
        shot = c.call("observe", **draw)
        assert not shot["view"]["track"] and not c.call("state", **key)["view"]
        stroke = dict(key, observation=shot["observation"])
        c.call("pointer", **stroke, phase="down", **SECOND)
        selected(c, key, "/tracks", ["a"])
        assert not c.call("state", **key)["view"]
        c.call("pointer", **stroke, phase=end, **(SECOND if end == "up" else {}))
    selected(c, key, "/tracks", ["b"])
    active = c.call("state", **key)["view"]
    assert active["editor"] == EDITOR and active["settings"]["track"] == "b", active
    c.call("view.update", **key, focus=dict(path="/tracks", keys=["a"]))
    assert settings(c, key)["track"] == "a"

    # A pointer on a different composition must not steal this view.
    c.call("view.update", **key, id=rig)
    c.call("view", **key, id=rig, editor="ct.rig.editor/main", settings=dict(part="a"))
    current = selected(c, key, "/parts", ["a"])
    editor = c.call("state", **key)["view"]
    other = c.call("observe", **draw)
    for phase in ("down", "up"):
        c.call("pointer", **key, observation=other["observation"], phase=phase, **SECOND)
    assert selected(c, key, "/parts", ["a"]) == current
    assert c.call("state", **key)["view"] == editor
    return active


def check_deletion(c):
    # Isolate this actual work edit from the on-disk selection-only fixture.
    space = c.call("blank")["space"]
    key = dict(space=space, observer="alice", viewId="layers")
    stroke = {"$id": "start", "points": [dict(x=.2, y=.3, pressure=1)]}
    rows = [{"$id": k, "strokes": [stroke]} for k in ("a", "b")]
    canvas = c.call("create", space=space, plugin="ct.canvas", values=dict(layers=rows))["id"]
    c.call("view.create", **key, id=canvas)
    c.call("view", **key, id=canvas, editor="ct.canvas.editor/main", settings=dict(layer="b", size=.1))
    before = selected(c, key, "/layers", ["b"])
    unread = dict(key, viewId="unread")
    c.call("view.create", **unread, id=canvas)
    c.call("view", **unread, id=canvas, editor="ct.canvas.editor/main", settings=dict(layer="b", size=.2))
    multi = dict(key, viewId="multi")
    batch = c.call("view.create", **multi, id=canvas, focus=dict(path="/layers", keys=["a", "b"]))
    nested = {}
    for layer in ("a", "b"):
        child = dict(key, viewId="strokes-" + layer)
        nested[layer] = c.call("view.create", **child, id=canvas, focus=dict(path=f"/layers/@{layer}/strokes", keys=["start"]))
    read = c.call("read", space=space, id=canvas)
    read["value"]["layers"].reverse()
    c.call("write", space=space, id=canvas, revision=read["revision"], values=read["value"])
    assert selected(c, key, "/layers", ["b"]) == before and settings(c, key)["layer"] == "b"
    assert selected(c, multi, "/layers", ["a", "b"]) == batch
    revision = c.call("state", space=space)["revision"]
    c.call("patch", space=space, id=canvas, revision=revision, patches=[dict(op="remove", path="/layers/@b")])
    after = c.call("view.attach", **key)
    assert not after["focus"]["keys"] and after["generation"] > before["generation"], after
    local = settings(c, key)
    assert not local["layer"] and local["size"] == .1, local
    # Never turn a two-row operation into a silent one-row operation.
    cleared = c.call("view.attach", **multi)
    assert not cleared["focus"]["keys"] and cleared["generation"] > batch["generation"], cleared
    sibling = c.call("view.attach", **dict(key, viewId="strokes-a"))
    lost = c.call("view.attach", **dict(key, viewId="strokes-b"))
    assert sibling == nested["a"] and not lost["focus"]["keys"], (sibling, lost)
    assert lost["generation"] > nested["b"]["generation"]
    c.call("undo", space=space)
    # This observer did not read the deleted version. Undo restores artwork
    # without reviving an old private selection in the dormant editor.
    for view_id in ("multi", "layers", "strokes-b", "unread"):
        assert not c.call("view.attach", **dict(key, viewId=view_id))["focus"]["keys"]
    dormant = settings(c, unread)
    assert not dormant["layer"] and dormant["size"] == .2, dormant
    return dict(before=before["focus"]["keys"], after=after["focus"]["keys"], layer=local["layer"],
                batch=cleared["focus"]["keys"], retained=sibling["focus"]["keys"], orphan=lost["focus"]["keys"],
                afterUndo=dormant["layer"])


def check_scopes(c, space, rig, sheet, singing):
    key = dict(space=space, observer="alice", viewId="parts")
    c.call("view.create", **key, id=rig)
    c.call("view", **key, id=rig, editor="ct.rig.editor/main", settings=dict(part="a", control="a", bones=False))
    selected(c, key, "/parts", ["a"])
    initial = settings(c, key)
    c.call("view.update", **key, focus=dict(path="/controls", keys=["b"]))
    selected(c, key, "/controls", ["b"])
    assert settings(c, key) == initial
    c.call("view.update", **key, focus=dict(path="/parts", keys=["b"]))
    assert settings(c, key) == dict(initial, part="b")
    result = {"ct.rig": settings(c, key)}

    # Both editors expose local note -> /notes. Only the singing editor
    # declares it to be the main selection.
    for target, editor, focus in ((sheet, "ct.score.sheet.editor/main", False), (singing, "ct.singing.editor/main", True)):
        key = dict(key, viewId=editor)
        c.call("view.create", **key, id=target)
        c.call("view", **key, id=target, editor=editor, settings=dict(note="b", range=dict(first=0, span=6)))
        before = selected(c, key, "/notes" if focus else "", ["b"] if focus else [])
        c.call("view.update", **key, focus=dict(path="/notes", keys=["a"]))
        after = selected(c, key, "/notes", ["a"])
        local = settings(c, key)
        assert local["note"] == ("a" if focus else "b") and local["range"] == dict(first=0, span=6), local
        result[editor] = dict(before=before["focus"]["keys"], after=after["focus"]["keys"], note=local["note"])
    return result


def check_desktop(gui, env, work, proof, connect, tracks, revision):
    def command(*steps):
        script = ["resize:1280x800", "live:0.45", *steps]
        return [gui, "--studio", "--silent", "--environment", ENV, "--id", str(tracks),
                "--nanoui-script=" + ";".join(script), f"--nanoui-snapshot={work}/last.png"]

    def targets(label):
        path = work / label
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if path.is_file():
                try:
                    return {v["id"]: v for v in json.loads(path.read_bytes())}
                except json.JSONDecodeError:
                    pass
            time.sleep(.02)
        raise AssertionError("missing NanoUI targets " + label)

    def rows(label, track):
        ui = targets(label)
        chosen = [k for k, v in ui.items() if k.startswith("row/tracks/") and v["selected"]]
        assert chosen == ["row/tracks/@" + track], (label, chosen)
        assert ui[f"field/tracks/@{track}/db"]["available"], (label, track)
        return ui

    def hit(canvas):
        zoom = max(1, .85 * canvas["deviceScale"])
        return point(canvas, SECOND["x"] * zoom / canvas["pixels"]["w"],
                     SECOND["y"] * zoom / canvas["pixels"]["h"])

    def accents(png, canvas):
        # Inspect the actual panel pixels as well as its shared selection.
        zoom = max(1, .85 * canvas["deviceScale"])
        p = canvas["pixels"]
        x, y = p["x"] + round(1.5 * zoom), p["y"]
        strip = subprocess.check_output(["ffmpeg", "-nostdin", "-v", "error", "-i", png,
                                        "-vf", f"crop=1:{p['h']}:{x}:{y}", "-frames:v", "1",
                                        "-f", "rawvideo", "-pix_fmt", "rgba", "pipe:1"], timeout=15)
        assert len(strip) == p["h"] * 4
        return [strip[i:i + 4].hex() for i in (4 * round(k * zoom) for k in (92, 148))]

    # Measure both canvases and verify their geometry again before the clicks.
    promote = ["id:canvas/" + EDITOR, "live:0.45"]
    subprocess.run(command(f"targets:{work}/panel", *promote, f"targets:{work}/probe"),
                   env=env, cwd=work, check=True,
                   stdout=subprocess.PIPE, timeout=30)
    panel_id = f"surface/{tracks}/{tracks}/{EDITOR}/root.0"
    panel = surface(rows("panel", "a"), panel_id)
    canvas = surface(rows("probe", "a"), "image/stage")
    args = command(f"targets:{work}/before", "down:" + hit(panel), "key:escape", "up", "live:0.25",
                   f"targets:{work}/cancel", "at:" + hit(panel), "live:0.45", f"targets:{work}/second",
                   f"snap:{proof}/second.png", "id:row/tracks/@a", "live:0.45", f"targets:{work}/first",
                   f"snap:{proof}/first.png", *promote, f"targets:{work}/start",
                   "at:" + hit(canvas), "live:0.45", f"snap:{proof}/stage.png",
                   f"targets:{work}/picked", "live:2", "id:tab/inspector", "live:0.3",
                   f"snap:{proof}/inspector.png", f"targets:{work}/inspector", "id:row/tracks/@a",
                   "live:0.3", f"targets:{work}/changed", "live:1.5")
    app = subprocess.Popen(args, env=env, cwd=work, stdout=subprocess.PIPE, text=True)
    result = dict(windowPoint=hit(canvas), panelPoint=hit(panel))
    try:
        for label, track in (("before", "a"), ("cancel", "a"), ("second", "b"), ("first", "a")):
            assert surface(rows(label, track), panel_id) == panel
        assert surface(rows("start", "a"), "image/stage") == canvas
        rows("picked", "b")
        with connect("attach") as c:
            space = c.call("open", environment=ENV)["space"]
            stage, = c.call("view.list", space=space)["views"]
            key = dict(space=space, observer=stage["observer"], viewId=stage["viewId"])
            for label, track in (("picked", "b"), ("changed", "a")):
                if label == "changed":
                    rows("inspector", "b")
                    rows(label, track)
                v = selected(c, key, "/tracks", [track])
                local = settings(c, key)
                # The full inspector mounts one more actor on the same view.
                count = 3 if label == "changed" else 2
                assert v["connections"] == count and v["id"] == tracks and local["track"] == track, (v, local)
                result[label] = dict(generation=v["generation"], selection=v["focus"]["keys"], track=local["track"],
                                     connections=v["connections"])
        stdout, _ = app.communicate(timeout=10)
        assert app.returncode == 0
        final = json.loads(stdout)
        assert final["revision"] == revision and final["selection"] == ["a"] and not final["message"], final
        second = accents(proof / "second.png", panel)
        first = accents(proof / "first.png", panel)
        assert first[0] != first[1] and first == second[::-1], (first, second)
        result.update(firstRowMarkers=first, secondRowMarkers=second)
        return result
    finally:
        if app.poll() is None:
            app.terminate()
            app.wait(timeout=10)


def exercise(base, gui, plugins, work, proof):
    seal = json.loads((base / "frozen.json").read_bytes())
    runtime = base / "Runtime/libcutrans-llvm.dylib"
    assert sha256(runtime.read_bytes()).hexdigest() == seal["compiler"]
    assert sha256((base / "SDK/client.py").read_bytes()).hexdigest() == seal["sdk"]["client.py"]
    sys.path.insert(0, str(base / "SDK"))
    from client import Client, install_services

    host = gui.with_name("cutrans-headless")
    home = work / "home"
    env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/",
               CUTRANS_HOME=str(home), CUTRANS_RUNTIME=str(runtime))
    installed = set(install_services(host, home, plugins, env=env, services=["gui", "mcp", "encode.wav"]))

    def connect(mode):
        c = Client(host, home=home, mode=mode)
        c.env = env
        return c

    def mix(c, space):
        result = c.call("observe", space=space, id=tracks, player="ct.tracks",
                        request=dict(t=.1, frames=128, rate=48000))
        audio = base64.b64decode(result["audio"], validate=True)
        assert audio.startswith(b"RIFF") and any(audio[-1024:])
        return sha256(audio).hexdigest()

    folder = home / "Environments" / ENV
    with connect("isolated") as c:
        space, tracks, rig, sheet, singing = prepare(c, plugins, installed)
        revision = c.call("state", space=space)["revision"]
        stamp = disk.stamp(folder)
        assert stamp
        audio = mix(c, space)
        mcp = check_tracks(c, space, tracks, rig)
        mcp["firstGesture"] = check_activation(c, space, tracks, rig)
        scopes = check_scopes(c, space, rig, sheet, singing)
        scopes["deletion"] = check_deletion(c)
        assert c.call("state", space=space)["revision"] == revision and mix(c, space) == audio
    desktop = check_desktop(gui, env, work, proof, connect, tracks, revision)
    with connect("isolated") as c:
        space = c.call("open", environment=ENV)["space"]
        assert c.call("state", space=space)["revision"] == revision and mix(c, space) == audio
    assert disk.stamp(folder) == stamp
    index = json.loads((plugins / "index.json").read_bytes())
    return dict(headless=sha256(host.read_bytes()).hexdigest(), desktop=sha256(gui.read_bytes()).hexdigest(),
                sdk=seal["version"], packages={name: index[name]["sha256"] for name in sorted(installed)},
                mcp=mcp, scopes=scopes, window=desktop, revision=revision, wav=audio, unchangedFiles=len(stamp))


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tools"))
    from freeze import app, binary, release, save

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, default=release)
    parser.add_argument("--desktop", type=Path)
    parser.add_argument("--plugins", type=Path)
    args = parser.parse_args()
    base = args.release.resolve()
    gui = (args.desktop or base / app / binary).resolve()
    plugins = (args.plugins or base / "Plugins").resolve()
    proof = Path(os.environ["CUTRANS_PROOF_DIR"]) / "focus92"
    proof.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        report = exercise(base, gui, plugins, Path(tmp), proof)
    if not args.desktop:
        frozen = json.loads((base / "frozen.json").read_bytes())
        assert report["headless"] == frozen["headless"] and report["desktop"] == frozen["binary"]
    save(proof / "focus.json", report)
    print("PASS 具名视图、编辑器选择、画布拾取、检查器与 MCP 同步，作品及声音未改变", proof)
