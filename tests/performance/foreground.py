"""Foreground A/B playback of build 89 and build 90 on their signed applications.

Run in a quiet foreground slot under tools/dev_task.py. Reuse the previous
measurement’s device, frame and native memory probes. Both editions get a
closed, warmed, independently installed profile. No system volume changes.
"""
import argparse
import base64
import hashlib
import json
from pathlib import Path
import re
from statistics import mean
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "system"))
from works import playback as w

BUILDS = {89: "0.38", 90: "0.39"}


def wait_for_idle():
    """Do not foreground a new window while the local keyboard or mouse is in use."""
    start = time.monotonic()
    while True:
        data = subprocess.check_output(["/usr/sbin/ioreg", "-c", "IOHIDSystem", "-d", "1", "-r"])
        idle = re.search(rb'"HIDIdleTime" = (\d+)', data)
        if not idle:
            raise RuntimeError("Cannot determine input idle time")
        if int(idle[1]) >= 5_000_000_000:
            return
        if time.monotonic() - start > 120:
            raise TimeoutError("Foreground occupied")
        time.sleep(1)


def phases(edition):
    """Separate offscreen startup probe. Never include it in foreground totals."""
    work = Path(tempfile.mkdtemp(dir=w.SCRATCH))
    w.clone(edition.profile(), work / "profile")
    markers = ("zero", "seek", "play", "pause")
    script = ("resize:1050x680;live:0.45;snap:zero.png;live:0.2;targets:zero.json;"
              "id:transport/seek;type:36;key:enter;live:0.55;snap:seek.png;live:0.2;targets:seek.json;"
              "id:transport/play;live:0.6;snap:play.png;live:0.2;targets:play.json;"
              "id:transport/pause;live:0.5;snap:pause.png;live:0.2;targets:pause.json;live:0.3")
    cmd = [*edition.command(), "--nanoui-script=" + script, f"--nanoui-snapshot={work}/result.png"]
    data = []
    stage = 0
    with (work / "stdout").open("w") as out, (work / "stderr").open("w") as err:
        proc = subprocess.Popen(cmd, stdout=out, stderr=err, cwd=work, env=w.context(work, "demand"))
        start = time.monotonic()
        try:
            while proc.poll() is None:
                if stage < len(markers) and (work / (markers[stage] + ".json")).exists():
                    stage += 1
                try:
                    usage = w.footprint(proc.pid)
                except OSError:
                    if proc.poll() is None:
                        raise
                    break
                elapsed = time.monotonic() - start
                data.append([stage, round(elapsed * 1000, 2), usage["footprintBytes"],
                             usage["rssBytes"], usage["peakFootprintBytes"]])
                if elapsed > 45:
                    raise TimeoutError("offscreen phases")
                time.sleep(.025)
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=10)
    assert proc.returncode == 0, (work / "stderr").read_text()[-1200:]
    state = json.loads((work / "stdout").read_text())
    assert state["time"] > w.START and state["revision"] == w.read(edition.info)["revision"]
    assert not state["message"] and state["audio"]["callbacks"] > 0
    first = {label: next(row for row in data if row[0] == i) for i, label in enumerate(markers, 1)}
    return dict(first=first, samples=data, build=edition.build, script=script,
                columns=["stage", "ms", "footprintBytes", "rssBytes", "peakFootprintBytes"])


def references(edition):
    # Compare pixels and Float32 channel samples, not the byte layout of
    # two distinct PNG encoders. Retain each encoder's own digest in input-*.
    work = Path(tempfile.mkdtemp(dir=w.SCRATCH))
    w.clone(edition.profile(), work / "profile")
    out = {}
    with edition.client(w.context(work, "demand")) as c:
        space = c.call("open", environment="试听")["space"]
        for t in (36., 38., 36.):
            for key in ("image", "audio"):
                request = dict(t=t, width=320, height=180, rate=w.RATE, frames=1024, signal=key)
                if key == "image":
                    result = c.call("observe", space=space, id=1, request=request, delivery={"encoding": "rgba"})
                    raw = base64.b64decode(result["rgba"], validate=True)
                    assert len(raw) == 320*180*4
                else:
                    result = c.call("observe", space=space, id=1, request=request)
                    wav = base64.b64decode(result["audio"], validate=True)
                    assert wav[:4] == b"RIFF" and wav[50:54] == b"data" and len(wav) == 58 + 1024*8
                    raw = wav[58:]
                digest = hashlib.sha256(raw).hexdigest()
                assert out.setdefault(f"{t}/{key}", digest) == digest
    return out


def run(duration, rounds, with_phases):
    editions = {build: w.Edition(build) for build in BUILDS}
    for edition in editions.values():
        edition.prepare()
    contents = [{k: v for k, v in w.read(e.info)["source"].items()
                 if "/Compositions/" in k or "/Assets/" in k} for e in editions.values()]
    assert contents[0] and contents[0] == contents[1]
    raw = {build: references(e) for build, e in editions.items()}
    assert raw[89] == raw[90], raw
    # Alternate AB and BA within modes, then reverse the entire sequence.
    order = [(b, mode) for i, mode in enumerate(w.MODES) for b in list(BUILDS)[::(-1)**i]]
    if rounds == 2:
        order += order[::-1]
    base = Path(tempfile.mkdtemp(dir=w.SCRATCH))
    started = time.monotonic()
    runs = []
    for i, (build, mode) in enumerate(order):
        wait_for_idle()
        row = w.trial(editions[build], base / str(i), mode, duration)
        name = f"trial-{i:02}.json"
        w.save(w.PROOF / name, row)
        runs.append(name)
        summary = w.total([row], row["flag"])
        print(i, build, mode, row["elapsed"], row["final"]["width"], row["final"]["height"],
              summary["meanVisibleMs"], summary["held_ticks"], summary["blank_ticks"], flush=True)
    w.save(w.PROOF / "runs.json", dict(duration=duration, rounds=rounds, order=order, runs=runs,
           elapsed=round(time.monotonic() - started, 3), inputs=[w.sha(e.info) for e in editions.values()],
           reference=raw))
    w.verify()
    consolidate()
    if with_phases:
        w.save(w.PROOF / "offscreen.json", {b: phases(e) for b, e in editions.items()})


def consolidate():
    # Keep launch, the first playback observation and the last observation
    # distinct. Neither RSS nor frame-cache capacity is a proxy for footprint.
    summary = w.read(w.PROOF / "summary.json")
    # Each process pauses on its own callback boundary. Compare equal spans
    # even when the independent device checks needed different block counts.
    common = min(v["offlineFrames"] for v in summary["devices"].values())
    assert common % 3072 == 0 and common > 0
    checks = {}
    for build in BUILDS:
        device = summary["devices"][str(build)]
        if device["offlineFrames"] == common:
            checks[build] = device["pcmSHA256"]
            continue
        edition = w.Edition(build)
        work = Path(tempfile.mkdtemp(dir=w.SCRATCH))
        w.clone(edition.profile(), work / "profile")
        digest = hashlib.sha256()
        with edition.client(w.context(work, "demand")) as c:
            space = c.call("open", environment="试听")["space"]
            for first in range(0, common, 3072):
                request = dict(t=w.START + first/w.RATE, rate=w.RATE, frames=3072, width=1, height=1, signal="audio")
                result = c.call("observe", space=space, id=1, request=request)
                wav = base64.b64decode(result["audio"], validate=True)
                assert wav[:4] == b"RIFF" and wav[50:54] == b"data" and len(wav) == 58 + 3072*8
                digest.update(wav[58:])
        checks[build] = digest.hexdigest()
    assert checks[89] == checks[90], checks
    summary["sameLengthPCM"] = dict(frames=common, rate=w.RATE, sha256=checks, start=w.START)
    rows = [w.read(w.PROOF / name) for name in summary["runs"]]
    summary["midpointLoad"] = [point["load"] for r in rows for point in r["series"] if "load" in point]
    summary["rasters"] = sorted({(r["final"]["width"], r["final"]["height"]) for r in rows})
    for group in summary["totals"]:
        selected = [r for r in rows if (r["mode"], r["build"]) == (group["mode"], group["build"])]
        first = [r["series"][0] for r in selected]
        last = [r["series"][-1] for r in selected]
        group.update(initialCallbacks=[p["session"]["callbacks"] for p in first],
                     initialFootprintBytes=mean(p["memory"]["footprintBytes"] for p in first),
                     lastFootprintBytes=mean(p["memory"]["footprintBytes"] for p in last),
                     lastRSSBytes=mean(p["memory"]["rssBytes"] for p in last),
                     firstSignalNs=[p["session"]["firstSignalNs"] for p in last])
    w.save(w.PROOF / "summary.json", summary)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--duration", default=3.5, type=float)
    parser.add_argument("--rounds", default=2, type=int, choices=(1, 2))
    parser.add_argument("--phases", action="store_true", help="also measure four offscreen memory phases")
    args = parser.parse_args()
    assert 3 <= args.duration <= 10
    w.BUILDS = BUILDS
    w.PROOF = w.PROOF / "work90"
    w.PROOF.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=w.SCRATCH) as folder:
        w.SCRATCH = Path(folder)
        run(args.duration, args.rounds, args.phases)
