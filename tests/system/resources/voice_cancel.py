"""Measure cancellation during actual GSV text preparation on a signed release.

Run with the same local --models and independent --release for each build.
The frozen SDK builds a fresh private model receipt. No mutable profile,
cache, session or callback is shared between the two builds.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
import tempfile
import time

from voice_heap import prepare
from voice_instances import GSV, LINE, synthesize


def run(root, release, models, repeats):
    sys.path.insert(0, str(release / "SDK"))
    from client import Client
    host, = release.glob("*.app/Contents/MacOS/cutrans-headless")
    digest = hashlib.sha256(host.read_bytes()).hexdigest()
    assert digest == json.loads((release / "frozen.json").read_bytes())["headless"]
    subprocess.run(["/usr/bin/codesign", "--verify", host], check=True)

    def connect():
        c = Client(host, home=root / "profile", mode="isolated")
        for key in ("CUTRANS_RUNTIME", "CUTRANS_INSTANCE_BYTES", "CUTRANS_INSTANCE_IDLE_MS"):
            c.env.pop(key, None)
        c.env.update(HOME=str(root), CFFIXED_USER_HOME=str(root), TMPDIR=str(root) + "/")
        return c

    packages = prepare(root, release, models, connect, False)
    report = dict(host=digest, packages=packages, events=[], takes={}, samples=["ct.speech.samples/aishell3_0011"],
                  trials=[], started=time.strftime("%F %T %Z"), load=os.getloadavg())
    with connect() as c:
        process = c.process
        c.call("env.create", environment="Voice")
        space = c.call("open", environment="Voice")["space"]
        target = c.call("create", space=space, plugin="ct.tts",
                        values=dict(segments=[{"$id": "one", "text": LINE}]))["id"]
        pcm, before = synthesize(c, space, target, report, "cold")
        assert [entry["provider"] for entry in before["entries"]] == [GSV]
        original = c.call("read", space=space, id=target)
        params = report["takes"]["cold"]["args"]
        for i in range(repeats):
            # Reverse alternating series to decorrelate delay and warmup.
            for delay in ((1, 5, 12, 20) if i % 2 == 0 else (20, 12, 5, 1)):
                start = time.monotonic()
                job = c.call("job.start", space=space, id=target, name="synthesize", args=params)["job"]
                while not (live := c.call("runtime.resources"))["leases"]:
                    assert time.monotonic() - start < 30
                    time.sleep(.0005)
                assert live["active"] == live["leases"] == 1
                acquired = time.monotonic()
                time.sleep(delay / 1000)
                sent = time.monotonic()
                assert c.call("job.cancel", space=space, job=job)["status"] == "cancelled"
                reply = time.monotonic()
                while (state := c.call("runtime.resources"))["leases"]:
                    assert time.monotonic() - start < 30
                    time.sleep(.0005)
                freed = time.monotonic()
                while state["scratch"]["bytes"] or state["scratch"]["unknownCount"]:
                    assert time.monotonic() - start < 30
                    time.sleep(.0005)
                    state = c.call("runtime.resources")
                cleared = time.monotonic()
                assert state["bytes"] == before["bytes"] and state["creates"] == before["creates"]
                assert c.call("read", space=space, id=target) == original
                assert c.call("job.status", space=space, job=job)["status"] == "cancelled"
                report["trials"].append(dict(delayMs=delay, observedMs=(sent - acquired)*1000,
                                              replyMs=(reply - sent)*1000, releaseMs=(freed - sent)*1000,
                                              cleanupMs=(cleared - sent)*1000))
        after, warm = synthesize(c, space, target, report, "afterCancel")
        assert [entry["provider"] for entry in warm["entries"]] == [GSV]
        assert after == pcm and before["creates"] == warm["creates"]
        assert warm["hits"] == before["hits"] + 1 + len(report["trials"])
        for level in ("warning", "critical"):
            details = dict(instances="all") if level == "critical" else {}
            cleaned = c.call("runtime.trim", level=level, **details)
            assert not cleaned["leases"]
            if level == "warning":
                assert cleaned["shrunk"] == 1 and cleaned["shrunkBytes"] > 0
            else:
                assert not cleaned["bytes"] and not cleaned["entries"]
    assert process.returncode == 0
    values = sorted(row["releaseMs"] for row in report["trials"])
    report.update(releaseMs=dict(median=median(values), p90=values[(len(values)*9-1)//10],
                                 maximum=max(values)), exit=process.returncode)
    return report


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--release", type=Path, required=True)
    p.add_argument("--models", type=Path, required=True)
    p.add_argument("--repeats", type=int, default=6)
    p.add_argument("--label", choices=("baseline", "current"), default="current")
    args = p.parse_args()
    assert args.repeats > 0
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as temp:
        report = run(Path(temp), args.release.resolve(), args.models.resolve(), args.repeats)
    proof = Path(os.environ["CUTRANS_PROOF_DIR"]) / f"voice-cancel-{args.label}.json"
    proof.write_text(json.dumps(report, indent=2) + "\n")
    print(proof, len(report["trials"]), report["takes"], report["releaseMs"])
