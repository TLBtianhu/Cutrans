"""Import the current release's sealed work into an empty profile, then check all cuts.

python3 -B tools/dev_task.py run TASK -- python3 -B tests/system/works/pinned_work.py
"""
import argparse
import base64
from copy import deepcopy
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools"))
import disk
import freeze
from works.themes import stage_pixels
from desktop.geometry import surface
from frontends.install import download, native
from works.work_grid import (CONTROLS, EDITOR, FPS, RANGE, RATE, SOURCE, TITLE, boundaries, read,
                         same_plot, samples, set_range, stage_plot, wait_targets)


BASE = freeze.release
REPO = BASE / "插件仓库"
REFERENCE = ROOT / ".local/task-records/work42/proof/pinned-work.json"
SAVED = "剪辑复核"
OVERVIEW = "overview"
EXTRAS = {"ct.gui", "ct.timeline", "ct.ui.canvas", "ct.ui.schema", "ct.edit.editor"}


def reverse_cuts(c, space):
    """Each adjacent pair references the same source. Only one path owns the cut."""
    root = dict(space=space, id=1)
    clips = c.call("read", **root, path="/tracks/@picture/clips")["value"]
    assert len(clips) == 21
    checked = []
    for left, right in zip(clips, clips[1:]):
        boundary = right["in"]
        assert boundary == right["start"] and left["source"] == right["source"] == 8
        before, after = math.nextafter(boundary, -math.inf), math.nextafter(boundary, math.inf)
        for t, wanted in ((before, left), (boundary, right), (after, right)):
            for clip in (left, right):
                path = "/tracks/@picture/clips/@" + clip["$id"] + "/source"
                hits = c.call("locate", **root, path=path, request=dict(position={"t": t}, reverse=True))["positions"]
                assert [p["position"]["t"] for p in hits] == ([t] if clip is wanted else []), (path, t, hits)
        checked.append(dict(cut=boundary, fromKey=left["$id"], toKey=right["$id"]))
    return checked


def inspect_timeline(host, env, remember):
    """Subscribe after the static image has appeared. Query this exact desktop frame."""
    from client import Client
    link = Client(host, mode="attach")
    link.env = env
    with link as c:
        space, = [v["space"] for v in c.call("env.list")["spaces"] if v["environment"] == TITLE]
        picture = c.call("read", space=space, id=1, path="/tracks/@picture/clips")["value"]
        clip, = [r for r in picture if r["start"] <= 36 < r["start"] + r["duration"]]
        key = "/tracks/@picture/clips/@" + clip["$id"]
        view, = c.call("view.list", space=space)["views"]
        named = dict(space=space, observer=view["observer"], viewId=view["viewId"])
        assert view["position"]["t"] == 36
        assert view["states"]["timeline"] == dict(type="ct.timeline/range", value=dict(first=30, span=10))
        updated = set_range(c, named)
        next_clip = picture[picture.index(clip)+1]
        assert 40 < next_clip["start"] < RANGE["first"] + RANGE["span"]
        next_key = "/tracks/@picture/clips/@" + next_clip["$id"]
        c.call("frame.watch", space=space, enabled=True)
        try:
            limit = time.monotonic() + 2
            while True:
                frames = c.call("frame.list", space=space)["frames"]
                frame = next((f for f in frames if f["desktop"] and f["id"] == 1 and
                              f.get("editor") == EDITOR and f.get("surface") == "image/stage" and
                              f["request"]["t"] == 36 and f["revision"] == 18), None)
                if frame:
                    # Wait for a new visible target entering the enlarged range.
                    # A clock and a composition revision alone do not identify the view.
                    next_page = c.call("frame.targets", space=space, frame=frame["frame"],
                                       targetQuery=dict(key=next_key, action="split"))
                    if next_page["targetCount"] == 1:
                        break
                assert time.monotonic() < limit, frames
                time.sleep(.02)
            scope = dict(space=space, frame=frame["frame"])
            query = dict(key=key, action="split")
            page = c.call("frame.targets", **scope, targetQuery=query)
            assert page["targetCount"] == 1 and "observation" not in page
            hit, = page["targets"]
            assert hit["key"] == key and hit["action"] == "split" and hit["value"] == clip["start"]
            x, y = int(hit["x"] + hit["w"] / 2), int(hit["y"] + hit["h"] / 2)
            point = c.call("frame.point", **scope, x=x, y=y)
            assert hit in point["targets"] and "observation" not in point
            assert (x, y) == (point["x"], point["y"])
            plot = page["plot"]
            assert plot == point["plot"] == next_page["plot"]
            # Both split targets inset the shared edge by the minimum piece duration.
            edge = (hit["x"] + hit["w"] + next_page["targets"][0]["x"]) / 2
            boundary = plot["a"] + (plot["b"] - plot["a"]) * (edge - plot["x"]) / plot["w"]
            assert abs(boundary - next_clip["start"]) < 1e-9, (boundary, next_clip["start"])
            after = c.call("frame.list", space=space)["frames"]
            assert frame in after and not any(not f["desktop"] for f in after)
            refreshed = c.call("view.attach", **named)
            assert refreshed["generation"] == updated["generation"] and refreshed["states"] == updated["states"]
            saved = None
            if remember:
                item = dict(observer=view["observer"], viewId=view["viewId"])
                c.call("view.save", **named, name=SAVED)
                c.call("view.remember", space=space, items=[item])
                c.call("view.flush")
                saved = dict(item=item, document=c.call("view.read", **named)["document"])
            return dict(key=key, sourceTime=clip["in"], start=clip["start"], point=[x, y],
                        time=frame["request"]["t"], visibleAfterResize=next_key, timeline=updated["states"]["timeline"],
                        candidates=point["targetCount"], frame=frame["frame"], stage=frame["sourceId"], saved=saved,
                        plot=plot, boundary=boundary)
        finally:
            c.call("frame.watch", space=space, enabled=False)


def ruler_scope(targets, shot, expected, controls=CONTROLS):
    """In the main editor a single ruler and the recording share one range."""
    ui = {r["id"]: r for r in read(targets)}
    assert "transport/ruler" not in ui and "transport/seek" in ui
    assert all(ui["transport/" + action]["available"] for action in ("wider", "closer"))
    assert "view/reset/showBeats" in ui and "view/reset/snapBeats" not in ui
    for key, value in controls.items():
        assert float(ui["view/field/" + key]["value"].split()[0]) == value
    assert "view/field/zoom" not in ui and "view/field/scroll" not in ui
    item = surface(ui, "image/stage")
    assert item["label"] == EDITOR and item["pixels"] == item["visiblePixels"]
    span = {key: float(ui["view/field/range/" + key]["value"].split()[0]) for key in ("first", "span")}
    assert span == expected, (span, expected)
    return dict(pixels=item["pixels"], stage=stage_pixels(shot, item["pixels"]), range=span,
                plot=stage_plot(item, expected))


def desktop(program, work, env, theme):
    """Navigate by visible controls. Only capture after switching to the timeline."""
    home, targets, shot = (work / (theme + ext) for ext in ("-home.json", "-timeline.json", ".png"))
    closer, detail = (work / (theme + "-closer" + ext) for ext in (".json", ".png"))
    events = ["resize:1360x820", f"targets:{home}", f"id:environment/{TITLE}", "id:composition/1",
              "id:transport/seek", "type:36", "key:enter", "id:stage/next", "id:stage/next",
              "id:view/inspector/more", "id:view/field/showBeats"]
    for key, value in CONTROLS.items():
        events.extend(["id:view/field/" + key, "chord:cmd+a", "type:" + str(value), "key:enter"])
    wide = work / (theme + "-wide.png")
    final = work / (theme + "-current.json")
    events.extend(["id:transport/closer", "move:-5,-5", "live:0.6", f"targets:{closer}", f"snap:{detail}",
                   "id:transport/wider", "move:-5,-5", "live:0.6", f"snap:{wide}", f"targets:{targets}", "live:3",
                   f"targets:{final}"])
    command = [program, "--silent", "--nanoui-" + theme, f"--nanoui-snapshot={shot}",
               "--nanoui-script=" + ";".join(events)]
    with subprocess.Popen(command, env=env, cwd=work, stdout=subprocess.PIPE) as proc:
        try:
            wait_targets(proc, targets)
            inspected = inspect_timeline(program.with_name(freeze.headless.name), env, theme == "dark")
            out, _ = proc.communicate(timeout=30)
            assert proc.returncode == 0, out
            state = json.loads(out)
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=10)
    start = {r["id"]: r for r in read(home)}
    assert start["studio/home"]["selected"] and start[f"environment/{TITLE}"]["available"]
    assert not state["message"] and not state["layoutIssue"], state
    assert (state["zone"], state["route"], state["id"], state["view"], state["time"],
            state["revision"]) == ("space", "stage", 1, EDITOR, 36, 18), state
    assert (state["rulerFirst"], state["rulerSpan"]) == (RANGE["first"], RANGE["span"]), state
    zoom = ruler_scope(closer, detail, dict(first=33, span=5))
    restored = ruler_scope(targets, wide, dict(first=30, span=10))
    page = ruler_scope(final, shot, RANGE)
    same_plot(page["plot"], inspected["plot"])
    assert zoom["pixels"] == restored["pixels"] == page["pixels"]
    assert len({zoom["stage"], restored["stage"], page["stage"]}) == 3, (zoom, restored, page)
    return dict(home=TITLE, theme=theme, id=1, editor=state["view"], revision=state["revision"], pid=proc.pid,
                time=state["time"], pixels=page["pixels"], stage=page["stage"],
                ruler=dict(first=state["rulerFirst"], span=state["rulerSpan"], owner=EDITOR,
                           zoom=zoom, restored=restored),
                screenshot=freeze.sha(shot), inspected=inspected)


def resume(c, item, expected):
    space = c.call("open", environment=TITLE)["space"]
    assert not c.call("view.list", space=space)["views"]
    result = c.call("view.resume", space=space)
    assert not result["warnings"], result
    view, = result["views"]
    assert all(view[k] == v for k, v in item.items())
    key = dict(space=space, **item)
    snapshot = c.call("view.read", **key)
    assert snapshot["document"] == expected, (snapshot, expected)
    state = c.call("state", **key)
    assert state["revision"] == 18 and state["view"]["editor"] == EDITOR, state["view"]
    assert state["view"]["settings"]["range"] == expected["states"]["timeline"]["value"]
    return key


def displayed(c, space, item, position):
    """Match the desktop frame at the restored time to the pixels in the window."""
    c.call("frame.watch", space=space, enabled=True)
    try:
        deadline = time.monotonic() + 2
        while True:
            frames = c.call("frame.list", space=space)["frames"]
            frame = next((f for f in frames if f["desktop"] and f["id"] == 1 and f["revision"] == 18
                          and f.get("surface") == "image/stage" and f.get("editor") == EDITOR
                          and all(f[k] == v for k, v in item.items()) and f["request"]["t"] == position), None)
            if frame:
                raw = c.call("frame.get", space=space, frame=frame["frame"], delivery=dict(encoding="rgba"))
                return dict(frame=frame["frame"], time=frame["request"]["t"], plot=raw["plot"], **item,
                            stage=freeze.digest(base64.b64decode(raw["rgba"], validate=True)))
            assert time.monotonic() < deadline, frames
            time.sleep(.02)
    finally:
        c.call("frame.watch", space=space, enabled=False)


def two_entries(c, key, active, original):
    """Keep an overview for the picture track next to a detail of the sound track."""
    c.call("view.store", **key, entry=OVERVIEW)
    assert c.call("view.read", **key)["document"] == original
    c.call("view.update", **key, position={"t": 15.5}, focus=dict(path="/tracks", keys=["picture"]),
           states={"timeline": dict(type="ct.timeline/range", value=dict(first=0, span=60))})
    c.call("view.bind", **key, entry=OVERVIEW)
    other = c.call("view.read", **key)
    c.call("view.recall", **key, entry=active)
    main = c.call("view.read", **key)
    assert main["document"] == original
    # A write to an inactive entry leaves the active token valid.
    c.call("view.patch", **key, entry=OVERVIEW, token=other["token"],
           patches=[dict(op="replace", path="/position/t", value=15.625)])
    c.call("view.patch", **key, token=main["token"],
           patches=[dict(op="replace", path="/position/t", value=36.625)])
    overview = c.call("view.read", **key, entry=OVERVIEW)["document"]
    assert overview == dict(other["document"], position={"t": 15.625})
    assert overview["states"]["timeline"]["value"] == dict(first=0, span=60)
    assert overview["focus"] == dict(path="/tracks", keys=["picture"])
    return overview


def reopen(program, work, proof, profile, env, client, window):
    """Edit a closed .view, resume by UID after a rename and seek from NanoUI."""
    saved = window["inspected"]["saved"]
    path = profile / "Views" / (SAVED + ".view")
    file = read(path)
    active = file["active"]
    doc = disk.view_entry(file)
    assert doc == saved["document"] and doc["target"] == 1 and doc["editor"] == EDITOR
    assert doc["position"] == {"t": 36} and doc["states"]["timeline"]["value"] == RANGE
    assert "range" not in doc["editors"][EDITOR] and doc["editors"][EDITOR]["origin"] == CONTROLS["origin"]
    doc["position"] = {"t": 36.375}
    doc["focus"] = dict(path="/tracks", keys=["stereo"])
    manual = dict(first=34.125, span=6.625)
    doc["states"]["timeline"]["value"] = manual
    doc["editors"][EDITOR]["origin"] = .125
    file["entries"][active] = {k: v for k, v in doc.items() if k != "environment"}
    freeze.save(path, file)
    patched = deepcopy(doc)
    patched["position"]["t"] = 36.625
    item = saved["item"]
    with client as c:
        first = c.process
        key = resume(c, item, doc)
        overview = two_entries(c, key, active, doc)
        c.call("view.flush")
    expected = read(path)
    assert first.returncode == 0 and disk.view_entry(expected) == patched
    assert expected["uid"] == file["uid"] and expected["active"] == active
    assert expected["entries"].keys() == file["entries"].keys() | {OVERVIEW}
    assert dict(target=1, entry=OVERVIEW) in expected["bindings"]
    assert disk.view_entry(dict(expected, active=OVERVIEW)) == overview
    path = path.rename(path.with_name("切点与概览.view"))
    home, ready, final = (work / ("resume-" + name + ".json") for name in ("home", "ready", "final"))
    shot, moved = work / "resumed.png", work / "moved.png"
    events = ["resize:1360x820", f"targets:{home}", f"id:resume/{TITLE}", "live:0.6",
              "id:view/inspector/more", "move:-5,-5", "live:0.5", f"snap:{shot}", f"targets:{ready}", "live:3",
              "id:transport/seek", "chord:cmd+a", "type:37.125", "key:enter", "move:-5,-5", "live:0.6", f"targets:{final}"]
    command = [program, "--studio", "--silent", "--nanoui-dark", f"--nanoui-snapshot={moved}",
               "--nanoui-script=" + ";".join(events)]
    with subprocess.Popen(command, env=env, cwd=work, stdout=subprocess.PIPE) as proc:
        try:
            wait_targets(proc, ready)
            from client import Client
            link = Client(program.with_name(freeze.headless.name), mode="attach")
            link.env = env
            with link as c:
                space, = [v["space"] for v in c.call("env.list")["spaces"] if v["environment"] == TITLE]
                key = dict(space=space, **item)
                view = c.call("view.attach", **key)
                assert view["id"] == 1 and view["connections"] >= 2
                assert view["position"] == patched["position"] and view["focus"] == patched["focus"], view
                restored = c.call("view.read", **key)
                assert restored["document"] == patched and restored["name"] == path.stem
                assert c.call("view.read", **key, entry=OVERVIEW)["document"] == overview
                assert c.call("env.status", space=space)["revision"] == 18
                frame = displayed(c, space, item, patched["position"]["t"])
            state = json.loads(proc.communicate(timeout=30)[0])
            assert proc.returncode == 0
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=10)
    assert any(row["id"] == "resume/" + TITLE and row["available"] for row in read(home))
    assert not state["message"] and not state["layoutIssue"], state
    assert (state["view"], state["time"], state["revision"], state["id"]) == (EDITOR, 37.125, 18, 1), state
    assert (state["rulerFirst"], state["rulerSpan"]) == (manual["first"], manual["span"]), state
    controls = dict(CONTROLS, origin=.125)
    before = ruler_scope(ready, shot, manual, controls)
    after = ruler_scope(final, moved, manual, controls)
    same_plot(before["plot"], frame["plot"])
    assert before["stage"] == frame["stage"], (before, frame)
    assert before["pixels"] == after["pixels"] and before["stage"] != after["stage"]
    committed = deepcopy(patched)
    committed["position"]["t"] = state["time"]
    expected["entries"][active]["position"] = committed["position"]
    assert read(path) == expected and disk.view_entry(expected) == committed, read(path)
    with client as c:
        second = c.process
        key = resume(c, item, committed)
        # Direct switching chooses the explicit binding, whereas resume restores the active entry.
        c.call("view.update", **key, id=8)
        c.call("view.update", **key, id=1)
        assert c.call("view.entries", **key)["active"] == OVERVIEW
        assert c.call("view.read", **key)["document"] == overview
        c.call("view.recall", **key, entry=active)
        assert c.call("view.read", **key)["document"] == committed
        c.call("view.remember", space=key["space"], items=[])
        c.call("view.flush")
    assert disk.view_entry(read(path)) == committed
    pids = [window["pid"], first.pid, proc.pid, second.pid]
    assert second.returncode == 0 and len(set(pids)) == len(pids)
    shutil.copyfile(shot, proof / "resumed.png")
    return dict(processes=pids, manual=doc, patched=patched, afterSeek=committed, revision=state["revision"],
                before=before, after=after, displayed=frame, screenshot=freeze.sha(shot), file=freeze.sha(path),
                active=active, uid=file["uid"], renamed=path.name, overview=overview)


def check_compute(client, profile, reference, pins):
    """The MCP endpoint and WAV encoder suffice to measure both signals without any GUI packages."""
    installed = disk.packages(profile)
    assert set(installed) == set(pins) | {"ct.mcp", "ct.wav"}
    with client as c:
        space = c.call("open", environment=TITLE)["space"]
        frames = boundaries(c, space)
        measured = samples(c, space, frames, compare=True)
        assert {str(k): v for k, v in measured.items()} == reference["frames"]
        status = c.call("env.status", space=space)
        assert not status["error"] and not status["pending"] and status["revision"] == status["savedRevision"] == 18
    return dict(positions=len(measured), revision=status["revision"], installed=sorted(installed), frames=measured)


def check(work, proof, bundle, original):
    seal = freeze.check_delivery(BASE)
    sys.path.insert(0, str(BASE / "SDK"))
    from client import Client

    reference = read(REFERENCE)
    source = bundle / "Environments" / TITLE
    document = read(source / "environment.json")
    pins = document["plugins"]
    # Recompute the exact dependency closure from the sealed logical values.
    expected = set()
    def include(name):
        if name in expected:
            return
        spec = json.loads(read(BASE / "Plugins" / (name + ".cti"))["manifest"])
        assert spec["name"] == name and spec["abi"] == 46 and not spec.get("editors") and not spec.get("viewTypes")
        expected.add(name)
        for parent in spec.get("requires", []):
            include(parent)
    for number in document["compositions"]:
        include(read(source / f"Compositions/{number}.cut")["plugin"])
    assert pins.keys() == expected == set(reference["pins"]), (pins, expected)
    assert len(pins) == 16 and not EXTRAS.intersection(pins)
    assert set(disk.packages(bundle)) == expected
    changed = {name: digest for name, digest in pins.items() if digest != reference["pins"].get(name)}
    assert set(changed) == expected
    assert len(document["compositions"]) == 9 and len(document["assets"]) == 3
    assert document["revision"] == 18
    assert len(reference["frames"]) == 40
    profile = work / "recipient"
    env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/",
               CUTRANS_HOME=str(profile), CUTRANS_SOURCE=str(REPO))
    for key in ("CUTRANS_RUNTIME", "CUTRANS_PROVIDERS", "CUTRANS_SERVICES"):
        env.pop(key, None)
    host = BASE / freeze.app / freeze.headless
    gui = BASE / freeze.app / freeze.binary
    assert not profile.exists()
    with native(host, env) as run:
        for name in ("ct.mcp", "ct.wav"):
            download(run, plugin=name)
    services = disk.packages(profile)
    assert set(services) == {"ct.mcp", "ct.wav"}
    catalog = read(REPO / "index.json")
    offered = {row["name"]: row["digest"] for row in catalog["packages"]}
    assert {key: offered[key] for key in pins} == pins
    assert all(len(rows) == 1 and rows[0]["digest"] == offered[k] for k, rows in services.items())
    client = Client(host, home=profile, mode="isolated")
    client.env = env
    with client as c:
        assert not c.call("env.list")["environments"]
        c.call("env.import", environment=TITLE, path=str(bundle))
    target = profile / "Environments" / TITLE
    before = disk.stamp(target)
    hashes = {key: value[2] for key, value in before.items()}
    prefix = f"Environments/{TITLE}/"
    assert hashes == {key[len(prefix):]: value[2] for key, value in original.items() if key.startswith(prefix)}
    receipts = disk.packages(profile)
    assert hashes.keys() == reference["hashes"].keys()
    assert {key for key in hashes if hashes[key] != reference["hashes"][key]} == {"environment.json"}
    assert receipts == {**services, **disk.packages(bundle)}
    assert {k: receipts[k][0]["digest"] for k in pins} == pins
    compute = check_compute(client, profile, reference, pins)
    with native(host, env) as run:
        for name in ("ct.gui", "ct.edit.editor"):
            download(run, plugin=name)
    installed = disk.packages(profile)
    assert installed.keys() - receipts.keys() == EXTRAS
    assert all(installed[key] == rows for key, rows in receipts.items())
    assert all(len(rows) == 1 and rows[0]["digest"] == offered[k] for k, rows in installed.items())
    assert disk.stamp(target) == before
    edit = freeze.sha(BASE / "Plugins/ct.edit.cti")
    assert receipts["ct.edit"][0]["files"][0]["sha256"] == edit
    packages = disk.stamp(profile / "Packages")
    result = dict(version=seal["version"], binary=seal["binary"], headless=seal["headless"],
                  sdk=seal["archive"], repository=freeze.sha(REPO / "index.json"),
                  services={k: rows[0]["digest"] for k, rows in installed.items() if k not in pins},
                  beforeInstall=compute,
                  pins=pins, hashes=hashes, reference=freeze.sha(REFERENCE), edit=edit, changed=changed,
                  serial=catalog["serial"], passes=[])
    previous = {p["desktop"]["theme"]: p["desktop"] for p in reference["passes"]}
    for theme in ("dark", "light"):
        window = desktop(gui, work, env, theme)
        if theme == "dark":
            result["resume"] = reopen(gui, work, proof, profile, env, client, window)
        assert disk.stamp(target) == before
        with client as c:
            space = c.call("open", environment=TITLE)["space"]
            meta = c.call("read", space=space, id=1, metadataOnly=True)
            assert meta["plugin"] == "ct.edit" and meta["title"] == TITLE + " · 全片"
            frames = boundaries(c, space)
            assert len(frames) == 40 and set(map(str, frames)) == reference["frames"].keys()
            reverse = reverse_cuts(c, space)
            assert result.setdefault("reverseCuts", reverse) == reverse
            measured = samples(c, space, frames, compare=True)
            for frame, pair in measured.items():
                assert pair == reference["frames"][str(frame)], (theme, frame, pair)
            status = c.call("env.status", space=space)
            assert status["id"] == document["id"] and status["revision"] == status["savedRevision"] == 18
            assert not status["pending"] and not status["error"]
        assert disk.stamp(target) == before and disk.stamp(profile / "Packages") == packages
        # Only compare captures taken for the same theme. Keep UI differences
        # separate from source, timeline and exported pixel correctness.
        same = {key: window[key] == previous[theme][key] for key in ("stage", "screenshot")}
        result["passes"].append(dict(desktop=window, sameAsReference=same, positions=len(measured),
                                     reversePositions=3*len(reverse), saved=status["savedRevision"]))
        print(theme, meta["title"], len(measured), "处音画与基线及上游一致", flush=True)
    # A saved view must never be bundled into the recipient's work or pin an editor.
    exported = work / "export"
    with client as c:
        space = c.call("open", environment=TITLE)["space"]
        reply = c.call("env.export", space=space, path=str(exported), includePackages=True)
        assert reply["revision"] == 18 and reply["packages"] == pins
    assert freeze.files(exported) == {key: stamp[2] for key, stamp in original.items()}
    result["reexportFiles"] = len(original)
    views = disk.stamp(profile / "Views")
    with native(host, env) as run:
        for name in ("ct.edit.editor", "ct.gui", "ct.ui.canvas", "ct.ui.schema", "ct.timeline"):
            run("uninstall", plugin=name)
    result["afterRemoval"] = check_compute(client, profile, reference, pins)
    assert result["afterRemoval"] == compute and disk.packages(profile) == receipts
    assert disk.stamp(target) == before and disk.stamp(profile / "Views") == views
    result.update(frames=measured, fps=FPS, sampleRate=RATE, framesPerBlock=RATE//FPS,
                  width=160, height=90, originalFilesUnchanged=len(original))
    for theme in ("dark", "light"):
        shutil.copyfile(work / (theme + ".png"), proof / ("timeline-" + theme + ".png"))
    return result


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("请保留 Python 断言")
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, default=SOURCE)
    bundle = parser.parse_args().bundle.resolve(strict=True)
    original = disk.stamp(bundle)
    try:
        with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
            report = check(Path(tmp), proof, bundle, original)
    finally:
        assert disk.stamp(bundle) == original
    freeze.save(proof / "pinned-work.json", report)
    print(report["version"], "原件未变", len(original), "份，记录见", proof)
