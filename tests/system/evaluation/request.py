"""Compare identical producers with and without declared layout arguments.

Run in a managed task with --release DIR. The probes use only the extracted
SDK. No GUI, media encoder, production profile or earlier build is required.
"""
import argparse
import base64
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
from statistics import median
import subprocess
import sys
import tempfile
from time import perf_counter_ns
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from frontends.runtime import Peer
from sdk_fixture import copy_sdk


# The two packages have identical code and logic. Only the second format
# declares the four parameters, which this particular calculation never uses.
DATA = r'''
CTV ct_render(CT *c, CTV values) {
    int station = c->number(c->get(c->request,"station"));
    double x = (station + c->number(c->get(values,"offset"))) / 100.0;
    for (int i=0; i<8192; ++i) x = 3.65 * x * (1.0 - x);
    CTV r = c->object(c);
    c->put(c,r,"station",c->num(c,station));
    c->put(c,r,"value",c->num(c,x));
    return r;
}
CTV ct_play(CT *c, CTV projection) {
    unsigned w = c->number(c->get(c->request,"width"));
    unsigned h = c->number(c->get(c->request,"height"));
    if (!w || !h || c->get(c->request,"rate") || c->get(c->request,"frames"))
        return c->fail(c,"invalid output layout");
    void *p;
    CTV image = c->buffer(c,w*h*4,&p);
    if (!image) return NULL;
    memset(p,(int)c->number(c->get(projection,"station")),w*h*4);
    return image;
}
CTV ct_draw(CT *c, CTV values, CTV view) {
    if (!c->get(c->request,"position")) return c->fail(c,"missing position");
    CTV projection = c->preview(c);
    return projection ? ct_play(c,projection) : NULL;
}
'''
IMAGE = r'''
CTV ct_render(CT *c, CTV values) {
    if (c->get(c->request,"rate") || c->get(c->request,"frames") || c->get(c->request,"t"))
        return c->fail(c,"unexpected raster parameter");
    unsigned w = c->number(c->get(c->request,"width"));
    unsigned h = c->number(c->get(c->request,"height"));
    void *p;
    CTV image = c->buffer(c,w*h*4,&p);
    if (!image) return NULL;
    memset(p,w,w*h*4);
    return image;
}
'''
AUDIO = r'''
CTV ct_render(CT *c, CTV values) {
    if (c->get(c->request,"width") || c->get(c->request,"height") || c->count(c->request)!=3)
        return c->fail(c,"unexpected sound parameter");
    size_t frames = c->number(c->get(c->request,"frames"));
    double rate = c->number(c->get(c->request,"rate"));
    void *p;
    CTV sound = c->object(c), pcm = c->buffer(c,4*frames,&p);
    if (!pcm) return NULL;
    for (size_t i=0; i<frames; ++i) ((float*)p)[i] = (float)(rate / 65536.);
    c->put(c,sound,"pcm",pcm);
    c->put(c,sound,"channels",c->num(c,1));
    c->put(c,sound,"latency",c->num(c,0));
    return sound;
}
'''
READER = r'''
CTV ct_render(CT *c, CTV v) {
    uint64_t id = c->number(c->get(v,"source"));
    CTV first = c->read(c,id,NULL);
    if (!first) return NULL;
    CTV q = c->clone(c,c->request);
    c->put(c,q,"width",c->num(c,999));
    c->put(c,q,"unrelated",c->num(c,1));
    CTV second = c->read(c,id,q);
    if (!second) return NULL;
    CTV r = c->object(c);
    c->put(c,r,"first",first);
    c->put(c,r,"second",second);
    uint64_t audio = c->number(c->get(v,"audio"));
    if (audio) {
        CTV sound = c->read(c,audio,NULL);
        if (!sound) return NULL;
        size_t n;
        const float *samples = c->data(c->get(sound,"pcm"),&n);
        if (!samples || n<4) return c->fail(c,"no PCM");
        c->put(c,r,"frames",c->num(c,n/4));
        c->put(c,r,"sample",c->num(c,samples[n/4-1]));
    }
    return r;
}
CTV ct_locate(CT *c, CTV v) {
    if (c->count(c->request)!=3 || !c->get(c->request,"path") || !c->get(c->request,"reverse"))
        return c->fail(c,"unexpected location fields");
    CTV hits = c->array(c), hit = c->object(c);
    c->put(c,hit,"position",c->get(c->request,"position"));
    c->append(c,hits,hit);
    return hits;
}
'''
SAMPLE, CONTROL, EMPTY = "probe.station", "probe.control", "probe.empty"
RASTER, SOUND, READER_NAME = "probe.picture", "probe.sound", "probe.reader"
WINDOW = dict(width=12, height=7, rate=44100, frames=13)
SELECTION = dict(station=7)


def fields(**keys):
    return dict(type="object", fields=keys)


def build(sdk, work):
    def pack(name, source, **manifest):
        folder = work / name
        folder.mkdir()
        spec = dict(abi=49, name=name, title=name, **manifest)
        (folder / "plugin.json").write_text(json.dumps(spec))
        if source:
            (folder / "plugin.c").write_text('#include "Cutrans.h"\n' + source)
        deps = [arg for pkg in spec.get("requires", []) for arg in ("--lib", work / pkg)]
        output = work / (name + ".cti")
        subprocess.run([sys.executable, "-B", sdk / "pack.py", folder, output, *deps],
                       cwd=work, check=True, timeout=150, stdout=subprocess.DEVNULL)
        return output

    media = work / "ct.media"
    media.mkdir()
    (media / "plugin.json").write_bytes((sdk / "deps/ct.media/plugin.json").read_bytes())
    archive = work / "ct.media.cti"
    subprocess.run([sys.executable, "-B", sdk / "pack.py", media, archive], cwd=work,
                   timeout=120, check=True, stdout=subprocess.DEVNULL)
    yield archive
    sizes = {k: dict(type="integer", default=v, min=1) for k, v in WINDOW.items()}
    station = dict(type="integer", min=1, max=90, default=7)
    for name, layout in ((SAMPLE, {}), (CONTROL, sizes)):
        fmt = dict(present="value", request=fields(station=station, **layout))
        editor = dict(target=name, title="Diagram", schema=fields(), **{"as": "image"})
        display = dict(editors=dict(main=editor), player={"for": name, "as": "image"}) if name == SAMPLE else {}
        yield pack(name, DATA, formats={name: fmt}, projection=name, **display,
                   schema=fields(offset=dict(type="integer", min=0, max=5)))
    yield pack(EMPTY, "CTV ct_render(CT *c,CTV v) { return c->request; }",
               formats={EMPTY: dict(present="value")}, schema=fields(), projection=EMPTY)
    for pkg, code, fmt in [(RASTER, IMAGE, "ct.image"), (SOUND, AUDIO, "ct.audio")]:
        yield pack(pkg, code, requires=["ct.media"], schema=fields(), projection=fmt)
    params = fields(station=station, t=dict(type="number"), **sizes)
    logic = fields(source=dict(type="ref", format=SAMPLE, required=True, locate="custom"),
                   audio=dict(type="ref", format="ct.audio"))
    yield pack(READER_NAME, READER, requires=[SAMPLE, "ct.media"], schema=logic, projection=READER_NAME,
               formats={READER_NAME: dict(present="value", request=params)})


def mock_checks(sdk, work):
    def call(pkg, *args, request=WINDOW):
        manifest = json.loads((work / pkg / "plugin.json").read_bytes())
        deps = [arg for dep in manifest.get("requires", []) for arg in ("--lib", work / dep)]
        return json.loads(subprocess.check_output(
            [sys.executable, "-B", sdk / "mock.py", work / pkg, *deps, *args,
             "--request", json.dumps(request)], cwd=work, timeout=120))

    assert call(EMPTY)["result"] == {}
    plain = call(SAMPLE)["result"]
    pixels = sha256(bytes([7]) * (WINDOW["width"] * WINDOW["height"] * 4)).hexdigest()
    for flag in ("--play", "--draw"):
        shown = call(SAMPLE, flag)
        assert shown["result"]["sha256"] == pixels, shown
    values = ["--values", '{"source":1}']
    child = call(READER_NAME, *values, "--read", "1=" + json.dumps(plain))
    assert child["reads"] == [dict(id=1, request=SELECTION)] * 2, child
    located = call(READER_NAME, *values, "--locate", "/source", request={"position": SELECTION})
    assert located["result"]["positions"] == [dict(position=SELECTION)]
    return dict(reads=child["reads"], data=plain, pixels=pixels, positions=located["result"]["positions"])


def trial(host, runtime, work, archives, mock, samples):
    # No service package required. The run protocol exercises the same
    # observation graph, using raw RGBA and a private consumer of raw PCM.
    log = work / "host.log"
    env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work)+"/",
               CUTRANS_HOME=str(work / "home"), CUTRANS_RUNTIME=str(runtime),
               CUTRANS_PROJECTION_CACHE="1", CUTRANS_PROJECTION_STATS="1")
    with log.open("wb") as stream, Peer(dict(exe=host, settings=dict(env=env, cwd=work, stderr=stream)),
                                        "run", "--isolated") as c:
        for path in archives:
            c.call("install", path=str(path))
        s = c.call("blank")["space"]

        def create(pkg, **logic):
            return c.call("create", space=s, plugin=pkg, values=logic)["id"]

        def observe(n, request=WINDOW, **options):
            return c.call("observe", space=s, id=n, request=request, **options)

        def reject(n, request, error, **options):
            args = dict(space=s, id=n, request=request, **options)
            reply = c.send(dict(op="observe", args=args))
            assert reply.get("err") == error, reply

        empty, sample, control, image, audio = map(create, (EMPTY, SAMPLE, CONTROL, RASTER, SOUND))
        reader = create(READER_NAME, source=sample, audio=audio)
        revision = c.call("state", space=s)["revision"]
        check = observe(empty, stats=True)
        assert check["value"] == check["request"] == check["stats"]["samples"][0]["request"] == {}
        reject(sample, dict(t=0), "UnknownRequestField")
        reject(empty, dict(station=1), "UnknownRequestField")
        reject(sample, dict(width=0), "InvalidRequestSize", player=SAMPLE)
        reject(image, dict(width=1 << 20, height=1024), "InvalidRequestSize")
        data = observe(sample, dict(WINDOW, station=7), stats=True)
        assert data["request"] == SELECTION and data["value"]["station"] == 7
        assert data["value"] == mock["data"], (data, mock)
        combined = observe(reader, dict(WINDOW, t=0.125), stats=True)
        stats = combined["stats"]
        assert (stats["memoHits"], stats["renders"]) == (1, 3), stats
        assert [r["request"] for r in stats["samples"] if r["id"] == sample] == [SELECTION] * 2
        sound, = [r["request"] for r in stats["samples"] if r["id"] == audio]
        assert sound == dict(t=.125, rate=44100, frames=13), sound
        assert combined["value"] == dict(first=data["value"], second=data["value"], frames=13, sample=44100/65536)
        mapped = c.call("locate", space=s, id=reader, path="/source", request=dict(position=SELECTION))
        assert mapped["positions"] == mock["positions"], mapped
        for display in [dict(player=SAMPLE), dict(editor=SAMPLE + "/main")]:
            seen = observe(sample, stats=True, delivery=dict(encoding="rgba"), **display)
            assert seen["stats"]["samples"][0]["request"] == SELECTION
            assert (seen["width"], seen["height"]) == (12, 7)
            assert "frames" not in seen["request"] and "rate" not in seen["request"]
            assert sha256(base64.b64decode(seen["rgba"])).hexdigest() == mock["pixels"]

        # Statistics bypass the shared table. Make all cache checks below
        # without stats and compare actual stores/hits on shutdown.
        expected = dict(hits=0, stores=0)
        rgba = dict(delivery=dict(encoding="rgba"))
        for width in (12, 13):
            for rate in (44100, 96000):
                picture = observe(image, dict(WINDOW, width=width, rate=rate), **rgba)
                assert picture["request"] == dict(width=width, height=7, region=dict(x=0, y=0, width=0, height=0))
                assert base64.b64decode(picture["rgba"]) == bytes([width]) * (width*7*4)
            expected["stores"] += 1
            expected["hits"] += 1
        # Width changes also force the reader itself to miss. The data and
        # PCM producers can still hit on their own, narrower requests.
        for width, rate, frames in [(12, 44100, 13), (13, 44100, 13), (14, 48000, 13), (15, 48000, 17)]:
            response = observe(reader, dict(WINDOW, width=width, rate=rate, frames=frames))
            assert response["value"] == dict(first=data["value"], second=data["value"],
                                             frames=frames, sample=rate/65536)
        expected["stores"] += 4 + 1 + 3
        expected["hits"] += 3 + 1
        assert observe(sample, dict(station=8))["value"]["station"] == 8
        expected["stores"] += 1
        # Preheat both code paths. Vary only layout, alternating call order.
        metrics = {sample: [], control: []}
        requests = [dict(width=i+32, height=32, frames=128+i, rate=48000+i) for i in range(samples + 12)]
        for index, q in enumerate(requests):
            for n in ((sample, control) if index % 2 == 0 else (control, sample)):
                start = perf_counter_ns()
                result = observe(n, q)
                elapsed = perf_counter_ns() - start
                assert result["value"] == data["value"]
                assert result["request"] == (SELECTION if n == sample else dict(q, **SELECTION))
                if index >= 12:
                    metrics[n].append(elapsed / 1000)
        expected["hits"] += len(requests)
        expected["stores"] += len(requests)
        assert c.call("state", space=s)["revision"] == revision
        c.call("patch", space=s, id=sample, revision=revision,
               patches=[dict(op="replace", path="/offset", value=1)])
        changed = observe(sample, WINDOW)["value"]
        assert changed["value"] != data["value"]["value"]
        expected["stores"] += 1
    counters, = [json.loads(row) for row in re.findall(r"CUTRANS_PROJECTION_STATS (\{.*?\})", log.read_text())]
    assert all(counters[k] == count for k, count in expected.items()), (counters, expected)

    def distribution(timings):
        return dict(n=len(timings), medianUs=median(timings), p95Us=sorted(timings)[math.ceil(len(timings)*.95)-1])

    return dict(host=sha256(host.read_bytes()).hexdigest(), trace=stats, media=sound, counters=counters,
                expected=expected, data=data["value"], changed=changed, warmup=12,
                roundTrip=dict(declaredStation=distribution(metrics[sample]),
                               declaredStationAndLayout=distribution(metrics[control])))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--release", type=Path)
    parser.add_argument("--sdk", type=Path)
    parser.add_argument("--host", type=Path)
    parser.add_argument("--runtime", type=Path)
    parser.add_argument("--samples", type=int, default=120)
    parser.add_argument("--mock-only", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as temp:
        work = Path(temp)
        if args.sdk:
            sdk = copy_sdk(args.sdk, work / "SDK")
        else:
            with zipfile.ZipFile(next(args.release.glob("Cutrans-SDK-*.zip"))) as package:
                package.extractall(work)
            sdk = work / "SDK"
        archives = list(build(sdk, work))
        mock = mock_checks(sdk, work)
        report = dict(mock=mock, packages={p.stem: sha256(p.read_bytes()).hexdigest() for p in archives})
        if not args.mock_only:
            host = (args.host or next(args.release.glob("Cutrans *.app/Contents/MacOS/cutrans-headless"))).resolve()
            runtime = (args.runtime or host.parents[1] / "Resources/Runtime/libcutrans-llvm.dylib").resolve()
            report.update(trial(host, runtime, work, archives, mock, args.samples))
    name = "request41-mock" if args.mock_only else "request41"
    out = Path(os.environ["CUTRANS_PROOF_DIR"]) / (name + ".json")
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print("PASS", out, report.get("roundTrip", ""))


if __name__ == "__main__":
    main()
