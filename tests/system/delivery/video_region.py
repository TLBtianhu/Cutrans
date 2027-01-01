"""Cross-check packed and full-frame RGBA delivery, including nested temporal sampling."""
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
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services
from sdk_fixture import dependency

ROOT = Path(__file__).resolve().parents[3]
W, H = 160, 90


def png(w, h):
    def part(name, data):
        return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))
    data = b"".join(b"\0" + bytes((13*x+31*y+j*73) % 256 for x in range(w) for j in range(4))
                    for y in range(h))
    return (b"\x89PNG\r\n\x1a\n" + part(b"IHDR", struct.pack(">2I5B", w, h, 8, 6, 0, 0, 0)) +
            part(b"IDAT", zlib.compress(data)) + part(b"IEND", b""))


def pixels(r):
    data = base64.b64decode(r["image"], validate=True)
    w, h = struct.unpack_from(">2I", data, 16)
    assert (w, h) == (r["width"], r["height"])
    body, pos = b"", 8
    while pos < len(data):
        n, key = struct.unpack_from(">I4s", data, pos)
        if key == b"IDAT":
            body += data[pos+8:pos+8+n]
        pos += n + 12
    stride = 4*w+1
    buf = zlib.decompress(body)
    assert len(buf) == stride*h and not any(buf[::stride])
    return b"".join(buf[j+1:j+stride] for j in range(0, len(buf), stride))


def crop(buf, stride, x, y, w, h):
    return b"".join(buf[(j*stride+x)*4:(j*stride+x+w)*4] for j in range(y, y+h))


def packages(work, sdk, plugins):
    author = ROOT / "examples/time_mapping"
    sources = [dependency(sdk, "ct.media"), dependency(sdk, "ct.curve"),
               *(ROOT/"plugins/src"/name for name in ("ct.decode", "ct.decode.image", "ct.decode.video",
                                                       "ct.edit", "ct.process", "ct.picture")),
               *(author/d for d in ("iris", "iris/wheel", "orbit", "reed/reed.slitscan", "reed/reed.gate"))]
    libs = {}
    for directory in sources:
        spec = json.loads((directory/"plugin.json").read_bytes())
        name = spec["name"]
        libs[name] = directory
        if plugins and name.startswith("ct."):
            yield plugins/(name + ".cti")
            continue
        archive = work/(name + ".cti")
        command = [sys.executable, "-B", sdk/"pack.py", directory, archive]
        for dep in spec.get("requires", []):
            command.extend(["--lib", libs[dep]])
        subprocess.run(command, cwd=work, check=True, stdout=subprocess.DEVNULL)
        yield archive


def exercise(work, host, runtime, sdk, plugins):
    from client import Client, ToolError
    from delivery.signal_av import assets, pcm
    files = list(packages(work, sdk, plugins))
    prepare_services(host, work / 'home', runtime=runtime)
    client = Client(host, mode="isolated", home=work/"home")
    client.env.update(CUTRANS_RUNTIME=str(runtime), HOME=str(work), TMPDIR=str(work)+"/")
    report = {"packages": {path.stem: hashlib.sha256(path.read_bytes()).hexdigest() for path in files},
              "host": hashlib.sha256(host.read_bytes()).hexdigest(), "checks": 0}
    with client as c:
        for archive in files:
            c.call("install", path=str(archive))
        space = c.call("blank")["space"]
        def call(op, **kw):
            return c.call(op, space=space, **kw)
        def make(plugin, **values):
            return call("create", plugin=plugin, values=values)["id"]
        def read(i, w=W, h=H, **kw):
            return call("observe", id=i, stats=True, request=dict(width=w, height=h, t=kw.pop("t",.125), **kw))
        def validate(i, w=W, h=H, fallback=False, **kw):
            full = read(i, w, h, **kw)
            frame = pixels(full)
            results = []
            for x, y, rw, rh in [(0, 0, 1, 1), (w-1, h-1, 0, 0), (7, 0, 0, 6),
                                  (0, 9, 8, 0), (9, 7, 11, 13), (w//3-2, h//3-1, w//2, h//2)]:
                area = dict(x=x, y=y, width=rw, height=rh)
                rw, rh = rw or w-x, rh or h-y
                local = read(i, w, h, region=area, **kw)
                assert local["request"]["region"] == area
                assert (local["width"], local["height"]) == ((w,h) if fallback else (rw,rh))
                actual = pixels(local)
                expected = frame if fallback else crop(frame,w,x,y,rw,rh)
                assert actual == expected, (i,w,h,area,sum(a!=b for a,b in zip(actual, expected)))
                assert local.get("audio") == full.get("audio")
                report["checks"] += 1
                results.append(local["stats"])
            return full["stats"], results
        def fixture(w,h):
            path = work/f"pattern-{w}x{h}.png"
            path.write_bytes(png(w,h))
            return call("asset.import", path=str(path))["id"]
        data = fixture(W,H)
        image = make("ct.decode.image", asset=data)
        av = make("ct.decode", asset=data)
        video = make("ct.decode.video", asset=data)
        for w,h in ((W,H),(71,51),(245,143),(161,89)):
            validate(image,w,h)
        validate(video)
        validate(av,signal="both",frames=513)
        _, wav = assets(work)
        tone = make("ct.decode", asset=call("asset.import",path=str(wav))["id"])
        timeline = make("ct.edit", duration=.36, tracks=[
            dict(clips=[dict(source=image, duration=.1875),
                        dict(source=image, start=.1875, duration=.1875, opacity=.3)]),
            dict(clips=[dict(source=tone, opacity=0)])])
        job = call("job.start", id=timeline, name="export", args=dict(width=W, height=H, fps=24))["job"]
        deadline = time.monotonic() + 20
        while True:
            status = call("job.status",job=job)
            if status["status"] == "ready":
                break
            assert status["status"] in ("queued","running") and time.monotonic() < deadline, status
            time.sleep(.02)
        movie, = call("job.commit", job=job)["createdAssets"]
        rendered = make("ct.decode",asset=movie)
        assert any(pcm(read(rendered, signal="audio", frames=513)))
        validate(rendered,signal="both",frames=513)
        validate(rendered,131,67,signal="both",frames=513)
        for region in (dict(x=W),dict(x=W-1,width=2),dict(height=H+1),dict(y=-1),dict(x=1.5)):
            try:
                read(av,region=region)
            except ToolError:
                continue
            raise AssertionError(region)
        report["invalid"] = 5
        def edit(src,**params):
            return make("ct.edit",tracks=[dict(clips=[dict(source=src,**params)])])
        for params in ({}, dict(scale=1.6,x=.12), dict(angle=28,scale=.85,y=-.1),
                       dict(enter="spin",enterTime=.5), dict(enter="wipe",enterTime=.3)):
            target = edit(av,**params)
            validate(target,signal="both",frames=511)
        direct = edit(edit(video))
        f, tiles = validate(direct,signal="image")
        assert tiles[0]["bytes"] == 12 and f["bytes"] == W*H*4*3
        report["nested"] = dict(full=f, point=tiles[0])
        validate(make("ct.process",source=av,mask=image), signal="image")
        process = make("ct.process",source=av,mask=image,fps=25)
        effect = make("ct.picture",source=av,chain=[dict(effect="blur")])
        for src in (effect,process):
            validate(src,fallback=True,signal="image")
            validate(edit(src,scale=1.34,x=-.2),signal="image")
        # Three independent SDK plugins: a horizontal exposure over a ring clock
        # over repeated sampling of the same vertical strip on a calibration film.
        gate = make("reed.gate")
        scan = make("reed.slitscan",source=gate,bands=3,step=125)
        orbit = make("orbit.iris",source=scan)
        final = make("iris.slit",source=orbit,axis="y",bands=3,span=.5,center=.45)
        full, tiles = validate(final)
        assert tiles[0]["renders"] == 4 and tiles[0]["bytes"] == 16
        assert full["bytes"] < full["renders"]*4*W*H
        report["authors"] = dict(full=full,point=tiles[0])
        report["authors"]["comparison"] = read(final, t=2.25)["stats"]
        wheel = make("iris.wheel")
        first = make("iris.slit",source=wheel,bands=5,span=1,center=.68)
        validate(make("iris.slit",source=first,bands=3,axis="y"), 139,87)
        print(report["checks"],"ROI comparisons;",full["renders"],"renders,",full["bytes"],"bytes for three clocks")
    return report


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    for name in ("host", "runtime", "sdk", "plugins"):
        p.add_argument("--"+name, type=lambda s: Path(s).resolve(), required=name!="plugins")
    args = p.parse_args()
    sys.path.insert(0,str(args.sdk))
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as d:
        report = exercise(Path(d),**vars(args))
    (Path(os.environ["CUTRANS_PROOF_DIR"])/"video-region.json").write_text(json.dumps(report,indent=2)+"\n")
