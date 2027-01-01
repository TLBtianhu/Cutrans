#!/usr/bin/env python3
"""A strict independent source checks rig demand, clipping, masks and coordinates."""
import argparse
import base64
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services
from sdk_fixture import copy_sdk
from packages.picture import W, H, unpng
from client import Client, ToolError

ROOT = Path(__file__).resolve().parents[3]

# Each source pixel encodes its global position. In strict mode even asking
# for a full-size projection or for a transform-only parent is an error.
PRODUCER = r'''
#include "layers/Layers.h"
CTV ct_render(CT *c, CTV v) {
    CTV q=c->request, keys=c->get(q,"layerKeys");
    CTRegion r;
    if (!ct_region(c,q,&r)) return c->fail(c,"invalid tile");
    if (c->number(c->get(v,"strict"))) {
        if (!c->count(keys) || (!ct_layers_style_only(c,q) && r.width*r.height>1024))
            return c->fail(c,"oversized request");
        for (size_t i=0;i<c->count(keys);++i)
            if (!strcmp(c->text(c->at(keys,i)),"spare")) return c->fail(c,"spare layer read");
    }
    CTV out=ct_layers_begin(c,c->get(v,"layers"),q), rows=c->get(out,"layers");
    for (size_t i=0;i<c->count(rows);++i) {
        CTV row=c->at(rows,i);
        CTLayerStyle style;
        if (!ct_layers_style(c,row,&style)) return NULL;
        if (!ct_layers_wants_pixels(c,q,style)) continue;
        const char *id=c->text(c->get(row,"$id"));
        int a=!strcmp(id,"base") ? 128 : !strcmp(id,"wash") ? 160 : 192;
        void *img=NULL, *mask=NULL;
        CTV pix=c->buffer(c,(size_t)r.width*r.height*4,&img);
        CTV cov=c->buffer(c,(size_t)r.width*r.height,&mask);
        if (!img || !mask) return NULL;
        for (int y=0;y<r.height;y++) for (int x=0;x<r.width;x++) {
            size_t at=(size_t)y*r.width+x;
            uint8_t *p=(uint8_t *)img+4*at;
            p[0]=(uint8_t)(x+r.x); p[1]=(uint8_t)(y+r.y); p[2]=id[0]; p[3]=255;
            ((uint8_t *)mask)[at]=(x+r.x<20 ? 0 : a);
        }
        c->put(c,row,"pixels",pix);
        c->put(c,row,"mask",cov);
    }
    return out;
}
// Display the requested raw pixels, even when their layer is hidden.
CTV ct_play(CT *c, CTV projection) {
    CTV rows=c->get(projection,"layers");
    if (c->count(rows)!=1) return c->fail(c,"expected one raw layer");
    return c->get(c->at(rows,0),"pixels");
}
'''


def fixture(work, sdk_source=ROOT / "sdk"):
    sdk = copy_sdk(sdk_source, work / "SDK")
    src = work / "probe.tiles"
    src.mkdir()
    style = dict(name=dict(type="string"), visible=dict(type="boolean", default=True),
                 opacity=dict(type="number", default=1), clip=dict(type="boolean"))
    fields = dict(strict=dict(type="boolean"), layers=dict(type="array", identity=True, label="name",
                  items=dict(type="object", fields=style)))
    manifest = dict(name=src.name, title="Independent layers", abi=49,
                    requires=["ct.layers"], link=["ct.layers"], projection="ct.layers",
                    player={"for": "ct.layers", "as": "image"}, publish=dict(layers=dict(path="/layers")),
                    schema=dict(type="object", fields=fields))
    (src / "plugin.c").write_text(PRODUCER)
    (src / "plugin.json").write_text(json.dumps(manifest))
    archive = work / "tiles.cti"
    subprocess.run([sys.executable, "-B", sdk / "pack.py", src, archive, "--lib", sdk / "deps/ct.layers"],
                   cwd=work, check=True, stdout=subprocess.DEVNULL)
    return archive


def row(key, **fields):
    return {"$id": key, "name": key, **fields}


def layer(key):
    return dict(collection="layers", key=key)


def pixel(frame, x, y):
    i = (W * y + x) * 4
    return tuple(frame[i:i + 4])


def test(c, space):
    def call(tool, **args):
        return c.call(tool, space=space, **args)

    def make(plugin, **v):
        return call("create", plugin=plugin, values=v)["id"]

    def put(i, path, value):
        call("patch", id=i, patches=[dict(op="replace", path=path, value=value)])

    def observe(i, *, keys=(), region=None, t=0., player="ct.canvas"):
        q = dict(width=W, height=H)
        options = {}
        if player:
            options["player"] = player
            q["layerKeys"] = keys
            q["t"] = t
        if region:
            q["region"] = region
        shot = call("observe", id=i, request=q, **options)
        return unpng(base64.b64decode(shot["image"]))

    def locate(i, path="/source", t=1., *, position=None, **request):
        if position is None:
            position = {k: request.pop(k) for k in ("x", "y", "signal") if k in request}
            if t is not None:
                position["t"] = t
            if "x" in position:
                position.update(width=W, height=H)
        return call("locate", id=i, path=path, request=dict(position=position, **request))["positions"]

    def reject(fn, reason):
        try:
            fn()
        except ToolError as exc:
            assert reason in str(exc), exc
        else:
            raise AssertionError(f"expected {reason}")

    # Source clips 'wash' to an invisible 'old'. Rebinding the parts puts
    # 'base' below 'wash'; clipping must be evaluated in that new order.
    layers = [row("spare"), row("old", visible=False), row("wash", clip=True),
              row("tile", clip=True), row("base", opacity=.5)]
    src = make("probe.tiles", layers=layers)
    parts = [row("joint", layer="spare"), row("lower", layer="base"),
             row("mid", layer="wash"), row("upper", layer="tile", parent="joint"),
             row("copy", layer="tile"), row("ghost", layer="old"), row("empty")]
    controls = [row("move", value=1.), row("blink", keys=[dict(t=0, value=0), dict(t=1, value=1)])]
    poses = [dict(control="move", part="joint", x=.075)]
    swaps = [dict(control="blink", part="mid", to=.5)]
    rig = make("ct.rig", source=src, parts=parts, controls=controls, poses=poses, swaps=swaps)
    frame = observe(rig, keys=["upper"])
    # round(128*.5) = 64, round(160*64/255) = 40, round(192*40/255) = 30
    assert pixel(frame, 80, 45) == (68, 45, ord("t"), 30), pixel(frame, 80, 45)
    assert not any(observe(rig, keys=["upper"], t=1))
    assert observe(rig, keys=["upper", "upper"]) == frame
    assert pixel(observe(rig, keys=["ghost"], player="probe.tiles"), 80, 45) == (80, 45, ord("o"), 255)
    assert not any(observe(rig, keys=["ghost"]))
    assert not any(observe(rig, keys=["empty"]))
    # The raw alpha of every test pixel is 255. At this point the mid and
    # upper parts contribute 40 and 30, so the editor must select 'lower'.
    call("view", id=rig, editor="ct.rig.editor/main",
         settings=dict(tool="pose", control="move", part="joint", trial=True, value=1))
    shot = call("observe", id=rig, editor="ct.rig.editor/main", request=dict(t=0., width=W, height=H))
    for phase in ("down", "up"):
        call("pointer", observation=shot["observation"], phase=phase, x=60, y=25)
    picked = call("state")["view"]["settings"]["part"]
    assert picked == "lower", picked
    reject(lambda: observe(rig, keys=["missing"]), "部件键")
    # Use distinct compositions so memoizing a prior frame cannot hide a
    # position-based random seed. The exposure changes within the interval.
    eyelid = [row("other"), row("lid", auto="blink", every=.5)]
    def blink(rows):
        i = make("ct.rig", source=src, parts=[row("eye", layer="base")], controls=rows,
                 poses=[dict(control="lid", part="eye", opacity=.05)])
        return [pixel(observe(i, keys=["eye"], t=j/40.), 80, 45) for j in range(20)]
    original = blink(eyelid)
    assert len(set(original)) > 1 and original == blink(eyelid[::-1])
    print("blink stays animated and identical after control reorder")
    # A full-frame reference is captured while reads are unrestricted.
    angle = poses + [dict(control="move", part="upper", angle=25, sx=1.2, sy=.8),
                     dict(control="move", part="mid", x=-.017, angle=-17)]
    put(rig, "/poses", angle)
    rotated = observe(rig, keys=["upper"])
    assert rotated != frame
    put(src, "/strict", True)
    reject(lambda: observe(rig, keys=["upper"]), "oversized request")
    reject(lambda: observe(rig, keys=["joint"], region=dict(x=80, y=45, width=1, height=1)), "spare layer read")
    tested = 0
    for x, y, w, h in [(67, 39, 19, 13), (0, 0, 18, 12), (159, 89, 1, 1),
                       (20, 36, 15, 15), (116, 77, 17, 13), (78, 43, 1, 1)]:
        region = dict(x=x, y=y, width=w, height=h)
        tile = observe(rig, keys=["upper"], region=region)
        expected = bytearray(len(rotated))
        for j in range(y, y+h):
            start = (j*W+x)*4
            expected[start:start+w*4] = rotated[start:start+w*4]
        assert tile == expected, (region, next(i for i, (a,b) in enumerate(zip(tile,expected)) if a!=b))
        tested += w*h
    print(f"strict upstream, clipping in part order, A8 mask, swaps, hidden raw, {tested} tile pixels OK")

    # A known part carries a unique branch even when a layer is reused.
    assert locate(rig) == [dict(position=dict(t=1))]
    hit, = locate(rig, member=layer("upper"), x=77.5, y=46)
    assert hit["member"] == layer("tile") and hit["branch"] == "upper", hit
    both = locate(rig, member=layer("tile"), reverse=True)
    assert [p["member"] for p in both] == [layer("upper"), layer("copy")], both
    back, = locate(rig, **hit, reverse=True)
    assert back["member"] == layer("upper") and math.hypot(back["position"]["x"]-77.5, back["position"]["y"]-46) < 1.e-7, back
    assert not locate(rig, member=layer("empty"))
    assert not locate(rig, member=layer("upper"), branch="copy")
    put(rig, "/poses", poses)
    moved, = locate(rig, member=layer("upper"), x=80, y=45)
    assert moved["position"]["x"] == 68 and moved["position"]["y"] == 45
    region = dict(x=71, y=36, width=14, height=12)
    flat = make("ct.canvas.image", source=rig, layer="upper", region=region)
    assert pixel(observe(flat, player=None), 80, 45) == pixel(frame, 80, 45)
    # The static projection samples the rig at its default. The caller's
    # playhead cannot select another animation frame through this edge.
    static, = locate(flat, t=None, x=80, y=45)
    assert static == dict(member=layer("upper"), position=dict(x=80, y=45, width=W, height=H))
    assert locate(flat, t=1, x=80, y=45) == [static]
    assert locate(flat, t=0, x=80, y=45, reverse=True, member=layer("upper")) == [
        dict(position=static["position"])]
    assert not locate(flat, t=1, x=80, y=45, reverse=True, member=layer("upper"))
    assert not locate(flat, x=85, y=45)
    canvas = make("ct.canvas", layers=[row("left", image=flat, x=.125, y=-.1)])
    origin, = locate(canvas, "/layers/@left/image", x=100, y=36)
    assert origin["position"] == static["position"]
    hidden, = locate(canvas, "/layers/@left/image", x=80, y=45, reverse=True)
    assert hidden == dict(member=layer("left"), position=dict(x=100, y=36, width=W, height=H))
    slot = dict(observer="rig", viewId="picture")
    placement = dict(t=.016, x=100, y=36, width=W, height=H)
    still = call("nav.enter", **slot, id=canvas, path="/layers/@left/image", request=dict(position=placement))
    assert still["position"] == static["position"]
    moved = call("nav.back", **slot, request=dict(sync=True, position=dict(still["position"], x=81)))
    assert moved["position"] == dict(placement, x=101) and moved["member"] == layer("left")
    for i, path, x, y, member, target, expected in [
        (canvas, "/layers/@left/image", 100, 36, "left", flat, (80,45)),
        (flat, "/source", 80, 45, None, rig, (80,45)),
        (rig, "/source", 80, 45, "upper", src, (68,45)),
    ]:
        sample = dict(position=dict(x=x, y=y, width=W, height=H)) if i == canvas else {}
        if member:
            sample["member"] = layer(member)
        step = call("nav.enter", **slot, id=i, path=path, request=sample)
        assert step["id"] == target and (step["position"]["x"], step["position"]["y"]) == expected, step
        if i == flat:
            assert step["position"] == static["position"]
    step = call("nav.back", **slot, request=dict(position=dict(t=4), sync=True))
    assert step["id"] == rig and step["position"]["t"] == 4, step
    parked = call("nav.state", **slot)
    reject(lambda: call("nav.back", **slot, request=dict(sync=True)), "NoLocation")
    assert call("nav.state", **slot) == parked
    restored = call("nav.back", **slot)
    assert restored["id"] == flat and restored["position"] == static["position"], restored
    origin = call("nav.back", **slot)
    assert origin["id"] == canvas and origin["position"] == dict(x=100, y=36, width=W, height=H)
    puppet = make("ct.puppet", source=rig, pins=[{"$id":"top", **dict(layer="upper", x=.5, y=.5, radius=.4,
                                                     keys=[dict(t=1, x=.55, y=.5)])}])
    video = make("ct.puppet.video", source=puppet)
    assert locate(video, x=88, y=45) == [dict(position=dict(t=1, x=88, y=45, width=W, height=H))]
    pin = dict(collection="pins", key="top")
    reject(lambda: locate(puppet, member=layer("upper")), "MissingLocationMember")
    for t in (.5, 1.):
        tip, = locate(puppet, t=t, member=pin, x=80+8*t, y=45)
        assert tip["member"] == layer("upper") and tip["branch"] == "top"
        assert math.hypot(tip["position"]["x"]-80, tip["position"]["y"]-45) < 1.e-7, tip
        undo, = locate(puppet, **tip, reverse=True)
        assert undo["member"] == pin
        assert locate(puppet, member=layer("upper"), reverse=True) == [dict(position=dict(t=1), branch="top",member=pin)]
        assert locate(puppet, member=layer("lower"), reverse=True) == [dict(position=dict(t=1))]
        assert math.hypot(undo["position"]["x"]-80-8*t, undo["position"]["y"]-45) < 1.e-7, undo
    print("branch disambiguation, affine transforms, crop, translation, pin mesh and reverse OK")

    # The same sound drives two delayed poses and an immediate swap.
    # Reading the delayed controls uses an 80 ms analysis window, but the
    # cursor follows its centre, never the first sample of that window.
    sheet = make("ct.score.sheet", bpm=60, notes=[dict(beat=1, duration=1, pitch=60, velocity=120)])
    voice = make("ct.score", source=sheet, instrument="organ", release=.02)
    delayed = [row("a", layer="base", lag=.25), row("b", layer="wash", lag=.5)]
    moving = [dict(control="sound", part="a", x=.1), dict(control="sound", part="b", y=.1),
              dict(control="sound", part="a", opacity=.7)]
    sound = make("ct.rig", source=src, parts=delayed, controls=[row("sound", auto="sound", source=voice)],
                 poses=moving, swaps=[dict(control="sound", part="b", to=.5)])
    path = "/controls/@sound/source"
    points = locate(sound, path, t=2, signal="audio")
    assert points == [dict(position=dict(t=1.75, signal="audio"), branch="pose/a"), dict(position=dict(t=1.5, signal="audio"), branch="pose/b"),
                      dict(position=dict(t=2, signal="audio"), branch="swap/b")], points
    assert locate(sound, path, t=2, member=layer("b")) == points[1:]
    assert locate(sound, path, t=2, branch="swap/b") == [points[2]]
    assert not locate(sound, path, t=2, branch="pose/removed")
    unknown, = locate(sound, member=layer("a"), x=72, y=45)
    assert unknown == dict(position=dict(t=1), member=layer("base"), branch="a"), unknown
    point = dict(x=80, y=45, width=1, height=1)
    early = pixel(observe(sound, keys=["a"], t=1.10, region=point), 80, 45)
    late = pixel(observe(sound, keys=["a"], t=1.50, region=point), 80, 45)
    assert early[0] == 80 and late[0] < early[0] and late[3] < early[3], (early, late)
    slot = dict(observer="rig", viewId="audio")
    request = dict(position=dict(t=2, signal="audio"))
    pending = call("nav.enter", **slot, id=sound, path=path, request=request)
    assert pending["ambiguous"] and pending["positions"] == points, pending
    assert call("nav.state", **slot)["depth"] == 0
    child = call("nav.enter", **slot, id=sound, path=path, revision=pending["revision"],
                 request=dict(request, choice=1))
    assert child["id"] == voice and child["position"]["t"] == 1.5 and child["branch"] == "pose/b", child
    put(sound, "/parts", delayed[::-1])
    previous = call("nav.back", **slot, request=dict(position=dict(t=3.5), sync=True))
    assert previous["id"] == sound and previous["position"]["t"] == 4, previous
    put(sound, "/controls/@sound/auto", "none")
    assert not locate(sound, path, t=2)
    print("audio-driven branches, lag, ambiguous navigation and reverse after reorder OK")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("host", type=Path)
    parser.add_argument("runtime", type=Path)
    parser.add_argument("plugins", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"], prefix="rig-demand-") as tmp:
        work = Path(tmp)
        archive = fixture(work)
        prepare_services(args.host.resolve(), work / 'home', runtime=args.runtime)
        c = Client(args.host.resolve(), home=work / "home", mode="isolated")
        c.env.update(CUTRANS_HOME=tmp+"/home", HOME=tmp, CFFIXED_USER_HOME=tmp, TMPDIR=tmp+"/",
                     CUTRANS_RUNTIME=str(args.runtime.resolve()))
        with c:
            for name in ["ct.media", "ct.layers", "ct.curve", "ct.canvas", "ct.canvas.image",
                         "ct.rig", "ct.rig.editor", "ct.puppet", "ct.puppet.video", "ct.score.sheet", "ct.score.voice", "ct.score"]:
                c.call("install", path=str((args.plugins / f"{name}.cti").resolve()))
            c.call("install", path=str(archive))
            test(c, c.call("blank")["space"])


if __name__ == "__main__":
    main()
