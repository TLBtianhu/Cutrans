"""Paired rebuild / reuse checks for voice_instances.py on a signed Mac release.

Use the same --release, --banks, --models and proof directory as the functional
test. Each process has its own observed working set. IOAccelerator counters cover
the whole machine, including other clients. No audio device or external service.
"""
import argparse
import ctypes
from hashlib import sha256
import json
import os
from pathlib import Path
import plistlib
import re
from statistics import median
import subprocess
import sys
import tempfile
import time

import voice_instances as v


def graphics():
    info, = plistlib.loads(subprocess.check_output(
        ["/usr/sbin/ioreg", "-r", "-d", "2", "-a", "-c", "IOAccelerator"], timeout=10))
    rows = info["PerformanceStatistics"]
    return dict(systemAllocatedBytes=rows["Alloc system memory"],
                systemInUseBytes=rows["In use system memory"],
                systemClients=len(info.get("IORegistryEntryChildren", [])))


def categories(pid):
    """Record large categories and graphics labels from the target process only."""
    result = subprocess.run(["/usr/bin/footprint", "-f", "bytes", "-p", str(pid)],
                            capture_output=True, text=True, timeout=20)
    if result.returncode:
        return dict(unavailable=result.returncode)
    rows = {}
    for line in result.stdout.splitlines():
        m = re.fullmatch(r"\s*(\d+) B\s+(\d+) B\s+(\d+) B\s+(\d+)\s+(.+?)\s*", line)
        if not m:
            continue
        dirty, clean, reclaimable, count = map(int, m.groups()[:4])
        title = m[5]
        if max(dirty, clean) >= 4 << 20 or re.search("Metal|IOKit|AGX|GPU|IOSurface|Accel", title, re.I):
            rows[title] = dict(dirty=dirty, clean=clean, reclaimable=reclaimable, regions=count)
    return rows


def measured(c, report, label, *, trim=False, detail=False):
    start = time.monotonic()
    ledger = v.snapshot(c, report, label, trim=trim)
    event = report["events"][-1]
    event["commandMs"] = round((time.monotonic() - start) * 1000, 3)
    assert ledger["device"]["creates"] == 0
    event["graphics"] = graphics()
    if detail:
        event["processCategories"] = categories(c.process.pid)
    return ledger


def cancel(c, space, target, report):
    """Cancel an actual running speaker and wait for the lease to be returned."""
    original = c.call("read", space=space, id=target)
    args = report["takes"]["gsv.first"]["args"]
    key = c.call("job.start", space=space, id=target, name="synthesize", args=args)["job"]
    deadline = time.monotonic() + 60
    while not (live := c.call("runtime.resources"))["leases"]:
        assert time.monotonic() < deadline
        time.sleep(.005)
    assert live["active"] == live["leases"] == 1
    start = time.monotonic()
    assert c.call("job.cancel", space=space, job=key)["status"] == "cancelled"
    while (current := c.call("runtime.resources"))["leases"]:
        assert time.monotonic() < deadline
        time.sleep(.005)
    report["cancelToReleaseMs"] = round((time.monotonic() - start) * 1000, 3)
    while current["scratch"]["bytes"] or current["scratch"]["unknownCount"]:
        assert time.monotonic() < deadline
        time.sleep(.005)
        current = c.call("runtime.resources")
    report["cancelToCleanupMs"] = round((time.monotonic() - start) * 1000, 3)
    assert current["bytes"] == live["bytes"]
    assert c.call("read", space=space, id=target) == original
    assert c.call("job.status", space=space, job=key)["status"] == "cancelled"
    measured(c, report, "gsv.cancelled")


def pairs(c, report, name, evaluate, count, target_hash, rounds=4):
    """Balance pair order. Force actual work on each request, including warm ones."""
    output, previous = evaluate(name + ".first")
    assert output == target_hash and len(previous["entries"]) == count
    times = dict(rebuild=[], reuse=[])
    for i in range(rounds):
        direction = ("reuse", "rebuild") if i % 2 == 0 else ("rebuild", "reuse")
        for mode in direction:
            label = f"{name}.{i + 1}.{mode}"
            if mode == "rebuild":
                previous = measured(c, report, label + ".trim", trim=True)
                assert previous["trimmed"] == count
            output, now = evaluate(label)
            if name == "asr":
                report["events"][-1]["graphics"] = graphics()
            assert output == target_hash and len(now["entries"]) == count
            assert now["creates"] - previous["creates"] == (count if mode == "rebuild" else 0)
            # One allocator instance is borrowed by two model consumers.
            assert now["hits"] - previous["hits"] == (count if mode == "reuse" else 0) + int(name == "asr")
            times[mode].append(report["timing"][label])
            previous = now
    report["pairs"][name] = dict(milliseconds=times,
                                  medians={k: round(median(vs), 3) for k, vs in times.items()})


def observe_tail(c, report, name):
    measured(c, report, name + ".beforeTrim", detail=True)
    measured(c, report, name + ".trim", trim=True)
    origin = time.monotonic()
    for seconds in (.1, 1, 5, 15, 30):
        time.sleep(max(0, seconds - (time.monotonic() - origin)))
        since = time.monotonic() - origin
        r = measured(c, report, f"{name}.trim+{seconds}", detail=seconds == 30)
        assert not r["entries"] and not r["bytes"] and not r["unknownCount"]
        report["events"][-1]["secondsAfterTrimSample"] = round(since, 3)


def after_exit(process, report, name):
    assert process.returncode == 0
    usage = (ctypes.c_uint64 * 37)()
    libc = ctypes.CDLL(None, use_errno=True)
    table = report["afterExit"][name] = []
    origin = time.monotonic()
    for seconds in (0, .1, 1, 5, 15, 30):
        time.sleep(max(0, seconds - (time.monotonic() - origin)))
        gone = libc.proc_pid_rusage(process.pid, 4, ctypes.byref(usage)) != 0
        table.append(dict(seconds=round(time.monotonic() - origin, 3), pidGone=gone, **graphics()))
        assert gone


def run(args, root):
    sys.path.insert(0, str(args.release / "SDK"))
    from client import Client, install_services
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    base = json.loads((proof / "voice-instances.json").read_bytes())
    assert base["complete"]
    host = args.release / "Cutrans 0.49.app/Contents/MacOS/cutrans-headless"
    assert base["host"] == sha256(host.read_bytes()).hexdigest()
    plugins = args.release / "Plugins"
    home = root / "profile"
    report = dict(host=base["host"], events=[], timing={}, pairs={}, takes={}, recognition={},
                  samples=base["samples"], afterExit={}, started=time.strftime("%F %T %Z"))

    def save():
        (proof / "voice-instance-cost.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")

    def connect():
        c = Client(host, home=home, mode="isolated")
        c.env.pop("CUTRANS_RUNTIME", None)
        c.env.pop("CUTRANS_INSTANCE_BYTES", None)
        c.env.pop("CUTRANS_INSTANCE_IDLE_MS", None)
        c.env.update(HOME=str(root), CFFIXED_USER_HOME=str(root), TMPDIR=str(root) + "/")
        return c

    install_services(host, home, plugins, env=connect().env, services=["mcp", "encode.wav"])
    resources = v.fixtures(root, plugins, args.banks, args.models)
    banks, models = next(resources), next(resources)
    with connect() as c:
        process = c.process
        packages = []
        for name in ("ct.media", "ct.singing.voice", "ct.score.sheet", "ct.listen",
                     "ct.singing", *v.GSV_PACKAGES, "ct.subtitle"):
            receipt, = (args.release / "Packages" / name).glob("*/package.json")
            packages.append(receipt.parent)
        for folder in [*packages, banks, models]:
            receipt = json.loads((folder / "package.json").read_bytes())
            assert receipt["digest"] == base["packages"][receipt["name"]]
            c.call("install", path=str(folder))
        c.call("env.create", environment=v.TITLE)
        space = c.call("open", environment=v.TITLE)["space"]
        song = c.call("create", space=space, plugin="ct.singing",
                      values=dict(v.PROBE, singer=v.BANKS + "/a"))["id"]

        def listen(label):
            start = time.monotonic()
            raw = v.audio(c, space, song)
            report["timing"][label] = round(1000 * (time.monotonic() - start), 3)
            return sha256(raw).hexdigest(), v.snapshot(c, report, label)

        pairs(c, report, "bank", listen, 1, base["bankPcm"]["a"], rounds=8)
        measured(c, report, "bank.done", trim=True)
        row = {"$id": "one", "text": v.LINE}
        target = c.call("create", space=space, plugin="ct.tts", values=dict(segments=[row]))["id"]

        def say(label):
            result = v.synthesize(c, space, target, report, label)
            report["timing"][label] = report["takes"][label]["jobMs"]
            return result

        measured(c, report, "gsv.before", detail=True)
        expected = base["takes"]["gsv.cold"]["pcm"]
        pairs(c, report, "gsv", say, 1, expected)
        cancel(c, space, target, report)
        assert say("gsv.afterCancel")[0] == expected
        c.call("env.flush", space=space)
        save()
        observe_tail(c, report, "gsv")
    assert process.returncode == 0
    report["gsvExit"] = process.returncode
    save()

    # No GSV session or previously imported asset is live in this process.
    report["graphicsBeforeAsr"] = graphics()
    with connect() as c:
        process = c.process
        space = c.call("open", environment=v.TITLE)["space"]
        captions = c.call("create", space=space, plugin="ct.subtitle", values=dict(audio=target))["id"]
        measured(c, report, "asr.before", detail=True)

        def recognize(label):
            result = v.recognize(c, space, captions, report, label)
            report["timing"][label] = report["recognition"][label]["jobMs"]
            return result

        pairs(c, report, "asr", recognize, len(v.RECOGNITION),
              base["recognition"]["asr.cold"]["wordsAndTiming"])
        c.call("env.flush", space=space)
        save()
        observe_tail(c, report, "asr")
    save()
    after_exit(process, report, "asr")
    save()
    # A normal exit does not require an explicit trim. Observe the same GPU
    # workload with the idle instances still present as the process exits.
    with connect() as c:
        process = c.process
        space = c.call("open", environment=v.TITLE)["space"]
        measured(c, report, "direct.before")
        output, state = v.recognize(c, space, captions, report, "direct.warmup")
        assert output == base["recognition"]["asr.cold"]["wordsAndTiming"]
        assert state["idle"] == len(v.RECOGNITION)
        c.call("env.flush", space=space)
        measured(c, report, "direct.beforeExit", detail=True)
    after_exit(process, report, "direct")
    report.update(complete=True, finished=time.strftime("%F %T %Z"))
    save()
    print(json.dumps(report["pairs"], indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, required=True)
    parser.add_argument("--banks", type=Path, nargs=2, required=True)
    parser.add_argument("--models", type=Path, required=True)
    options = parser.parse_args()
    options.release = options.release.resolve()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as work:
        run(options, Path(work))
