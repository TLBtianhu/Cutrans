"""Exercise guest.wedge with the frozen SDK and its matching signed app."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
RELEASE = Path(sys.argv[1]).resolve()
SDK = RELEASE / "SDK"
sys.path.insert(0, str(SDK))
from client import Client, ToolError, install_services

APP = RELEASE / "Cutrans 0.49.app/Contents/MacOS"
HOST = APP / "cutrans-headless"
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"])
PACKAGE = "guest.wedge"
ENV = "Wedge"
report = {}


def note(k, v):
    report[k] = v
    print(k, str(v)[:280], flush=True)
    (PROOF / "check.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")


def audit(path, phase, strips, copy):
    header = f"P5\n16384 {strips * 64:05d}\n255\n".encode()
    digest = hashlib.sha256()
    with path.open("rb") as f:
        assert f.read(len(header)) == header
        digest.update(header)
        for strip in range(strips):
            index = strip.to_bytes(8, "little")
            offset = phase + 23 * copy + strip * 7
            expected = b"".join(index + bytes([(offset + i) % 256]) * 16376 for i in range(64))
            block = f.read(1 << 20)
            assert block == expected, (path, strip)
            digest.update(block)
        assert f.read(1) == b""
    return digest.hexdigest()


def rss_kib(c):
    return int(subprocess.check_output(["ps", "-o", "rss=", "-p", str(c.process.pid)]))


def until(predicate):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(.004)
    raise TimeoutError("未收到预期的状态")


def run(root):
    profile = root / "user"
    env = profile / "Environments" / ENV
    dest = root / "delivery"
    dest.mkdir()
    package = root / (PACKAGE + ".cti")
    note("source", {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                    for p in sorted((HERE / PACKAGE).glob("plugin.*"))})
    subprocess.run([sys.executable, "-B", SDK / "pack.py", HERE / PACKAGE, package], check=True)
    mock = [sys.executable, "-B", SDK / "mock.py", HERE / PACKAGE, "--action", "print",
            "--args", json.dumps(dict(strips=2, copies=2))]
    mock_env = dict(os.environ, TMPDIR=str(root))
    simulated = json.loads(subprocess.check_output([*mock, "--output"], env=mock_env))
    sample_mock = json.loads(subprocess.check_output(mock, env=mock_env))
    assert simulated["outputResets"] == 4 and len(simulated["files"]) == 2
    assert len(sample_mock["stored"]) == 1
    note("mock", dict(outputResets=simulated["outputResets"], stored=sample_mock["stored"][0]["bytes"]))
    note("cti", hashlib.sha256(package.read_bytes()).hexdigest())
    note("services", install_services(HOST, profile, RELEASE / "Plugins", services=["gui", "mcp"]))
    with Client(HOST, home=profile, mode="isolated") as c:
        installed = c.call("install", path=str(package))
        assert installed["name"] == PACKAGE
        c.call("env.create", environment=ENV)
        s = c.call("open", environment=ENV)["space"]
        i = c.call("create", space=s, plugin=PACKAGE)["id"]
        ctx = dict(space=s, id=i)

        def flush():
            state = c.call("env.flush", space=s)
            assert state["savedRevision"] == state["revision"]
            return state["revision"], int((env / "next").read_text())

        before = flush()
        raw = c.call("read", **ctx)
        note("initial", dict(revisionAndNext=before, values=raw["value"]))
        base = raw["value"]["phase"]

        def launch(label=None, strips=1, copies=1, fault=0, reuse=0):
            output = dict(output=str(dest / label)) if label else {}
            return c.call("job.start", **ctx, name="print", args=dict(
                strips=strips, copies=copies, fault=fault, reuse=reuse), **output)

        def wait(job, expected, during=None):
            deadline = time.monotonic() + 90
            while job["status"] in {"running", "queued"}:
                assert time.monotonic() < deadline
                if during:
                    during(job)
                time.sleep(.002)
                job = c.call("job.status", space=s, job=job["job"])
            assert job["status"] == expected, job
            return job

        def job_call(op, job):
            return c.call("job." + op, space=s, job=job["job"])

        def rejected(fn):
            try:
                response = fn()
            except ToolError as exc:
                return exc.payload["err"]
            raise AssertionError(response)

        def verify(label, job, strips, copies):
            path = dest / label
            expected = [dict(name=f"wedge-{k:02}.pgm", bytes=19 + strips * (1 << 20)) for k in range(copies)]
            assert job["files"] == expected, job
            assert job["output"] == str(path)
            assert job["stagedCount"] == 0 and not job["stale"]
            assert sorted(x.name for x in path.iterdir()) == [x["name"] for x in expected]
            hashes = [audit(path / f["name"], base, strips, k) for k, f in enumerate(expected)]
            note(label, dict(count=copies, bytesEach=expected[0]["bytes"], sha256=hashes,
                             base=job["baseRevision"], revision=job["revision"]))

        batch = wait(launch("batch", 2, 17), "exported")
        verify("batch", batch, 2, 17)
        assert report["batch"]["sha256"][:2] == [f["sha256"] for f in simulated["files"]]
        denied = {op: rejected(lambda: job_call(op, batch)) for op in ["observe", "commit"]}
        assert set(denied.values()) == {"JobNotReady"}
        note("disallowed", denied)
        job_call("discard", batch)
        assert (dest / "batch/wedge-16.pgm").exists()
        existing = rejected(lambda: launch("batch"))
        assert existing == "PathAlreadyExists"
        note("existing", existing)
        for fault in (1, 2):
            job = wait(launch("failed", 2, 4, fault), "failed")
            code = "PluginFailed" if fault == 1 else "InvalidOutputOffset"
            assert job["error"].startswith(code) and PACKAGE in job["error"]
            note("fault" + str(fault), job["error"])
            until(lambda: set(dest.iterdir()) == {dest / "batch"})

        progress = {}

        def interrupt(job):
            if not progress and job["progress"] > 0:
                progress["cancel"] = job["progress"]
                job_call("cancel", job)
        wait(launch("cancel", 700), "cancelled", interrupt)
        until(lambda: set(dest.iterdir()) == {dest / "batch"})

        occupied = dest / "race"

        def take(job):
            if not occupied.exists() and job["progress"] > 0:
                progress["race"] = job["progress"]
                occupied.mkdir()
                (occupied / "original").write_bytes(b"prior")
        race = wait(launch("race", 128), "failed", take)
        until(lambda: set(dest.iterdir()) == {dest / "batch", occupied})
        assert list(occupied.iterdir()) == [occupied / "original"]
        assert (occupied / "original").read_bytes() == b"prior"
        assert set(progress) == {"race", "cancel"} and race["error"].strip() == existing
        note("raceAndCancel", dict(progress=progress, error=race["error"]))
        note("afterFailureRevisionAndNext", flush())
        assert flush() == before

        rss = [rss_kib(c)]
        scratch = [c.call("runtime.resources")["scratch"]["peakBytes"]]

        def sample(job):
            rss.append(rss_kib(c))
            scratch.append(c.call("runtime.resources")["scratch"]["peakBytes"])
        started = time.monotonic()
        big = wait(launch("big", 513), "exported", sample)
        duration = time.monotonic() - started
        sample(big)
        note("rss", dict(startKiB=rss[0], peakKiB=max(rss), endKiB=rss[-1], samples=len(rss),
                         scratchBefore=scratch[0], scratchPeak=max(scratch), seconds=duration))
        verify("big", big, 513, 1)
        assert big["baseRevision"] == big["revision"] == before[0]
        job_call("discard", big)
        assert flush() == before and c.call("read", **ctx)["value"] == raw["value"]
        verify("temporary", wait(launch("temporary", 64), "exported"), 64, 1)
        note("bufferScratch", c.call("runtime.resources")["scratch"])
        managed = wait(launch("allocator", 64, reuse=1), "exported")
        verify("allocator", managed, 64, 1)
        assert report["temporary"]["sha256"] == report["allocator"]["sha256"]
        stats = c.call("runtime.resources")["scratch"]
        note("allocatorScratch", stats)
        assert stats["peakBytes"] >= 1 << 20 and stats["bytes"] == stats["leaks"] == 0
        assert flush() == before
        unused = wait(launch(), "ready")
        job_call("discard", unused)
        assert flush() == before
        staged = wait(launch(), "ready")
        assert staged["stagedCount"] == 1
        preview = job_call("observe", staged)["value"]
        assert preview["proof"] and c.call("read", **ctx)["value"] == raw["value"]
        assert flush() == before
        adopted = job_call("commit", staged)
        assert adopted["createdAssets"] == [before[1]]
        note("commit", {k: adopted[k] for k in ("revision", "createdAssets", "baseRevision")})
        job_call("discard", staged)
        after = flush()
        assert after == (before[0] + 1, before[1] + 1)
        asset = c.call("read", **ctx)["value"]["proof"]
        assert asset == before[1]
        sample_path = root / "proof.pgm"
        c.call("asset.export", space=s, id=asset, path=str(sample_path))
        original = audit(sample_path, base, 1, 0)
        assert sample_mock["stored"][0]["sha256"] == original
        c.call("undo", space=s, revision=after[0])
        assert c.call("read", **ctx)["value"] == raw["value"]
        remaining = c.call("assets", space=s)
        assert remaining["items"] == [] and remaining["revision"] == after[0] + 1
        note("undoAssets", remaining)
        assert (dest / "big/wedge-00.pgm").stat().st_size == 513 * (1 << 20) + 19
        c.call("redo", space=s, revision=after[0] + 1)
        saved = flush()
        note("asset", dict(sha256=original, adopted=after, redone=saved))
    cut = env / "Compositions" / f"{i}.cut"
    data = json.loads(cut.read_bytes())
    data["values"]["phase"] = 214
    cut.write_text(json.dumps(data, ensure_ascii=False))
    desktop(profile, i, root, saved[0] + 1)
    with Client(HOST, home=profile, mode="isolated") as c:
        s = c.call("open", environment=ENV)["space"]
        ctx = dict(space=s, id=i)
        reopened = c.call("read", **ctx)
        note("reopened", dict(value=reopened["value"], revision=reopened["revision"]))
        assert reopened["value"] == dict(data["values"], proof=saved[1])
        assert reopened["revision"] == saved[0] + 2
        base = reopened["value"]["phase"]
        verify("edited", wait(launch("edited"), "exported"), 1, 1)
        assert flush() == (saved[0] + 2, saved[1] + 1)
        assert audit(env / "Assets" / f"{saved[1]}.pgm", base, 1, 0) == report["edited"]["sha256"][0]
        assert audit(env / "Assets" / f"{asset}.pgm", raw["value"]["phase"], 1, 0) == original
        change = {}

        def edit(job):
            if not change and 0 < job["progress"] < 1:
                assert not (dest / "snapshot").exists()
                c.call("write", **ctx, values=dict(reopened["value"], phase=22),
                       revision=reopened["revision"])
                check = job_call("status", job)
                change.update(progressBefore=job["progress"], progressAfter=check["progress"],
                              statusAfter=check["status"])
        snapshot = wait(launch("snapshot", 256), "exported", edit)
        assert change["statusAfter"] == "running", change
        assert snapshot["baseRevision"] == reopened["revision"]
        assert snapshot["revision"] == reopened["revision"] + 1
        verify("snapshot", snapshot, 256, 1)
        assert c.call("read", **ctx)["value"]["phase"] == 22
        note("concurrentEdit", change)
        base = 22
        verify("new", wait(launch("new"), "exported"), 1, 1)
        assert flush() == (saved[0] + 3, saved[1] + 1)
        children = set(dest.iterdir())
        closing = launch("closing", 700)

        def writing():
            status = job_call("status", closing)
            assert status["status"] in ("queued", "running")
            return status["progress"] > 0
        until(writing)
        c.call("close", space=s)
        until(lambda: set(dest.iterdir()) == children)
        note("spaceClosedDuringWrite", True)
    note("passed", True)


def desktop(profile, i, root, edited_rev):
    targets = root / "targets.json"
    script = (f"id:composition/{i};id:tab/inspector;targets:{targets};snap:{PROOF / 'inspector.png'};"
              f"id:action/proof;live:0.12;id:tab/tasks;live:0.15;targets:{root / 'jobs.json'};"
              f"snap:{PROOF / 'tasks.png'};click:采纳;live:0.1")
    result = subprocess.run([APP / "cutrans", "--studio", "--silent", "--environment", ENV,
                             f"--nanoui-snapshot={PROOF / 'desktop.png'}", f"--nanoui-script={script}"],
                            text=True, capture_output=True, timeout=60,
                            env=dict(os.environ, CUTRANS_HOME=str(profile)))
    assert not result.returncode, (result.stderr, result.stdout)
    summary = json.loads(result.stdout.splitlines()[-1])
    assert summary["revision"] == edited_rev + 1 and summary["id"] == i
    elements = json.loads(targets.read_bytes())
    fields = {x["id"]: x["value"] for x in elements if x["id"].startswith("field/")}
    assert fields["field/phase"] == "214" and fields["field/proof"].startswith("#2 ")
    note("inspector", fields)
    buttons = [x["id"].split("/")[-1] for x in json.loads((root / "jobs.json").read_bytes())
               if x["id"].startswith("job/") and x["available"]]
    assert "commit" in buttons
    note("desktop", dict(buttons=buttons, afterAdoption=summary["revision"]))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as directory:
        run(Path(directory))
