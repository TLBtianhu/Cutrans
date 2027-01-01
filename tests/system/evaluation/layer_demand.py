"""Exercise style-only rows and pixel windows across several typed projections."""
import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services
from evaluation.rig_demand import Client, ToolError, fixture, row, unpng, pixel, W, H


def rect(x, y, w, h):
    return dict(x=x, y=y, width=w, height=h)


def inspector(work):
    """An independent consumer uses only the published style, even in a job."""
    src = work / "probe.style"
    src.mkdir()
    fields = dict(source=dict(type="ref", format="ct.layers"),
                  layer=dict(type="member", collection="layers", source="/source"),
                  saved=dict(type="number"))
    spec = dict(name=src.name, title="Style inspector", abi=49, requires=["ct.layers"],
                formats={"probe.style.result":dict(present="value")}, projection="probe.style.result",
                schema=dict(type="object", fields=fields),
                actions=dict(sample=dict(title="Read style", background=True,
                                         args=dict(type="object", fields={}))))
    (src / "plugin.json").write_text(json.dumps(spec))
    (src / "plugin.c").write_text(r'''
#include "layers/Layers.h"
CTV ct_render(CT *c, CTV values) { return values; }
CTV ct_action(CT *c, const char *name, CTV values, CTV args) {
    CTV keys=c->array(c), key=c->get(values,"layer");
    c->append(c,keys,key);
    CTV q=ct_layers_style_request(c,keys);
    CTV result=q ? c->read(c,c->number(c->get(values,"source")),q) : NULL;
    if (!result || !ct_layers_style_only(c,result)) return c->fail(c,"expected style");
    CTV rows=c->get(result,"layers"), row=c->byKey(rows,c->text(key));
    if (!row || c->get(row,"pixels") || c->get(row,"mask")) return c->fail(c,"unexpected planes");
    CTV next=c->clone(c,values);
    c->put(c,next,"saved",c->get(row,"opacity"));
    return next;
}
''')
    sdk, package = work / "SDK", work / "style.cti"
    subprocess.run([sys.executable, "-B", sdk / "pack.py", src, package, "--lib", sdk / "deps/ct.layers"],
                   cwd=work, check=True, stdout=subprocess.DEVNULL)
    return package


def test(c):
    space = c.call("blank")["space"]

    def call(tool, **kw):
        return c.call(tool, space=space, **kw)

    def make(name, **kw):
        return call("create", plugin=name, values=kw)["id"]

    def shot(i, **request):
        return call("observe", id=i, request=dict(width=W, height=H, **request), stats=True)

    def samples(result, i):
        return [s for s in result["stats"]["samples"] if s["id"] == i]

    def image(i):
        r = call("observe", id=i, request=dict(width=W, height=H), player="ct.canvas")
        return unpng(base64.b64decode(r["image"]))

    def reject(**opts):
        try:
            call("observe", **opts)
        except ToolError:
            return
        raise AssertionError(opts)

    def pending(source, layer):
        probe = make("probe.style", source=source, layer=layer)
        job = call("job.start", id=probe, name="sample", args={})["job"]
        deadline = time.monotonic()+10
        while True:
            status = call("job.status", job=job)
            if status["status"] == "ready":
                return probe, job
            assert time.monotonic()<deadline and status["status"] in ("queued","running"), status
            time.sleep(.005)

    src = make("probe.tiles", layers=[row("hidden", visible=False), row("base"), row("ink", clip=True)])
    rig = make("ct.rig", source=src, parts=[row("a", layer="base"), row("b", layer="ink")],
               controls=[row("fade", keys=[dict(t=0, value=0), dict(t=1, value=1)])],
               poses=[dict(control="fade", part="a", opacity=0)])
    area = rect(68, 20, 15, 11)
    args = dict(layerKeys=["b"], region=area)
    # The caller gets the same rows, order and dynamic opacity without loading
    # any pixel or mask. This includes dependencies in the *rig's* own order.
    for t in [0, .5, 1]:
        styles = shot(rig, styleOnly=True, t=t, **args)
        color = shot(rig, t=t, **args)
        items = styles["summary"]["layers"]
        assert styles["summary"]["styleOnly"] and [r["$id"] for r in items] == ["a", "b"]
        assert items[0]["dependency"] and abs(items[0]["opacity"] - (1-t)) < 1e-7
        assert items == [{k:v for k,v in r.items() if k not in ("pixels", "mask")}
                         for r in color["summary"]["layers"]]
        assert styles["stats"]["bytes"] == 0
        assert all(s["request"]["styleOnly"] for s in samples(styles, src))
    reject(id=rig, request=dict(styleOnly=True), player="ct.canvas")
    reject(id=rig, request=dict(styleOnly=True, width=W, height=H, region=rect(W, 0, 1, 1)))
    reject(id=rig, request=dict(styleOnly=True, layerKeys=["unknown"]))

    # Sound used only for motion has no bearing on a style read. With the
    # same source bound to opacity the sound is a real input to that read.
    sheet = make("ct.score.sheet", bpm=60, notes=[dict(beat=0, duration=1, pitch=69)])
    tone = make("ct.score", source=sheet, instrument="organ")
    driven = make("ct.rig", source=src, parts=[row("joint"), row("face", layer="base", parent="joint")],
                  controls=[row("voice", auto="sound", source=tone)],
                  poses=[dict(control="voice", part="joint", x=.2), dict(control="voice", part="face", y=.1)])
    style = dict(t=.5, styleOnly=True, layerKeys=["face"])
    assert not samples(shot(driven, **style), tone)
    call("patch", id=driven, patches=[dict(op="replace", path="/poses/1/opacity", value=.5)])
    tint = shot(driven, **style)
    assert samples(tint,tone) and tint["summary"]["layers"][0]["opacity"] < 1
    assert not samples(tint,src)[0]["bytes"]

    # A hidden part still has a style. Explicit raw requests and point reads
    # must fetch real A8 and RGBA data. An offscreen transform fetches neither.
    hidden = make("ct.rig", source=src, parts=[row("hide", layer="base", hidden=True)])
    point = rect(79, 39, 1, 1)
    for r in [shot(hidden), shot(hidden, layerKeys=["hide"], styleOnly=True)]:
        step, = samples(r, src)
        assert step["request"]["styleOnly"] and not step["bytes"] and not r["stats"]["bytes"]
    one, = samples(shot(hidden, layerKeys=["hide"], region=point), src)
    assert not one["request"]["styleOnly"] and one["request"]["region"] == point and one["bytes"] == 5
    moved = make("ct.rig", source=src, parts=[row("eye", layer="base")],
                 controls=[row("shift", value=1)], poses=[dict(control="shift", part="eye", x=1.5)])
    for area_request in [{}, {"region": point}]:
        off = shot(moved, **area_request)
        assert off["stats"]["bytes"] == 0 and samples(off, src)[0]["request"]["styleOnly"]
        assert "pixels" not in off["summary"]["layers"][0]

    # A second consumer displays the same layer twice at different offsets.
    # A metadata observation must not reach the ct.image provider.
    flat = make("ct.canvas.image", source=src, layer="base", region=rect(30, 12, 71, 54))
    canvas = make("ct.canvas", layers=[row("paper", image=flat), row("copy", image=flat, clip=True)])
    out = shot(canvas, styleOnly=True, layerKeys=["copy"])
    assert not samples(out, flat) and out["stats"]["bytes"] == 0
    assert [r["$id"] for r in out["summary"]["layers"]] == ["paper", "copy"]
    # Inserting a new clipping source invalidates the previous style plan.
    call("patch", id=canvas, patches=[dict(op="add", path="/layers/1", value=row("cover", visible=False))])
    out = shot(canvas, styleOnly=True, layerKeys=["copy"])
    assert [r["$id"] for r in out["summary"]["layers"]] == ["cover", "copy"]
    q = dict(width=W, height=H)
    reject(id=canvas, request=dict(q, styleOnly=True), player="ct.canvas")

    # A job can still use a captured style after a stroke is added. Changing
    # the published opacity invalidates it. Undo restores the exact dependency.
    probe, job = pending(canvas,"paper")
    stroke = dict(points=[dict(x=.5, y=.5)])
    call("patch", id=canvas, patches=[dict(op="add", path="/layers/@paper/strokes/-", value=stroke)])
    assert not call("job.status", job=job)["stale"]
    call("patch", id=canvas, patches=[dict(op="replace", path="/layers/@paper/opacity", value=.25)])
    conflict = call("job.status", job=job)
    assert conflict["stale"] and "/layers/@paper/opacity" in conflict["staleReason"]
    call("undo")
    assert call("job.commit", job=job)["status"] == "committed"
    assert call("read", id=probe)["value"]["saved"] == 1

    # Another part, a geometry-only input and a new sibling are independent
    # of the shading of this unclipped part. Its own opacity binding matters.
    partial = make("ct.rig", source=canvas, parts=[row("a", layer="paper"), row("b", layer="copy")],
                   controls=[row("move"), row("shade")],
                   poses=[dict(control="move", part="a", x=.2), dict(control="shade", part="a", opacity=.5)])
    _, token = pending(partial,"a")
    for edit in (dict(op="replace", path="/parts/@b/hidden", value=True),
                 dict(op="replace", path="/controls/@move/value", value=.5),
                 dict(op="add", path="/controls/0", value=row("newControl")),
                 dict(op="add", path="/parts/0", value=row("extra",layer="paper"))):
        call("patch", id=partial, patches=[edit])
        pending_style = call("job.status", job=token)
        assert not pending_style["stale"], (edit, pending_style)
    call("patch", id=partial, patches=[dict(op="replace", path="/controls/@shade/value", value=.5)])
    binding = call("job.status", job=token)
    assert binding["stale"] and "/controls/@shade" in binding["staleReason"], binding
    call("job.cancel", job=token)

    # Check the exact pixel at an interior point and the eyedropper result.
    single = make("ct.canvas", layers=[row("plate", image=flat)])
    assert pixel(image(single), 79, 39) == (79, 39, ord("b"), 128)
    call("view", id=single, editor="ct.canvas.editor/main", settings=dict(tool="pick"))
    shot_id = call("observe", id=single, editor="ct.canvas.editor/main", request=q)["observation"]
    for phase in ("down", "up"):
        call("pointer", observation=shot_id, phase=phase, x=79.5, y=39.5)
    assert call("state")["view"]["settings"]["color"] == "#4F2762"

    # For a nested crop, the source should only see the intersection.
    border = shot(single, region=rect(27, 10, 8, 6))
    step, = samples(border, src)
    assert step["request"]["region"] == rect(30, 12, 5, 4) and step["bytes"] == 5*4*5, step
    assert not samples(shot(single, region=rect(144, 0, 5, 3)), src)

    checks = 0
    regions = [area, point, rect(27, 10, 8, 6), rect(5, 12, 35, 7), rect(99, 64, 6, 5),
               rect(0, 0, 1, 1), rect(W-1, H-1, 1, 1), rect(0, 0, W, H)]
    for dx, dy in [(0, 0), (11, -4), (-3.5, 4.25), (0, -.5), (11.5, 0), (W*1.5, 0)]:
        call("patch", id=single, patches=[dict(op="replace", path="/layers/@plate/"+key, value=value)
                                          for key, value in (("x", dx/W), ("y", dy/H))])
        frame = image(single)
        for region in regions:
            w, h = region["width"], region["height"]
            x, y = region["x"], region["y"]
            result = shot(single, region=region)
            raw = result["summary"]["layers"][0]["pixels"]
            expected = b"".join(frame[4*(j*W+x):4*(j*W+x+w)] for j in range(y,y+h))
            assert raw["bytes"] == len(expected) and raw["sha256"] == hashlib.sha256(expected).hexdigest(), (dx,dy,region)
            for sample in samples(result, flat):
                assert sample["bytes"] <= (w+1)*(h+1)*4, sample
            checks += w*h
    return dict(styleBytes=styles["stats"]["bytes"], pointBytes=one["bytes"],
                opacityVoiceBytes=samples(tint,tone)[0]["bytes"],
                stale=[conflict["staleReason"],binding["staleReason"]],
                clippingIntersection=step, comparedPixels=checks)


def run(exe, runtime, plugins):
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        work = Path(tmp)
        archive = fixture(work)
        probe = inspector(work)
        prepare_services(exe, work / 'home', runtime=runtime)
        client = Client(exe, home=work / "home", mode="isolated")
        client.env.update(CUTRANS_HOME=tmp+"/home", HOME=tmp, CFFIXED_USER_HOME=tmp, TMPDIR=tmp+"/",
                          CUTRANS_RUNTIME=str(runtime))
        with client as c:
            for name in ["ct.media", "ct.layers", "ct.curve", "ct.canvas", "ct.canvas.editor", "ct.canvas.image", "ct.rig",
                         "ct.score.sheet", "ct.score.voice", "ct.score"]:
                c.call("install", path=str(plugins / (name + ".cti")))
            c.call("install", path=str(archive))
            c.call("install", path=str(probe))
            return test(c)


if __name__ == "__main__":
    report = run(*(Path(p).resolve() for p in sys.argv[1:4]))
    print(json.dumps(report, ensure_ascii=False))
    (Path(os.environ["CUTRANS_PROOF_DIR"])/"layer-demand.json").write_text(json.dumps(report,indent=2))
