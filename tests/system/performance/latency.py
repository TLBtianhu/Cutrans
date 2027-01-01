"""Measure desktop presentation while a nested source is pending.

Run via tools/dev_task.py run TASK -- python3 -B tests/system/performance/latency.py.
Add --foreground to run just the live macOS window trial, which quits via its own menu.
All timings use CLOCK_MONOTONIC, like the relay source's trace.
"""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
from statistics import median
import subprocess as sp
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import only_services, prepare_services

ROOT = Path(__file__).resolve().parents[3]
RELAY = ROOT / "examples/interactive_rendering/relay"
DELAY = 1200
POLL = .002
EDITOR = dict(editor="relay.pass/check", observer="alice", viewId="cursor")
SMALL = dict(width=192, height=108)


def now():
    return time.clock_gettime_ns(time.CLOCK_MONOTONIC)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def wait(fn, timeout=6):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        result = fn()
        if result:
            return result
        time.sleep(POLL)
    raise TimeoutError(fn)


def oracle(work, rounds):
    exe = work/"field"
    sp.run(["cc", "-std=c11", "-O3", "-ffp-contract=off", "field.c", "cli.c", "-o", exe],
           check=True, cwd=RELAY)
    samples = {}
    for k in (220, 221, 222, 223, *range(112, 112+rounds), *range(140, 140+rounds)):
        raw = work/f"{k}.rgba"
        sp.run([exe, str(k), "1", raw], check=True, capture_output=True)
        samples[k] = raw.read_bytes()
        assert len(samples[k]) == 192*108*4
    return samples


def scaled(grid, width, height):
    # Match the standalone grid to the desktop's pixel centres. Check the entire frame.
    columns = [4*((2*x+1)*192//(2*width)) for x in range(width)]
    rows = [b"".join(grid[y+x:y+x+4] for x in columns) for y in range(0, len(grid), 192*4)]
    return b"".join(rows[(2*y+1)*108//(2*height)] for y in range(height))


def events(log):
    active, jobs = {}, []
    for line in log.read_text().splitlines():
        if not line.startswith("RELAY ") or len(line.split()) != 8:
            continue
        _, ns, tag, k, delay, w, h, phase = line.split()
        if tag == "0":  # synchronous control has no pending lifecycle
            continue
        key = (tag, k, delay, w, h)
        if phase == "begin":
            assert key not in active, line
            active[key] = dict(k=int(k), delay=int(delay), size=[int(w), int(h)], ns={})
            jobs.append(active[key])
        job = active[key]
        assert phase not in job["ns"], line
        job["ns"][phase] = int(ns)
        if phase == "release":
            active.pop(key)
    return jobs


def starts(log, k, since):
    matches = [j for j in events(log) if j["k"] == k and j["ns"]["begin"] > since]
    return matches if len({tuple(j["size"]) for j in matches}) >= 2 else None


def patch(c, space, **values):
    patches = [dict(op="replace", path="/"+k, value=v) for k, v in values.items()]
    return c.call("patch", space=space, id=1, patches=patches)["revision"]


def observe(c, space, target=3, request=SMALL, **kw):
    from client import ToolError
    sent = now()
    try:
        r = c.call("observe", space=space, id=target, request=request,
                   delivery=dict(encoding="rgba"), **kw)
    except ToolError as exc:
        return dict(exc.payload, sent_ns=sent, received_ns=now())
    digest = sha(base64.b64decode(r.pop("rgba"), validate=True))
    return dict(r, sha256=digest, sent_ns=sent, received_ns=now())


def stage(c, space, target=3):
    frames = [f for f in c.call("frame.list", space=space)["frames"]
              if f["desktop"] and f["id"] == target and f["viewId"] == "stage"]
    assert len(frames) <= 1, frames
    return frames[0] if frames else None


def visible(c, space, revision, previous, grid, work):
    valid = revision if isinstance(revision, set) else {revision}
    seen = []
    def check():
        f = stage(c, space)
        if not f:
            return
        if not seen or seen[-1]["frame"] != f["frame"]:
            seen.append(dict(frame=f["frame"], revision=f["revision"], listed_ns=now()))
        assert f["revision"] == previous or f["revision"] in valid, seen
        if f["revision"] in valid:
            return f
    frame = wait(check)
    path = work/f'{frame["frame"]}.rgba'
    result = c.call("frame.get", space=space, frame=frame["frame"],
                    delivery=dict(encoding="file", path=str(path)))
    pixels = path.read_bytes()
    path.unlink()
    expected = scaled(grid, frame["width"], frame["height"])
    assert pixels == expected, (frame, sha(pixels), sha(expected))
    assert "observation" not in result
    c.call("frame.release", space=space, frame=result["frame"])
    return dict(frame=frame, listed_ns=seen[-1]["listed_ns"], seen=seen, sha256=sha(pixels))


def trial(clients, space, log, work, grids, i, prev, pool):
    slow, writer, reader, watch = clients
    old_k, k = 112+i, 140+i
    start = now()
    old_rev = patch(writer, space, k=old_k, delay=DELAY)
    pending = pool.submit(observe, slow, space, **EDITOR)
    wait(lambda: starts(log, old_k, start))
    edit = now()
    memo = patch(writer, space, memo=f"in flight {i}")
    read = reader.call("read", space=space, id=1, path="/memo")
    read_at = now()
    assert read["revision"] == memo and read["value"] == f"in flight {i}"
    quick = observe(reader, space, 4)
    assert quick["sha256"] == sha(grids[220]) and not pending.done()
    changed = now()
    revision = patch(writer, space, k=k, delay=0)
    read = reader.call("read", space=space, id=1, path="/k")
    changed_read = now()
    assert read["revision"] == revision and read["value"] == k
    # Poll separately from the old observation and from fetching the new MCP image.
    shown = pool.submit(visible, watch, space, revision, prev, grids[k], work)
    fresh = observe(reader, space)
    assert fresh["sha256"] == sha(grids[k]) and fresh["revision"] == revision, fresh
    desktop = shown.result(timeout=8)
    # Keep watching through the old reply. A late result mustn't replace the new image.
    def complete():
        current = stage(watch, space)
        assert current and current["frame"] == desktop["frame"]["frame"], current
        if pending.done():
            return all("release" in job["ns"] for job in events(log) if job["k"] == old_k)
    wait(complete)
    stale = pending.result(timeout=6)
    assert stale.get("err") == "StaleInput" or stale.get("sha256") == fresh["sha256"], stale
    final = stage(watch, space)
    assert final and final["frame"] == desktop["frame"]["frame"], final
    confirmed = now()
    jobs = [j for j in events(log) if j["k"] in (k, old_k) and j["ns"]["begin"] > start]
    first_gui = min(j["ns"]["begin"] for j in jobs if j["k"] == k and j["size"] != [192, 108])
    times = dict(memo_read=read_at-edit, other=quick["received_ns"]-edit,
                 changed_read=changed_read-edit, mcp=fresh["received_ns"]-edit,
                 gui_begin=first_gui-edit, displayed=desktop["listed_ns"]-edit,
                 patch_to_display=desktop["listed_ns"]-changed,
                 old_reply=stale["received_ns"]-edit)
    return dict(old_k=old_k, k=k, old_revision=old_rev, memo_revision=memo, revision=revision,
                memo_start_ns=edit, change_start_ns=changed, changed_read_ns=changed_read,
                ms={name:v/1e6 for name,v in times.items()}, mcp=fresh, old=stale, desktop=desktop,
                confirmed_ns=confirmed, final_frame=final["frame"], jobs=jobs)


def profile(connect, packages):
    with connect("isolated") as c:
        assert only_services(c)
        for pkg in packages:
            c.call("install", path=str(pkg))
        c.call("env.create", environment="Relay")
        s = c.call("open", environment="Relay")["space"]
        for i, (kind, fields) in enumerate([("julia", dict(k=220)), ("pass", dict(source=1)),
                                             ("pass", dict(source=2)), ("julia", dict(k=220, mode="sync"))], 1):
            r = c.call("create", space=s, plugin="relay."+kind, title=f"Relay {i}", values=fields)
            assert r["id"] == i
        return c.call("env.flush", space=s)["savedRevision"]


def front_pid():
    tool = "/usr/bin/lsappinfo"
    front = sp.check_output([tool, "front"], text=True).strip()
    info = sp.check_output([tool, "info", "-only", "pid", front], text=True)
    match = re.search(r"\bpid\s*=\s*(\d+)", info)
    return int(match[1]) if match else None


@contextmanager
def studio(work, desktop, host, packages, script, shot, foreground=None):
    from client import Client
    work.mkdir()
    env = dict(os.environ, CUTRANS_HOME=str(work/"profile"), HOME=str(work),
               TMPDIR=str(work)+"/", CFFIXED_USER_HOME=str(work))
    for key in ("CUTRANS_RUNTIME", "CUTRANS_PROJECTION_CACHE"):
        env.pop(key, None)

    prepare_services(host, env['CUTRANS_HOME'], env=env)
    def connect(mode):
        c = Client(host, mode=mode)
        c.env = env.copy()
        return c

    revision = profile(connect, packages)
    log = work/"desktop.log"
    cmd = [desktop, "--studio", "--silent", "--environment", "Relay", "--id", "3"]
    if foreground is not None:
        prior = front_pid()
        cmd.append("--nanoui-play="+script)
    else:
        cmd.extend(["--nanoui-script="+script, "--nanoui-snapshot="+str(shot)])
    with log.open("w") as err:
        app = sp.Popen(cmd, env=env, cwd=work, stdout=sp.PIPE, stderr=err)
        try:
            wait((work/"ready").exists, timeout=15)
            if foreground is not None:
                foreground.update(pid=app.pid, active_on_start=front_pid() == app.pid)
            with ExitStack() as stack, ThreadPoolExecutor(max_workers=2) as pool:
                clients = [stack.enter_context(connect("attach")) for _ in range(4)]
                c = clients[-1]
                space = c.call("open", environment="Relay")["space"]
                c.call("frame.watch", space=space, enabled=True)
                yield clients, space, revision, log, pool
                c.call("frame.watch", space=space, enabled=False)
                revision = c.call("env.flush", space=space)["savedRevision"]
            duration = sum(float(step[5:]) for step in script.split(";") if step.startswith(("live:", "wait:")))
            raw = app.communicate(timeout=duration+5)[0]
            assert app.returncode == 0, log.read_text()[-1200:]
            if foreground is not None:
                assert (work/"quit").is_file()
                time.sleep(.2)
                foreground.update(closed_normally=True, prior_restored=front_pid() == prior)
            else:
                state = json.loads(raw)
                assert state["id"] == 3 and state["revision"] == revision and not state["message"], state
        except BaseException:
            print(log.read_text()[-1400:])
            raise
        finally:
            if app.poll() is None:
                app.kill()
                app.wait()
            app.stdout.close()
    jobs = events(log)
    for job in jobs:
        marks = [m for m in job["ns"] if m not in ("compute", "computed")]
        assert marks in (["begin", "success", "exit", "join", "release"],
                         ["begin", "cancel", "exit", "join", "release"]), job


def run_window(work, proof, size, desktop, host, packages, grids, rounds, foreground=False):
    rows = []
    shot = proof/f"{size}.png"
    duration = 3 + rounds*2.3
    native = {} if foreground else None
    if foreground:
        script = f"drag:{size};wait:0.4;targets:{work}/ready;wait:{duration};targets:{work}/quit;menukey:q"
    else:
        script = f"resize:{size};live:0.3;targets:{work}/ready;live:{duration}"
    with studio(work, desktop, host, packages, script, shot, native) as session:
        clients, space, revision, log, pool = session
        before = visible(clients[-1], space, revision, None, grids[220], work)
        for i in range(rounds):
            if foreground:
                active = front_pid() == native["pid"]
            row = trial(clients, space, log, work, grids, i, revision, pool)
            if foreground:
                row.update(active_before=active, active_after=front_pid() == native["pid"])
            revision = row["revision"]
            rows.append(row)
            print(size, i+1, row["ms"], flush=True)
    medians = {key:median(r["ms"][key] for r in rows) for key in rows[0]["ms"]}
    if foreground:
        assert native["active_on_start"] and all(r["active_before"] and r["active_after"] for r in rows)
    return dict(window=size, before=before, trials=rows, median_ms=medians, jobs_checked=len(events(log)),
                native=native, script=script.replace(str(work), "$WORK"),
                screenshot=None if foreground else sha(shot.read_bytes()))


def benchmark(work, proof, desktop, host, packages, grids, rounds, foreground=False):
    proof.mkdir(parents=True, exist_ok=True)
    report = dict(desktop=sha(desktop.read_bytes()), host=sha(host.read_bytes()),
                  packages={p.name:sha(p.read_bytes()) for p in packages},
                  oracle={k:sha(g) for k,g in grids.items()}, delay_ms=DELAY,
                  kernel={p:sha((RELAY/p).read_bytes()) for p in ("cli.c", "field.c", "field.h")},
                  clock="CLOCK_MONOTONIC", foreground=foreground, poll_ms=POLL*1000,
                  rounds=rounds, results=[])
    for size in (("1280x800",) if foreground else ("1040x700", "1280x800")):
        result = run_window(work/size, proof, size, desktop, host, packages, grids, rounds, foreground)
        report["results"].append(result)
        print("Median", size, result["median_ms"])
    return report


def check_latency(report):
    for series in report["results"]:
        for row in series["trials"]:
            slow = [job for job in row["jobs"] if job["k"] == row["old_k"]]
            assert len(slow) == 2 and all(j["delay"] == DELAY for j in slow), slow
            gui, = [j for j in slow if j["size"] != [192, 108]]
            exact, = [j for j in slow if j["size"] == [192, 108]]
            # Compare to the slow producer's minimum sleep, not its measured cancellation time.
            deadline = gui["ns"]["begin"] + DELAY*1_000_000
            assert row["mcp"]["received_ns"] < deadline, row
            assert row["desktop"]["listed_ns"] < deadline, row
            assert row["ms"]["gui_begin"] > row["ms"]["other"], row
            assert "cancel" in gui["ns"], gui
            assert row["desktop"]["listed_ns"] < exact["ns"]["success"] < row["confirmed_ns"], row


def selected(marker, target):
    def read_targets():
        try:
            return json.loads(marker.read_bytes())
        except (FileNotFoundError, json.JSONDecodeError):
            return None
    controls = wait(read_targets)
    chosen = [c["id"] for c in controls if c["selected"] and c["id"].startswith("composition/")]
    assert chosen == [f"composition/{target}"], chosen
    return now()


def gui_first(work, session, size, grid):
    clients, space, _, log, pool = session
    slow, writer, _, watch = clients
    wait((work/"first").exists)
    first = patch(writer, space, k=222, delay=1450)
    wait(lambda: any(j["k"] == 222 for j in events(log)))
    follower = pool.submit(observe, slow, space, request=size)
    selected(work/"away", 4)
    other_stage = wait(lambda: stage(watch, space, 4))
    away = now()
    assert not follower.done()
    mcp = follower.result(timeout=5)
    assert mcp["revision"] == first and mcp["sha256"] == sha(scaled(grid, **size)), mcp
    jobs = [j for j in events(log) if j["k"] == 222]
    assert jobs[0]["ns"]["begin"] < mcp["sent_ns"] < away < jobs[-1]["ns"]["success"], jobs
    return dict(jobs=jobs, switched=other_stage, away_ns=away, mcp=mcp)


def exchange(work, proof, desktop, host, packages, grids):
    """A desktop and an attached client each start and leave one shared computation."""
    steps = [
        "resize:1040x700", "live:0.3", f"targets:{work}/ready", "live:2.6",
        f"targets:{work}/first", "live:0.65", "id:composition/4", "live:0.25",
        f"targets:{work}/away", "live:1.9", f"targets:{work}/second", "live:0.55",
        "id:composition/3", "live:0.35", f"targets:{work}/returned", "live:2.4",
        f"snap:{proof}/mcp-to-gui.png", f"targets:{work}/review", "id:stage/dismissFrame",
        "live:0.3",
    ]
    with studio(work, desktop, host, packages, ";".join(steps), proof/"restored.png") as session:
        clients, space, initial, log, pool = session
        slow, writer, other, watch = clients
        before = visible(watch, space, initial, None, grids[220], work)["frame"]
        size = {key:before[key] for key in ("width", "height")}
        lane = dict(observer="review", viewId="left", demand="latest", demandTarget="primary")

        # Give the desktop several event loops to notice an unrelated edit.
        start = now()
        source = patch(writer, space, k=221, delay=650)
        exact = pool.submit(observe, slow, space)
        wait(lambda: starts(log, 221, start))
        memo = patch(writer, space, memo="unrelated")
        read = other.call("read", space=space, id=1, path="/memo")
        read_at = now()
        assert read["revision"] == memo and read["value"] == "unrelated"
        displayed = visible(watch, space, {source, memo}, initial, grids[221], work)
        kept = exact.result(timeout=4)
        assert kept["sha256"] == sha(grids[221])
        memo_jobs = [j for j in events(log) if j["k"] == 221]
        assert len(memo_jobs) == 2, memo_jobs
        assert all(j["ns"]["begin"] < read_at < j["ns"]["success"] for j in memo_jobs), memo_jobs

        # GUI asked first. It switches compositions before the exact MCP read completes.
        shared = gui_first(work, session, size, grids[222])
        assert len(shared["jobs"]) == 1, shared

        # MCP asked first. The desktop rejoins while that request is still waiting.
        wait((work/"second").exists)
        second = patch(writer, space, k=223, delay=1600)
        leader = pool.submit(observe, slow, space, request=size, **lane)
        wait(lambda: any(j["k"] == 223 for j in events(log)))
        assert stage(watch, space, 4)
        returned = selected(work/"returned", 3)
        assert not leader.done()
        fresh = observe(other, space, 4, **lane)
        stale = leader.result(timeout=4)
        assert stale.get("err") == "Superseded" and "frame" not in stale, stale
        assert fresh["sha256"] == sha(grids[220]) and fresh["revision"] == second
        current = visible(watch, space, second, None, grids[223], work)
        mcp_job, = [j for j in events(log) if j["k"] == 223]
        assert stale["sent_ns"] < mcp_job["ns"]["begin"] < returned < fresh["sent_ns"]
        assert max(stale["received_ns"], fresh["received_ns"]) < mcp_job["ns"]["success"], mcp_job

        # Retain a read-only desktop frame. Show a different client image and release its handle.
        frame = current["frame"]
        retained = other.call("frame.get", space=space, frame=frame["frame"], delivery=dict(encoding="none"))
        listed = {f["frame"]:f for f in watch.call("frame.list", space=space)["frames"]}
        assert listed[retained["frame"]]["sourceId"] == frame["sourceId"]
        point = slow.call("frame.point", space=space, frame=retained["frame"], x=0, y=0)
        assert "observation" not in point
        show = writer.call("frame.show", space=space, frame=fresh["frame"], observer=frame["observer"])
        assert show["frame"] == fresh["frame"]
        assert other.call("frame.release", space=space, frame=fresh["frame"])["released"]
        selected(work/"review", 3)
        assert "stage/dismissFrame" in (work/"review").read_text()
        copy = slow.call("frame.get", space=space, frame=retained["frame"], delivery=dict(encoding="rgba"))
        assert sha(base64.b64decode(copy["rgba"], validate=True)) == current["sha256"]
        for r in (retained, copy, shared["mcp"], kept):
            assert other.call("frame.release", space=space, frame=r["frame"])["released"]
        assert other.call("state", space=space)["revision"] == second
    return dict(memo=dict(source=source, read=read, read_ns=read_at, jobs=memo_jobs,
                          displayed=displayed, exact=kept),
                gui_first=shared,
                mcp_first=dict(job=mcp_job, returned_ns=returned, superseded=stale, latest=fresh, desktop=current),
                review=dict(show=show, point=point, source=frame["sourceId"], retained=retained["frame"],
                            shown_sha256=sha((proof/"mcp-to-gui.png").read_bytes()),
                            restored_sha256=sha((proof/"restored.png").read_bytes())))


def pack(work, sdk):
    packages = []
    for plugin, source in [("ct.media", sdk/"deps/ct.media"), ("relay.julia", RELAY/"source"),
                           ("relay.pass", RELAY/"pass")]:
        package = work/(plugin+".cti")
        libs = [] if plugin == "ct.media" else ["--lib", sdk/"deps/ct.media"]
        sp.run([sys.executable, "-B", sdk/"pack.py", source, package, *libs], cwd=work, check=True)
        packages.append(package)
    return packages


def main(work, proof, rounds, foreground):
    sys.path.insert(0, str(ROOT/"tools"))
    import freeze
    frozen = freeze.verify()
    sdk = freeze.release/"SDK"
    sys.path.insert(0, str(sdk))
    desktop = freeze.release/freeze.app/freeze.binary
    host = freeze.release/freeze.app/freeze.headless
    packages = pack(work, sdk)
    grids = oracle(work, rounds)
    proof = proof/f"build{freeze.build}"
    report = benchmark(work, proof, desktop, host, packages, grids, rounds, foreground)
    check_latency(report)
    report.update(version=frozen["version"], sdk=frozen["archive"])
    if not foreground:
        report["exchange"] = exchange(work/"exchange", proof, desktop, host, packages, grids)
    freeze.save(proof/("foreground.json" if foreground else "latency.json"), report)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--foreground", action="store_true", help="Run a visible 1280 × 800 macOS window")
    parser.add_argument("--rounds", type=int, default=5, choices=range(1, 21))
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as folder:
        main(Path(folder), Path(os.environ["CUTRANS_PROOF_DIR"]), args.rounds, args.foreground)
