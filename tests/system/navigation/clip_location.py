#!/usr/bin/env python3
"""Use public MCP calls to compare clip mapping with actual rendered pixels and PCM."""
import argparse
import base64
import json
import math
import os
from pathlib import Path
import struct
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import install_packages, prepare_services

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "sdk"))
from client import Client
from packages.picture import W, H, png, unpng


def row(key, **fields):
    return {"$id": key, **fields}


def check(c, plugins, tmp):
    install_packages(c, plugins, "ct.space", "ct.edit", "ct.decode.image", "ct.score", "ct.wavefx", "ct.fx.ducker",
                     "ct.rack", "ct.picture", "ct.process", "ct.analysis", "ct.subtitle")
    space = c.call("blank")["space"]
    call = lambda op, /, **k: c.call(op, space=space, **k)
    make = lambda plugin, **values: call("create", plugin=plugin, values=values)["id"]
    path = "/tracks/@base/clips/@cut/source"

    def hit(i, t, route=path, **q):
        options = {k: q.pop(k) for k in ("reverse", "branch") if k in q}
        return call("locate", id=i, path=route, request=dict(position=dict(t=t, **q), **options))

    def at(i, t, route=path, **q):
        return hit(i, t, route, **q)["positions"]

    def frame(i, t, av=True):
        req = dict(t=t, width=W, height=H)
        if av:
            req["signal"] = "image"
        return unpng(base64.b64decode(call("observe", id=i, request=req)["image"]))

    # Both references have the same source AND the same clip key. Only the
    # combination of track and clip identifies the occurrence.
    model = make("ct.space", camera=dict(keys=[dict(t=0), dict(t=10, yaw=120)]))
    def clip(source, start, offset, speed, **extra):
        return row("cut", source=source, start=start, duration=6, speed=speed, **{"in": offset}, **extra)

    def edit(p):
        return make("ct.edit", duration=20, tracks=[row("base", clips=[p])])

    mid = edit(clip(model, 5, 2, .5))
    first = row("other", clips=[clip(mid, 10, 8, .25)], muted=True)
    second = row("base", clips=[clip(mid, 10, 3, 2)])
    film = make("ct.edit", duration=15, tracks=[first, second])
    top = hit(film, 12)
    assert top["mode"] == "custom" and top["source"] == mid
    assert top["positions"] == [dict(position=dict(t=7), branch="cut")], top
    other = path.replace("@base", "@other")
    assert at(film, 12, other) == [dict(position=dict(t=8.5), branch="cut")]
    assert at(film, 12, other, width=W, height=H, x=60, y=30) == []
    assert at(film, 12, branch="elsewhere") == []
    assert at(film, 10)[0]["position"]["t"] == 3 and at(film, 9.999) == []
    assert at(film, 15) == [] and at(film, 13, reverse=True) == []
    assert at(mid, 11) == [] and at(mid, 5, reverse=True) == []
    child = hit(mid, top["positions"][0]["position"]["t"])
    assert child["source"] == model and child["positions"] == [dict(position=dict(t=3), branch="cut")]
    assert at(mid, 3, reverse=True, branch="cut")[0]["position"]["t"] == 7
    assert at(film, 7, reverse=True, branch="cut")[0]["position"]["t"] == 12
    assert hit(film, 12)["revision"] == top["revision"]
    assert frame(film, 12) == frame(model, 3, False) != frame(model, 4, False)
    # Walk to the model, then reorder its grandparent's tracks while the
    # model is open. A synced return follows the same stable occurrence.
    view = dict(observer="artist", viewId="camera")
    parent = call("nav.enter", **view, id=film, path=path, request=dict(position=dict(t=12)), revision=top["revision"])
    assert (parent["id"], parent["position"]["t"]) == (mid, 7)
    opened = call("nav.enter", **view, id=mid, path=path)
    assert (opened["id"], opened["position"]["t"], opened["depth"]) == (model, 3, 2)
    values = call("read", id=film)["value"]
    call("patch", id=film, patches=[dict(op="replace", path="/tracks", value=values["tracks"][::-1])])
    assert at(film, 12) == top["positions"]
    parent = call("nav.back", **view, request=dict(sync=True, position=dict(t=3.5)))
    assert (parent["id"], parent["position"]["t"]) == (mid, 8)
    returned = call("nav.back", **view, request=dict(sync=True))
    assert (returned["id"], returned["position"]["t"], returned["depth"]) == (film, 12.5, 0)
    assert frame(film, returned["position"]["t"]) == frame(model, 3.5, False)

    # The reference colour encodes its original pixel coordinate. Compare
    # lookup with a real frame under animated translation, rotation and wipe.
    pixels = bytes(v for y in range(H) for x in range(W) for v in (x, y, 200, 255))
    image = tmp / "colour.png"
    image.write_bytes(png(pixels))
    still = make("ct.decode.image", asset=call("asset.import", path=str(image))["id"])
    move = edit(clip(still, 1, 2, .5, angle=90, keys=[dict(t=0, x=0, ease="linear"), dict(t=2, x=.25)]))
    point = dict(width=W, height=H, x=93.5, y=50.5)
    mapped, = at(move, 2, **point)
    assert (mapped["position"]["x"], mapped["position"]["y"], mapped["position"]["t"]) == (85.5, 51.5, 2.5), mapped
    offset = 4 * (50 * W + 93)
    assert frame(move, 2)[offset:offset+4] == bytes((85, 51, 200, 255))
    back, = at(move, **mapped["position"], branch=mapped["branch"], reverse=True)
    assert back["position"]["t"] == 2 and all(math.isclose(back["position"][f], point[f]) for f in ("x", "y"))
    assert at(move, 2, **dict(point, x=0)) == []
    # A nearest-neighbour boundary. Using (x-left)/scale here and centre
    # coordinates in the query used to select adjacent pixels at scale .7.
    plain = edit(clip(still, 1, 0, 1, scale=.7))
    sample, = at(plain, 2, width=W, height=H, x=27.5, y=45.5)
    offset = 4 * (45 * W + 27)
    assert frame(plain, 2)[offset:offset+2] == bytes(math.floor(sample["position"][k]) for k in ("x", "y"))
    wipe = edit(clip(still, 1, 0, 1, enter="wipe", enterTime=2, way=0))
    assert at(wipe, 2, **dict(point, x=20)) and not at(wipe, 2, **dict(point, x=140))

    # Nested seconds, not sample numbers. The composed speed is exactly one.
    score = make("ct.score.sheet", bpm=60, notes=[dict(beat=1, duration=4, pitch=65)])
    tone = make("ct.score", source=score, instrument="organ")
    wave = make("ct.wavefx", source=tone)
    ducker = make("ct.fx.ducker")
    rack = make("ct.rack", source=wave, chain=[row("bus", effect="processor", processor=ducker, side=tone)])
    inner = edit(clip(rack, 5, 2, .5))
    outer = edit(clip(inner, 10, 3, 2))
    direct = edit(clip(rack, 0, 0, 1))
    rates = (44100, 48000, 96000)
    for rate in rates:
        sound = dict(signal="audio", rate=rate)
        t = at(inner, at(outer, 12, **sound)[0]["position"]["t"], **sound)[0]["position"]["t"]
        assert t == 3
        def pcm(i, sec):
            req = dict(t=sec, frames=128, **sound)
            data = base64.b64decode(call("observe", id=i, request=req)["audio"])
            return data[data.index(b"data") + 8:]
        chunk = pcm(outer, 12)
        assert chunk == pcm(direct, t) and max(map(abs, struct.unpack("<256f", chunk))) > 1e-5

    # Every identity declaration is exercised through its real projection.
    picture = make("ct.picture", source=model, chain=[row("fx", effect="matte", matte=dict(source=still))])
    process = make("ct.process", source=film, mask=still)
    analysis = make("ct.analysis", source=tone, start=2, end=4)
    subtitle = make("ct.subtitle", audio=wave)
    refs = [(wave, "/source", tone), (rack, "/source", wave), (rack, "/chain/@bus/processor", ducker),
            (rack, "/chain/@bus/side", tone), (analysis, "/source", tone), (subtitle, "/audio", wave),
            (picture, "/source", model), (picture, "/chain/@fx/matte/source", still),
            (process, "/source", film), (process, "/mask", still)]
    for i, route, source in refs:
        for reverse in (False, True):
            r = hit(i, 3.25, route, reverse=reverse)
            assert r["mode"] == "identity" and r["source"] == source and r["positions"] == [dict(position=dict(t=3.25))], r
    return dict(threeDSeconds=[12, 7, 3], syncedAfterReorder=[3.5, 8, 12.5], sampleRates=rates,
                sampleFramesComparedPerRate=128, identityRefs=len(refs), sourcePoint=mapped)


def main():
    parser = argparse.ArgumentParser()
    for name in ("host", "runtime", "plugins"):
        parser.add_argument(name, type=Path)
    opts = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="cutrans-clip-", dir=os.getenv("CUTRANS_SCRATCH_DIR")) as tmp:
        prepare_services(opts.host.resolve(), Path(tmp) / 'home', runtime=opts.runtime, services=("mcp", "encode.png", "encode.wav"))
        c = Client(opts.host.resolve(), home=Path(tmp) / "home", mode="isolated")
        c.env.update(HOME=tmp, CFFIXED_USER_HOME=tmp, TMPDIR=tmp + "/", CUTRANS_RUNTIME=str(opts.runtime.resolve()))
        with c:
            print(json.dumps(check(c, opts.plugins, Path(tmp)), ensure_ascii=False))


if __name__ == "__main__":
    main()
