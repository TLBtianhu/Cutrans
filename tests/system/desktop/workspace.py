"""Follow the everyday path through the workspace and read every edit back over MCP."""
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import time
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services
from playback.audio_meter import check_startup, desktop_audio
from desktop.geometry import plot_point, point, surface

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "sdk"))
from client import Client


def picture(path, rgb):
    def chunk(name, body):
        return struct.pack(">I", len(body)) + name + body + struct.pack(">I", zlib.crc32(name + body))
    rows = (b"\0" + bytes(rgb) * 8) * 8
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 8, 8, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def check(work, desktop, host, runtime, plugins, *, measure_startup=False, idle_seconds=0):
    proof = Path(os.environ["CUTRANS_PROOF_DIR"]) / "workspace"
    proof.mkdir(parents=True, exist_ok=True)
    home = work / "home"
    env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/",
               CUTRANS_HOME=str(home), CUTRANS_RUNTIME=str(runtime))
    image = work / "海 1.png"
    picture(image, (200, 40, 10))

    prepare_services(host, home, env=env)
    def connect():
        client = Client(host, home=home, mode="isolated")
        client.env.update(env)
        return client

    with connect() as c:
        for name in json.loads((plugins / "index.json").read_bytes()):
            c.call("install", path=str(plugins / (name + ".cti")))
        c.call("env.create", environment="作品")

    def stage(name, script, *options, message=""):
        targets = work / (name + ".json")
        command = [desktop, "--studio", "--silent", "--environment", "作品", "--nanoui-dark", *options,
                   f"--nanoui-snapshot={proof / (name + '.png')}", f"--nanoui-script={script};targets:{targets}"]
        result = subprocess.run(command, cwd=work, env=env, capture_output=True, text=True, timeout=60)
        assert result.returncode == 0, (name, result.stderr[:1800])
        state = json.loads(result.stdout)
        assert message in state["message"] and bool(message) == bool(state["message"]), (name, state)
        return state, {row["id"]: row for row in json.loads(targets.read_bytes())}

    def read(call="state", **args):
        with connect() as c:
            space = c.call("open", environment="作品")["space"]
            return c.call(call, space=space, **args)

    # Find a package by what it does. The keyboard alone can finish the job.
    state, items = stage("find", "id:composition/new;type:图片解码")
    offered = [key for key in items if key.startswith("plugin/")]
    assert offered == ["plugin/ct.decode.image"] and state["revision"] == 0, offered
    state, items = stage("create", "id:composition/new;type:图片解码;key:enter")
    assert state["id"] == state["revision"] == 1 and "plugin/ct.decode.image" not in items
    # An empty composition asks for its file where the picture will be, and
    # takes it there too.
    ask = items["stage/import"]["rect"]
    state, items = stage("onstage", f"drop:{ask['x']},{ask['y'] - 40},{image};id:studio/undo;id:studio/undo", "--id", "1")
    assert state["revision"] == 5 and "stage/import" in items, state
    # Drop a file on the asset field. It is imported, then connected.
    field = items["field/asset"]["rect"]
    x, y = field["x"] + field["w"] / 2, field["y"] + field["h"] / 2
    state, items = stage("drop", f"drop:{x},{y},{image}", "--id", "1")
    comp = read()
    assert state["revision"] == 7 and comp["comps"]["1"]["values"]["asset"] in {a["id"] for a in comp["assets"].values()}
    assert [a["title"] for a in comp["assets"].values()] == [image.name], comp["assets"]
    # One undo disconnects the file. It stays in the environment.
    state, items = stage("undo", f"drop:{x},{y},{image};id:studio/undo", "--id", "1")
    comp = read()
    assert len(comp["assets"]) == 2 and state["revision"] == 10, state

    with connect() as c:
        space = c.call("open", environment="作品")["space"]
        track = {"name": "画面", "clips": [{"name": "海", "source": 1, "duration": 2}]}
        edit = c.call("create", space=space, plugin="ct.edit", title="成片", values={"tracks": [track]})["id"]
        rows = c.call("read", space=space, id=edit)["value"]["tracks"][0]
    clip = f"/tracks/@{rows['$id']}/clips/@{rows['clips'][0]['$id']}"
    start = ("--id", str(edit))
    # Walk from the cut to its source and back to where the work was.
    state, items = stage("source", f"id:row{clip};id:source{clip}/source", *start)
    assert state["id"] == 1 and items["stage/back"]["label"] == "成片", items.get("stage/back")
    state, items = stage("back", f"id:row{clip};id:source{clip}/source;id:stage/back", *start)
    assert state["id"] == edit and "stage/back" not in items
    before = read()["revision"]
    state, items = stage("duplicate", "id:composition/duplicate", *start)
    comp = read()
    copy = comp["comps"][str(state["id"])]
    assert state["revision"] == before + 1 and copy["title"] == "成片 副本"
    assert copy["values"] == comp["comps"][str(edit)]["values"] and state["id"] != edit
    with connect() as c:
        space = c.call("open", environment="作品")["space"]
        c.call("folder.set", space=space, name="片头", ids=[1])
    # Looking at one group is a view. It hides rows and writes nothing.
    before = read()["revision"]
    state, items = stage("group", "id:sidebar/group;id:menu/groups/片头", *start)
    assert {key for key in items if key.startswith("composition/") and key[12:].isdigit()} == {"composition/1"}, items
    assert state["revision"] == before
    # A new composition continues from the open one, and a new row connects
    # itself. Neither may stop at a required source nobody could fill in.
    state, items = stage("continue", "id:composition/new;type:补帧;key:enter", *start)
    made = state["id"]
    assert read()["comps"][str(made)]["values"]["source"] == edit
    state, items = stage("alone", "id:composition/new;type:提取单轨;key:enter", *start, message="分轨来源")
    assert state["id"] == edit and state["revision"] == before + 1
    with connect() as c:
        space = c.call("open", environment="作品")["space"]
        voices = [c.call("create", space=space, plugin="ct.score", title=t)["id"] for t in ("高音", "低音")]
        mixer = c.call("create", space=space, plugin="ct.mixer", title="混音")["id"]
    state, items = stage("rows", "id:list/add/tracks;id:list/add/tracks", "--id", str(mixer))
    tracks = read()["comps"][str(mixer)]["values"]["tracks"]
    assert [row["source"] for row in tracks] == voices, tracks
    # The track to extract is looked up in the source chosen a moment earlier.
    with connect() as c:
        space = c.call("open", environment="作品")["space"]
        parts = c.call("create", space=space, plugin="ct.score.tracks", title="分轨",
                       values={"tracks": [{"name": "主唱"}]})["id"]
    single, _ = stage("single", "id:composition/new;type:提取单轨;key:enter", "--id", str(parts))
    values = read()["comps"][str(single["id"])]["values"]
    assert values["source"] == parts and values["track"], values
    assert items[f"row/tracks/@{tracks[1]['$id']}"]["selected"]
    before = single["revision"]
    # Reopen without --id. The exact title should be selected even when
    # another package also matches the search in its description.
    search = "id:composition/new;type:分层画布"
    state, items = stage("canvas-search", search)
    matches = {key: row["selected"] for key, row in items.items() if key.startswith("plugin/")}
    assert state["revision"] == before and matches.get("plugin/ct.canvas"), (state, matches)
    assert sum(matches.values()) == 1 and items["plugin/ct.canvas"]["available"], matches
    assert "plugin/ct.canvas.editor" not in matches, matches
    # A cold plugin may still be compiling when Enter returns. Let the event
    # loop run and sample visible targets without submitting a second action.
    start_mark = work / "enter.json"
    script = f"{search};targets:{start_mark};key:enter"
    samples = []
    last = 0
    for ms in (0, 50, 150, 300, 600, 1200, 2400, 4000):
        mark = work / f"canvas-{ms}.json"
        if ms > last:
            script += f";live:{(ms - last) / 1000}"
        script += f";targets:{mark}"
        samples.append((ms, mark))
        last = ms
    state, items = stage("canvas", script)
    painting = state["id"]
    comp = read()
    timeline = []
    for ms, mark in samples:
        rows = json.loads(mark.read_bytes())
        ready = any(row["id"] == "view/option/tool/paint" and row["selected"] and row["available"]
                    for row in rows)
        timeline.append(dict(liveMs=ms, elapsedNs=mark.stat().st_mtime_ns - start_mark.stat().st_mtime_ns,
                             brushReady=ready))
    evidence = dict(matches=matches, previous=before, desktop=state["revision"], reopened=comp["revision"],
                    id=painting, samples=timeline)
    (proof / "canvas.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n")
    assert timeline[-1]["brushReady"], evidence
    assert state["revision"] == comp["revision"] == before + 1, (before, state, comp["revision"])
    assert comp["comps"][str(painting)]["plugin"] == "ct.canvas" and items[f"composition/{painting}"]["selected"]
    assert {"ct.canvas", "ct.edit"} <= comp["packages"].keys()
    assert not {"ct.canvas.editor", "ct.edit.editor", "ct.timeline"}.intersection(comp["packages"])
    # A canvas opens ready to draw. Pick a colour above it, then draw.
    assert items["view/option/tool/paint"]["selected"] and items["view/option/tool/paint"]["label"] == "画笔", items
    canvas = surface(items, "image/stage")
    stroke = f"down:{point(canvas, .25, .45)};move:{point(canvas, .4, .6)};move:{point(canvas, .55, .5)};up"
    state, items = stage("paint", "id:view/field/color;type:#FF2200;key:enter;" + stroke, "--id", str(painting))
    strokes = read()["comps"][str(painting)]["values"]["layers"][-1]["strokes"]
    assert len(strokes) == 1 and strokes[0]["color"] == "#FF2200" and len(strokes[0]["points"]) == 3, strokes
    before = state["revision"]
    # Scrub, then start and stop with the space bar.
    state, items = stage("ruler", "id:composition/" + str(edit), *start)
    assert state["id"] == edit and state["revision"] == before
    at = lambda f: plot_point(items["transport/ruler"], f)
    state, _ = stage("scrub", f"down:{at(.2)};move:{at(.45)};up", *start)
    assert abs(state["time"] - 4.5) < 0.05 and state["revision"] == before, state
    state, _ = stage("typed", "id:transport/seek;type:1:05.5;key:enter", *start)
    assert state["time"] == 65.5, state
    state, _ = stage("nonsense", "id:transport/seek;type:很久;key:enter", *start, message="分:秒")
    assert state["time"] == 0 and state["revision"] == before, state
    def play(label, seconds):
        state, _ = stage(label, f"down:{at(.2)};up;chord:space;live:{seconds};chord:space", *start)
        sample = {k: state[k] for k in ("time", "callbacks", "underruns", "revision", "audio", "device")}
        sample.update(start=2.0, liveSeconds=seconds)
        return sample

    state = play("space", 0.3)
    (proof / "playback.json").write_text(json.dumps(state, indent=2) + "\n")
    rows = [state]
    if measure_startup:
        # Keep the original short trial and its assertion. Separate, longer
        # observations can measure latency beyond that trial's stop event.
        extra = [play("start-probe", seconds) for seconds in (0.9, 0.3, 0.9, 0.3, 0.9, 0.3, 0.9)]
        rows.extend(extra)
        (proof / "startup.json").write_text(json.dumps(rows, indent=2) + "\n")
        print("first_callback_ns", [v["audio"]["first_callback_ns"] for v in rows])
    if idle_seconds:
        # A short play can be over before the driver calls back. Keep the missed
        # trial and also measure long plays after gaps, without reusing a process.
        for wait, duration in ((0, .9), (idle_seconds, .9), (0, .3), (idle_seconds, .9), (0, .3)):
            begin = time.monotonic()
            time.sleep(wait)
            elapsed = time.monotonic() - begin
            trial = play("idle-probe", duration)
            trial["gapBeforeLaunch"] = elapsed
            rows.append(trial)
            (proof / "idle.json").write_text(json.dumps(rows, indent=2) + "\n")
            print("gap, first callback", elapsed, trial["audio"]["first_callback_ns"], flush=True)
    for v in rows:
        audio = v["audio"]
        assert v["callbacks"] == audio["callbacks"] > 0 and 2.05 < v["time"] < 3.5, v
        assert v["revision"] == before and not v["underruns"] and not audio["missing_frames"], v
        assert audio["underruns"] == audio["max_gap_frames"] == 0 and audio["output_frames"] > 0, v
        check_startup(v["device"], desktop_audio(audio))
    print("PASS find, create, drop, undo, source, back, duplicate, group, continue, rows, paint, scrub and space bar")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("desktop", "host", "runtime", "plugins"):
        parser.add_argument(name, type=Path)
    options = parser.add_mutually_exclusive_group()
    options.add_argument("--idle-seconds", type=int, default=0, help="compare consecutive and spaced desktop launches")
    options.add_argument("--measure-startup", action="store_true",
                        help="collect seven more device starts alongside the original assertion")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        check(Path(tmp).resolve(), args.desktop.resolve(), args.host.resolve(),
              args.runtime.resolve(), args.plugins.resolve(), measure_startup=args.measure_startup, idle_seconds=args.idle_seconds)
