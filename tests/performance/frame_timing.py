"""Repeat build 89's absolute 4K clocks and separate preparation from scheduling.

Run inside tools/dev_task.py run after the host, SDK and plugins are frozen.
The benchmark compiler, test profile and movie never enter the installation.
"""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
from statistics import median
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "system"))
from playback.prerender import HERE, ROOT, pixels, seed, sha, timed
from service_fixture import prepare_services

sys.path.insert(0, str(ROOT / "tools"))
from freeze import app, binary, compiler, embedded, headless, release, verify

MODES = ("demand", "cache", "predict", "ordered", "prepared-demand", "prepared")
REFERENCE = ROOT / ".local/task-records/movie89/proof/timing89.json"
MONITOR = """
#include "Workspace.h"
CTV ct_service(CT *c, CTV input) {
    CTV page = ct_ui(c,"column");
    CTV monitor = ct_add(c,page,ct_ui(c,"monitor"));
    ct_ui_number(c,monitor,"fps",30);
    ct_add(c,page,ct_ui(c,"ruler"));
    ct_add(c,page,ct_ui(c,"transport"));
    return ct_root(c,page,"film");
}
"""


def desktop_trials(folder, home, env, client, sdk, target, proof, fixed=True, native=False):
    """Exercise NanoUI in an offscreen window or in its AppKit event loop.

    No image transport during playback. Ask for one complete desktop frame
    after pause, then compare a fresh render in an independent process.
    """
    from client import Client
    from desktop.gui_frames import footprint
    desktop = release / app / binary
    name = "bench.monitor" if fixed else "ct.gui"
    window = [1920, 1370] if fixed else [2530, 1308]
    archive = release / "Plugins" / (name + ".cti")
    if fixed:
        source = folder / "monitor"
        source.mkdir()
        manifest = dict(name=name, title="定帧监看", abi=46, services=["gui"], uses=["canvas"])
        (source / "plugin.c").write_text(MONITOR)
        (source / "plugin.json").write_text(json.dumps(manifest))
        archive = folder / (name + ".cti")
        subprocess.run([sys.executable, "-B", sdk / "pack.py", source, archive], env=env, cwd=folder, check=True)
    with client(home) as c:
        if fixed:
            c.call("install", path=str(archive))
        space = c.call("open", environment="video")["space"]
        rev = c.call("state", space=space)["revision"]
    report = dict(desktop=sha(desktop.read_bytes()), gui=sha(archive.read_bytes()),
                  source=[3840, 2160], window=window, fixed=fixed, native=native, trials=[])
    policies = ["ordered" if fixed else "predict"]
    if not native:
        policies[:0] = ["demand", "cache"]
    for mode in policies:
        profile = shutil.copytree(home, folder / mode)
        local = dict(env, CUTRANS_HOME=str(profile), CUTRANS_VIDEO_STATS="1",
                     CUTRANS_VIDEO_PREFETCH="1" if mode in ("ordered", "predict") else "0",
                     CUTRANS_VIDEO_CACHE_MIB="0" if mode == "demand" else "64",
                     CUTRANS_PROJECTION_CACHE="0" if mode == "demand" else "1",
                     CUTRANS_PROVIDERS=json.dumps({"gui": name}))
        start, end = folder / ("start-" + mode), folder / ("end-" + mode)
        snapshot = proof / (("monitor-" if fixed else "default-") + mode + ".png")
        script = [f"resize:{window[0]}x{window[1]}", "live:0.25", "id:stage/aspect", "live:0.6",
                  f"targets:{start}", "live:1", "id:transport/play", "live:2.6",
                  "id:transport/pause", "live:0.7", f"targets:{end}", "live:2"]
        cmd = [desktop, "--studio", "--silent", "--environment", "video", "--id", str(target)]
        if native:
            script = [f"drag:{window[0]}x{window[1]}", "wait:0.45", "id:stage/aspect", "wait:0.65",
                      f"targets:{start}", "wait:0.75", "id:transport/play", "wait:2.6",
                      "id:transport/pause", "wait:0.7", f"targets:{end}", "wait:1.8", "menukey:q"]
            cmd.append("--nanoui-play=" + ";".join(script))
        else:
            cmd.extend(["--nanoui-script=" + ";".join(script), "--nanoui-snapshot=" + str(snapshot)])
        output = tempfile.TemporaryFile(dir=folder)
        errors = tempfile.TemporaryFile(dir=folder)
        proc = subprocess.Popen(cmd, env=local, cwd=folder, stdout=output, stderr=errors)

        def until(marker):
            stop = time.monotonic() + 30
            while not marker.exists():
                if proc.poll() is not None:
                    errors.seek(0)
                    raise RuntimeError(errors.read()[-1800:])
                if time.monotonic() > stop:
                    raise TimeoutError(str(marker))
                time.sleep(0.012)

        try:
            until(start)
            c = Client(release / app / headless, mode="attach")
            c.env = local
            with c:
                space = c.call("open", environment="video")["space"]
                c.call("frame.watch", space=space, enabled=True)
                baseline = footprint(proc.pid)
                active = None
                if native:
                    from playback.forecast import frontpid
                    time.sleep(2.0)
                    active = frontpid() == proc.pid
                until(end)
                paused = footprint(proc.pid)
                frames = [f for f in c.call("frame.list", space=space)["frames"] if f["desktop"] and f["id"] == target]
                assert len(frames) == 1 and frames[0]["revision"] == rev, frames
                frame, = frames
                pool = c.call("frame.stats", space=space)
                rgba = sha(pixels(c.call("frame.get", space=space, frame=frame["frame"])))
            proc.wait(timeout=20)
            output.seek(0)
            errors.seek(0)
            raw, log = output.read(), errors.read()
            assert proc.returncode == 0, log[-2400:]
            assert frame["request"]["t"] > 0 and b"nanoui: --nanoui-play:" not in log, (frame, log[-1200:])
            if not native:
                state = json.loads(raw)
                assert not state["message"] and state["revision"] == rev, state
                assert state["framing"] == 1 and state["time"] == frame["request"]["t"], (frame, state)
            all_stats = [json.loads(x) for x in re.findall(rb"CUTRANS_VIDEO_STATS (\{.*\})", log)]
            stats, = [row for row in all_stats if row["live_presented"]]
            if fixed:
                assert (stats["scheduled"] > 0) == (mode == "ordered"), stats
            assert stats["peak_bytes"] <= int(local["CUTRANS_VIDEO_CACHE_MIB"]) * 1024 * 1024, stats
            request = dict(t=frame["request"]["t"], width=frame["width"], height=frame["height"])
            if not native:
                assert (request["width"], request["height"]) == (3840, 2160), request
            with client(profile) as other:
                s = other.call("open", environment="video")["space"]
                direct = other.call("observe", space=s, id=target, request=request)
                assert rgba == sha(pixels(direct))
            ms = stats["total_visible_age_ns"] / max(1, stats["visible_ticks"]) / 1e6
            info = dict(mode=mode, presentation=request, stats=stats, frame_pool=pool, rgba=rgba,
                        baseline=baseline, paused=paused,
                        active_at_midpoint=active, script=";".join(script).replace(str(folder), "$WORK"),
                        mean_visible_age_ms=ms, screenshot=None if native else snapshot.name,
                        presentations_per_media_second=stats["live_presented"] / frame["request"]["t"])
            report["trials"].append(info)
            print(mode, request, stats["live_presented"], stats["prefetch_hits"], round(ms, 3), flush=True)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            output.close()
            errors.close()
    return report


def summary(rows):
    waits = sorted((r["delivered"] - r["issued"]) / 1e6 for r in rows)
    late = [(r["delivered"] - r["deadline"]) / 1e6 for r in rows]
    return dict(frames=len(rows), on_time=sum(x <= 0 for x in late),
                first_wait=(rows[0]["delivered"] - rows[0]["issued"]) / 1e6,
                first_lag=late[0], end_lag=late[-1], worst_lag=max(late),
                wait_median=median(waits), wait_p95=waits[(len(waits)*95+99)//100-1])


def totals(trials):
    output = {}
    for mode in sorted({trial["mode"] for trial in trials}):
        series = [trial for trial in trials if trial["mode"] == mode]
        group = output[mode] = {}
        for name, segment in (("cold", slice(60)), ("warm", slice(60, 120))):
            part = group[name] = summary([r for x in series for r in x["rows"][segment]])
            part["by_round"] = [x[name]["on_time"] for x in series]
        group["first_requested_ms"] = [round(x["cold"]["first_wait"] + x["prepare_ns"]/1e6, 4) for x in series]
        group["preparation_ms"] = [x["prepare_ns"]/1e6 for x in series]
        group["peak_rss"] = max(x["process"]["peak_rss"] for x in series)
        group["peak_footprint"] = max(x["process"]["peak_footprint_bytes"] for x in series)
        group["peak_cache"] = max(x["counters"]["peak_bytes"] for x in series)
        for counter in ("scheduled", "scheduled_hits", "scheduled_joined", "prefetched",
                        "prefetch_hits", "renders", "wasted", "render_ns", "prefetch_ns"):
            group[counter] = sum(x["counters"][counter] for x in series)
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", type=Path, default=REFERENCE,
                        help="An existing timing89.json with the movie identity and independent MCP hashes")
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--check-only", action="store_true")
    parser.add_argument("--gui", action="store_true", help="Run only the signed desktop trials with a fixed-rate monitor")
    parser.add_argument("--free", action="store_true", help="With --gui, run the default GUI without a fixed sampling grid")
    parser.add_argument("--native", action="store_true", help="Measure both GUIs in real native windows, without the scripted 50 ms frame loop")
    parser.add_argument("--full", action="store_true", help="Run both desktop trials and all fixed-clock trials on the same movie")
    parser.add_argument("--pause-before-timing", action="store_true", help="Prepare the driver and movie, then wait for Enter to start the timed trials")
    args = parser.parse_args()
    if args.native:
        args.gui = True
    assert args.rounds >= 1
    baseline = json.loads(args.reference.read_bytes())
    verify()
    sdk = release / "SDK"
    sys.path.insert(0, str(sdk))
    from client import Client

    host = release / app / headless
    runtime = release / embedded / compiler
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        folder = Path(tmp)
        driver = Path(os.environ["CUTRANS_TASK_DIR"]) / "build" / "bin" / "frame_timing"
        if not args.gui:
            driver.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(["zig", "build-exe", "-O", "safe", "--dep", "session",
                            "-Mroot=tests/system/performance/frame_stages.zig", "-O", "safe", "-lc", "-framework", "AudioToolbox",
                            "-Msession=src/host/session.zig", "-femit-bin=" + str(driver)], check=True, cwd=ROOT)
        env = dict(os.environ, HOME=tmp, CFFIXED_USER_HOME=tmp, TMPDIR=tmp + "/", CUTRANS_RUNTIME=str(runtime), LC_ALL="C")
        home = folder / "seed"
        prepare_services(host, home, env=env)

        def client(path):
            c = Client(host, mode="isolated")
            c.env = dict(env, CUTRANS_HOME=str(path), CUTRANS_PROJECTION_CACHE="0")
            return c

        packages = {name: release / "Plugins" / (name + ".cti") for name in ("ct.media", "ct.decode", "ct.decode.video")}
        grade = folder / "bench.grade.cti"
        # Compile the exact same C filter for this SDK in a disposable package.
        source = shutil.copytree(HERE / "prerender33", folder / "bench.grade")
        spec = source / "plugin.json"
        spec.write_text(json.dumps(dict(json.loads(spec.read_bytes()), abi=46)))
        subprocess.run([sys.executable, "-B", sdk / "pack.py", source, grade, "--lib", sdk / "deps/ct.media"],
                       env=env, cwd=tmp, check=True)
        packages["bench.grade"] = grade
        checksums = {k: sha(v.read_bytes()) for k, v in packages.items()}
        src, dst, movie = seed(folder, shutil.which("ffmpeg"), client(home), packages, 3840)
        assert movie == baseline["movie"], movie
        if args.pause_before_timing:
            print("Prepared movie and driver", flush=True)
            input()
        if args.gui or args.full:
            for fixed in ((False, True) if args.full or args.native else (not args.free,)):
                prefix = "native-" if args.native else ""
                workspace = folder / (prefix + ("monitor" if fixed else "default"))
                workspace.mkdir()
                baseline_home = shutil.copytree(home, workspace / "seed")
                gui = desktop_trials(workspace, baseline_home, env, client, sdk, dst, proof, fixed=fixed, native=args.native)
                gui.update(fixture=checksums, movie=movie)
                previous = args.reference.with_name(workspace.name + "89.json")
                if previous.exists():
                    data = json.loads(previous.read_bytes())
                    assert data["movie"] == movie
                    gui["reference"] = dict(sha256=sha(previous.read_bytes()), desktop=data["desktop"],
                                            trials=[dict(mode=t["mode"], presentation=t["presentation"],
                                                         mean_visible_age_ms=t["mean_visible_age_ms"],
                                                         peak_bytes=t["stats"]["peak_bytes"],
                                                         presented=t["stats"]["live_presented"])
                                                    for t in data["trials"]])
                (proof / (workspace.name + ".json")).write_text(json.dumps(gui, indent=2) + "\n")
        if args.gui:
            return
        report = dict(host=sha(host.read_bytes()), runtime=sha(runtime.read_bytes()), fixture=checksums,
                      movie=movie, ids=[src, dst], driver=sha(driver.read_bytes()), trials=[],
                      reference=dict(sha256=sha(args.reference.read_bytes()), host=baseline["host"],
                                     totals=baseline["totals"], mcp=baseline["mcp"]))
        expected = {int(k): v for k, v in baseline["mcp"].items()}

        def run(mode, label):
            with tempfile.TemporaryDirectory(dir=tmp) as workspace:
                path = shutil.copytree(home, Path(workspace) / label)
                cache = "0" if mode in ("demand", "prepared-demand", "check") else "1"
                response, process, _ = timed([driver, mode, str(dst)], folder,
                                             dict(env, CUTRANS_HOME=str(path), CUTRANS_PROJECTION_CACHE=cache))
                response["process"] = process
                return response

        guard = report["verification"] = run("check", "verification")
        assert guard["held_sha"] == expected[0]
        assert guard["stats"]["peak_bytes"] <= 3840 * 2160 * 4
        with client(shutil.copytree(home, folder / "mcp")) as c:
            space = c.call("open", environment="video")["space"]

            def observe(tick):
                photo = c.call("observe", space=space, id=dst, request=dict(t=tick/30, width=3840, height=2160))
                return sha(pixels(photo))

            actual = {tick: observe(tick) for tick in expected}
            assert actual == expected, (actual, expected)
            c.call("patch", space=space, id=dst, patches=[dict(op="replace", path="/amount", value=4)])
            assert observe(2) == guard["edited_sha"] and observe(47) == guard["seek_sha"]
        report["mcp"] = actual
        print("Independent MCP, preparation, edit, seek, pause, lease and live delivery verified", flush=True)
        (proof / "frame_verification.json").write_text(json.dumps(report, indent=2) + "\n")
        if args.check_only:
            return
        for n in range(args.rounds):
            # Rotate pairs and reverse the second pass to avoid always
            # giving the same policy the first (or last) run.
            modes = MODES[2*(n%3):] + MODES[:2*(n%3)]
            for mode in (modes if n % 2 == 0 else modes[::-1]):
                start = time.time()
                row = run(mode, f"t{n}-{mode}")
                rows = row["rows"]
                assert len(rows) == 120 and dict(zip(row["probes"], row["digests"])) == expected
                row.update(mode=mode, round=n+1, epoch_start=start, epoch_end=time.time(),
                           cold=summary(rows[:60]), warm=summary(rows[60:]))
                report["trials"].append(row)
                print(mode, n+1, row["cold"]["on_time"], row["warm"]["on_time"],
                      round(row["prepare_ns"]/1e6, 2), round(row["cold"]["first_wait"], 2),
                      row["counters"]["scheduled_hits"], row["counters"]["scheduled_joined"], flush=True)
        report["totals"] = totals(report["trials"])
        (proof / "frame_timing.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
