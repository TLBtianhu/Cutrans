"""Exercise independent transport, ruler and monitor choices in the signed desktop."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import disk
from playback.audio_meter import wait_frames
from sdk_fixture import copy_sdk
from service_fixture import install_packages


LABEL = "取景交接"
TRACE = "lab.scope"
DESK = "lab.desk"
MODES = ("self", "external", "none", "scrub", "unspecified")

DRAW = r"""
#include "Canvas.h"
#include <string.h>

CTV ct_render(CT *c, CTV values) { return c->object(c); }

CTV ct_draw(CT *c, CTV values, CTV view) {
    CTCanvas b;
    if (!ct_canvas(c,&b)) return NULL;
    int own = !strcmp(c->editor,"lab.scope/self");
    CTV range=c->get(view,"detail");
    int custom=c->get(range,"length")!=NULL;
    double first=c->number(c->get(range,custom?"offset":"first"));
    double span=c->number(c->get(range,custom?"length":"span"));
    double t=c->number(c->get(c->request,"t"));
    if (!(span>0)) return c->fail(c,"缺少取景");
    if (own) {
        // The blue strip under the ticks can be sampled on the actual desktop frame.
        CTRect bar={0,0,b.w,28};
        ct_panel(&b,bar,0,0x315aae,1,0);
        ct_ruler(&b,bar,-first*b.w/span,b.w/span/5,5);
    }
    // Omitting plot exercises the full-width default for external rulers.
    double x=(t-first)*b.w/span;
    ct_panel(&b,(CTRect){x-1,30,2,b.h-30},0,0xf48a08,1,0);
    return b.image;
}
"""

GUI = r"""
#include "Workspace.h"
#include <string.h>
CTV ct_service(CT *c, CTV in) {
    const char *route=c->text(c->get(in,"route"));
    int linked=!route || strcmp(route,"local");
    CTV tree=ct_ui(c,"column");
    CTV button=ct_add(c,tree,ct_link(c,"switch",linked?"仅本窗":"重新挂接",linked?"local":"linked"));
    ct_ui_number(c,button,"height",38);
    ct_add(c,tree,ct_ui(c,"monitor"));
    ct_add(c,tree,ct_ui(c,"ruler"));
    ct_add(c,tree,ct_ui(c,"transport"));
    CTV out=ct_root(c,tree,linked?"linked":"local");
    if (linked) {
        CTV refs=c->object(c), monitor=c->object(c), range=c->object(c);
        ct_ui_text(c,monitor,"type","lab.desk/screen");
        ct_ui_text(c,monitor,"instance","screen");
        ct_ui_text(c,monitor,"aspect","shape");
        ct_ui_text(c,monitor,"source","channel");
        ct_ui_text(c,range,"type","lab.scope/window");
        ct_ui_text(c,range,"instance","zoom");
        ct_ui_text(c,range,"origin","offset");
        ct_ui_text(c,range,"extent","length");
        ct_ui_text(c,range,"position","elapsed");
        c->put(c,refs,"monitor",monitor);
        c->put(c,refs,"transport",range);
        c->put(c,out,"bindings",refs);
    }
    return out;
}
"""


def obj(**fields):
    return dict(type="object", fields=fields)


def packages(sdk, work, env):
    editors = {}
    for mode in MODES:
        spec = {"target": TRACE, "title": mode, "as": "image", "schema": obj(),
                "bindings": dict(detail=dict(type="ct.timeline/range", instance="timeline")),
                "primary": mode == "self"}
        if mode == "scrub":
            spec["presentation"] = dict(ruler="external", transport=False)
        elif mode != "unspecified":
            spec["presentation"] = dict(ruler=mode)
        editors[mode] = spec
    # Two independent editors can read the same custom instance as the GUI.
    for name in ("window", "zoom"):
        editors[name] = dict(editors["external"], title="区间" if name == "window" else "细部",
                             bindings=dict(detail=dict(type=TRACE+"/window", instance="zoom")))
    window = obj(offset=dict(type="number", title="起点", default=.125, display=dict(decimals=5)),
                 length=dict(type="number", title="跨度", default=8, min=.01),
                 tag=dict(type="string", title="标记"))
    fmt = dict(present="value", request=obj(t=dict(type="number")))
    trace = dict(abi=46, name=TRACE, title="分段观察", requires=["ct.timeline"], editors=editors,
                 presentation=dict(transport=True),
                 formats={"lab.trace": fmt}, schema=obj(), projection="lab.trace", viewTypes=dict(window=window))
    screen = obj(shape=dict(type="integer", default=-1), channel=dict(type="string"), tag=dict(type="string"))
    desk = dict(abi=46, name=DESK, title="取景台", services=["gui"], uses=["canvas"],
                requires=[TRACE], viewTypes=dict(screen=screen))
    for manifest, code in [(trace, DRAW), (desk, GUI)]:
        folder = work / manifest["name"]
        folder.mkdir()
        (folder / "plugin.json").write_text(json.dumps(manifest, ensure_ascii=False))
        (folder / "plugin.c").write_text(code)
        path = work / (folder.name + ".cti")
        libs = ["--lib", sdk / "deps/ct.timeline"]
        if manifest is desk:
            libs += ["--lib", work / TRACE]
        subprocess.run([sys.executable, "-B", sdk / "pack.py", folder, path, *libs],
                       cwd=work, env=env, check=True, stdout=subprocess.DEVNULL)
        yield path


def wait(proc, check, label, timeout=15):
    deadline = time.monotonic() + timeout
    while proc.poll() is None and time.monotonic() < deadline:
        value = check()
        if value:
            return value
        time.sleep(.015)
    raise AssertionError((label, proc.poll()))


def targets(proc, path):
    wait(proc, lambda: path.exists() and path.stat().st_size, path.name)
    return json.loads(path.read_bytes())


def actual_frame(c, proc, key, editor, moment):
    def match():
        for frame in c.call("frame.list", space=key["space"])["frames"]:
            if (frame.get("editor") == editor and frame.get("surface") == "image/stage" and frame["desktop"]
                    and frame["request"]["t"] == moment and frame["observer"] == key["observer"]):
                return frame
    return wait(proc, match, (editor, moment), 2)


def cursor_fraction(c, key, frame, rows, expected):
    """Compare the orange line on the displayed frame to the ruler's own plot."""
    width = frame["width"]
    region = dict(x=0, y=frame["height"]//2, width=width, height=1)
    reply = c.call("frame.get", space=key["space"], frame=frame["frame"],
                   delivery=dict(crop=region, encoding="rgba"))
    pixels = base64.b64decode(reply["rgba"])
    matches = [x+.5 for x in range(width) if pixels[x*4:x*4+4] == bytes.fromhex("f48a08ff")]
    ruler, = [r["plot"] for r in rows if r["id"] == "transport/ruler"]
    canvas, = [r for r in rows if r["id"] == "image/stage"]
    assert ruler["mapping"] == "linear"
    x = ruler["x"] + ruler["w"] * expected
    at = x*canvas["deviceScale"] - canvas["pixels"]["x"]
    assert matches and abs(sum(matches)/len(matches) - at) < 1, (matches, at, expected)
    return dict(width=width, pixel=sum(matches)/len(matches), rulerPixel=at, fraction=expected)


def controls(c, folder):
    """Check the actual GUI service, including its spacebar and cursor bindings."""
    def nodes(node):
        yield node
        for child in node.get("children", []):
            yield from nodes(child)

    timed = dict(request=obj(t=dict(type="number")))
    result = {}

    def check(name, transport, ruler, zoom, **monitor):
        for width, full_width in ((748, True), (840, True), (1180, False)):
            request = dict(width=width, height=650, id=1, monitor=monitor)
            plan = c.call("service.call", service="gui", name="ct.gui", input=request)["value"]
            tree = list(nodes(plan["root"]))
            bars = [n for n in tree if n["kind"] == "transport"]
            assert len(bars) == int(transport) and plan["spacebar"] is transport, (name, plan)
            assert sum(n["kind"] == "ruler" for n in tree) == int(ruler), (name, plan)
            assert ("transport" in plan["bindings"]) == (transport or ruler), (name, plan)
            if bars:
                assert bars[0].get("range", True) is zoom, (name, bars)
                # At 840 points the inspector widens and only 310 points
                # remain under the image. Keep the shared clock legible.
                parent, = [n for n in tree if bars[0] in n.get("children", [])]
                assert any(n["kind"] == "properties" for n in nodes(parent)) is full_width, (name, width)
        result[name] = dict(transport=transport, external=ruler, zoom=zoom)

    check("still", False, False, False, present="image", request=obj())
    check("opaque", False, False, False, present="opaque", **timed)
    check("player", True, True, True, present="opaque", player="lab.play", **timed)
    check("movie", True, True, True, present="image", **timed)
    check("disabled", False, False, False, present="image", presentation=dict(transport=False), **timed)
    check("enabled", True, False, False, present="audio", presentation=dict(transport=False),
          editorPresentation=dict(transport=True, ruler="none"), **timed)
    check("cursor", False, True, False, present="audio", presentation=dict(transport=True),
          editorPresentation=dict(transport=False, ruler="external"), **timed)
    # Each graph has its own horizontal axis. An impulse tail may use seconds
    # without referring to the playhead of any composition.
    effects = sorted(folder.glob("ct.fx.*.editor.cti"))
    assert len(effects) >= 14
    for path in effects:
        spec = json.loads(json.loads(path.read_bytes())["manifest"])["editors"]["main"]
        check(path.stem, False, False, False, present="opaque", editor=path.stem + "/main",
              editorPresentation=spec["presentation"], **timed)
    return result


def prepare_audio(c, space, sdk, plugins, work, env):
    """One processor has no source. One audio editor can audition wet, dry and delta."""
    install_packages(c, plugins, "ct.fx.equalizer.editor", "ct.wavefx.editor")
    tone = work / "test.tone.cti"
    subprocess.run([sys.executable, "-B", sdk / "pack.py", Path(__file__).resolve().parents[1] / "playback_tone",
                    tone, "--lib", sdk / "deps/ct.media"], check=True, cwd=work, env=env, stdout=subprocess.DEVNULL)
    c.call("install", path=str(tone))
    eq = c.call("create", space=space, plugin="ct.fx.equalizer")["id"]
    source = c.call("create", space=space, plugin="test.tone", values=dict(gain=.1))["id"]
    wave = c.call("create", space=space, plugin="ct.wavefx",
                  values=dict(source=source, lowDb=-12, midDb=-12, highDb=-12))["id"]
    request = dict(rate=48000, frames=1531, t=.125)
    view = dict(space=space, observer="probe", viewId="audio", id=wave)
    c.call("view.create", **view)
    view["editor"] = "ct.wavefx.editor/main"

    def projection(ident):
        return c.call("observe", space=space, id=ident, request=request)["audio"]

    expected = {"dry": projection(source), "wet": projection(wave)}
    samples = {}
    for mode in ("dry", "wet", "difference"):
        c.call("view", **view, settings=dict(monitor=mode))
        full = c.call("observe", **view, request=dict(request, width=480, height=240), delivery=dict(encoding="none"))
        audio = c.call("observe", **view, request=dict(request, signal="audio"))
        assert audio["transport"] == "audio" and not audio.get("frame") and "image" not in audio
        assert full["audio"] == audio["audio"] and audio["channels"] == 1
        if full.get("frame"):
            c.call("frame.release", space=space, frame=full["frame"])
        if mode in expected:
            assert audio["audio"] == expected[mode]
        wav = base64.b64decode(audio["audio"], validate=True)
        samples[mode] = struct.unpack_from(f"<{request['frames']}f", wav, wav.index(b"data", 12) + 8)
    assert all(abs(wet - dry - delta) < 1e-8 for wet, dry, delta in zip(
        samples["wet"], samples["dry"], samples["difference"]))
    assert projection(wave) == expected["wet"] != expected["dry"]
    return eq, wave, {k: max(map(abs, v)) for k, v in samples.items()}


def audio_stage(gui, work, proof, env, client, revision, eq, wave):
    steps = ["resize:748x630", "live:0.5", f"targets:{work}/eq", f"snap:{proof}/equalizer.png",
             f"id:composition/{wave}", "live:0.5", "id:canvas/ct.wavefx.editor/main", "live:0.4",
             f"targets:{work}/wave", "id:transport/play", "live:1.5", "id:view/option/monitor/dry",
             "live:0.7", f"targets:{work}/dry", f"snap:{proof}/monitor.png", "live:0.9", "id:transport/pause"]
    args = [gui, "--studio", "--silent", "--environment", LABEL, "--id", str(eq), "--nanoui-light",
            "--nanoui-script=" + ";".join(steps), f"--nanoui-snapshot={work}/paused.png"]
    with subprocess.Popen(args, env=env, cwd=work, stdout=subprocess.PIPE) as proc:
        try:
            targets(proc, work / "wave")
            with client() as c:
                stream, = wait(proc, lambda: c.call("playback.list")["sessions"], "monitor playback")
                assert stream["id"] == wave and stream["monitor"]["editor"] == "ct.wavefx.editor/main"
                wet = wait_frames(c, stream["session"], 4800)
                assert 0 < wet["peak"] < .026, wet
                targets(proc, work / "dry")
                dry = c.call("playback.status", session=stream["session"])
                assert dry["outputFrames"] > wet["outputFrames"] and dry["peak"] > .05, dry
            state = json.loads(proc.communicate(timeout=15)[0])
            assert not proc.returncode
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=10)
    assert state["revision"] == revision and not state["message"] and not state["layoutIssue"], state
    # The source peaks above .05. At -12 dB the work could never reach that level.
    assert state["callbacks"] and state["peak"] > .05 and not state["underruns"], state
    for marker, editor in (("eq", "ct.fx.equalizer.editor/main"), ("wave", "ct.wavefx.editor/main")):
        items = {item["id"]: item for item in json.loads((work / marker).read_bytes())}
        assert items["image/stage"]["label"] == editor and items["image/stage"]["available"]
        assert not {"transport/ruler", "transport/closer", "transport/wider"}.intersection(items)
        if marker == "eq":
            assert not any(key.startswith("transport/") for key in items)
        else:
            assert items["transport/play"]["available"] and items["transport/seek"]["available"]
            assert all(items["view/option/monitor/" + mode]["available"] for mode in ("dry", "wet", "difference"))
    return dict(wetPeak=wet["peak"], dryPeak=dry["peak"], callbacks=state["callbacks"],
                underruns=state["underruns"], revision=state["revision"])


def run(release, work, proof):
    sdk = copy_sdk(release / "SDK", work / "SDK")
    sys.path.insert(0, str(sdk))
    from client import Client, install_services

    gui, = release.glob("Cutrans *.app/Contents/MacOS/cutrans")
    host = gui.with_name("cutrans-headless")
    home = work / "home"
    env = dict(os.environ, HOME=str(work), TMPDIR=str(work)+"/", CFFIXED_USER_HOME=str(work),
               CUTRANS_HOME=str(home), CUTRANS_PROVIDERS="{}")
    env.pop("CUTRANS_RUNTIME", None)
    install_services(host, home, release / "Plugins", services=["mcp", "gui", "encode.wav"], env=env)

    def client(mode="attach"):
        c = Client(host, home=home, mode=mode)
        c.env = env
        return c

    with client("isolated") as c:
        layouts = controls(c, release / "Plugins")
        for package in packages(sdk, work, env):
            c.call("install", path=str(package))
        c.call("env.create", environment=LABEL)
        space = c.call("open", environment=LABEL)["space"]
        ident = c.call("create", space=space, plugin=TRACE, values={})["id"]
        eq, wave, peaks = prepare_audio(c, space, sdk, release / "Plugins", work, env)
        revision = c.call("env.flush", space=space)["savedRevision"]

    root = home / "Environments" / LABEL
    before = disk.stamp(root)
    report = dict(gui=hashlib.sha256(gui.read_bytes()).hexdigest(), revision=revision, rulers={}, layouts=layouts)
    report["audio"] = dict(peaks=peaks, desktop=audio_stage(gui, work, proof, env, client, revision, eq, wave))
    assert disk.stamp(root) == before
    for custom in [False, True]:
        env["CUTRANS_PROVIDERS"] = json.dumps({"gui": DESK if custom else "ct.gui"})
        marker = work / ("custom" if custom else "factory")
        steps = ["resize:1180x760", "live:0.4", f"targets:{marker}", "live:2.8"]
        if custom:
            steps += ["id:transport/seek", "type:6.875", "key:enter", "id:transport/closer",
                      "id:stage/next", "resize:840x650", "live:0.5", f"targets:{work}/bound", "live:1.6",
                      "id:switch", "id:transport/seek", "type:9.875", "key:enter", "live:0.3",
                      f"targets:{work}/local", "live:1.2", "id:switch", "live:0.4"]
        else:
            for i, mode in enumerate(MODES):
                if i:
                    steps += ["id:stage/next", "live:0.4"]
                steps += [f"targets:{work}/{mode}", f"snap:{proof}/{mode}.png", "live:1.2"]
        args = [gui, "--studio", "--silent", "--environment", LABEL, "--id", str(ident),
                "--nanoui-light" if custom else "--nanoui-dark", "--nanoui-script=" + ";".join(steps),
                f"--nanoui-snapshot={proof}/{marker.name}.png"]
        with subprocess.Popen(args, cwd=work, env=env, stdout=subprocess.PIPE) as proc:
            try:
                rows = targets(proc, marker)
                with client() as c:
                    space, = [s["space"] for s in c.call("env.list")["spaces"] if s["environment"] == LABEL]
                    view, = [v for v in c.call("view.list", space=space)["views"] if v["id"] == ident]
                    key = dict(space=space, observer=view["observer"], viewId=view["viewId"])
                    original = c.call("view.attach", **key)
                    c.call("frame.watch", space=space, enabled=True)
                    if custom:
                        assert not original["states"], original
                        ruler, = [r for r in rows if r["id"] == "transport/ruler"]
                        assert "0.125–8.125" in ruler["label"], ruler
                        states = dict(screen=dict(type=DESK+"/screen", value=dict(shape=2, channel=TRACE+"/window", tag="A")),
                                      zoom=dict(type=TRACE+"/window", value=dict(offset=4.125, length=8, tag="B")))
                        c.call("view.update", **key, generation=original["generation"], states=states,
                               position=dict(elapsed=6.125, t=42.625, station="B3"))
                        first = actual_frame(c, proc, key, TRACE+"/window", 6.125)
                        left = cursor_fraction(c, key, first, rows, .25)
                        bound = targets(proc, work / "bound")
                        second = actual_frame(c, proc, key, TRACE+"/zoom", 6.875)
                        right = cursor_fraction(c, key, second, bound, .34375)
                        shared = c.call("view.attach", **key)
                        states["screen"]["value"]["channel"] = TRACE+"/zoom"
                        states["zoom"]["value"].update(offset=5.15625, length=5)
                        assert shared["states"] == states, shared
                        assert shared["position"] == dict(elapsed=6.875, t=42.625, station="B3"), shared
                        local = targets(proc, work / "local")
                        ruler, = [r for r in local if r["id"] == "transport/ruler"]
                        assert ruler["value"] == "9.875 s", ruler
                        assert c.call("view.attach", **key) == shared
                        report["custom"] = dict(position=shared["position"], states=states,
                                                local=ruler["value"], rendered=[left, right])
                    else:
                        span = dict(type="ct.timeline/range", value=dict(first=.125, span=8))
                        c.call("view.update", **key, generation=original["generation"],
                               states=dict(timeline=span), position=dict(t=2.125))
                        for mode in MODES:
                            rows = targets(proc, work / mode)
                            frame = actual_frame(c, proc, key, TRACE+"/"+mode, 2.125)
                            region = dict(x=0, y=1, width=40, height=1)
                            strip = c.call("frame.get", space=space, frame=frame["frame"],
                                           delivery=dict(crop=region, encoding="rgba"))
                            pixels = base64.b64decode(strip["rgba"])
                            own = pixels.count(bytes.fromhex("315aaeff")) > 20
                            external = sum(r["id"] == "transport/ruler" for r in rows)
                            assert own == (mode == "self") and external == int(mode in ("external", "scrub", "unspecified")), mode
                            available = {r["id"] for r in rows if r["available"]}
                            for control in ("play", "seek"):
                                assert ("transport/" + control in available) == (mode != "scrub"), mode
                            for control in ("closer", "wider"):
                                assert ("transport/" + control in available) == (mode not in ("none", "scrub")), mode
                            current = c.call("view.attach", **key)
                            assert current["states"]["timeline"] == span and current["position"] == {"t": 2.125}
                            report["rulers"][mode] = dict(drawn=own, external=external, range=span["value"])
                            if external:
                                report["rulers"][mode]["rendered"] = cursor_fraction(c, key, frame, rows, .25)
                    c.call("frame.watch", space=space, enabled=False)
                output = json.loads(proc.communicate(timeout=15)[0])
                assert not proc.returncode and not output["message"] and not output["layoutIssue"], output
                assert output["revision"] == revision, output
                if custom:
                    assert (output["time"], output["rulerFirst"], output["rulerSpan"]) == (6.875, 5.15625, 5), output
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=10)
        assert disk.stamp(root) == before
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", required=True, type=Path)
    proof = Path(os.environ["CUTRANS_PROOF_DIR"]) / "presentation"
    proof.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as folder:
        result = run(parser.parse_args().release.resolve(), Path(folder), proof)
    (proof / "presentation41.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(result)
