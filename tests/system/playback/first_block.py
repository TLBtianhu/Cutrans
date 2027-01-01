"""Time the same 3072-frame PCM request on two signed releases.

Use --release DIR --reference DIR in an otherwise idle managed task.
Alternate clean users, each with its release's SDK, app and packages.
Keep unmodified factory trials separate from a forwarding plugin which
also times symbol lookup and the call into the release's ct.decode.
Optionally compare new-user desktop starts in separate fresh profiles.
"""
import argparse
import base64
from contextlib import contextmanager
from hashlib import sha256
import importlib.util
import json
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from playback import monitoring as m
from playback.audio_meter import check_startup, desktop_audio, now_ns
from playback.device_reuse import samples
from performance.desktop_actions import background
from service_fixture import install_packages
from freeze import sha, save


PROBE = r"""
#include "Cutrans.h"
#include <time.h>
extern int dprintf(int, const char *, ...);
typedef CTV (*Render)(CT *, CTV);
CTV ct_render(CT *c, CTV values) {
    uint64_t a = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
    CT *bound = NULL;
    Render render = (Render)c->symbol(c,"ct.decode","ct_decode_audio",&bound);
    uint64_t b = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
    if (!render || !bound) return c->fail(c,"missing ct_decode_audio");
    CTV result = render(bound,values);
    uint64_t d = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
    dprintf(2,"CT_DECODE {\"lookup_ns\":%llu,\"render_ns\":%llu}\n",
            (unsigned long long)(b-a),(unsigned long long)(d-b));
    return result;
}
"""


def probe(base, folder):
    def manifest(name):
        package = json.loads((base / "Plugins" / (name + ".cti")).read_bytes())
        return json.loads(package["manifest"])

    spec = manifest("ct.decode.audio")
    spec.update(name="test.decode.clock", title="解码计时")
    target, library = folder / spec["name"], folder / "ct.decode"
    target.mkdir()
    library.mkdir()
    save(library / "plugin.json", manifest("ct.decode"))
    save(target / "plugin.json", spec)
    (target / "plugin.c").write_text(PROBE)
    sdk, package = base / "SDK", folder / (spec["name"] + ".cti")
    subprocess.run([sys.executable, "-B", sdk / "pack.py", target, package,
                    "--lib", sdk / "deps/ct.media", "--lib", library],
                   cwd=folder, check=True, stdout=subprocess.DEVNULL)
    return package


@contextmanager
def capture(client, log):
    # The SDK client inherits stderr. Scope redirection to child creation.
    original = os.dup(2)
    try:
        os.dup2(log.fileno(), 2)
        client.__enter__()
    finally:
        os.dup2(original, 2)
        os.close(original)
    try:
        yield client
    finally:
        client.close()


def group(log, rows, decoder):
    log.seek(0)
    probes, native, i = [], [], 0
    for line in log:
        kind, _, contents = line.partition(" ")
        if kind == "CT_DECODE":
            probes.append(json.loads(contents))
        if kind == "CT_NATIVE":
            event = json.loads(contents)
            parts = ("setup", "wait", "verify", "compile", "link", "publish", "open")
            assert sum(event[k + "_ns"] for k in parts) == event["total_ns"], event
            if event["digest"] == decoder:
                native.append(event)
        if kind == "CT_SESSION":
            rows[i].update(json.loads(contents), decoderCalls=probes, decoderImages=native)
            for field in ("setup", "wait", "verify", "compile", "link", "publish", "open", "total"):
                if native:
                    rows[i]["decoder_" + field + "_ns"] = sum(e[field + "_ns"] for e in native)
            probes, native = [], []
        if kind == "CT_WIRE":
            rows[i].update(json.loads(contents))
            i += 1
    assert i == len(rows) and not probes and not native


def desktop(host, work, env, cut):
    # A new user and process for every trial. No explicit idle gap here,
    # unlike device_reuse.py. The callback meters PCM before muting.
    cmd = [host.with_name("cutrans"), "--studio", "--silent", "--environment", m.ENV, "--id", str(cut),
           "--nanoui-dark", f"--nanoui-snapshot={work / 'start.png'}",
           "--nanoui-script=chord:space;live:0.3;chord:space"]
    launch = now_ns()
    reply = json.loads(subprocess.check_output(cmd, cwd=work, env=env, timeout=40))
    stream, device = desktop_audio(reply["audio"]), reply["device"]
    assert reply["id"] == cut and not reply["message"] and not reply["underruns"]
    assert reply["callbacks"] == stream["callbacks"] and round(reply["time"] * m.RATE) == stream["outputFrames"]
    check_startup(device, stream)
    checksum = samples(stream, 0)
    return dict(stage="desktop", stream=stream, device=device, checksum=checksum,
                preparation=reply.get("preparation"), launch_to_play_ns=stream["startedNs"] - launch,
                device_lead_ns=stream["startedNs"] - device["requestedNs"], device_start_ns=device["startedNs"],
                first_block_ns=stream["firstBlockNs"], attached_ns=stream["deviceAttachedNs"],
                signal_ns=stream["firstSignalNs"], stopped_ns=stream["stoppedNs"],
                launch_to_signal_ns=stream["startedNs"] + stream["firstSignalNs"] - launch)


def prepare(c, space, cut, request):
    start = now_ns()
    ticket = c.call("runtime.prepare", space=space, id=cut, request=request)
    accepted = now_ns()
    while True:
        row = c.call("job.status", space=space, job=ticket["job"])
        if row["status"] not in ("queued", "running"):
            break
        assert now_ns() - start < 20_000_000_000
        time.sleep(.002)
    ready = now_ns()
    assert row["status"] == "prepared" and row["phase"] == "sample", row
    assert row["revision"] == row["baseRevision"] and not row["merged"]
    c.call("job.discard", space=space, job=ticket["job"])
    return start, dict(submit_ns=accepted - start, prepared_ns=ready - start,
                       prepare_code_ns=row["codeNs"], prepare_sample_ns=row["sampleNs"])


def measure(base, sdk, host, work, adapter, expected, live, prepared=False):
    home, plugins = work / "user", base / "Plugins"
    env = {k: v for k, v in os.environ.items() if not k.startswith("CUTRANS_")}
    env.update(HOME=str(work), TMPDIR=str(work) + "/", CFFIXED_USER_HOME=str(work),
               CUTRANS_HOME=str(home), CUTRANS_RUNTIME=str(base / "Runtime" / m.compiler),
               CUTRANS_PROVIDERS="{}")

    def connection():
        c = sdk.Client(host, mode="isolated")
        c.env = env
        return c

    services = ["mcp", "encode.wav"] + (["gui"] if live else [])
    sdk.install_services(host, home, plugins, env=env, services=services)
    with connection() as c:
        install_packages(c, plugins, "ct.decode.audio", "ct.rack", "ct.tracks", "ct.mixer.faders", "ct.edit")
        decoder = "ct.decode.audio"
        if adapter:
            decoder = c.call("install", path=str(adapter))["name"]
        space, ids = m.fixture(c, work, decoder=decoder)
        tracks = [dict(clips=[dict(source=ids["mix"], duration=12)])]
        cut = c.call("create", space=space, plugin="ct.edit", values=dict(duration=12, tracks=tracks))["id"]
        assert not c.call("env.flush", space=space)["pending"]
    result = dict(inputs=[sha(work / name) for name in ("a.wav", "b.wav")], before=background(), rows=[])
    if live:
        result["rows"].append(desktop(host, work, env, cut))
        return dict(result, after=background())
    env["CUTRANS_MEDIA_TIMING"] = "1"
    request = dict(signal="audio", rate=m.RATE, frames=3072, t=0)
    for stages in (("first", "repeat"), ("reopen",)):
        rows = []
        with tempfile.TemporaryFile(mode="w+", dir=work) as log:
            with capture(connection(), log) as c:
                space = c.call("open", environment=m.ENV)["space"]
                for stage in stages:
                    timings = {}
                    if prepared and stage == "first":
                        begin, timings = prepare(c, space, cut, request)
                    start = now_ns()
                    reply = c.call("observe", space=space, id=cut, request=request, stats=True)
                    elapsed = now_ns() - start
                    if timings:
                        timings["prepare_to_result_ns"] = start + elapsed - begin
                    body = base64.b64decode(reply["audio"], validate=True)
                    pcm = body[body.index(b"data", 12) + 8:]
                    assert pcm == expected and reply["channels"] == 2
                    stats = c.call("runtime.resources")
                    assert stats["device"]["generation"] == 0
                    rows.append(dict(stage=stage, roundtrip_ns=elapsed, renders=reply["stats"]["renders"],
                                     creates=stats["creates"], hits=stats["hits"], **timings))
            group(log, rows, json.loads((plugins / "ct.decode.cti").read_bytes())["sha256"])
        for row in rows:
            assert row["total_ns"] == row["observe_ns"] + row["delivery_ns"]
            assert row["roundtrip_ns"] >= row["total_ns"]
            calls = row["decoderCalls"]
            if row["stage"] != "repeat":
                assert len(calls) == (2 if adapter else 0), row
            if adapter:
                for key in ("lookup_ns", "render_ns"):
                    row[key] = sum(item[key] for item in calls)
                row["remaining_observe_ns"] = row["observe_ns"] - row["lookup_ns"] - row["render_ns"]
        result["rows"].extend(rows)
    return dict(result, after=background())


def run(args, work):
    editions = {}
    expected = m.expected("ab", 0, 3072)
    report = dict(script=sha(Path(__file__)), pcm=sha256(expected).hexdigest(),
                  rounds=args.rounds, releases={}, trials=[], medianNs={})
    for key in ("reference", "release"):
        base = getattr(args, key).resolve(strict=True)
        app, = base.glob("*.app")
        host, client = app / m.headless, base / "SDK/client.py"
        stamp = json.loads((base / "frozen.json").read_bytes())
        assert sha(host) == stamp["headless"] and sha(client) == stamp["sdk"]["client.py"]
        assert sha(app / m.binary) == stamp["binary"]
        assert sha(base / "Runtime" / m.compiler) == stamp["compiler"]
        subprocess.run(["codesign", "--verify", "--deep", "--strict", app], check=True)
        folder = work / key
        folder.mkdir()
        # A historical probe, when supplied, must have been built separately
        # using the reference SDK. Do not keep obsolete ABI calls in this test.
        clock = args.reference_probe.resolve(strict=True) if key == "reference" and args.reference_probe else probe(base, folder)
        report["releases"][key] = dict(version=stamp["version"], host=sha(host), desktop=stamp["binary"], sdk=stamp["archive"],
                                       decoder=sha(base / "Plugins/ct.decode.cti"), adapter=sha(clock))
        spec = importlib.util.spec_from_file_location(key, client)
        sdk = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sdk)
        editions[key] = base, sdk, host, clock
    modes = ["factory", "probe"] + (["desktop"] if args.desktop else []) + (["prepared"] if args.prepared else [])
    for i in range(args.rounds):
        for mode in modes[::(-1)**i]:
            for key in list(editions)[::(-1)**i]:
                if mode == "prepared" and key == "reference":
                    continue
                base, sdk, host, clock = editions[key]
                with tempfile.TemporaryDirectory(dir=work) as folder:
                    data = measure(base, sdk, host, Path(folder), clock if mode == "probe" else None,
                                   expected, mode == "desktop", mode == "prepared")
                inputs = data.pop("inputs")
                assert report.setdefault("inputs", inputs) == inputs
                if key == "release":
                    if mode == "desktop":
                        receipt = data["rows"][0]["preparation"]
                        assert receipt and receipt["kind"] == "prepare" and receipt["status"] == "prepared", receipt
                        assert receipt["phase"] == "sample" and receipt["sampleNs"] > 0
                    else:
                        cold, _, reopened = data["rows"]
                        assert sum(not v["hit"] for v in cold["decoderImages"]) == 1, cold
                        assert [v["hit"] for v in reopened["decoderImages"]] == [True], reopened
                report["trials"].append(dict(data, mode=mode, key=key, index=i))
                save(Path(os.environ["CUTRANS_PROOF_DIR"]) / "first-block.json", report)
    for mode in modes:
        for key in editions:
            if mode == "prepared" and key == "reference":
                continue
            summary = report["medianNs"][mode + "-" + key] = {}
            for stage in (["desktop"] if mode == "desktop" else ["first", "repeat", "reopen"]):
                rows = [r for t in report["trials"] if t["mode"] == mode and t["key"] == key
                        for r in t["rows"] if r["stage"] == stage]
                summary[stage] = {k: median(r[k] for r in rows) for k in rows[0] if k.endswith("_ns")}
            print(mode, key, summary)
    save(Path(os.environ["CUTRANS_PROOF_DIR"]) / "first-block.json", report)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, required=True)
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--reference-probe", type=Path, help="test.decode.clock.cti compiled with the reference SDK")
    parser.add_argument("--rounds", type=int, default=4)
    parser.add_argument("--desktop", action="store_true", help="also run paired fresh 0.3 s pre-mute device trials")
    parser.add_argument("--prepared", action="store_true", help="measure a separate fresh user that prepares the exact offline request first")
    args = parser.parse_args()
    if args.rounds < 1 or not __debug__:
        parser.error("Use positive rounds and enable Python assertions.")
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as folder:
        run(args, Path(folder))
