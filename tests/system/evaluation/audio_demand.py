"""Check exact per-stage PCM demand using two independent public SDK fixtures."""
import hashlib
import json
import math
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import install_packages, prepare_services
from packages.effects import pcm
from client import Client, ToolError

ROOT = Path(__file__).resolve().parents[3]

# Samples encode their absolute source frame. Powers of two keep reference
# arithmetic exact. No previous block, file or signal generator is involved.
SOURCE = r"""
#include "audio/PCM.h"
CTV ct_render(CT *c, CTV v) {
    CTAudioWindow w;
    if (!ct_audio_window(c,c->request,&w)) return NULL;
    float base=(float)c->number(c->get(v,"base"));
    void *p=NULL;
    CTV pcm=c->buffer(c,ct_pcm_size(w.frames,2),&p);
    if (!pcm || !p) return NULL;
    for (size_t i=0;i<w.frames;i++) {
        float x=base+(float)(w.first+(int64_t)i)/4096;
        ((float *)p)[2*i]=x;
        ((float *)p)[2*i+1]=-x;
    }
    return ct_audio_value(c,pcm,2,(uint32_t)c->number(c->get(v,"latency")));
}
"""

# Each output consumes both ends of the sidechain interval and the
# time-aligned main input. A one-frame shift changes the delivered samples.
PROCESSOR = r"""
#include "audio/Processor.h"
static int process(const CTProcessor *p,const CTProcessorBlock *b) {
    CTAudioWindow w=b->window, s=b->sidechain.window;
    if (!b->sidechain.samples || s.first!=w.first-p->history ||
        s.frames!=w.frames+p->history+p->latency || s.rate!=w.rate) return 0;
    for (size_t i=0;i<w.frames*2;i++) {
        b->output[i]=b->input.samples[i+2*p->history]
            + b->sidechain.samples[i]/2
            + b->sidechain.samples[i+2*(p->history+p->latency)]/4;
    }
    return 1;
}
CTV ct_render(CT *c, CTV v) {
    CTAudioWindow w;
    if (!ct_audio_window(c,c->request,&w)) return NULL;
    CTProcessor *p=malloc(sizeof(*p));
    if (!p) return NULL;
    *p=(CTProcessor){.abi=CT_ABI_VERSION,.size=sizeof(*p),.rate=w.rate,.channels=2,
        .history=(uint32_t)c->number(c->get(v,"history")),
        .latency=(uint32_t)c->number(c->get(v,"ahead")),
        .sidechain=CT_SIDE_REQUIRED,.side_channels=2,.process=process};
    CTV value=ct_processor_publish(c,p,sizeof(*p),free);
    if (!value) free(p);
    return value;
}
"""


def pack(work, sdk, name, code, fields, fmt, lib):
    src = work / name
    src.mkdir()
    spec = dict(name=name, title=name, abi=49, projection=fmt,
                requires=[json.loads((lib / "plugin.json").read_text())["name"]],
                schema=dict(type="object", fields=fields))
    (src / "plugin.c").write_text(code)
    (src / "plugin.json").write_text(json.dumps(spec))
    output = work / (name + ".cti")
    subprocess.run([sys.executable, "-B", sdk / "pack.py", src, output, "--lib", lib],
                   check=True, cwd=work, stdout=subprocess.DEVNULL)
    return output


def row(key, **values):
    return {"$id": key, **values}


def stereo(samples):
    return b"".join(struct.pack("<ff", x, -x) for x in samples)


def run(c, space):
    def make(plugin, **values):
        return c.call("create", plugin=plugin, space=space, values=values)["id"]

    def observe(item, first=100, n=10, rate=48000, **query):
        request = dict(t=first/rate, rate=rate, frames=n, **query)
        reply = c.call("observe", id=item, space=space, stats=True, request=request)
        assert not reply["stats"]["truncated"]
        return reply

    def windows(reply, item):
        return [(round(q["t"]*q["rate"]), q["frames"]) for step in reply["stats"]["samples"]
                if step["id"] == item for q in [step["request"]]]

    main = make("probe.pcm", base=.125, latency=5)
    side1 = make("probe.pcm", base=.25, latency=0)
    side2 = make("probe.pcm", base=.5, latency=15)
    extra = make("probe.pcm", base=.0625, latency=99)
    group = make("ct.tracks", tracks=[
        row("a", source=main, name="同名"),
        row("b", source=extra, name="同名"),
        row("late", source=side1, start=105/48000),
        row("mute", source=side2, mute=True)])
    full = observe(group)
    single = observe(group, trackKeys=["a"])
    subset = observe(group, trackKeys=["late", "a"])
    assert single["summary"]["tracks"] == full["summary"]["tracks"][:1]
    assert single["summary"]["latency"] == 5 and full["summary"]["latency"] == 99
    assert subset["summary"]["tracks"] == full["summary"]["tracks"][::2]
    assert windows(single, main) == [(100, 10)] and not windows(single, extra)
    assert windows(subset, side1) == [(0, 5)] and not windows(subset, extra)
    assert not windows(full, side2)
    assert not windows(observe(group, 0, 105, trackKeys=["late"]), side1)
    one = make("ct.track.extract", source=group, track="a")
    dry = pcm(observe(one))
    assert hashlib.sha256(dry).hexdigest() == single["summary"]["tracks"][0]["pcm"]["sha256"]
    assert dry == stereo(.125+i/4096 for i in range(100, 110))
    # Auto stereo bypasses ct.pan. Route only input 1 to exercise the
    # portable library's coordinate buffers and returned channel weights.
    # At x=.5 the squared distances around a four-speaker ring are
    # 1.25, .25, 1.25, 2.25. The weights are proportional to their reciprocals.
    panning = {}
    for name, position, layout, gains in (
        ("stereo", -.5, [], [math.sqrt(3), 1]),
        ("ring", .5, [], [9, 45, 9, 5]),
        ("custom", 0, [dict(x=-1), dict(y=.5), dict(z=.25)], [1, 4, 16]),
    ):
        panned = make("ct.mixer", channels=len(gains), speakers=layout,
                      tracks=[dict(source=main, input=1, x=position)])
        rendered = observe(panned)
        norm = math.hypot(*gains)
        reference = b"".join(struct.pack("<f", (.125 + i/4096) * gain/norm)
                             for i in range(100, 110) for gain in gains)
        assert rendered["channels"] == len(gains) and rendered["latency"] == 5, name
        assert windows(rendered, main) == [(100, 10)] and pcm(rendered) == reference, name
        assert pcm(observe(panned, 100, 3)) + pcm(observe(panned, 103, 7)) == reference, name
        panning[name] = dict(channels=len(gains), sha256=hashlib.sha256(reference).hexdigest())
    late = make("ct.track.extract", source=group, track="late")
    assert pcm(observe(late)) == bytes(5*8) + stereo(.25+i/4096 for i in range(5))
    for keys in ([""], ["unknown"], ["a", "a"]):
        try:
            observe(group, trackKeys=keys)
        except ToolError:
            continue
        raise AssertionError(keys)
    # The detector is not in the audible output. The selected bus receives
    # only a send, and the disconnected track with a larger lag is ignored.
    bus = make("ct.mixer", stem="out", groups=[
        row("control", sendOnly=True), row("out", sidechain="control", threshold=-18)],
        tracks=[dict(source=group, member="a", sendOnly=True, sends=[dict(group="out")]),
                dict(source=side1, group="control"), dict(source=extra)])
    result = observe(bus)
    assert windows(result, main) == windows(result, side1) == [(100, 10)]
    assert not windows(result, extra) and result["latency"] == 5
    assert any(pcm(result)) and pcm(result) != dry
    first = make("probe.stage", history=8, ahead=3)
    second = make("probe.stage", history=2, ahead=1)
    skip = make("probe.stage", history=89, ahead=27)
    slots = [dict(processor=first, sidechain=side1),
             dict(processor=skip, sidechain=extra, bypass=True),
             dict(processor=second, sidechain=side2)]
    mix = make("ct.mixer", tracks=[dict(source=group, member="a", inserts=slots)])
    rack = make("ct.rack", source=main, chain=[dict(effect="processor", processor=r["processor"],
               side=r["sidechain"], bypass=r.get("bypass", False)) for r in slots])

    def expected(i):
        return (.125+i/4096 + (.25+(i-8)/4096)/2 + (.25+(i+3)/4096)/4
                + (.5+(i-2)/4096)/2 + (.5+(i+1)/4096)/4)

    report = {}
    for rate in (44100, 48000, 96000):
        for item in (mix, rack):
            reply = observe(item, rate=rate)
            assert not windows(reply, extra) and not windows(reply, skip)
            assert windows(reply, main) == windows(reply, side1) == [(90, 24)]
            assert windows(reply, side2) == [(98, 13)], windows(reply, side2)
            assert reply["latency"] == 16
            assert pcm(reply) == stereo(expected(i) for i in range(100, 110))
            assert pcm(reply) == pcm(observe(item, 100, 3, rate)) + pcm(observe(item, 103, 7, rate))
            report[f"{'mixer' if item == mix else 'rack'}-{rate}"] = dict(
                main=windows(reply, main), first=windows(reply, side1),
                second=windows(reply, side2), latency=reply["latency"])
    # Exercise the cache threshold, then invalidate a previously selected
    # input. A cache hit may shorten or skip reads, never change the samples.
    for item in (mix, rack):
        assert pcm(observe(item, 100, 4096)) == stereo(expected(i) for i in range(100, 4196))
        assert pcm(observe(item, 200, 4096)) == stereo(expected(i) for i in range(200, 4296))
    c.call("patch", space=space, id=side2, revision=c.call("state", space=space)["revision"],
           patches=[dict(op="replace", path="/base", value=.25)])
    for item in (mix, rack):
        assert pcm(observe(item, 300, 4096)) == stereo(expected(i)-.1875 for i in range(300, 4396))
    # The real limiter is before the ducker. Its history and future input
    # should change the main interval but never the ducker's detector interval.
    limiter, duck = make("ct.fx.limiter"), make("ct.fx.ducker")
    signal, detector = make("probe.pcm", base=-35), make("probe.pcm", base=-34.5)
    duck_slot = dict(effect="processor", processor=duck, side=detector)
    reference = make("ct.rack", source=signal, chain=[duck_slot])
    fixture = make("ct.rack", source=signal, chain=[dict(effect="processor", processor=limiter), duck_slot])
    console = make("ct.mixer", tracks=[dict(source=signal, inserts=[
        dict(processor=limiter), dict(processor=duck, sidechain=detector)])])
    span = windows(observe(reference, 144000, 2048), detector)
    a = observe(fixture, 144000, 2048)
    b = observe(console, 144000, 2048)
    assert windows(a, detector) == windows(b, detector) == span and len(span) == 1
    assert windows(a, signal)[0][1] > span[0][1]
    assert pcm(a) == pcm(b) and any(pcm(b)) and a["latency"] == b["latency"]
    assert pcm(b) == pcm(observe(console, 144000, 991)) + pcm(observe(console, 144991, 1057))
    return dict(tracks=single["summary"], selectedBytes=single["stats"]["bytes"], panning=panning,
                fullBytes=full["stats"]["bytes"], routedLatency=result["latency"], stages=report,
                limiterDucker=dict(main=windows(a, signal), side=span, latency=b["latency"]))


def check(work, host, runtime, plugins):
    sdk = ROOT / "sdk"
    integer = dict(type="integer", min=0, max=256)
    packages = [
        pack(work, sdk, "probe.pcm", SOURCE, dict(base=dict(type="number"), latency=integer),
             "ct.audio", ROOT / "plugins/src/ct.media"),
        pack(work, sdk, "probe.stage", PROCESSOR, dict(history=integer, ahead=integer),
             "ct.processor", ROOT / "plugins/src/ct.processor")]
    prepare_services(host, work / 'home', runtime=runtime, services=("mcp", "encode.wav"))
    client = Client(host, home=work / "home", mode="isolated")
    client.env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/",
                      CUTRANS_HOME=str(work / "home"), CUTRANS_RUNTIME=str(runtime))
    with client as c:
        install_packages(c, plugins, "ct.tracks", "ct.track.extract", "ct.mixer", "ct.rack", "ct.fx.limiter", "ct.fx.ducker")
        for path in packages:
            c.call("install", path=str(path))
        return run(c, c.call("blank")["space"])


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        report = check(Path(tmp).resolve(), *(Path(p).resolve() for p in sys.argv[1:4]))
    Path(os.environ["CUTRANS_PROOF_DIR"], "audio-demand.json").write_text(json.dumps(report, indent=2))
    print("PASS track selection, bus routing, sidechains, exact windows and split PCM")
