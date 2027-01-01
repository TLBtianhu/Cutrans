"""Retain a 4K CPU frame across two observers and different deliveries.

Run under tools/dev_task.py run on macOS. No app instrumentation or modified
host. The same fixture drives the 4K desktop benchmark in tests/system/desktop/gui_frames.py.
"""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
from statistics import median
import subprocess
import sys
from time import perf_counter_ns

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from desktop.gui_frames import NAME, ToolError, fixture, footprint, freeze, wait_until
from delivery.video_region import pixels

MIB = 1024**2
RAW = 3840 * 2160 * 4
REQUEST = dict(t=1.25, width=3840, height=2160)


def mappings(pid):
    # Independently count mappings that could hold a full raster, with or
    # without a trailing metadata page. Count changes relative to open space.
    vm = subprocess.check_output(["vmmap", "-wide", "-noCoalesce", "-pages", str(pid)],
                                 text=True, timeout=30)
    page = int(re.search(r"VM page size:\s+(\d+) bytes", vm)[1])
    assert page == os.sysconf("SC_PAGE_SIZE")
    regions = []
    for line in vm.splitlines():
        match = re.match(r"^Untagged\s+[a-fA-F0-9-]+\s+\[\s*(\d+)\s+(\d+)\s+(\d+)\s+(\d+)", line)
        if match:
            size, resident, dirty, swapped = (int(n) * page for n in match.groups())
            if RAW <= size <= RAW + page:
                regions.append(dict(size=size, rss=resident, dirty=dirty, swapped=swapped))
    return regions


def snapshot(c, space):
    listed = c.call("frame.list", space=space)["frames"]
    out = dict(memory=footprint(c.process.pid), frames=len(listed),
               observers=sorted({f["observer"] for f in listed}), mappings=mappings(c.process.pid))
    out["pool"] = c.call("frame.stats", space=space)
    out["sources"] = sorted({f["sourceId"] for f in listed})
    return out


def invalid(c, s, frame):
    try:
        c.call("frame.get", space=s, frame=frame, delivery=dict(encoding="none"))
    except ToolError as e:
        assert e.payload["err"] == "InvalidFrame", e.payload
    else:
        raise AssertionError(("A retired frame is still readable", frame))


def measure(work, connect, target, revision, trial):
    c = connect("isolated")
    log = work / f"host-{trial}.log"
    # The shell execs the signed host in place, so c.process.pid is its PID.
    c.command = ["/bin/sh", "-c", 'exec "$@" 2>"$BENCH_LOG"', "measure", *c.command]
    c.env.update(BENCH_LOG=str(log), CUTRANS_MEDIA_TIMING="1",
                 CUTRANS_PROJECTION_CACHE="1", CUTRANS_PROJECTION_STATS="1")
    stages, calls = {}, []
    with c:
        s = c.call("open", environment=NAME)["space"]

        def mark(label):
            stages[label] = snapshot(c, s)

        def timed(name, op, **args):
            begin = perf_counter_ns()
            answer = c.call(op, space=s, **args)
            elapsed = perf_counter_ns() - begin
            calls.append(dict(name=name, sdk_ns=elapsed))
            assert answer["revision"] == revision and answer["frame"] is not None
            return answer

        def release(frame):
            assert c.call("frame.release", space=s, frame=frame)["released"]

        def observe(label, index):
            return timed(label, "observe", id=target, observer="AB"[index % 2],
                         viewId="stage", request=REQUEST, delivery=dict(encoding="none"))["frame"]

        mark("open")
        for i in range(3):
            release(observe("warmup", i))
        mark("cacheOnly")
        for i in range(8):
            last = observe("observe", i)
            if i in (0, 1, 7):
                mark(f"observe{i+1}")
        for i in range(16):
            alias = timed("alias", "frame.get", frame=last,
                          delivery=dict(encoding="none", maxWidth=960))
            assert (alias["width"], alias["height"]) == (960, 540)
        mark("aliases")
        # Release every handle except the last thumbnail. From there it must
        # still be possible to recover the full original, including alpha=1.
        kept = alias["frame"]
        for f in c.call("frame.list", space=s)["frames"]:
            if f["frame"] != kept:
                release(f["frame"])
        mark("oneAlias")
        path = work / "raster.rgba"
        raw = timed("file", "frame.get", frame=kept, delivery=dict(encoding="file", path=str(path)))
        assert raw["bytes"] == RAW
        reference = path.read_bytes()
        assert len(reference) == RAW and reference[:4] == bytes([226, 4, 83, 1])
        release(raw["frame"])
        path.unlink()
        for _ in range(3):
            png = timed("png", "frame.get", frame=kept, delivery=dict(encoding="png"))
            assert pixels(png) == reference
            release(png["frame"])
        mark("encoded")
        release(kept)
        mark("released")
        assert c.call("state", space=s)["revision"] == revision
        c.call("close", space=s)
        after = dict(memory=footprint(c.process.pid), mappings=mappings(c.process.pid))
    assert c.process is None
    text = log.read_text()
    projection, = [json.loads(x) for x in re.findall(r"CUTRANS_PROJECTION_STATS (\{.*\})", text)]
    session = [json.loads(x) for x in re.findall(r"CT_SESSION (\{.*\})", text)]
    png_times = iter(json.loads(x) for x in re.findall(r"CT_PNG (\{.*\})", text))
    assert len(session) == len(calls)
    for call, times in zip(calls, session):
        call.update(times)
        if call["name"] == "png":
            call["png"] = next(png_times)
            assert call["png"]["total_ns"] <= times["delivery_ns"]
    assert next(png_times, None) is None
    assert projection["hits"] >= 8 and projection["stores"] >= 1, projection
    return dict(stages=stages, closed=after, projection=projection, calls=calls,
                rgbaSha256=freeze.digest(reference))


def verify_reuse(stages):
    for key, stage in stages.items():
        pool = stage["pool"]
        assert pool["peakBytes"] <= pool["budgetBytes"] == 96 * MIB, pool
        assert pool["chargedBytes"] == pool["pixelBytes"] + pool["metadataBytes"], pool
        assert pool["borrows"] == 0 and pool["frames"] == stage["frames"], pool
        assert pool["blocks"] == len(stage["sources"]), pool
        assert len(stage["mappings"]) == int(key != "open"), stage
        if key in ("open", "cacheOnly", "released"):
            assert pool["chargedBytes"] == 0, pool
        else:
            assert stage["sources"] == stages["observe1"]["sources"]
            assert pool["blocks"] == 1 and pool["pixelBytes"] == RAW, pool
            process = pool["process"]
            assert process["rgbaBytes"] == RAW and process["copiedBytes"] == 0, process
            assert process["conversions"] == process["readbacks"] == 0, process
    for name, count in (("observe1", 1), ("observe2", 2), ("observe8", 8), ("aliases", 24),
                        ("oneAlias", 1), ("encoded", 1)):
        assert stages[name]["frames"] == count, stages[name]
    assert stages["observe8"]["observers"] == ["A", "B"]


def budget(connect, target):
    """Break sharing deliberately. Track independent frames, eviction and close."""
    c = connect("isolated")
    c.env["CUTRANS_PROJECTION_CACHE"] = "0"
    with c:
        s = c.call("open", environment=NAME)["space"]
        samples = []
        for i in range(6):
            f = c.call("observe", space=s, id=target, request=dict(REQUEST, t=i),
                       delivery=dict(encoding="none"))
            samples.append(f)
        full = c.call("frame.stats", space=s)
        assert full["blocks"] == full["frames"] == 3 and full["pixelBytes"] == 3 * RAW, full
        assert full["evictions"] >= 3 and full["peakBytes"] <= full["budgetBytes"], full
        invalid(c, s, samples[0]["frame"])
        for i in range(3, 6):
            serial = samples[i]["frame"]
            f = c.call("frame.get", space=s, frame=serial,
                       delivery=dict(encoding="rgba", crop=dict(x=0, y=0, width=1, height=1)))
            assert base64.b64decode(f["rgba"]) == bytes([1000*i % 256, 1000*i // 256, 83, 1])
            assert f["sourceId"] == samples[i]["sourceId"]
            c.call("frame.release", space=s, frame=f["frame"])
        too_big = c.call("observe", space=s, id=target, request=dict(t=1, width=5120, height=5120),
                         delivery=dict(encoding="rgba", crop=dict(x=0, y=0, width=1, height=1)))
        assert too_big["frame"] is None and base64.b64decode(too_big["rgba"]) == bytes([232, 3, 83, 1])
        refused = c.call("frame.stats", space=s)
        assert refused["rejected"] > full["rejected"] and refused["chargedBytes"] == full["chargedBytes"]
        # Exceed the handle limit using a single source. Each crop is
        # relative to the original, even when the parent is itself a crop.
        alias = samples[-1]
        for i in range(132):
            alias = c.call("frame.get", space=s, frame=alias["frame"], delivery=dict(
                encoding="none", crop=dict(x=i, y=i, width=256, height=256), maxWidth=128))
            assert alias["sourceId"] == samples[-1]["sourceId"]
        capped = c.call("frame.stats", space=s)
        assert capped["frames"] == 128 and capped["pixelBytes"] == RAW and capped["blocks"] == 1
        invalid(c, s, samples[-1]["frame"])
        point = c.call("frame.point", space=s, frame=alias["frame"], x=0, y=0)
        assert (point["x"], point["y"], point["sourceId"]) == (132, 132, alias["sourceId"])
        c.call("close", space=s)
        reopened = c.call("open", environment=NAME)["space"]
        invalid(c, reopened, alias["frame"])
        closed = c.call("frame.stats", space=reopened)
        assert closed["chargedBytes"] == closed["process"]["liveBytes"] == 0, closed
        return dict(retained=full, refused=refused, capped=capped, reopened=closed)


def in_flight(desktop, work, env, connect, target, digest):
    """Release both observers' handles after a third read has acquired the raster."""
    ready = work / "ready"
    cmd = [desktop, "--studio", "--silent", "--environment", NAME, "--id", str(target),
           f"--nanoui-script=resize:1040x700;live:0.5;targets:{ready};live:3",
           f"--nanoui-snapshot={work / 'last.png'}"]
    app = subprocess.Popen(cmd, env=env, cwd=work, stdout=subprocess.PIPE)
    try:
        wait_until(ready.exists, timeout=25)
        with connect("attach") as a, connect("attach") as b, ThreadPoolExecutor(1) as worker:
            s = a.call("open", environment=NAME)["space"]
            assert b.call("open", environment=NAME)["space"] == s

            def observe(client, observer):
                return client.call("observe", space=s, id=target, observer=observer,
                                   viewId="stage", request=REQUEST, delivery=dict(encoding="none"))

            for _ in range(3):
                a.call("frame.release", space=s, frame=observe(a, "A")["frame"])
            left, right = observe(a, "A"), observe(b, "B")
            assert left["frame"] != right["frame"] and left["sourceId"] == right["sourceId"]
            shared = a.call("frame.stats", space=s)
            assert shared["frames"] == 2 and shared["blocks"] == 1 and shared["pixelBytes"] == RAW
            a.call("frame.release", space=s, frame=left["frame"])
            future = worker.submit(b.call, "frame.get", space=s, frame=right["frame"],
                                   delivery=dict(encoding="png"))
            while not future.done():
                if a.call("frame.stats", space=s)["borrows"] > 0:
                    break
            else:
                raise AssertionError("Did not observe a live PNG reader")
            a.call("frame.release", space=s, frame=right["frame"])
            retired = a.call("frame.stats", space=s)
            assert retired["frames"] == 0 and retired["borrows"] == 1, retired
            assert retired["pixelBytes"] == RAW and retired["chargedBytes"] > RAW, retired
            read = future.result(timeout=5)
            assert freeze.digest(pixels(read)) == digest and read["sourceId"] == right["sourceId"]
            if read["frame"] is not None:
                b.call("frame.release", space=s, frame=read["frame"])
            released = a.call("frame.stats", space=s)
            assert released["frames"] == released["borrows"] == released["chargedBytes"] == 0
        raw, _ = app.communicate(timeout=15)
        assert not app.returncode and not json.loads(raw)["message"], raw
        return dict(shared=shared, retired=retired, released=released, rgbaSha256=digest)
    finally:
        if app.poll() is None:
            app.kill()
            app.wait()
        app.stdout.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dev-runtime", type=Path)
    args = parser.parse_args()
    with fixture(args.dev_runtime) as (desktop, work, proof, env, connect, target, revision, report):
        trials = [measure(work, connect, target, revision, i) for i in range(3)]
        assert len({t["rgbaSha256"] for t in trials}) == 1
        for trial in trials:
            verify_reuse(trial["stages"])
            assert not trial["closed"]["mappings"], trial["closed"]
        report.update(trials=trials, budget=budget(connect, target))
        report["inFlight"] = in_flight(desktop, work, env, connect, target, trials[0]["rgbaSha256"])
        freeze.save(proof / "memory-4k.json", report)
        for name in ("observe", "alias", "file", "png"):
            rows = [r for t in trials for r in t["calls"] if r["name"] == name]
            print(name, len(rows), "median ms to SDK", median(r["sdk_ns"] for r in rows) / 1e6)
        print(proof)


if __name__ == "__main__":
    main()
