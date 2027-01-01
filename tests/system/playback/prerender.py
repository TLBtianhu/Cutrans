"""Paired demand/cache/prediction trials. Run under tools/dev_task.py run.
Default: verify the frozen build, test its signed GUI and MCP, and time the
same Stream compiled from that verified source tree with a controlled clock.
Use --dev-runtime ... [--desktop ...] for preliminary local measurements.
"""
import argparse
from collections import defaultdict
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
from statistics import median
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sdk_fixture import dependency
from delivery.video_region import pixels

ROOT = Path(__file__).resolve().parents[3]
HERE = Path(__file__).resolve().parents[1]
MODES = ("demand", "cache", "predict")
MIB = 1024 ** 2


def sha(data):
    return hashlib.sha256(data).hexdigest()


def build(work, sdk, driver, runtime, host):
    # All binaries outside the distribution are under this task's scratch.
    cmd = ["zig", "build-exe", "-O", "safe", "--dep", "session",
           "-Mroot=tests/system/playback/prerender.zig", "-O", "safe", "-lc", "-framework", "AudioToolbox",
           "-Msession=src/host/session.zig", f"-femit-bin={driver}"]
    subprocess.run(cmd, check=True, cwd=ROOT)
    if host is None:
        host = work / "headless"
        subprocess.run(["zig", "build-exe", "-O", "safe", "-lc", "-framework", "AudioToolbox",
                        "src/host/main.zig", f"-femit-bin={host}"], check=True, cwd=ROOT)
    elif not host.is_file():
        raise FileNotFoundError(host)
    if not runtime.is_file():
        raise FileNotFoundError(runtime)
    output = {}
    libs = {}
    for path in (dependency(sdk, "ct.media"), ROOT / "plugins/src/ct.decode", ROOT / "plugins/src/ct.decode.video",
                 HERE / "prerender33"):
        original = json.loads((path / "plugin.json").read_bytes())
        name = original["name"]
        src = shutil.copytree(path, work / name)
        archive = work / (name + ".cti")
        flags = [arg for dep in original.get("requires", []) for arg in ("--lib", libs[dep])]
        subprocess.run([sys.executable, "-B", sdk / "pack.py", src, archive, *flags],
                       cwd=work, check=True, stdout=subprocess.DEVNULL)
        output[name] = archive
        libs[name] = src
    return host, output


def seed(work, ffmpeg, client, packages, width):
    movie = work / "testsrc.mov"
    size = max(1280, width)
    args = ["-f", "lavfi", "-i", f"testsrc2=size={size}x{size*9//16}:rate=30:duration=4", "-c:v", "libx264",
            "-threads", "1", "-g", "120", "-bf", "3", "-sc_threshold", "0", "-pix_fmt", "yuv420p"]
    subprocess.run([ffmpeg, "-v", "error", *args, movie], check=True)
    with client as c:
        for archive in packages.values():
            c.call("install", path=str(archive))
        c.call("env.create", environment="video")
        s = c.call("open", environment="video")["space"]
        media = c.call("asset.import", space=s, path=str(movie))["id"]
        src = c.call("create", space=s, plugin="ct.decode.video", values={"asset": media})["id"]
        dst = c.call("create", space=s, plugin="bench.grade", values={"source": src})["id"]
        c.call("env.flush", space=s)
    return src, dst, dict(ffmpeg=args, sha256=sha(movie.read_bytes()), bytes=movie.stat().st_size)


def timed(command, work, env):
    # macOS time -l reports peak RSS in bytes, including decoder, modules
    # and UI, unlike Stream.stats().peak_bytes which counts cached RGBA only.
    run = subprocess.run(["/usr/bin/time", "-l", *command], cwd=work, capture_output=True, text=True,
                         env=env, timeout=120)
    if run.returncode:
        raise RuntimeError(f"{command} exited {run.returncode}\n{run.stderr[-2200:]}\n{run.stdout[-1000:]}")
    times = re.search(r"([\d.]+) real\s+([\d.]+) user\s+([\d.]+) sys", run.stderr)
    wall, user, system = map(float, times.groups())
    peak = int(re.search(r"(\d+)\s+maximum resident set size", run.stderr)[1])
    process = dict(wall_s=wall, user_s=user, system_s=system, peak_rss=peak)
    process["peak_footprint_bytes"] = int(re.search(r"(\d+)\s+peak memory footprint", run.stderr)[1])
    process["projection_cache"] = [json.loads(x) for x in re.findall(r"CUTRANS_PROJECTION_STATS (\{.*?\})", run.stderr)]
    return json.loads(run.stdout), process, run.stderr


def summarize(samples):
    waits = sorted(x["wait_ns"] / 1e6 for x in samples)
    return dict(n=len(waits), median_ms=round(median(waits), 4),
                p95_ms=round(waits[math.ceil(.95*len(waits))-1], 4), max_ms=round(waits[-1], 4),
                sampled_peak_rss=max(x["resident_bytes"] for x in samples),
                # Waiting for this frame and accumulated lateness against
                # an absolute 30 Hz clock are two different quantities.
                wait_over_33ms=sum(x["wait_ns"] > 1e9/30 for x in samples),
                elapsed_over_33ms=sum(x["late_ns"] > 1e9/30 for x in samples))


def keys(samples):
    return [(x["name"], x["tick"], x["width"], x["height"], x["rgba"]) for x in samples]


def timeline(samples):
    # Keep compact per-frame data. Aggregate medians don't distinguish the
    # first slow request after a seek from later prediction misses.
    columns = ("name", "tick", "wait_ns", "late_ns", "resident_bytes")
    counters = ("bytes", "hits", "prefetched", "prefetch_hits", "cancelled", "evictions",
                "wasted", "throttled", "cycle_kept", "backoffs")
    return {**{key: [s[key] for s in samples] for key in columns},
            **{key: [s["counters"][key] for s in samples] for key in counters}}


def check_stream(mode, data):
    stats = data["counters"]
    samples = data["samples"]
    grouped = defaultdict(list)
    for s in samples:
        grouped[s["name"]].append(s)
    by_name = {name: rows[0] for name, rows in grouped.items()}
    assert len({s["rgba"] for s in grouped["forward"]}) == 36
    assert by_name["scrubEnd"]["rgba"] == by_name["reopen"]["rgba"]
    assert by_name["base"]["rgba"] == by_name["unrelated"]["rgba"]
    assert by_name["unrelated"]["rgba"] != by_name["local"]["rgba"]
    assert by_name["local"]["rgba"] != by_name["upstream"]["rgba"]
    assert stats["peak_bytes"] <= 64*MIB and stats["cancelled"] > 0, stats
    assert data["release"]["cancel_cache_bytes"] == 0, data["release"]
    if mode == "demand":
        assert not any(stats[x] for x in ("hits", "peak_bytes", "prefetched")), stats
    else:
        assert stats["reused"] >= 1 and stats["invalidations"] >= 2, stats
        # Sequential forward and reverse frames can now skip local insertion.
        # At 720p this can eliminate evictions entirely. Check avoided
        # local reservations; the resize uses manual mode.
        if stats["evictions"] == 0:
            assert stats["bypassed_stores"] >= len(grouped["forward"]), stats
            full = 4 * samples[0]["width"] * samples[0]["height"]
            assert stats["bypassed_bytes"] == stats["bypassed_stores"] * full, stats
            assert stats["peak_bytes"] + stats["bypassed_bytes"] > 64*MIB, stats
        assert by_name["unrelated"]["counters"]["reused"] > by_name["base"]["counters"]["reused"]
        # At 3840×2160 only two frames fit. A 5-frame cycle cannot be held.
        capacity = (64 * MIB) // (4 * samples[0]["width"] * samples[0]["height"])
        loop_hits = grouped["loop"][-1]["counters"]["hits"] - grouped["fill"][-1]["counters"]["hits"]
        # Keep the resident portion of a repeated cycle even when it cannot
        # all fit, instead of evicting all of it on every pass.
        assert loop_hits == min(5, capacity) * 3, (capacity, loop_hits)
        if 0 < capacity < 5:
            for key in ("evictions", "cycle_kept"):
                delta = grouped["loop"][-1]["counters"][key] - grouped["fill"][-1]["counters"][key]
                expected = len(grouped["loop"]) - loop_hits if key == "cycle_kept" else 0
                assert delta == expected, (key, delta, stats)
        assert stats["shared_hits"] >= stats["hits"] >= loop_hits
    if mode == "cache":
        assert stats["prefetched"] == 0, stats
    if mode == "predict":
        assert stats["prefetch_hits"] > 0, stats
        assert grouped["near"][-1]["counters"]["prefetch_hits"] > by_name["park"]["counters"]["prefetch_hits"]
    return {name: summarize(rows) for name, rows in grouped.items()}


def check_reference(client, ids, sequence, clocks):
    """Separate process, no Stream: observe every distinct required picture via MCP."""
    src, dst = ids
    count = 0
    seen = {}
    with client as c:
        space = c.call("open", environment="video")["space"]
        def edit(target, path, value):
            c.call("patch", space=space, id=target, patches=[dict(op="replace", path=path, value=value)])
            seen.clear()
        for name, tick, w, h, expected in sequence:
            if name == "unrelated":
                edit(dst, "/note", "no effect")
            if name == "local":
                edit(dst, "/amount", 4)
            if name == "upstream":
                edit(src, "/offset", .1)
            key = (tick, w, h)
            if key not in seen:
                frame = c.call("observe", space=space, id=dst, stats=True, request=dict(t=tick/30, width=w, height=h))
                assert {x["id"] for x in frame["stats"]["samples"]} == {src, dst}
                seen[key] = sha(pixels(frame))
                count += 1
            assert seen[key] == expected, (name, tick, w, h, expected, seen[key])
        for (t, w, h), expected in clocks.items():
            frame = c.call("observe", space=space, id=dst, request=dict(t=t, width=w, height=h))
            assert sha(pixels(frame)) == expected, ("refresh", t, w, h, expected)
    return count


def check_clock(data, clocks, w, h):
    ages = []
    displayed = None
    misses = 0
    rows = data["clock"]
    for r in rows:
        if r["refresh"] is not None:
            displayed = r["refresh"]
            key = (displayed, w, h)
            assert clocks.setdefault(key, r["rgba"]) == r["rgba"]
        else:
            misses += 1
        if displayed is not None:
            ages.append((r["t"] - displayed) * 1000)
    assert ages and min(ages) >= 0
    stats = data["total"]
    assert stats["blank_ticks"] == len(rows)-len(ages)
    assert stats["held_ticks"] == misses-stats["blank_ticks"]
    assert stats["live_presented"] == len(rows)-misses
    assert abs(stats["total_visible_age_ns"] - sum(ages) * 1e6) <= len(rows)
    return dict(refreshes=len(rows), no_new_picture=misses, blank=len(rows)-len(ages),
                median_age_ms=round(median(ages), 4), p95_age_ms=round(sorted(ages)[math.ceil(.95*len(ages))-1], 4),
                max_enqueue_ms=round(max(r["submit_ns"] for r in rows)/1e6, 4),
                deadline_hits=data["total"]["deadline_hits"]-data["counters"]["deadline_hits"])


def gui(work, desktop, env, dst, proof, mode, label):
    snap = proof / f"video-{label}-{mode}.png"
    script = ("resize:1060x700;id:stage/aspect;live:0.45;id:transport/play;live:1.35;id:transport/pause;"
              "live:0.45;id:transport/reset;live:0.4;id:transport/play;live:0.4;id:transport/pause;live:0.3")
    cmd = [desktop, "--environment", "video", "--studio", "--id", str(dst), "--silent",
           "--nanoui-dark", f"--nanoui-snapshot={snap}", f"--nanoui-script={script}"]
    extra = dict(CUTRANS_VIDEO_STATS="1", CUTRANS_VIDEO_PREFETCH="1" if mode == "predict" else "0",
                 CUTRANS_VIDEO_CACHE_MIB="0" if mode == "demand" else "64",
                 CUTRANS_PROJECTION_CACHE="0" if mode == "demand" else "1", CUTRANS_PROJECTION_STATS="1")
    state, process, log = timed(cmd, work, dict(env, **extra))
    stats = [json.loads(x) for x in re.findall(r"CUTRANS_VIDEO_STATS (\{.*\})", log)]
    assert state["id"] == dst and state["framing"] == 1 and not state["message"] and state["time"] > 0, state
    assert stats and sum(s["displayed"] for s in stats) > 0, log[-1200:]
    if mode == "demand":
        assert all(s["peak_bytes"] == 0 for s in stats)
    if mode != "predict":
        assert all(s["prefetched"] == 0 for s in stats)
    else:
        assert sum(s["prefetched"] for s in stats) > 0, stats
    return dict(process=process, script=script, stats=stats, time=state["time"],
                snapshot=snap.name, revision=state["revision"])


def bench(args, work, proof):
    sys.path.insert(0, str(ROOT / "tools"))
    from service_fixture import prepare_services
    from freeze import app, binary, compiler, embedded, headless, kit, release, verify
    if args.dev_runtime:
        runtime, sdk, host, desktop = args.dev_runtime.resolve(), kit, None, args.desktop
        if desktop and desktop.with_name("cutrans-headless").is_file():
            host = desktop.with_name("cutrans-headless").resolve()
        version = "development"
    else:
        rec = verify()
        runtime, sdk = release / embedded / compiler, release / "SDK"
        host, desktop = release / app / headless, release / app / binary
        version = rec["version"]
    sys.path.insert(0, str(sdk))
    from client import Client
    driver = work / "driver"
    host, packages = build(work, sdk, driver, runtime, host)
    original = work / "seed"
    env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work),
               TMPDIR=str(work)+"/", CUTRANS_RUNTIME=str(runtime), LC_ALL="C")
    # Both the benchmark and the MCP reference start from copies of the
    # same installed profile. Keep service installation out of every timer.
    prepare_services(host, original, env=env)
    def isolated(path):
        c = Client(host, mode="isolated")
        c.env = dict(env, CUTRANS_HOME=str(path), CUTRANS_PROJECTION_CACHE="0")
        return c
    src, dst, movie = seed(work, args.ffmpeg, isolated(original), packages, args.width)
    ids = (src, dst)
    info = dict(version=version, host=sha(host.read_bytes()), runtime=sha(runtime.read_bytes()),
                desktop=sha(desktop.read_bytes()) if desktop else None, driver=sha(driver.read_bytes()),
                fixture={k:sha(v.read_bytes()) for k,v in packages.items()}, movie=movie, ids=ids,
                cpu=subprocess.check_output(["sysctl", "-n", "machdep.cpu.brand_string"], text=True).strip(),
                os=subprocess.check_output(["sw_vers", "-productVersion"], text=True).strip(),
                pixel_format="RGBA8", width=args.width, height=args.width*9//16, trials=[], gui={})
    expected, all_samples, clocks = None, defaultdict(lambda: defaultdict(list)), {}
    modes = ("demand", "local", "cache") if args.cache_split else MODES
    for i in range(args.rounds):
        # Rotate order so no mode always gets the first run.
        for mode in modes[i%3:] + modes[:i%3]:
            path = shutil.copytree(original, work / f"case-{i}-{mode}")
            run_mode = "cache" if mode == "local" else mode
            cmd = [driver, run_mode, *map(str, ids), str(info["width"]), str(info["height"])]
            condition = dict(env, CUTRANS_HOME=str(path), CUTRANS_PROJECTION_STATS="1",
                             CUTRANS_PROJECTION_CACHE="0" if mode in ("demand", "local") else "1")
            data, cost, _ = timed(cmd, work, condition)
            if mode == "local":
                assert not cost["projection_cache"], "upstream cache unexpectedly enabled"
            clock = check_clock(data, clocks, info["width"], info["height"])
            breakdown = check_stream(run_mode, data)
            sequence = keys(data["samples"])
            if expected is None:
                expected = sequence
            assert len(expected) == len(sequence), (len(expected), len(sequence))
            assert expected == sequence, next((before, after) for before, after in zip(expected, sequence) if before != after)
            for sample in data["samples"]:
                all_samples[mode][sample["name"]].append(sample)
            trial = dict(round=i+1, mode=mode, process=cost, counters=data["counters"], clock=clock,
                         digest_ns=data["digest_ns"], live_digest_ns=data["live_digest_ns"],
                         incl_clock=data["total"], timeline=timeline(data["samples"]), release=data["release"],
                         elapsed_ns=data["elapsed_ns"], phases=breakdown)
            print(mode, i+1, "forward", breakdown["forward"], cost, data["counters"], flush=True)
            info["trials"].append(trial)
    info["latency"] = {mode:{name:summarize(rows) for name,rows in phases.items()}
                       for mode, phases in all_samples.items()}
    info["rgba_checks_per_trial"] = len(expected)
    ref = isolated(shutil.copytree(original, work / "reference"))
    info["mcp_pictures"] = check_reference(ref, ids, expected, clocks)
    info["mcp_live_pictures"] = len(clocks)
    info["sequence_sha256"] = sha(json.dumps(expected).encode())
    path = shutil.copytree(original, work / "overlap")
    cmd = [driver, "overlap", *map(str, ids), str(info["width"]), str(info["height"])]
    overlap, _, _ = timed(cmd, work, dict(env, CUTRANS_HOME=str(path), CUTRANS_PROJECTION_CACHE="0"))
    by_tick = {tick: digest for name, tick, w, h, digest in expected if name == "forward"}
    assert overlap["retired"] == len(overlap["photos"]) == 3
    assert all(s["rgba"] == by_tick[s["tick"]] for s in overlap["photos"])
    info["overlap"] = dict(retired=overlap["retired"], verifiedTicks=[s["tick"] for s in overlap["photos"]])
    assert len(overlap["paused"]) == 10
    assert all(s["rgba"] == by_tick[s["tick"]] for s in overlap["paused"])
    info["paused_loop"] = dict(settled=overlap["settled"], timeline=timeline(overlap["paused"]))
    print("MCP pictures", info["mcp_pictures"], "live", info["mcp_live_pictures"],
          "checked positions", len(expected)*len(info["trials"]), flush=True)
    if desktop and not args.cache_split:
        label = f"{'dev-' if args.dev_runtime else ''}{args.width}"
        for mode in MODES:
            path = shutil.copytree(original, work / f"gui-{mode}")
            info["gui"][mode] = gui(work, desktop.resolve(), dict(env, CUTRANS_HOME=str(path)), dst, proof, mode, label)
            print("GUI", mode, info["gui"][mode]["stats"], flush=True)
    return info


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--dev-runtime", type=Path)
    p.add_argument("--desktop", type=Path)
    p.add_argument("--ffmpeg", default=shutil.which("ffmpeg"))
    p.add_argument("--rounds", type=int, default=3)
    p.add_argument("--cache-split", action="store_true", help="关闭预取，分别测无缓存、只有本地整帧缓存、两级缓存")
    p.add_argument("--width", type=int, default=1280, choices=[640, 1280, 1920, 3840])
    a = p.parse_args()
    if not a.ffmpeg or a.rounds < 1 or (a.desktop and not a.dev_runtime):
        p.error("Need ffmpeg and positive rounds. --desktop is only for development.")
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        info = bench(a, Path(tmp), proof)
        name = f"prerender33-{'dev-' if a.dev_runtime else ''}{a.width}{'-split' if a.cache_split else ''}.json"
        (proof / name).write_text(json.dumps(info, indent=2, ensure_ascii=False)+"\n")


if __name__ == "__main__":
    main()
