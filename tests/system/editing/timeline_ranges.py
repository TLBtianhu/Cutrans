"""Check shared time ranges through the public SDK and signed factory editors."""
import argparse
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sdk_fixture import copy_sdk
from desktop.geometry import surface

ROOT = Path(__file__).resolve().parents[3]
TYPE = "ct.timeline/range"
LABEL = "共同时间取景"
CHECK = r"""
#include "Timeline.h"
#include <assert.h>
int main(void) {
    CTTimeRange view={.016,15.799};
    CTRect plot={41,10,960,20};
    CTAxis axis=ct_time_axis(view,plot);
    double t=ct_unmap(axis,281);
    assert(fabs(t-(view.first+.25*view.span))<1e-13);
    CTTimeRange zoom=ct_time_zoom(view,t,view.span/7);
    assert(fabs(ct_map(ct_time_axis(zoom,plot),t)-281)<1e-10);
    assert(ct_time_zoom(view,INFINITY,3).first==view.first);
    assert(ct_time_pan(view,-1).first==view.first-1);
    assert(ct_time_page(view,view.first).first==view.first);
    assert(ct_time_page(view,view.first+view.span).first==view.first+view.span);
    assert(ct_time_page(view,-.1).first==view.first-view.span);
    assert(ct_time_fit(view,1,1).first==view.first);
    assert(ct_time_fit(view,-.375,1.625).span==2);
    return 0;
}
"""


def unit(sdk, work):
    exe = work / "time-axis"
    subprocess.run(["cc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-I", sdk / "api",
                    "-x", "c", "-", "-o", exe], input=CHECK.encode(), check=True, cwd=work)
    subprocess.run([exe], check=True, cwd=work)
    doc = json.loads((sdk / "deps/ct.timeline/plugin.json").read_bytes())
    fields = doc["viewTypes"]["range"]["fields"]
    assert {k: v["default"] for k, v in fields.items()} == dict(first=0, span=10)
    return dict(axis=True, page=True, zoom=True, pan=True, fit=True)


def state(first, span):
    return dict(type=TYPE, value=dict(first=first, span=span))


def near(actual, expected):
    assert math.isclose(actual, expected, rel_tol=0, abs_tol=1e-9), (actual, expected)


def check(c, folder, include_static):
    index = json.loads((folder / "index.json").read_bytes())
    installed = set()

    def add(package):
        if package in installed:
            return
        for dep in index[package]["requires"]:
            add(dep)
        c.call("install", path=str(folder / (package + ".cti")))
        installed.add(package)

    # The visual middle of the first four beats is at one second, not 1.5.
    tempo = dict(bpm=120, tempos=[dict(beat=2, bpm=60)])
    edit = dict(duration=30, tracks=[dict(clips=[dict(start=s, duration=.4) for s in (3, 4)])])
    # Coordinates are frame pixels at scale=1 in the corresponding editor.
    editors = {
        "ct.edit.editor/main": (edit, None),
        "ct.edit.editor/timeline": (edit, None),
        "ct.score.sheet.editor/main": (tempo, (521, 10)),
        "ct.singing.editor/main": (tempo, (520, 10)),
        "ct.tracks.editor/main": ({}, (604, 45)),
        "ct.analysis.editor/main": ({}, (500, 32)),
        "ct.subtitle.editor/main": ({}, (545, 240)),
    }
    for name in editors:
        add(name.split("/")[0])
    if include_static:
        add("ct.canvas.editor")
    c.call("env.create", environment=LABEL)
    space = c.call("open", environment=LABEL)["space"]
    objects, report = {}, {}
    for editor, (values, point) in editors.items():
        plugin = editor.split("/")[0].removesuffix(".editor")
        if plugin not in objects:
            objects[plugin] = c.call("create", space=space, plugin=plugin, values=values)["id"]
        target = objects[plugin]
        initial = c.call("read", space=space, id=target)
        named = dict(space=space, observer="author", viewId=editor.replace("/", "-"))
        peer = dict(named, observer="assistant")
        draw = dict(named, id=target, editor=editor)
        first, span = (0, 3) if values == tempo else (.016, 15.799)
        primary = state(first, span)
        overview = state(-2, 300)
        c.call("view.create", **named, id=target, position=dict(t=.125),
               states=dict(timeline=primary, overview=overview))
        other = c.call("view.create", **peer, id=target, position=dict(t=-.125))
        assert c.call("view", **draw)["settings"]["range"] == primary["value"], editor
        req = dict(width=1000, height=400, scale=1, t=.75)
        if plugin == "ct.edit":
            req["signal"] = "image"
        if plugin in ("ct.singing", "ct.tracks"):
            req.update(rate=48000, frames=128)

        def observe():
            return c.call("observe", **draw, request=req, delivery=dict(encoding="none"))

        def inspect():
            return c.call("view.attach", **named)

        baseline = inspect()
        frame = observe()
        assert inspect() == baseline and frame["pointer"], editor
        if point is None:
            rail, = [r for r in frame["targets"] if r["key"].startswith("/tracks/@") and "/clips/" not in r["key"]]
            plot = frame["plot"]
            assert rail["action"] == "select"
            assert plot["mapping"] == "linear" and plot["y"] < rail["y"], plot
            near(plot["x"], rail["w"])
            near(plot["x"] + plot["w"], req["width"])
            near(plot["a"], first)
            near(plot["b"], first + span)
            point = (plot["x"] + plot["w"] / 2, rail["y"] - 3)

        def press(frame, dx=0, commit=True):
            x, y = point
            stroke = dict(named, observation=frame["observation"])
            before = inspect()
            c.call("pointer", **stroke, phase="down", x=x, y=y)
            if dx:
                c.call("pointer", **stroke, phase="drag", x=x + dx, y=y)
            assert inspect()["position"] == before["position"], editor
            if commit:
                c.call("pointer", **stroke, phase="up", x=x + dx, y=y)
            else:
                c.call("pointer", **stroke, phase="cancel")
                assert inspect() == before, editor

        press(frame, commit=False)
        press(observe())
        current = inspect()
        expected = 1 if values == tempo else first + .5 * span
        near(current["position"]["t"], expected)
        assert current["states"] == baseline["states"], editor
        report[editor] = dict(press=point, time=current["position"]["t"], range=primary["value"])
        if plugin == "ct.edit":
            report[editor]["plot"] = plot
            dx = -plot["w"] * .1
            press(observe(), dx, commit=False)
            press(observe(), dx)
            current = inspect()
            near(current["position"]["t"], expected)
            shifted = current["states"]["timeline"]["value"]
            near(shifted["first"], first + span * .1)
            alternate = "ct.edit.editor/main" if editor.endswith("/timeline") else "ct.edit.editor/timeline"
            sibling = dict(draw, editor=alternate)
            assert c.call("view", **sibling)["settings"]["range"] == shifted
            c.call("view", **sibling, settings=dict(showBeats=True))
            assert c.call("view", **draw)["settings"]["range"] == shifted
            report[editor]["pan"] = shifted
        for edge in (state(-.0015, .001), state(-10000.125, 1000000)):
            c.call("view.update", **named, states=dict(timeline=edge))
            still = inspect()
            assert observe()["view"]["range"] == edge["value"]
            assert inspect() == still and still["states"]["overview"] == overview
        assert c.call("view.attach", **peer) == other, editor
        assert c.call("read", space=space, id=target) == initial, editor
    if include_static:
        objects["ct.canvas"] = c.call("create", space=space, plugin="ct.canvas",
                                      values=dict(layers=[dict(name="无时间轴")]))["id"]
    c.call("env.flush", space=space)
    return report, objects, c.call("state", space=space)["revision"]


def check_displayed_scales(host, env, proc, path, target, revision):
    """Read both displayed canvases. A shared cursor alone can conceal a different zoom."""
    from client import Client

    deadline = time.monotonic() + 30
    while not path.exists() or not path.stat().st_size:
        assert proc.poll() is None and time.monotonic() < deadline, path
        time.sleep(.02)
    client = Client(host, mode="attach")
    client.env = env
    with client as c:
        space, = [s["space"] for s in c.call("env.list")["spaces"] if s["environment"] == LABEL]
        c.call("frame.watch", space=space, enabled=True)
        try:
            while True:
                frames = c.call("frame.list", space=space)["frames"]
                both = {f["editor"]: f for f in frames if f["desktop"] and f["id"] == target and
                        f["revision"] == revision and f.get("editor") in ("ct.edit.editor/main", "ct.edit.editor/timeline")
                        and f["request"]["t"] == 2.25}
                if len(both) == 2:
                    break
                assert time.monotonic() < deadline and proc.poll() is None, frames
                time.sleep(.02)
            readings = {}
            for editor, frame in both.items():
                assert (frame["surface"] == "image/stage") == (editor == "ct.edit.editor/main")
                response = c.call("frame.targets", space=space, frame=frame["frame"], targetQuery=dict(limit=8))
                rows, plot = response["targets"], response["plot"]
                rail, = [row["w"] for row in rows if row["action"] == "select" and "/clips/" not in row["key"]]
                x1, x2 = sorted(row["x"] + row["w"] / 2 for row in rows if "/clips/" in row["key"])
                # The clips' midpoints are 3.2 s and 4.2 s. Infer first and
                # span independently from these points on each drawing.
                px_per_second = x2 - x1
                first = 3.2 - (x1 - rail) / px_per_second
                span = (frame["request"]["width"] - rail) / px_per_second
                near(plot["x"], rail)
                near(plot["a"], first)
                near(plot["b"], first + span)
                readings[editor] = dict(surface=frame["surface"], first=first, span=span, centers=[x1, x2], plot=plot)
            return readings
        finally:
            c.call("frame.watch", space=space, enabled=False)


def desktop(gui, env, work, report, objects, revision):
    proof = Path(os.environ["CUTRANS_PROOF_DIR"]) / "stages"
    proof.mkdir(exist_ok=True)
    result = {}
    for i, editor in enumerate(report):
        name = editor.replace("/", "-")
        target = objects[editor.split("/")[0].removesuffix(".editor")]
        targets = work / (name + ".json")
        steps = ["resize:1360x800", "id:transport/seek", "type:2.25", "key:enter"]
        # The score projection opens directly in its main editor. Other
        # projections start with their player or the projected value.
        if editor not in ("ct.score.sheet.editor/main", "ct.analysis.editor/main"):
            steps.append("id:stage/next" if editor == "ct.edit.editor/main" else "id:canvas/" + editor)
        steps += ["id:transport/closer", "move:-5,-5", "live:0.45", f"targets:{targets}"]
        inspect = editor == "ct.edit.editor/main"
        if inspect:
            steps.append("live:2.5")
        cmd = [gui, "--studio", "--silent", "--environment", LABEL, "--id", str(target),
               "--nanoui-dark" if i % 2 == 0 else "--nanoui-light",
               f"--nanoui-snapshot={proof}/{name}.png", "--nanoui-script=" + ";".join(steps)]
        with subprocess.Popen(cmd, cwd=work, env=env, stdout=subprocess.PIPE) as proc:
            try:
                if inspect:
                    readings = check_displayed_scales(gui.with_name("cutrans-headless"), env,
                                                      proc, targets, target, revision)
                data, _ = proc.communicate(timeout=45)
                assert proc.returncode == 0, (editor, data)
                output = json.loads(data)
            finally:
                if proc.poll() is None:
                    proc.kill()
        assert not output["message"] and not output["layoutIssue"], (editor, output)
        assert output["revision"] == revision, (editor, revision, output)
        ui = {row["id"]: row for row in json.loads(targets.read_bytes())}
        image = surface(ui, "image/stage")
        assert image["label"] == editor, (editor, image)
        assert "transport/ruler" not in ui, editor
        for key in ("transport/closer", "transport/wider", "transport/seek"):
            assert ui[key]["available"], (editor, key)
        near(output["time"], 2.25)
        near(output["rulerSpan"], 5)
        result[editor] = dict(time=output["time"], first=output["rulerFirst"], span=output["rulerSpan"],
                              pixels=image["pixels"], revision=revision)
        if inspect:
            for reading in readings.values():
                for field in ("first", "span"):
                    assert math.isclose(reading[field], result[editor][field], abs_tol=1e-8), readings
            result[editor]["displayed"] = readings
    # Drawing has no transport. Do not infer a ruler just because its
    # provider also knows how to preview time-varying layered images.
    targets = work / "canvas.json"
    cmd = [gui, "--studio", "--silent", "--environment", LABEL, "--id", str(objects["ct.canvas"]),
           "--nanoui-light", f"--nanoui-snapshot={proof}/ct.canvas.png",
           f"--nanoui-script=resize:1360x800;live:0.5;targets:{targets}"]
    out = json.loads(subprocess.check_output(cmd, cwd=work, env=env, timeout=45))
    assert out["revision"] == revision and not out["message"] and not out["layoutIssue"], out
    ui = {row["id"]: row for row in json.loads(targets.read_bytes())}
    assert not any(key.startswith("transport/") for key in ui), sorted(ui)
    result["ct.canvas"] = dict(transport=False, revision=revision)
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--only-sdk", action="store_true")
    parser.add_argument("--desktop", action="store_true")
    parser.add_argument("--release", type=Path)
    args = parser.parse_args()
    if args.release:
        release = args.release.resolve()
    else:
        sys.path.insert(0, str(ROOT / "tools"))
        from freeze import release
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        work = Path(tmp)
        sdk = copy_sdk(ROOT / "sdk" if args.only_sdk else release / "SDK", work / "SDK")
        report = dict(unit=unit(sdk, work))
        if not args.only_sdk:
            sys.path.insert(0, str(sdk))
            from client import Client, install_services
            home = work / "profile"
            env = dict(os.environ, HOME=tmp, CFFIXED_USER_HOME=tmp, TMPDIR=tmp + "/", CUTRANS_HOME=str(home))
            env.pop("CUTRANS_RUNTIME", None)
            host = release / "Cutrans 0.46.app/Contents/MacOS/cutrans-headless"
            folder = release / "Plugins"
            install_services(host, home, folder, env=env, services=None if args.desktop else ["mcp", "encode.wav"])
            client = Client(host, home=home, mode="isolated")
            client.env = env
            with client as c:
                report["mcp"], objects, revision = check(c, folder, args.desktop)
            if args.desktop:
                report["gui"] = desktop(host.with_name("cutrans"), env, work, report["mcp"], objects, revision)
    dest = Path(os.environ["CUTRANS_PROOF_DIR"]) / ("axes.json" if args.only_sdk else "timeline40.json")
    dest.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(dest)


if __name__ == "__main__":
    main()
