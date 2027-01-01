"""Public-SDK black-box tests for ink.cells. All transient writes use the task scratch."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import lru_cache
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
NAME = "ink.cells"
ENVIRONMENT = "印花"
POINT = dict(x=723, y=917)
ATLAS_BYTES = 1536**2 * 2 + 576 * 4 + 16
clock = time.monotonic_ns


@lru_cache(maxsize=None)
def geometry(seed, x, y):
    """Independent oracle. Count pixels by intersecting integer half-planes on each row."""
    sites = [(i % 24 * 64 + 12 + (151 * i**2 + 97 * seed) % 4093 % 41,
              i // 24 * 64 + 12 + (773 * i + 103 * seed) % 4087 % 41)
             for i in range(576)]
    d2, cell = min(((u-x)**2 + (v-y)**2, i) for i, (u, v) in enumerate(sites))
    u, v = sites[cell]
    # An earlier rival wins any exact tie, so use a strict integer bound for it.
    limits = [(2 * (a-u), 2 * (b-v), a*a + b*b - u*u - v*v - int(i < cell))
              for i, (a, b) in enumerate(sites) if i != cell]
    limits.sort(key=lambda abc: abc[0]**2 + abc[1]**2)
    area = 0
    for row in range(1536):
        lo, hi = 0, 1535
        for k, m, bound in limits:
            v0 = bound - m * row
            if k > 0:
                hi = min(hi, v0 // k)
            elif k < 0:
                lo = max(lo, -(-v0 // k))
            elif v0 < 0:
                break
            if lo > hi:
                break
        else:
            area += hi - lo + 1
    assert area > 0
    return dict(cell=cell, area=area, distance2=d2)


def check(reply, request, *, seed=31, radius=12, revision=1):
    point = dict(POINT, **request)
    expected = geometry(seed, **point)
    expected = dict(expected, ink=expected["distance2"] <= radius**2)
    assert reply["transport"] == "value" and reply["format"] == "ink.probe"
    assert reply["request"] == point and reply["revision"] == revision, reply
    assert reply["value"] == expected, (reply, expected)
    if "stats" in reply:
        stats = reply["stats"]
        assert stats["renders"] == 1 and stats["samples"][0]["request"] == point
    return expected


def wait_until(read, ready, seconds=15):
    deadline = clock() + seconds * 10**9
    while True:
        current = read()
        if ready(current):
            return current
        if clock() > deadline:
            raise TimeoutError(current)
        time.sleep(.002)


def resources(c):
    return c.call("runtime.resources")


def counters(r):
    result = {k: r[k] for k in (
        "bytes", "idle", "creating", "waiting", "leases", "requests", "hits", "creates",
        "failures", "cancelled", "rejected", "destroys", "peakBytes", "managedBytes")}
    result.update(physicalBytes=r["pressure"]["processBytes"], cacheBytes=r["cache"]["currentBytes"])
    return result


def done(job):
    return job["status"] not in ("queued", "running")


def job_fields(task):
    return {k: task.get(k) for k in (
        "phase", "baseRevision", "revision", "merged", "status", "codeNs", "sampleNs")}


def terminal(c, target, job):
    return wait_until(lambda: c.call("job.status", space=target["space"], job=job["job"]), done)


def timed_observe(c, target, request, **extra):
    start = clock()
    reply = c.call("observe", **target, request=request, **extra)
    end = clock()
    return reply, end - start


def install(home, gui=False):
    services = ["mcp", "gui"] if gui else ["mcp"]
    return install_services(host, home, args.release / "Plugins", services=services)


def create(c, *, saved=False):
    assert c.call("install", path=str(pkg))["name"] == NAME
    if saved:
        c.call("env.create", environment=ENVIRONMENT)
        s = c.call("open", environment=ENVIRONMENT)["space"]
    else:
        s = c.call("blank")["space"]
    target = c.call("create", space=s, plugin=NAME)
    assert target["revision"] == 1
    return dict(space=s, id=target["id"])


def cold(case):
    # Fresh MCP daemon and profile for each route, including the service compilation.
    home = tmp / case
    install(home)
    client = Client(host, home=home, mode="isolated")
    if case == "zeroBudget":
        client.env["CUTRANS_INSTANCE_BYTES"] = "0"
    started = clock()
    with client as c:
        opened = clock()
        target = create(c)
        assert resources(c)["requests"] == 0
        start = clock()
        rec = dict(mcpStartNs=opened-started, installAndSetupNs=start-opened)
        if case in ("code", "sample"):
            options = {} if case == "code" else {"request": {}}
            job = c.call("runtime.prepare", **target, **options)
            rec["submitNs"] = clock() - start
            # No server-side queue timestamp. Bound the transition with client calls.
            lower = 0
            while job["status"] == "queued":
                poll = clock() - start
                if poll > 15 * 10**9:
                    raise TimeoutError(job)
                job = c.call("job.status", space=target["space"], job=job["job"])
                if job["status"] == "queued":
                    lower = poll
            rec["queueTransitionBoundsNs"] = [lower, clock() - start]
            if not done(job):
                job = terminal(c, target, job)
            rec["preparedByNs"] = clock() - start
            rec["job"] = job_fields(job)
            assert job["status"] == "prepared" and job["phase"] == case, job
            assert job["baseRevision"] == job["revision"] == 1
            assert job["codeNs"] > 0 and (job["sampleNs"] > 0) == (case == "sample")
            before = resources(c)
            assert before["requests"] == before["creates"] == int(case == "sample")
            rec["requestsAfterPrepare"] = before["requests"]
        first, rec["demandNs"] = timed_observe(c, target, {})
        rec["throughReplyNs"] = clock() - start
        rec["value"] = check(first, {})
        after = c.call("runtime.resources", instances="all")
        rec["afterFirst"] = counters(after)
        if case == "zeroBudget":
            assert after["budgetBytes"] == after["creates"] == after["bytes"] == 0
            assert after["rejected"] == 1
            return rec
        assert after["creates"] == 1 and after["idle"] == 1 and after["leases"] == 0
        entry, = after["entries"]
        assert entry["provider"] == NAME and entry["mode"] == "shared"
        assert entry["bytes"] == after["managedBytes"] == ATLAS_BYTES
        rec["createNs"] = entry["createNs"]
        if case == "sample":
            # Identical request: the prepared projection can skip ct_render entirely.
            assert after["requests"] == before["requests"]
        if case in ("sample", "code"):
            c.call("job.discard", space=target["space"], job=job["job"])
        rec["reuse"] = []
        for request in [dict(x=0, y=0), dict(x=1535, y=1535)]:
            r, elapsed = timed_observe(c, target, request, stats=True)
            old, after = after, resources(c)
            assert after["creates"] == 1 and after["hits"] == old["hits"] + 1
            rec["reuse"].append(dict(request=request, ns=elapsed, value=check(r, request)))
        if case == "direct":
            rec["trim"] = trims(c, target, after)
        assert c.call("read", **target)["revision"] == 1
        return rec


def trims(c, target, before):
    measures = {}
    for name in ("warning", "normal", "critical"):
        opts = {} if name == "normal" else dict(level=name)
        release = c.call("runtime.trim", **opts)
        expected = int(name != "warning")
        assert release["trimmed"] == expected
        assert release["bytes"] == (0 if expected else ATLAS_BYTES)
        assert release["pressure"]["level"] == before["pressure"]["level"]
        r, elapsed = timed_observe(c, target, {}, stats=True)
        after = resources(c)
        assert after["creates"] == before["creates"] + expected
        assert after["hits"] == before["hits"] + 1 - expected
        assert after["destroys"] == before["destroys"] + expected
        assert after["bytes"] == ATLAS_BYTES
        measures[name] = dict(trimmed=release["trimmed"], shrunk=release["shrunk"],
                              bytes=release["bytes"], value=check(r, {}), demandNs=elapsed,
                              creates=after["creates"], hits=after["hits"])
        before = after
    return measures


@contextmanager
def pair():
    home = tmp / "server"
    install(home)
    with subprocess.Popen([host, "serve"], env=dict(os.environ, CUTRANS_HOME=str(home)),
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as p:
        try:
            p.stdin.write('{"op":"service.list","args":{}}\n')
            p.stdin.flush()
            assert json.loads(p.stdout.readline())["services"]
            with Client(host, home=home, mode="attach") as a, Client(host, home=home, mode="attach") as b:
                yield a, b, create(a)
        finally:
            p.stdin.close()
            try:
                assert p.wait(timeout=20) == 0
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait(timeout=5)
                raise


def constructing(c):
    return wait_until(lambda: resources(c),
                      lambda r: r["creating"] == 1 and r["creatingBytes"] == ATLAS_BYTES)


def released(c):
    return wait_until(lambda: resources(c),
                      lambda r: r["creating"] == r["leases"] == r["waiting"] == 0)


def waiters():
    cases = {}
    with pair() as (a, b, target), ThreadPoolExecutor(max_workers=1) as worker:
        s = target["space"]
        started = a.call("runtime.prepare", **target, request={})
        constructing(a)
        t = clock()
        a.call("job.cancel", space=s, job=started["job"])
        assert terminal(a, target, started)["status"] == "cancelled"
        cleaned = released(a)
        cases["lastCancel"] = dict(untilReleasedNs=clock()-t, after=counters(cleaned))
        assert cleaned["bytes"] == cleaned["creates"] == 0
        a.call("job.discard", space=s, job=started["job"])
        for i, (kind, cancel) in enumerate([("same", False), ("same", True),
                                            ("different", False), ("different", True)]):
            # Each pair has a fresh request to exclude a prior projection-cache hit.
            request = dict(x=10+i)
            consumer = dict(x=10+i+(23 if kind == "different" else 0))
            start = a.call("runtime.prepare", **target, request=request)
            constructing(a)
            read = worker.submit(b.call, "observe", **target, request=consumer)
            before = wait_until(lambda: resources(a), lambda r: r["waiting"] == 1 or read.done())
            assert before["waiting"] == before["creating"] == 1, before
            assert before["creatingBytes"] == ATLAS_BYTES
            if cancel:
                a.call("job.cancel", space=s, job=start["job"])
            row = dict(prepare=request, observe=consumer, before=counters(before))
            try:
                row["value"] = check(read.result(timeout=20), consumer)
            except ToolError as error:
                row["error"] = error.payload
                if not cancel or error.payload.get("err") != "PluginFailed":
                    raise
            status = terminal(a, target, start)
            assert status["status"] == ("cancelled" if cancel else "prepared"), status
            row["job"] = job_fields(status)
            row["after"] = counters(released(a))
            if "error" in row:
                assert row["after"]["bytes"] == 0
                assert row["after"]["failures"] == before["failures"] + 1
                row["manualRetry"] = check(b.call("observe", **target, request=consumer), consumer)
            else:
                assert row["after"]["creates"] == before["creates"] + 1
            assert resources(a)["bytes"] == ATLAS_BYTES
            a.call("job.discard", space=s, job=start["job"])
            assert a.call("runtime.trim")["bytes"] == 0
            cases[kind + ("Cancel" if cancel else "Keep")] = row
        assert a.call("read", **target)["revision"] == 1
        assert not a.call("job.list", space=s)["jobs"]
    return cases


def desktop():
    home = tmp / "gui"
    request = dict(x=724, y=917)
    rec = dict(services=install(home, gui=True))
    with Client(host, home=home, mode="isolated") as c:
        target = create(c, saved=True)
        assert c.call("env.flush", space=target["space"])["savedRevision"] == 1
        i = target["id"]
        rec["before"] = check(c.call("observe", **target, request=request), request)
    enter, leave = Pause(tmp), Pause(tmp)
    targets = tmp / "desktop.json"
    steps = [f"id:composition/{i}", "id:tab/cut", "id:cut/text", "chord:cmd+a",
             'type:{"seed":31,"radius":3}', enter.step, "id:cut/commit", leave.step,
             f"snap:{tmp}/edit.png", "id:tab/tasks", f"targets:{targets}"]
    cmd = [host.with_name("cutrans"), "--studio", "--environment", ENVIRONMENT, "--silent",
           "--nanoui-script=" + ";".join(steps), f"--nanoui-snapshot={tmp}/tasks.png"]
    p = subprocess.Popen(cmd, env=dict(os.environ, CUTRANS_HOME=str(home)),
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        enter.wait(p)
        with Client(host, home=home, mode="attach") as a, Client(host, home=home, mode="attach") as b:
            s = next(r["space"] for r in a.call("env.list")["spaces"] if r["environment"] == ENVIRONMENT)
            target = dict(space=s, id=i)
            old = b.call("read", **target)
            assert old["revision"] == 1 and old["value"] == dict(seed=31, radius=12)
            # The initial stage may already have run a preview. Wait for it to exit.
            released(a)
            baseline = a.call("runtime.trim")
            assert baseline["bytes"] == 0
            first = a.call("runtime.prepare", **target, request=request)
            constructing(a)
            second = b.call("runtime.prepare", **target, request=request)
            assert first["job"] != second["job"] and not first["merged"] and second["merged"]
            a.call("job.cancel", space=s, job=first["job"])
            assert terminal(a, target, first)["status"] == "cancelled"
            begin_us = time.time_ns() // 1000
            start = clock()
            enter.resume()
            leave.wait(p)
            edited = b.call("read", **target)
            rec["handoffAndReadNs"] = clock()-start
            end_us = time.time_ns() // 1000
            assert edited["revision"] == 2 and edited["value"] == dict(seed=31, radius=3), edited
            assert resources(b)["creatingBytes"] == ATLAS_BYTES
            finished = terminal(b, target, second)
            assert finished["status"] == "prepared" and finished["baseRevision"] == 1
            assert finished["revision"] == 2
            rec["survivor"] = job_fields(finished)
            after = resources(a)
            assert after["creates"] == baseline["creates"] + 1
            assert after["requests"] == baseline["requests"] + 1
            rec["sharedCreates"] = after["creates"] - baseline["creates"]
            latest = b.call("observe", **target, request=request)
            rec["after"] = check(latest, request, revision=2, radius=3)
            assert rec["before"]["ink"] and not rec["after"]["ink"]
            assert b.call("env.flush", space=s)["savedRevision"] == 2
        leave.resume()
        output, log = p.communicate(timeout=30)
        assert p.returncode == 0, log[-1000:]
    finally:
        if p.poll() is None:
            p.terminate()
            p.wait(timeout=10)
            print(p.stderr.read()[-1000:], file=sys.stderr)
    report = json.loads(output.splitlines()[-1])
    assert report["id"] == i and report["revision"] == 2 and not report["layoutIssue"]
    marks = re.findall(r"ink.cells (begin|end) 31 (\d+)", log)
    intervals = [(int(x[1]), int(y[1])) for x, y in zip(marks, marks[1:])
                 if x[0] == "begin" and y[0] == "end" and int(x[1]) < begin_us < end_us < int(y[1])]
    (left, right), = intervals
    rec["wallUs"] = dict(constructorStart=left, resume=begin_us, readBack=end_us, constructorEnd=right)
    controls = {row["id"]: row for row in json.loads(targets.read_bytes())}
    assert controls[f'job/{second["job"]}/discard']["available"]
    assert controls[f'job/{first["job"]}/discard']["available"]
    label = controls[f'prepare/{second["job"]}']
    rec["timingLabel"] = label["label"] or label["value"]
    assert "共用计算" in rec["timingLabel"] and "取样" in rec["timingLabel"]
    with Client(host, home=home, mode="isolated") as c:
        target["space"] = c.call("open", environment=ENVIRONMENT)["space"]
        assert c.call("read", **target) == edited
        rec["reopen"] = check(c.call("observe", **target, request=request), request, revision=2, radius=3)
        assert resources(c)["creates"] == 1
    for image in ("edit.png", "tasks.png"):
        (proof / image).write_bytes((tmp / image).read_bytes())
    return rec


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def verify_sources():
    draft = {path: sha for sha, path in (row.split() for row in (HERE / "draft.sha256").read_text().splitlines())}
    manifest, name = (HERE / "manifests.sha256").read_text().split()
    assert name == NAME + "/plugin.json" and set(draft) == {name, NAME + "/plugin.zig"}
    current = {path: digest(HERE / path) for path in draft}
    assert current == {**draft, name: manifest}, current
    return dict(draft=draft, current=current)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", required=True, type=Path, help="frozen SDK, Plugins and app")
    parser.add_argument("--app", type=Path, help="replacement signed application only")
    parser.add_argument("--waiters-only", action="store_true")
    parser.add_argument("--reproduce-waiter-failure", action="store_true",
                        help="require both known failures on the original application")
    args = parser.parse_args()
    args.release = args.release.resolve(strict=True)
    sdk = args.release / "SDK"
    app = (args.app or args.release / "Cutrans 0.49.app").resolve(strict=True)
    host = app / "Contents/MacOS/cutrans-headless"
    sys.path.insert(0, str(sdk))
    from client import Client, ToolError, install_services
    from automation import Pause

    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    if args.app:
        proof /= "candidate"
        proof.mkdir(exist_ok=True)
    scratch = Path(os.environ["CUTRANS_SCRATCH_DIR"])
    with tempfile.TemporaryDirectory(dir=scratch) as folder:
        tmp = Path(folder).resolve()
        os.environ["TMPDIR"] = str(tmp)
        os.environ["CUTRANS_HOME"] = str(tmp / "unused")
        for key in ("CUTRANS_INSTANCE_BYTES", "CUTRANS_INSTANCE_IDLE_MS", "CUTRANS_PROVIDERS", "CUTRANS_RUNTIME"):
            os.environ.pop(key, None)
        os.chdir(tmp)
        pkg = tmp / (NAME + ".cti")
        sources = verify_sources()
        subprocess.run([sys.executable, "-B", sdk / "pack.py", HERE / NAME, pkg], check=True)
        result = dict(app=app.name, sources=sources, ctiSha256=digest(pkg), headlessSha256=digest(host),
                      guiSha256=digest(host.with_name("cutrans")))
        if not args.waiters_only:
            for test in ("direct", "code", "sample", "zeroBudget"):
                result[test] = cold(test)
                print(test, result[test]["demandNs"], "ns")
            result["desktop"] = desktop()
            print("desktop:", result["desktop"])
        rows = result["waiters"] = waiters()
        failed = [key for key in ("sameCancel", "differentCancel") if "error" in rows[key]]
        name = "waiters.json" if args.waiters_only else "result.json"
        result["failedObservers"] = failed
        (proof / name).write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
        print(proof / name, "failed observers:", failed)
        if args.reproduce_waiter_failure:
            assert failed == ["sameCancel", "differentCancel"], failed
        else:
            assert not failed, {key: rows[key]["error"] for key in failed}
