"""Paired real movie trials on the signed desktop, each with a fresh profile.

Run from a registered tools/dev_task.py task. --kind foreground opens visible
application windows, drives only these processes through their built-in script,
and verifies the frontmost PID while observing device clocks over attached MCP.
No interaction with another app or system audio settings is required.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import resource
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools"))
from freeze import app, binary, build, headless, files, release, save, sha, verify

GUI = release / app / binary
HOST = release / app / headless
MOVIE = ROOT / "out/works" / f"急性恋愛中毒 · 构建 {build}" / "作品环境"


def client(env, mode="isolated"):
    from client import Client
    prepare_services(HOST, env['CUTRANS_HOME'], env=env)
    c = Client(HOST, mode=mode)
    c.env = env
    return c


def setup(path, flag, reference):
    path.mkdir()
    env = dict(os.environ, HOME=str(path), TMPDIR=str(path) + "/", CFFIXED_USER_HOME=str(path),
               CUTRANS_HOME=str(path / "profile"))
    for key in ("CUTRANS_RUNTIME", "CUTRANS_VIDEO_CACHE_MIB", "CUTRANS_PROJECTION_CACHE", "NANOUI_RESTORE"):
        env.pop(key, None)
    # Different processes importing an environment would contend for the
    # source directory lock. Each trial gets its own byte-identical clone.
    source = path / "handoff"
    subprocess.run(["/bin/cp", "-cR", MOVIE, source], check=True)
    assert files(source) == files(MOVIE)
    with client(env) as c:
        c.call("env.import", path=str(source), environment="试听")
        space = c.call("open", environment="试听")["space"]
        # Supply the same start point and warming policy for each run.
        for t in (36., 38., 36.):
            result = c.call("observe", space=space, id=1, request=dict(t=t, width=320, height=180,
                                                                       rate=48000, frames=1024))
            for kind in ("image", "audio"):
                key = f"{t}/{kind}"
                digest = hashlib.sha256(result[kind].encode()).hexdigest()
                assert reference.setdefault(key, digest) == digest, key
    env.update(CUTRANS_VIDEO_STATS="1", CUTRANS_VIDEO_PREFETCH=str(flag))
    return env


def extract(stderr):
    stats = [json.loads(x) for x in re.findall(r"CUTRANS_VIDEO_STATS (\{.*\})", stderr)]
    assert stats and sum(s["visible_ticks"] for s in stats) > 0, stderr[-1200:]
    assert all(s["bytes"] == 0 for s in stats), stats
    return stats


def cpu():
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_utime + usage.ru_stime


def finish(proc, timeout):
    """Collect this app's own macOS peak RSS and CPU, excluding attached MCP."""
    deadline = time.monotonic() + timeout
    try:
        while time.monotonic() < deadline:
            pid, status, usage = os.wait4(proc.pid, os.WNOHANG)
            if pid:
                proc.returncode = os.waitstatus_to_exitcode(status)
                return dict(exitCode=proc.returncode, peakRSS=usage.ru_maxrss,
                            appCPUSeconds=round(usage.ru_utime + usage.ru_stime, 4))
            time.sleep(.05)
        raise subprocess.TimeoutExpired(proc.args, timeout)
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=10)


def total(rows, flag):
    rows = [row for row in rows if row["flag"] == flag]
    frames = [x for row in rows for x in row["videoStats"]]
    values = {k: sum(x[k] for x in frames) for k in (
        "requests", "displayed", "renders", "prefetched", "deadline_hits", "deadline_offers",
        "live_presented", "ready_replaced", "empty_ticks", "deadline_early", "deadline_late", "backoffs",
        "unpresented", "held_ticks", "late_presentations", "slow_intervals", "wasted",
        "deadline_inflight", "deadline_invalidated",
        "cancelled", "visible_ticks", "blank_ticks", "cadence_matches", "render_ns", "prefetch_ns")}
    if not flag:
        assert not values["prefetched"], values
    assert values["visible_ticks"] > 0 and values["live_presented"] > 0, values
    assert values["deadline_hits"] <= values["live_presented"] <= values["displayed"], values
    return dict(flag=flag, runs=len(rows), **values,
                evaluations=values["renders"] + values["prefetched"],
                meanAgeMs=round(sum(x["total_age_ns"] for x in frames) / values["live_presented"] / 1e6, 3),
                meanVisibleMs=round(sum(x["total_visible_age_ns"] for x in frames) / values["visible_ticks"] / 1e6, 3),
                maxAgeMs=round(max(x["max_age_ns"] for x in frames) / 1e6, 3),
                maxVisibleMs=round(max(x["max_visible_age_ns"] for x in frames) / 1e6, 3),
                maxIntervalMs=round(max(x["max_interval_ns"] for x in frames) / 1e6, 3),
                peakBytes=max(x["peak_bytes"] for x in frames),
                peakRSS=max(row["peakRSS"] for row in rows),
                appCPUSeconds=round(sum(row["appCPUSeconds"] for row in rows), 4),
                cpuChildrenSeconds=round(sum(row["cpuChildrenSeconds"] for row in rows), 4),
                **{k: sum(row["audio"][k] for row in rows)
                   for k in ("callbacks", "underruns", "missing_frames", "output_frames")})


def common(theme):
    return [GUI, "--studio", "--environment", "试听", "--id", "1", "--silent", "--nanoui-" + theme]


def offscreen(base, proof, reference, duration):
    rows = []
    proof.mkdir(exist_ok=True)
    for i, (theme, flag) in enumerate((("dark", 0), ("dark", 1), ("light", 1), ("light", 0))):
        work = base / f"quiet{i}"
        env = setup(work, flag, reference)
        shot = proof / f"画布-{theme}-{flag}.png"
        script = ("resize:1050x680;id:transport/seek;type:36;key:enter;live:1.5;"
                  f"id:transport/play;live:{duration};id:transport/pause;live:0.5")
        begin = cpu()
        with open(work / "stderr", "w") as log, open(work / "stdout", "w") as out:
            proc = subprocess.Popen([*common(theme), f"--nanoui-snapshot={shot}", f"--nanoui-script={script}"],
                                    env=env, cwd=work, stderr=log, stdout=out)
            cost = finish(proc, duration + 60)
        stderr = (work / "stderr").read_text()
        assert proc.returncode == 0, stderr[-1500:]
        row = json.loads((work / "stdout").read_text())
        assert row["id"] == 1 and not row["message"] and row["time"] > 36, row
        assert row["audio"]["callbacks"] > 0 and row["audio"]["peak"] > 0, row
        row.update(videoStats=extract(stderr), flag=flag, theme=theme, shot=shot.name, **cost,
                   cpuChildrenSeconds=round(cpu() - begin, 4))
        rows.append(row)
        print("offscreen", i, total([row], flag), flush=True)
    summary = [total(rows, f) for f in (0, 1)]
    save(proof / "playback.json", dict(host=sha(GUI), build=build, script=script, samples=rows,
                                       reference=reference, totals=summary))
    print("offscreen totals", summary, flush=True)
    assert all(not x["underruns"] and not x["missing_frames"] for x in summary), summary


def frontpid():
    tool = "/usr/bin/lsappinfo"
    front = subprocess.check_output([tool, "front"], text=True).strip()
    info = subprocess.check_output([tool, "info", "-only", "pid", front], text=True)
    pid = re.search(r"\bpid\s*=\s*(\d+)", info)
    return int(pid[1]) if pid is not None else None


def foreground(base, proof, reference, duration, stamp, pairs):
    proof.mkdir(exist_ok=True)
    rows = []
    for i in range(2*pairs):
        flag = (0, 1, 1, 0)[i % 4]
        work = base / f"foreground{i}"
        env = setup(work, flag, reference)
        script = ("drag:1050x680;id:transport/seek;type:36;key:enter;wait:1.0;"
                  f"id:transport/play;wait:{duration};id:transport/pause;targets:{work}/after.json;menukey:q")
        before = frontpid()
        series = []
        active = None
        start = time.monotonic()
        begin = cpu()
        with open(work / "stderr", "w") as log, open(work / "stdout", "w") as out:
            proc = subprocess.Popen([*common("dark"), f"--nanoui-play={script}"], cwd=work, env=env,
                                    stdout=out, stderr=log)
            try:
                while proc.poll() is None:
                    ping = subprocess.run([HOST, "mcp", "--attach"], env=env, cwd=work, timeout=5, capture_output=True,
                                          input=b'{"jsonrpc":"2.0","id":1,"method":"ping"}\n')
                    if ping.returncode == 0:
                        break
                    assert time.monotonic() - start < 25, ping.stderr
                    time.sleep(.15)
                with client(env, "attach") as c:
                    while proc.poll() is None:
                        elapsed = time.monotonic() - start
                        assert elapsed < duration + 25, "playback timed out"
                        sessions = c.call("playback.list")["sessions"]
                        if sessions:
                            session, = sessions
                            assert session["id"] == 1 and session["silent"], session
                            series.append(dict(wallMs=round(1000*elapsed, 2), session=session,
                                               memory=c.call("frame.stats", space=session["space"])))
                            if active is None and session["position"] - 36 >= duration / 2:
                                active = frontpid() == proc.pid
                            if session["position"] - 36 >= duration - .4:
                                break
                        elif series:
                            break
                        time.sleep(.25)
                cost = finish(proc, 20)
                code = proc.returncode
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=10)
        elapsed = time.monotonic() - start
        stderr = (work / "stderr").read_text()
        assert series and code == 0 and (work / "after.json").is_file(), stderr[-1200:]
        audio = series[-1]["session"]
        row = dict(activeAtMidpoint=active, desktop=sha(GUI), host=sha(HOST), flag=flag,
                   build=build, script=script.replace(str(work), "$WORK"), series=series,
                   elapsed=round(elapsed, 3), videoStats=extract(stderr), closedNormally=code == 0,
                   sourceUntouched=files(MOVIE) == stamp, **cost,
                   cpuChildrenSeconds=round(cpu() - begin, 4), priorRestored=frontpid() == before,
                   audio=dict(callbacks=audio["callbacks"], underruns=audio["underruns"],
                              missing_frames=audio["missingFrames"], output_frames=audio["outputFrames"]))
        rows.append(row)
        suffix = "" if i < 2 else f"-pair{i//2+1}"
        save(proof / f"play-{flag}{suffix}.json", row)
        print("native", total([row], flag), "active", active, flush=True)
        assert active and row["sourceUntouched"] and audio["callbacks"] > 0 and audio["peak"] > 0
        assert not audio["underruns"] and not audio["missingFrames"], row["audio"]
    save(proof / "summary.json", dict(reference=reference, totals=[total(rows, f) for f in (0, 1)]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kind", choices=("all", "offscreen", "foreground"), default="all")
    parser.add_argument("--duration", type=float, default=7)
    parser.add_argument("--pairs", type=int, default=2, choices=range(1, 6),
                        help="repeat native window pairs, reversing their order each time")
    args = parser.parse_args()
    assert 2 <= args.duration <= 30
    verify()
    sys.path.insert(0, str(release / "SDK"))
    snapshot = files(MOVIE)
    reference = {}
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as path:
        if args.kind != "foreground":
            offscreen(Path(path), proof / "long", reference, args.duration)
        if args.kind != "offscreen":
            foreground(Path(path), proof / "foreground", reference, args.duration, snapshot, args.pairs)
    assert files(MOVIE) == snapshot
