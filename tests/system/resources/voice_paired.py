"""Compare signed synthesis and ASR jobs in two isolated resident processes.

Give --baseline-input a JSON object with assets (model format package), packages
(to install after ct.media) and args (synthesis request) to test a different
setup. Each release receives the supplied inputs directly through its own SDK.
Use --wait to defer measurement until both profiles and packages are ready.
"""
import argparse
from contextlib import ExitStack
from hashlib import sha256
import json
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
import tempfile
import time

from voice_heap import prepare
import voice_instances as v


SAMPLE = "ct.speech.samples/aishell3_0011"
DEFAULT = dict(assets=v.ASSETS, packages=v.GSV_PACKAGES, args=v.synthesis_args(SAMPLE))
ASR_ARGS = dict(language="zh", end=6)


def result(c, space, target, job):
    value = c.call("read", space=space, id=target)["value"]
    if job == "synthesize":
        recipe = json.loads(value["segments"][0]["recipe"])
        assert recipe["model"] == v.MODELS + "/turbo" and recipe["sample"] == SAMPLE
        assert recipe["seed"] == 42 and recipe["speed"] == 1
        raw = v.audio(c, space, target, frames=ASR_ARGS["end"] * v.RATE)
        assert any(raw) and not any(raw[-v.RATE:])
    else:
        cues = value["cues"]
        assert cues and all(row["words"] for row in cues)
        letters = lambda text: "".join(ch for ch in text if ch.isalnum())
        assert letters("".join(row["text"] for row in cues)) == letters(v.LINE)
        timing = [[row["text"], row["start"], row["end"],
                   [[w["text"], w["start"], w["end"]] for w in row["words"]]] for row in cues]
        raw = json.dumps(timing).encode()
    return sha256(raw).hexdigest()


def measure(c, space, target, job, params, mode):
    before = c.call("runtime.resources" if mode == "reuse" else "runtime.trim")
    if mode != "reuse":
        assert not before["bytes"] and not before["unknownCount"]
    start = time.perf_counter()
    key = c.call("job.start", space=space, id=target, name=job, args=params)["job"]
    while (status := c.call("job.status", space=space, job=key))["status"] in ("queued", "running"):
        assert time.perf_counter() - start < 90, status
        time.sleep(.002)
    ready = time.perf_counter()
    assert status["status"] == "ready", status
    c.call("job.commit", space=space, job=key)
    committed = time.perf_counter()
    state = c.call("runtime.resources")
    assert not state["leases"] and not state["scratch"]["bytes"] and not state["device"]["creates"]
    hits, created = state["hits"] - before["hits"], state["creates"] - before["creates"]
    count = 1 if job == "synthesize" else 5
    assert (created == 0 and hits >= count) if mode == "reuse" else created >= count, (created, hits)
    return dict(job=job, mode=mode, readyMs=(ready-start)*1000, jobMs=(committed-start)*1000,
                output=result(c, space, target, job), hits=hits, creates=created,
                instanceBytes=state["bytes"], footprint=state["pressure"]["processBytes"])


def child(release, root, models, setup):
    sys.path.insert(0, str(release / "SDK"))
    from client import Client
    host, = release.glob("*.app/Contents/MacOS/cutrans-headless")
    digest = sha256(host.read_bytes()).hexdigest()
    seal = json.loads((release / "frozen.json").read_bytes())
    assert digest == seal["headless"]
    subprocess.run(["/usr/bin/codesign", "--verify", host], check=True)

    def connect():
        c = Client(host, home=root / "profile", mode="isolated")
        for key in ("CUTRANS_RUNTIME", "CUTRANS_INSTANCE_BYTES"):
            c.env.pop(key, None)
        c.env.update(HOME=str(root), CFFIXED_USER_HOME=str(root), TMPDIR=str(root) + "/",
                     CUTRANS_INSTANCE_IDLE_MS="600000")
        return c

    packages = prepare(root, release, models, connect, False,
                       assets=setup["assets"], packages=setup["packages"])
    files = json.loads((root / v.MODELS / "package.json").read_bytes())["files"]
    attachments = [f for f in files if f["path"].startswith("files/")]
    assert attachments
    model_digest = sha256(json.dumps(attachments, sort_keys=True).encode()).hexdigest()
    title = "交错发声与识别"
    with connect() as c:
        process = c.process
        folder, = (release / "Packages/ct.subtitle").glob("*/package.json")
        c.call("install", path=str(folder.parent))
        packages["ct.subtitle"] = json.loads(folder.read_bytes())["digest"]
        c.call("env.create", environment=title)
        space = c.call("open", environment=title)["space"]
        row = {"$id": "one", "text": v.LINE, "language": "zh-CN"}
        target = c.call("create", space=space, plugin="ct.tts", values=dict(segments=[row]))["id"]
        captions = c.call("create", space=space, plugin="ct.subtitle", values=dict(audio=target))["id"]
        c.call("env.flush", space=space)
        print(json.dumps(dict(release=release.name, host=digest, sdk=seal["archive"], packages=packages,
                              setup=setup, models=model_digest)), flush=True)
        tasks = dict(synthesize=(target, setup["args"]), recognize=(captions, ASR_ARGS))
        for line in sys.stdin:
            job, mode = line.split()
            source, params = tasks[job]
            print(json.dumps(measure(c, space, source, job, params, mode)), flush=True)
        clean = c.call("runtime.trim")
        assert not clean["bytes"] and not clean["unknownCount"]
    assert process.returncode == 0


def run(paths, models, root, wait):
    peers = {}
    report = dict(runs={}, order=[], text=v.LINE, sample=SAMPLE, asr=ASR_ARGS)
    with ExitStack() as stack:
        for name, (release, setup) in paths.items():
            workspace = root / name
            workspace.mkdir()
            peers[name] = stack.enter_context(subprocess.Popen(
                [sys.executable, "-B", Path(__file__).resolve(), "--release", release, "--models", models,
                 "--child", workspace, "--baseline-input", json.dumps(setup)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True))
        for name, p in peers.items():
            report["runs"][name] = dict(json.loads(p.stdout.readline()), rows=[])
        assert len({x["models"] for x in report["runs"].values()}) == 1
        if wait and input("Both profiles ready. Type go to measure.\n").strip() != "go":
            return
        report.update(start=time.strftime("%F %T %Z"), load=os.getloadavg())
        for job in ("synthesize", "recognize"):
            expected = None
            for n in range(5):
                for mode in ("rebuild" if n else "first", "reuse"):
                    for name in (reversed(peers) if n % 2 else peers):
                        p = peers[name]
                        p.stdin.write(job + " " + mode + "\n")
                        p.stdin.flush()
                        row = json.loads(p.stdout.readline())
                        if expected is None:
                            expected = row["output"]
                        assert row["output"] == expected
                        row["round"] = n
                        report["runs"][name]["rows"].append(row)
                        report["order"].append(name)
                        print(job, n, mode, name, round(row["jobMs"], 2), flush=True)
        report["end"] = time.strftime("%F %T %Z")
        for p in peers.values():
            p.stdin.close()
        for p in peers.values():
            assert p.wait(timeout=15) == 0
    for key, d in report["runs"].items():
        d["medians"] = {}
        for job in ("synthesize", "recognize"):
            for mode in ("rebuild", "reuse"):
                rows = [r for r in d["rows"] if r["round"] and r["job"] == job and r["mode"] == mode]
                assert len(rows) == 4
                d["medians"][job + "." + mode] = {
                    k: median(r[k] for r in rows) for k in ("readyMs", "jobMs", "instanceBytes", "footprint")}
        print(key, d["medians"])
    return report


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--release", type=Path, required=True)
    p.add_argument("--baseline", type=Path)
    p.add_argument("--baseline-input", type=json.loads, default=DEFAULT)
    p.add_argument("--models", type=Path, required=True)
    p.add_argument("--wait", action="store_true")
    p.add_argument("--child", type=Path, help=argparse.SUPPRESS)
    args = p.parse_args()
    if args.child:
        child(args.release, args.child, args.models, args.baseline_input)
    else:
        assert args.baseline
        with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as temp:
            paths = dict(baseline=(args.baseline.resolve(), args.baseline_input),
                         current=(args.release.resolve(), DEFAULT))
            report = run(paths, args.models.resolve(), Path(temp), args.wait)
        if report:
            path = Path(os.environ["CUTRANS_PROOF_DIR"]) / "voice-paired.json"
            path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
