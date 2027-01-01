"""Time axes and dependent tool menus in a small independent SDK editor."""
import argparse
import base64
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services
from sdk_fixture import copy_sdk
import disk
from desktop.geometry import plot_point

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools"))
from freeze import app, binary, headless, kit, release, save, sha, verify

SOURCE = r'''
#include "Timeline.h"
#include "audio/PCM.h"

CTV ct_render(CT *c, CTV values) {
    CTAudioWindow w;
    if (!ct_audio_window(c,c->request,&w)) return NULL;
    void *p=0;
    CTV pcm=c->buffer(c,ct_pcm_size(w.frames,1),&p);
    if (!pcm) return NULL;
    for (int i=0;i<w.frames;i++) {
        // A fixed 100 ms pulse. Its screen position must follow the ruler.
        double s=(double)(w.first+i)/w.rate;
        ((float*)p)[i]=fabs(s-2.5)<.05 ? (i%2?.5f:-.5f) : 0.f;
    }
    return ct_audio_value(c,pcm,1,0);
}

CTV ct_draw(CT *c, CTV values, CTV view) {
    CTCanvas b;
    if (!ct_canvas(c,&b)) return NULL;
    CTTimeRange v={c->number(c->get(view,"first")),c->number(c->get(view,"span"))};
    double t=c->number(c->get(c->request,"t"));
    CTTimeRange page=ct_time_page(v,t);
    CTRect plot={0,0,b.w,b.h};
    CTAxis axis=ct_time_axis(page,plot);
    double x=ct_map(axis,t);
    if (fabs(ct_unmap(axis,x)-t)>1e-9 || ct_time_fit(v,7,7).span!=v.span ||
            ct_time_fit(v,5,7).first!=5 || ct_time_fit(v,5,7).span!=2)
        return c->fail(c,"Time range error");
    for (int i=0;i<10;i++)
        ct_tick_at(&b,plot,axis,page.first+i*page.span/10,0,i%2==0);
    ct_panel(&b,(CTRect){x-1,0,2,b.h},0,0xe26c20,1,0);
    return b.image;
}
'''


def obj(**fields):
    return dict(type="object", fields=fields)


def rows(**fields):
    return dict(type="array", identity=True, label="name", items=obj(name=dict(type="string"), **fields))


def package(work, sdk, env):
    folder = work / "lab.pulse"
    folder.mkdir()
    fields = obj(note=dict(type="local", title="音符", target="/tracks/{track}/clips/{clip}/notes"),
                 clip=dict(type="local", title="片段", target="/tracks/{track}/clips"),
                 track=dict(type="local", title="轨道", target="/tracks"),
                 first=dict(type="number", title="起点", unit="s", default=0),
                 span=dict(type="number", title="可见时长", unit="s", min=.01, default=10))
    editor = {"target": folder.name, "title": "刻度", "as": "image",
              "schema": fields, "tools": ["note", "span"]}
    tracks = rows(clips=rows(notes=rows()),
                  gain=dict(type="number", title="增益", min=-6, max=6, unit="dB"),
                  shape=dict(type="string", title="波形", enum=["flat", "ramp"], default="flat"))
    ui = dict(kind="column", children=[dict(kind="list", path="/tracks"),
                                       dict(kind="field", path="/tracks/@/gain"),
                                       dict(kind="field", path="/tracks/@/shape", control="menu")])
    save(folder / "plugin.json", dict(abi=49, name=folder.name, title="脉冲定位",
         requires=["ct.media"], projection="ct.audio", schema=obj(tracks=tracks),
         ui=ui, editors=dict(time=editor)))
    (folder / "plugin.c").write_text(SOURCE)
    for source, libs in [(sdk / "deps/ct.media", []), (folder, ["--lib", sdk / "deps/ct.media"])]:
        path = work / (source.name + ".cti")
        subprocess.run([sys.executable, "-B", sdk / "pack.py", source, path, *libs],
                       cwd=work, env=env, check=True, stdout=subprocess.DEVNULL)
        yield str(path)


def scan(png, work, targets, width, state):
    # Locate the actual orange playhead in the rendered native window.
    bmp = work / "screen.bmp"
    subprocess.run(["sips", "-s", "format", "bmp", png, "--out", bmp],
                   check=True, stdout=subprocess.DEVNULL)
    data = bmp.read_bytes()
    w, h = struct.unpack_from("<ii", data, 18)
    depth = struct.unpack_from("<H", data, 28)[0] // 8
    stride = (w * depth + 3) & ~3
    offset = struct.unpack_from("<I", data, 10)[0]
    scale = w / width

    def rgb(x, y):
        row = int(y * scale)
        i = offset + stride * (h - row - 1 if h > 0 else row) + depth * x
        return tuple(data[i:i + 3][::-1])

    wave, bar = [targets["transport/" + k]["plot"] for k in ("waveform", "ruler")]
    assert wave["x"] == bar["x"] and wave["w"] == bar["w"]
    first, span = state["rulerFirst"], state["rulerSpan"]
    for plot in (wave, bar):
        assert (plot["mapping"], plot["a"], plot["b"]) == ("linear", first, first + span), plot

    def expected(t):
        return bar["x"] + (t - first) / span * bar["w"]

    def cursor(y):
        xs = []
        for x in range(int(bar["x"] * scale), int((bar["x"] + bar["w"]) * scale)):
            r, g, b = rgb(x, y)
            if r > g + 35 and g > b + 24:
                xs.append((x + .5) / scale)
        assert xs and max(xs) - min(xs) < 4, (png.name, y, xs[:10])
        return sum(xs) / len(xs)

    a = cursor(wave["y"] + .32 * wave["h"])
    b = cursor(bar["y"] + 25)
    x = expected(state["time"])
    assert max(abs(a - b), abs(a - x), abs(b - x)) <= 1, (png.name, a, b, x)
    result = dict(expected=x, waveform=a, ruler=b)
    if first < 2.5 < first + span and abs(2.5 - state["time"]) > .1:
        xs = []
        for i in range(int(bar["x"] * scale), int((bar["x"] + bar["w"]) * scale)):
            r, g, blue = rgb(i, wave["y"] + .32 * wave["h"])
            if g > r + 35 and blue > r + 25:
                xs.append((i + .5) / scale)
        assert xs and abs(sum(xs) / len(xs) - expected(2.5)) < 1.5, (png.name, xs, expected(2.5))
        result.update(pulse=sum(xs) / len(xs), expectedPulse=expected(2.5))
    return result


def check(work, proof, gui, host, runtime, sdk):
    sys.path.insert(0, str(sdk))
    from client import Client, ToolError
    home = work / "profile"
    env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/",
               CUTRANS_HOME=str(home))
    env.pop("CUTRANS_RUNTIME", None)
    if runtime:
        env["CUTRANS_RUNTIME"] = str(runtime)
    report = dict(gui=sha(gui), host=sha(host), sdk=sha(sdk / "api/Timeline.h"), windows={})

    def track(key):
        return {"$id": key, "name": "轨道", "clips": [{"$id": "same", "name": "片段",
                "notes": [{"$id": "one", "name": key + "1"}]}]}

    label = "时间范围"
    prepare_services(host, home, env=env)
    client = Client(host, home=home, mode="isolated")
    client.env = env
    with client as c:
        for path in package(work, sdk, env):
            c.call("install", path=path)
        c.call("env.create", environment=label)
        space = c.call("open", environment=label)["space"]
        ident = c.call("create", space=space, plugin="lab.pulse", values=dict(tracks=[track("a"), track("b")]))["id"]
        opts = dict(space=space, id=ident)
        ref = c.call("observe", **opts, request=dict(t=2.5, frames=80))["audio"]
        ctx = dict(**opts, editor="lab.pulse/time", viewId="main")
        positions = []
        for owner, key, first, span, t, pixel in (
                ("A", "a", 0, 10, 6, 120), ("B", "b", 5, 2, 6, 100),
                ("A", "a", 0, 10, -2, 160)):
            settings = dict(track=key, clip="same", note="one", first=first, span=span)
            args = dict(**ctx, observer=owner)
            c.call("view", **args, settings=settings)
            assert c.call("view", **args)["settings"] == settings
            items = c.call("candidates", **args, path="/note")["items"]
            assert any(r["value"] == "one" and key + "1" in r["label"] for r in items), items
            rgba = base64.b64decode(c.call("observe", **args, request=dict(t=t, width=200, height=80),
                                           delivery=dict(encoding="rgba"))["rgba"])
            xs = [i for i in range(200) if rgba[i * 4:i * 4 + 3] == bytes.fromhex("e26c20")]
            assert xs == [pixel - 1, pixel], xs
            positions.append(dict(observer=owner, first=first, span=span, t=t, x=pixel))
        assert c.call("view", **ctx, observer="B")["settings"]["span"] == 2
        # Reproduce the same invalid controls through a non-GUI client.
        rejected = report["rejected"] = {}
        for key, path, value, error in [
                ("bounds", "/tracks/@b/gain", 18, "AboveMaximum"),
                ("enum", "/tracks/@b/shape", "bad", "NotInEnum"),
                ("view", "/span", 0, "BelowMinimum")]:
            try:
                if key == "view":
                    c.call("view", **ctx, observer="B", settings=dict(span=value))
                else:
                    c.call("patch", **opts, revision=1, patches=[dict(op="replace", path=path, value=value)])
            except ToolError as exc:
                assert error == exc.payload["err"] and path in exc.payload["message"], exc.payload
                rejected[key] = exc.payload["message"]
            else:
                raise AssertionError((path, value, error))
        assert c.call("view", **ctx, observer="B")["settings"]["span"] == 2
        assert c.call("observe", **opts, request=dict(t=2.5, frames=80))["audio"] == ref
        c.call("env.flush", space=space)
        report["mcp"] = positions
    folder = home / "Environments" / label
    before = disk.stamp(folder)

    def stage(name, width, script, dark=False, waveform=False):
        targets = work / (name + ".json")
        shot = proof / (name + ".png")
        cmd = [gui, "--studio", "--silent", "--environment", label, "--id", str(ident),
               "--nanoui-dark" if dark else "--nanoui-light", f"--nanoui-snapshot={shot}",
               f"--nanoui-script=resize:{width}x740;{script};targets:{targets}"]
        state = json.loads(subprocess.check_output(cmd, cwd=work, env=env, timeout=60))
        assert not state["message"] and state["revision"] == 1 and before == disk.stamp(folder), state
        items = {row["id"]: row for row in json.loads(targets.read_bytes())}
        detail = report["windows"][name] = {k: state[k] for k in ["time", "rulerSpan", "rulerFirst", "revision"]}
        if waveform:
            detail["x"] = scan(shot, work, items, width, state)
            assert items["transport/ruler"]["value"] == items["transport/waveform"]["value"]
        else:
            detail["tools"] = {k: v["value"] for k, v in items.items() if k.startswith("view/field/")}
        return state, items

    seek = "id:transport/seek;type:6.25;key:enter"
    current, items = stage("wave-light", 1280, seek + ";live:2.5", waveform=True)
    assert current["rulerFirst"] == 0 and current["rulerSpan"] == 10
    zoom, _ = stage("wave-dark", 1280, seek + ";id:transport/closer;live:1.5", dark=True, waveform=True)
    assert zoom["rulerSpan"] == 5
    narrow, _ = stage("wave-narrow", 840, "id:transport/seek;type:14;key:enter;live:2.5", waveform=True)
    assert narrow["rulerFirst"] == 10
    for control in ("ruler", "waveform"):
        at = plot_point(items["transport/" + control], .32)
        hit, _ = stage("pick-" + control, 1280, f"at:{at};live:2.5", waveform=True)
        assert abs(hit["time"] - 3.2) <= .02, hit

    edit = "id:stage/next"
    _, wide = stage("tools-wide", 1280, edit)
    xs = [wide["view/field/" + k]["rect"]["x"] for k in ["track", "clip", "note", "span"]]
    assert xs == sorted(xs) and "view/field/first" not in wide
    _, slim = stage("tools-narrow", 840, edit, dark=True)
    assert "view/field/track" in slim and "view/field/note" not in slim
    choose = (edit + ";id:view/inspector/more;id:view/field/track;id:view/option/track/a;"
              "id:view/field/clip;id:view/option/clip:/tracks/@a/clips/same;"
              "id:view/field/note;id:view/option/note:/tracks/@a/clips/@same/notes/one")
    _, selected = stage("tools-open", 840, choose, dark=True)
    assert selected["view/field/note"]["value"] == "a1"
    _, after = stage("tools-rebind", 840, choose + ";id:view/field/track;id:view/option/track/b")
    assert after["view/field/clip"]["value"] == "无"
    assert after["view/field/note"]["value"] == "请先选择上级"
    _, typed = stage("tools-limit", 1280, edit + ";id:view/field/span;type:0;key:enter")
    assert "/span" in typed["view/inspector/problem"]["value"]
    _, bad = stage("row-limit", 840, "id:row/tracks/@b;id:field/tracks/@b/gain;type:18;key:enter", dark=True)
    problem = bad["inspector/problem"]["value"]
    assert "/tracks/@b/gain" in problem and "-6" in problem and "6 dB" in problem, problem
    options = bad["field/tracks/@b/shape"]["hint"]
    assert "/tracks/@b/shape" in options and "ramp" in options and "flat" in options, options
    report["hints"] = dict(view=typed["view/inspector/problem"]["value"],
                           bounds=problem, enum=options, source=wide["view/field/clip"]["hint"])
    assert "/track" in report["hints"]["source"]
    for key, reason in rejected.items():
        assert report["hints"][key] in reason, (key, report["hints"][key], reason)
    _, corrected = stage("row-correct", 840,
        "id:row/tracks/@b;id:field/tracks/@b/gain;type:18;key:enter;key:escape")
    assert "inspector/problem" not in corrected
    save(proof / "report.json", report)
    print("PASS timeline, GUI playheads, two MCP views and scoped tool dependencies")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--desktop", type=Path, default=release / app / binary)
    p.add_argument("--runtime", type=Path)
    p.add_argument("--host", type=Path)
    args = p.parse_args()
    gui = args.desktop.resolve()
    host = (args.host or gui.with_name(headless.name)).resolve()
    frozen = gui.is_relative_to(release)
    if frozen:
        verify()
    proof = Path(os.environ["CUTRANS_PROOF_DIR"]) / ("timeline36" if frozen else "timeline-dev")
    proof.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as temp:
        work = Path(temp)
        sdk = copy_sdk(release / "SDK" if frozen else kit, work / "sdk")
        check(work, proof, gui, host, args.runtime.resolve() if args.runtime else None, sdk)
    if frozen:
        verify()
