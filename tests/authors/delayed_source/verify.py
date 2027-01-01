"""Run with the published SDK and binaries in an isolated, disposable profile."""
import base64
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path

HERE = Path(__file__).resolve().parent
RELEASE = Path(sys.argv[1]).resolve()
SDK = RELEASE / "SDK"
PLUGINS = RELEASE / "Plugins"
GUI = RELEASE / "Cutrans 0.49.app/Contents/MacOS/cutrans"
HOST = GUI.with_name("cutrans-headless")
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"])
SCRATCH = Path(os.environ["CUTRANS_SCRATCH_DIR"])
NAME = "慢启动校验"
LENGTH = 14413
RATE = 48000
sys.path.insert(0, str(SDK))
from automation import Pause
from client import Client, ToolError, install_services


def until(fetch, done, timeout=15):
    deadline = time.monotonic() + timeout
    while True:
        result = fetch()
        if done(result):
            return result
        if time.monotonic() > deadline:
            raise TimeoutError(result)
        time.sleep(.006)


def counters(c):
    reply = c.call("runtime.resources", instances="all")
    return {k: reply[k] for k in (
        "creates", "hits", "requests", "cancelled", "failures", "waits", "waiting",
        "creating", "leases", "destroys", "idle", "bytes", "peakBytes", "rejected", "entries"
    )}


def observe(c, item, observer, start, frames, level, rate=RATE):
    # Force evaluation even when the same projection was previously cached.
    req = dict(rate=rate, frames=frames, t=start / rate)
    reply = c.call("observe", **item, observer=observer, viewId="desk", stats=True, request=req)
    assert reply["stats"]["renders"] == 1 and reply["channels"] == 2
    wav = base64.b64decode(reply["audio"], validate=True)
    assert wav[:4] == b"RIFF" and wav[8:12] == b"WAVE"
    assert struct.unpack_from("<HHI", wav, wav.index(b"fmt ") + 8) == (3, 2, rate)
    data = wav.index(b"data") + 8
    pcm = wav[data:]
    assert len(pcm) == frames * 8
    for i, pair in enumerate(struct.iter_unpack("<ff", pcm)):
        pos = (start + i) % 16384
        x = level if pos % 193 == 0 else -level / 2 if pos % 293 == 0 else 0
        assert pair == (x, x / 2), (start, i, pair, x)
    return pcm


def prepare(c, item, **kwargs):
    return c.call("runtime.prepare", **item, **kwargs)


def finish_job(c, item, job, expected):
    key = dict(space=item["space"], job=job["job"])
    result = until(lambda: c.call("job.status", **key),
                   lambda row: row["status"] not in ("queued", "running"))
    assert result["status"] == expected, result
    c.call("job.discard", **key)
    return result


def audition(c, item, *, start=0, cancel=False, wall=False):
    args = {} if wall else dict(lengthFrames=LENGTH)
    row = c.call("playback.start", **item, **args, t=start, waitReady=False, silent=True)
    session = dict(session=row["session"])
    try:
        if cancel or wall:
            if wall:
                time.sleep(.3)
                assert counters(c)["creating"] == 1
            pending = c.call("playback.status", **session)
            assert pending["waitingFor"] == "firstBlock", pending
        else:
            try:
                c.call("playback.seek", **session, t=0)
                raise AssertionError("fixed range accepted seek")
            except ToolError as e:
                assert e.payload["err"] == "FixedPlaybackRange", e.payload
            until(lambda: c.call("playback.status", **session), lambda stream: not stream["playing"])
    finally:
        stop_at = time.monotonic_ns()
        final = c.call("playback.stop", **session)
        final["stopCallNs"] = time.monotonic_ns() - stop_at
    assert final["silent"] and final["peak"] == 0 and final["firstSignalNs"] is None
    if cancel or wall:
        assert final["phase"] == "stopped" and final["consumedFrames"] == 0, final
        assert final["completedNs"] is final["firstCallbackNs"] is final["firstBlockNs"] is None
    else:
        assert final["phase"] == "completed" and final["consumedFrames"] == LENGTH, final
        assert final["outputFrames"] - final["missingFrames"] == LENGTH
        assert abs(final["position"] - (start + LENGTH / RATE)) < 1e-9
        assert final["firstBlockNs"] <= final["firstCallbackNs"] <= final["completedNs"]
        assert final["callbacks"] > 0 and final["missingFrames"] == 0
        device = c.call("playback.list")["device"]
        assert device["generation"] == final["deviceGeneration"] and device["callbacks"] > 0
        final["device"] = device
    return final


def close_idle(c):
    t0 = time.monotonic_ns()
    c.call("runtime.trim")
    device = until(lambda: c.call("runtime.resources")["device"], lambda d: d["state"] == "closed")
    closed = counters(c)
    drained = until(lambda: counters(c), lambda r: not (r["creating"] or r["waiting"] or r["leases"]))
    c.call("runtime.trim")
    idle = until(lambda: counters(c), lambda r: not r["entries"])
    assert idle["bytes"] == 0
    return dict(device=device, whenClosed=closed, drained=drained,
                cleanupNs=time.monotonic_ns() - t0)


def stop_before_first_block(c, item, *, wall):
    before = counters(c)
    assert not before["entries"] and before["bytes"] == 0
    stopped = audition(c, item, start=-2 if wall else -1, cancel=not wall, wall=wall)
    # Wait for the plugin's cooperative cancellation before any trim can hide an idle table.
    t0 = time.monotonic_ns()
    after = until(lambda: counters(c), lambda r: not (r["creating"] or r["waiting"] or r["leases"]))
    wait_ns = time.monotonic_ns() - t0
    closure = close_idle(c)
    for row in (after, closure["whenClosed"], closure["drained"]):
        assert not row["entries"] and row["bytes"] == row["idle"] == 0, row
        assert row["creates"] == before["creates"] and row["failures"] == row["rejected"] == 0, row
        # An immediate stop may win the race before the renderer even requests an instance.
        requests = row["requests"] - before["requests"]
        assert int(wall) <= requests <= 1 and row["cancelled"] - before["cancelled"] == requests, row
    closure.update(beforeStart=before, beforeTrim=after, waitAfterStopNs=wait_ns)
    return stopped, closure


def exercise(c, first, second, item, report):
    cold = counters(c)
    assert cold["requests"] == 0 and "entries" not in c.call("runtime.resources")
    code = finish_job(c, item, prepare(c, item), "prepared")
    assert code["phase"] == "code" and code["sampleNs"] == counters(c)["requests"] == 0
    one = prepare(c, item, request={})
    until(lambda: counters(c), lambda r: r["creating"] == 1)
    two = prepare(first, item, request={})
    assert two["merged"] and two["job"] != one["job"]
    c.call("job.cancel", space=item["space"], job=one["job"])
    cancelled = finish_job(c, item, one, "cancelled")
    kept = finish_job(first, item, two, "prepared")
    assert kept["phase"] == "sample" and kept["sampleNs"] > 0
    assert c.call("playback.list")["device"]["creates"] == 0
    assert counters(c)["creates"] == 1
    report["prepare"] = dict(code=code, cancelled=cancelled, kept=kept)

    # Two new positions must reuse the same instance, even across sample rates.
    base = observe(first, item, "left", -317, 17407, .25)
    split = (observe(second, item, "right", -317, 1001, .25) +
             observe(first, item, "left", 684, 16406, .25))
    assert split == base
    for rate in (44100, 96000):
        observe(second, item, "right", -23, 500, .25, rate)
    before = counters(c)
    assert before["creates"] == 1 and before["hits"] == 5, before
    report["shared"] = dict(resources=before, pcmSHA256=sha256(base).hexdigest())
    assert c.call("runtime.trim")["trimmed"] == 1

    # A cancelled constructor must hand the key to the surviving callers.
    starter = prepare(c, item, request=dict(t=-3, frames=55))
    until(lambda: counters(c), lambda r: r["creating"] == 1)
    with ThreadPoolExecutor(2) as pool:
        a = pool.submit(observe, first, item, "left", 2, 501, .25)
        b = pool.submit(observe, second, item, "right", 3, 502, .25)
        during = until(lambda: counters(c), lambda r: r["waiting"] == 2)
        c.call("job.cancel", space=item["space"], job=starter["job"])
        ended = finish_job(c, item, starter, "cancelled")
        assert a.result()[8:] == b.result()[:-16]
    after = counters(c)
    assert after["cancelled"] > before["cancelled"] and after["failures"] == 0, after
    assert after["creates"] == before["creates"] + 1 and after["hits"] > before["hits"]
    assert after["idle"] == 1 and after["waiting"] == after["leases"] == 0
    report["handoff"] = dict(during=during, after=after, cancelled=ended)
    assert c.call("read", **item)["revision"] == 1

    # Silence is part of the projection. Also suppress physical output on each stream.
    c.call("write", **item, revision=1, values=dict(amplitude=0))
    assert not any(observe(first, item, "left", -337, 489, 0))
    close_idle(c)
    report["immediateStop"], report["afterImmediateStop"] = stop_before_first_block(c, item, wall=False)
    report["wall300ms"], report["afterWall"] = stop_before_first_block(c, item, wall=True)
    before_cold = counters(c)
    report["cold"] = audition(c, item, start=-.25)
    assert counters(c)["creates"] == before_cold["creates"] + 1
    report["closed"] = close_idle(c)
    t0 = time.monotonic_ns()
    prepared = finish_job(c, item, prepare(c, item, request=dict(t=-.25, frames=17)), "prepared")
    wait = time.monotonic_ns() - t0
    assert c.call("runtime.resources")["device"]["state"] == "closed"
    pre = counters(c)
    idle = time.monotonic_ns() - t0 - wait
    stream = audition(c, item, start=-.25)
    report["prepared"] = dict(job=prepared, prepareWaitNs=wait, idleNs=idle, stream=stream,
                              sumUntilCallbackNs=wait + idle + stream["firstCallbackNs"])
    assert counters(c)["hits"] > pre["hits"] and counters(c)["creates"] == pre["creates"]

    # Pressure tests run last, as they can temporarily suppress prediction.
    c.call("write", **item, revision=2, values=dict(amplitude=.25))
    shrunk = c.call("runtime.trim", level="warning")
    assert shrunk["shrunk"] == 1 and shrunk["shrunkBytes"] == 65536, shrunk
    assert observe(first, item, "left", -317, 17407, .25) == base
    warning = counters(c)
    assert warning["entries"][0]["instance"] == pre["entries"][0]["instance"]
    assert c.call("runtime.trim", level="critical")["trimmed"] == 1
    assert counters(c)["bytes"] == 0
    assert observe(second, item, "right", -317, 17407, .25) == base
    rebuilt = counters(c)
    assert rebuilt["creates"] == warning["creates"] + 1
    close_idle(c)
    assert counters(c)["bytes"] == 0
    report["pressure"] = dict(warning=warning, rebuilt=rebuilt, final=counters(c))
    c.call("write", **item, revision=3, values=dict(amplitude=0))
    c.call("env.flush", space=item["space"])
    return base


def desktop(tmp, home, n, report):
    edit = Pause(tmp)
    playing = Pause(tmp)
    steps = [
        "resize:960x660", f"id:composition/{n}", "id:tab/cut", "id:cut/text",
        "chord:cmd+a", 'type:{"amplitude":0.125}', "id:cut/commit", edit.step,
        "id:tab/stage", "live:0.4", "id:transport/length", "chord:cmd+a",
        f"type:{LENGTH}f", "key:enter", playing.step, "live:0.6",
    ]
    shot = PROOF / "desktop.png"
    proc = subprocess.Popen(
        [GUI, "--studio", "--environment", NAME, "--silent",
         "--nanoui-snapshot=" + str(shot), "--nanoui-script=" + ";".join(steps)],
        env=dict(os.environ, CUTRANS_HOME=str(home)), stdout=subprocess.PIPE, text=True)
    try:
        edit.wait(proc)
        with Client(HOST, home=home, mode="attach") as c:
            opened, = c.call("env.list")["spaces"]
            assert opened["environment"] == NAME
            item = dict(space=opened["space"], id=n)
            edited = c.call("read", **item)
            assert edited["value"] == dict(amplitude=.125) and edited["revision"] == 5
            observe(c, item, "remote", -19, 739, .125)
            c.call("write", **item, revision=5, values=dict(amplitude=0))
            assert c.call("read", **item)["value"] == dict(amplitude=0)
            edit.resume()
            playing.wait(proc)
            start, = c.call("playback.list")["sessions"]
            assert start["silent"] and start["lengthFrames"] == LENGTH and start["id"] == n
            playing.resume()
        stdout = proc.communicate(timeout=45)[0]
        assert proc.returncode == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    gui = json.loads(stdout)
    assert gui["revision"] == 6 and gui["layoutIssue"] == "" and gui["id"] == n
    assert abs(gui["time"] - LENGTH / RATE) < 1e-9
    audio = gui["audio"]
    assert audio["started_ns"] == start["startedNs"] and audio["completed_ns"] is not None
    assert audio["consumed_frames"] == audio["output_frames"] == audio["length_frames"] == LENGTH
    assert audio["missing_frames"] == 0 and audio["first_signal_ns"] is None
    assert audio["first_callback_ns"] is not None and audio["peak"] == 0
    assert shot.read_bytes().startswith(b"\x89PNG")
    report["desktop"] = dict(gui=gui, mcpSession=start, read=edited)
    dark = PROOF / "narrow.png"
    more = subprocess.run([
        GUI, "--studio", "--environment", NAME, "--silent", "--nanoui-dark",
        "--nanoui-snapshot=" + str(dark), "--nanoui-script=" + ";".join([
            "resize:840x600", f"id:composition/{n}", "live:0.6", "id:transport/length",
            "chord:cmd+a", f"type:{LENGTH}f", "key:enter", "live:1.1"])],
        env=dict(os.environ, CUTRANS_HOME=str(home)), text=True, capture_output=True, timeout=45)
    assert more.returncode == 0, more.stderr
    narrow = json.loads(more.stdout)
    assert narrow["revision"] == 6 and narrow["layoutIssue"] == ""
    assert narrow["audio"]["consumed_frames"] == LENGTH and narrow["audio"]["missing_frames"] == 0
    report["narrow"] = narrow
    with Client(HOST, home=home, mode="isolated") as c:
        item = dict(space=c.call("open", environment=NAME)["space"], id=n)
        reopened = c.call("read", **item)
        assert reopened["revision"] == 6 and reopened["value"] == dict(amplitude=0)
        assert not any(observe(c, item, "reopen", 12, 900, 0))
        same = audition(c, item)
        assert same["consumedFrames"] == audio["consumed_frames"] and same["position"] == gui["time"]
        report["reopen"] = dict(read=reopened, stream=same)


def run(tmp):
    os.environ["TMPDIR"] = str(tmp)
    for key in ("CUTRANS_RUNTIME", "CUTRANS_PROVIDERS", "CUTRANS_INSTANCE_BYTES"):
        os.environ.pop(key, None)
    source = {}
    for line in (HERE / "SHA256SUMS").read_text().splitlines():
        expected, name = line.split()
        source[name] = sha256((HERE / name).read_bytes()).hexdigest()
        assert source[name] == expected
    package = shutil.copytree(HERE / "author.late", tmp / "author.late")
    cti = tmp / "author.late.cti"
    subprocess.run([sys.executable, "-B", SDK / "pack.py", package, cti, "--lib",
                    SDK / "deps/ct.media"], cwd=tmp, check=True)
    home = tmp / "home"
    services = install_services(HOST, home, PLUGINS, services=["mcp", "encode.wav", "gui"])
    report = dict(source=source, ctiSHA256=sha256(cti.read_bytes()).hexdigest(), services=services)
    with Client(HOST, home=home, mode="isolated") as c:
        for path in (PLUGINS / "ct.media.cti", cti):
            c.call("install", path=str(path))
        c.call("env.create", environment=NAME)
        space = c.call("open", environment=NAME)["space"]
        n = c.call("create", space=space, plugin="author.late", values=dict(amplitude=.25))["id"]
        c.call("env.flush", space=space)
    with subprocess.Popen([HOST, "serve"], env=dict(os.environ, CUTRANS_HOME=str(home)),
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as server:
        server.stdin.write('{"op":"service.list","args":{}}\n')
        server.stdin.flush()
        assert "services" in json.loads(server.stdout.readline())
        with Client(HOST, home=home, mode="attach") as c, Client(
                HOST, home=home, mode="attach") as left, Client(HOST, home=home, mode="attach") as right:
            item = dict(space=c.call("open", environment=NAME)["space"], id=n)
            report["server"] = c.server["serverInfo"]
            base = exercise(c, left, right, item, report)
    assert server.returncode == 0
    zero = Client(HOST, home=home, mode="isolated")
    zero.env["CUTRANS_INSTANCE_BYTES"] = "0"
    with zero as c:
        scratch_space = c.call("blank")["space"]
        trial = c.call("create", space=scratch_space, plugin="author.late", values=dict(amplitude=.25))
        item = dict(space=scratch_space, id=trial["id"])
        assert observe(c, item, "budget", -317, 17407, .25) == base
        rejected = counters(c)
        assert rejected["rejected"] == 1 and rejected["creates"] == rejected["bytes"] == 0
        report["zeroBudget"] = rejected
    desktop(tmp, home, n, report)
    (PROOF / "result.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print("Verified", PROOF / "result.json")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=SCRATCH) as root:
        run(Path(root))
