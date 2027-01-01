"""Independent pool/consumer check using the SDK and the matching application."""
import base64
import concurrent.futures
from contextlib import contextmanager
from hashlib import sha256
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
APP = RELEASE / "Cutrans 0.49.app" / "Contents" / "MacOS"
HOST = APP / "cutrans-headless"
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"]).resolve()
sys.path.insert(0, str(SDK))
from client import Client, install_services

NAMES = ["horizon.quartz", "horizon.paper", "horizon.mirror"]
PAGE = 512 * 256 * 4
ENVIRONMENT = "海岸线"
REPORT = {}


def build(root):
    files = []
    for name in NAMES:
        target = root / (name + ".cti")
        dependency = ["--lib", files[0]] if files else []
        subprocess.run([sys.executable, "-B", SDK / "pack.py", HERE / name, target, *dependency],
                       check=True, timeout=180, cwd=root)
        files.append(target)
    REPORT["cti"] = {p.stem: sha256(p.read_bytes()).hexdigest() for p in files}
    return files


def install(root, files):
    home = root / "user"
    os.environ.update(CUTRANS_HOME=str(home))
    REPORT["services"] = install_services(HOST, home, RELEASE / "Plugins", services=["mcp", "gui"])
    with Client(HOST, mode="isolated") as c:
        for path in files:
            assert c.call("install", path=str(path))["name"] == path.stem
        c.call("env.create", environment=ENVIRONMENT)
        s = c.call("open", environment=ENVIRONMENT)["space"]
        ids = [c.call("create", space=s, plugin=p, values={"sun": 320})["id"] for p in NAMES[1:]]
        c.call("env.flush", space=s)
    return ids


@contextmanager
def serve(budget):
    env = dict(os.environ, CUTRANS_INSTANCE_BYTES=str(budget))
    with subprocess.Popen([HOST, "serve"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          text=True, env=env) as owner:
        try:
            owner.stdin.write('{"op":"service.list","args":{}}\n')
            owner.stdin.flush()
            assert "services" in json.loads(owner.stdout.readline())
            with Client(HOST, mode="attach") as ctl, Client(HOST, mode="attach") as a, Client(HOST, mode="attach") as b:
                s = ctl.call("open", environment=ENVIRONMENT)["space"]
                yield ctl, a, b, s, owner.pid
        finally:
            owner.stdin.close()
            try:
                assert owner.wait(timeout=20) == 0
            except subprocess.TimeoutExpired:
                owner.kill()
                raise


def observe(c, s, i, probe=0, stats=False):
    return c.call("observe", space=s, id=i, request={"width": 512, "height": 256, "probeMs": probe},
                  delivery={"encoding":"rgba"}, stats=stats)


def pixels(result):
    data = base64.b64decode(result["rgba"], validate=True)
    assert len(data) == PAGE
    assert data[:4] == bytes.fromhex("ffb46eff") and data[-4:] == bytes.fromhex("212742ff")
    return data


def frame_check(c, s, frame, expected):
    result = c.call("frame.get", space=s, frame=frame, delivery={"encoding":"rgba"})
    assert pixels(result) == expected
    assert c.call("frame.release", space=s, frame=result["frame"])["released"]


def until(c, check, timeout=6):
    stop = time.monotonic() + timeout
    while True:
        r = c.call("runtime.resources", instances="all")
        if check(r):
            return r
        if time.monotonic() >= stop:
            raise AssertionError(r)
        time.sleep(0.015)


def sample(label, r, pid):
    # Only compare exact counters during a known hold or after the calls have returned.
    for group in (r, r["scratch"], r["detached"], *r["entries"]):
        assert group["bytes"] == group["managedBytes"] + group["knownBytes"] + group["estimatedBytes"]
    for k in ("bytes", "unknownCount", "leases"):
        assert r[k] == sum(row[k] for row in r["entries"])
    cache = r["cache"]
    assert cache["currentBytes"] == cache["tableBytes"] + cache["inFlightBytes"]
    assert cache["uniqueBytes"] == cache["currentBytes"] + cache["outputBytes"] - cache["sharedBytes"]
    assert 0 <= cache["sharedBytes"] <= min(cache["outputBytes"], cache["currentBytes"])
    assert r["detached"]["bytes"] == r["scratch"]["leaks"] == 0
    rss = int(subprocess.check_output(["/bin/ps", "-o", "rss=", "-p", str(pid)])) * 1024
    fields = ("budgetBytes", "requests", "creates", "destroys", "hits", "rejected", "failures",
              "allocationDenied", "leases", "bytes", "managedBytes", "knownBytes", "estimatedBytes",
              "unknownCount", "shrinks", "shrinkBytes", "trimmed", "shrunk", "shrunkBytes", "evictedResults")
    data = {k: r[k] for k in fields if k in r}
    data["rssBytes"] = rss
    data["pressure"] = r["pressure"]
    data["scratch"] = r["scratch"]
    data["cache"] = cache
    data["pool"] = r["entries"][0]["pool"] if r["entries"] else None
    REPORT.setdefault("snapshots", {})[label] = data
    print(label, "leases", r["leases"], "bytes", r["bytes"], "scratch", r["scratch"]["bytes"],
          "output", cache["outputBytes"], "pool", data["pool"])


def pooled(r, active, idle):
    entry, = r["entries"]
    assert entry["provider"] == NAMES[0] and entry["mode"] == "shared"
    assert entry["kind"] == "quartz.rgba/1" and entry["canShrink"]
    assert entry["status"] == ("active" if active else "idle")
    assert entry["leases"] == active and entry["unknownCount"] == 1
    assert entry["knownBytes"] == (active + idle) * PAGE
    assert entry["managedBytes"] == REPORT["metadataBytes"]
    assert entry["estimatedBytes"] == 0
    assert entry["digest"] == REPORT["instanceDigest"]
    assert r["activeBytes" if active else "idleBytes"] == r["bytes"]
    pool = entry["pool"]
    assert pool["activeBytes"] == active * PAGE
    assert pool["idleBytes"] == pool["reclaimableBytes"] == idle * PAGE
    assert pool["idleDelayMs"] == 900
    assert r["scratch"]["bytes"] == r["scratch"]["managedBytes"] == REPORT["scratchPerCall"] * active
    assert r["scratch"]["unknownCount"] == 0


def resources(ids):
    with serve(16 << 20) as (c, a, b, s, pid):
        sample("empty", c.call("runtime.resources", instances="all"), pid)
        cold = observe(a, s, ids[0])
        paper = pixels(cold)
        # A second observer asks for the very same projection, with no forced recompute.
        repeat = observe(b, s, ids[0])
        assert pixels(repeat) == paper
        cached = c.call("runtime.resources", instances="all")
        sample("sameProjection", cached, pid)
        assert cached["creates"] == cached["requests"] == 1
        assert cached["cache"]["sharedBytes"] == cached["cache"]["outputBytes"] == PAGE
        REPORT["metadataBytes"] = cached["managedBytes"]
        REPORT["instanceDigest"] = cached["entries"][0]["digest"]
        REPORT["scratchPerCall"] = cached["scratch"]["peakBytes"]
        assert REPORT["scratchPerCall"] > 512 * 4
        pooled(cached, 0, 1)

        flip = pixels(observe(b, s, ids[1], stats=True))
        rows = memoryview(paper).cast("I")
        expected = b"".join(rows[i:i+512][::-1].tobytes() for i in range(0, len(rows), 512))
        assert flip == expected and flip != paper
        REPORT["rgba"] = dict(paper=sha256(paper).hexdigest(), mirror=sha256(flip).hexdigest())
        other = c.call("runtime.resources", instances="all")
        sample("otherPackage", other, pid)
        pooled(other, 0, 1)
        assert other["hits"] == other["creates"] == 1
        assert other["entries"][0]["pool"]["reports"] == cached["entries"][0]["pool"]["reports"] + 2
        assert other["scratch"]["releases"] == other["scratch"]["allocations"]

        # Distinct input on the second writer exposes mistaken sharing of a writable page.
        alt_space = c.call("blank")["space"]
        alt = c.call("create", space=alt_space, plugin=NAMES[2], values={"sun": 150})["id"]

        def held(r, n):
            return (r["leases"] == n and r["scratch"]["bytes"] == n * REPORT["scratchPerCall"]
                    and r["cache"]["outputBytes"] == other["cache"]["outputBytes"] + n * PAGE
                    and r["entries"][0]["pool"]["activeBytes"] == n * PAGE)

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as threads:
            slow = threads.submit(observe, a, s, ids[0], 3600, True)
            until(c, lambda r: held(r, 1))
            fast = threads.submit(observe, b, alt_space, alt, 600, True)
            both = until(c, lambda r: held(r, 2))
            sample("twoConsumers", both, pid)
            pooled(both, 2, 0)
            assert both["hits"] == 3 and both["creates"] == 1
            warning = c.call("runtime.trim", level="warning", instances="all")
            sample("warningWhileBusy", warning, pid)
            pooled(warning, 2, 0)
            assert warning["trimmed"] == warning["shrunk"] == 0
            different = pixels(fast.result(timeout=10))
            assert different != flip
            REPORT["rgba"]["concurrentMirror"] = sha256(different).hexdigest()
            b.close()
            # One unused page is reclaimable but the shared owner is still borrowed.
            time.sleep(1.1)
            assert not slow.done()
            one = c.call("runtime.resources", instances="all")
            sample("oneLeftBeyondDelay", one, pid)
            pooled(one, 1, 1)
            assert one["shrinks"] == both["shrinks"]
            for level in ({}, {"level":"critical"}):
                hold = c.call("runtime.trim", instances="all", **level)
                sample("busy." + level.get("level", "plain"), hold, pid)
                pooled(hold, 1, 1)
                assert hold["trimmed"] == hold["shrunk"] == 0
            slow_result = slow.result(timeout=10)
            released_at = time.monotonic()
            assert pixels(slow_result) == paper

        last = c.call("runtime.resources", instances="all")
        sample("lastReturned", last, pid)
        pooled(last, 0, 2)
        assert last["scratch"]["allocations"] == last["scratch"]["releases"]
        time.sleep(0.35)
        pooled(c.call("runtime.resources", instances="all"), 0, 2)
        auto = until(c, lambda r: r["shrinks"] > last["shrinks"] and not r["shrinking"])
        REPORT["observedIdleMsAfterReply"] = round(1000 * (time.monotonic() - released_at))
        sample("idleTimer", auto, pid)
        pooled(auto, 0, 0)
        assert auto["shrinkBytes"] - last["shrinkBytes"] == 2 * PAGE
        assert auto["entries"][0]["pool"]["reports"] == last["entries"][0]["pool"]["reports"] + 1

        assert pixels(observe(a, s, ids[0], stats=True)) == paper
        rebuilt = c.call("runtime.resources", instances="all")
        sample("rebuiltInSameInstance", rebuilt, pid)
        pooled(rebuilt, 0, 1)
        assert rebuilt["hits"] == 4 and rebuilt["creates"] == 1
        shrunk = c.call("runtime.trim", level="warning", instances="all")
        sample("warningIdle", shrunk, pid)
        pooled(shrunk, 0, 0)
        assert shrunk["shrunkBytes"] == PAGE and shrunk["shrunk"] == 1
        assert pixels(observe(a, s, ids[1], stats=True)) == flip
        assert pixels(observe(a, alt_space, alt, stats=True)) == different
        c.call("close", space=alt_space)
        for args, n in [({"level":"critical"}, 1), ({}, 2)]:
            r = c.call("runtime.trim", instances="all", **args)
            sample("idle." + args.get("level","plain"), r, pid)
            assert r["trimmed"] == 1 and r["entries"] == []
            assert r["unknownCount"] == r["bytes"] == 0 and r["destroys"] == n
            frame_check(c, s, cold["frame"], paper)
            assert pixels(observe(a, s, ids[0], stats=True)) == paper
            assert c.call("runtime.resources")["creates"] == n + 1
        assert c.call("env.status", space=s)["revision"] == cold["revision"]
        c.call("runtime.trim", level="critical")
        for item in c.call("frame.list", space=s)["frames"]:
            assert c.call("frame.release", space=s, frame=item["frame"])["released"]
        free = c.call("runtime.resources", instances="all")
        sample("afterRelease", free, pid)
        assert free["bytes"] == free["scratch"]["bytes"] == 0
        assert free["cache"]["outputBytes"] == free["cache"]["sharedBytes"] == 0
        return paper


def budget_case(ids, paper, budget):
    with serve(budget) as (c, a, _, s, pid):
        with concurrent.futures.ThreadPoolExecutor(1) as threads:
            pending = threads.submit(observe, a, s, ids[0], 400, True)
            hold = until(c, lambda r: r["scratch"]["knownBytes"] == PAGE and r["cache"]["outputBytes"] == PAGE)
            sample(f"budget{budget}.busy", hold, pid)
            assert hold["entries"] == [] and hold["bytes"] == 0
            assert hold["scratch"]["unknownCount"] == 1 and hold["scratch"]["managedBytes"] > 0
            assert hold["rejected"] == (budget == 0)
            assert hold["allocationDenied"] == hold["failures"] == (budget != 0)
            assert pixels(pending.result(timeout=5)) == paper
        released = c.call("runtime.resources", instances="all")
        sample(f"budget{budget}.returned", released, pid)
        assert released["creates"] == released["scratch"]["bytes"] == released["scratch"]["unknownCount"] == 0
        assert released["scratch"]["releases"] == released["scratch"]["allocations"]


def desktop(root, first, baseline):
    sequence = ["resize:1120x720", f"id:composition/{first}", "id:tab/cut", "id:cut/text",
                "chord:cmd+a", 'type:{"sun":200}', "id:cut/commit", "id:tab/stage", "live:0.25",
                f"snap:{PROOF / 'poster.png'}", "id:tab/tasks", "id:runtime/resources",
                f"targets:{root / 'before.json'}", "id:runtime/instances", "live:0.2",
                f"snap:{PROOF / 'pool.png'}", f"targets:{root / 'details.json'}", "id:runtime/overview",
                "id:runtime/shrink", f"targets:{root / 'shrunk.json'}", "id:runtime/trim",
                f"targets:{root / 'trimmed.json'}"]
    result = subprocess.run([APP / "cutrans", "--studio", "--silent", "--environment", ENVIRONMENT,
                             "--nanoui-script=" + ";".join(sequence),
                             f"--nanoui-snapshot={root / 'end.png'}"],
                             text=True, capture_output=True, timeout=90)
    assert result.returncode == 0, result.stderr
    final = json.loads(result.stdout)
    assert final["id"] == first and final["revision"] == 3 and not final["layoutIssue"]
    gui = REPORT["desktop"] = dict(revision=final["revision"])
    for step in ("before", "details", "shrunk", "trimmed"):
        items = json.loads((root / (step + ".json")).read_bytes())
        gui[step] = {r["id"]: r["value"] or r["label"] for r in items
                     if r["id"].startswith("runtime/") and (r["value"] or r["id"] == "runtime/result")}
        print(step, gui[step])
    assert "池内在用 0B · 空闲 512.0KiB · 可收缩 512.0KiB" in gui["details"]["runtime/instance/0"]
    assert "未知 1 项" in gui["before"]["runtime/sources"]
    assert "外部已知 512.0KiB" in gui["before"]["runtime/sources"]
    assert "未知 1 项" in gui["shrunk"]["runtime/sources"]
    assert "外部已知 0B" in gui["shrunk"]["runtime/sources"]
    assert "未知 0 项" in gui["trimmed"]["runtime/sources"]
    assert "释放 1" in gui["trimmed"]["runtime/counters"]
    with Client(HOST, mode="isolated") as c:
        s = c.call("open", environment=ENVIRONMENT)["space"]
        key = dict(space=s, id=first)
        saved = c.call("read", **key)
        assert saved["value"] == {"sun": 200} and saved["revision"] == 3
        edited = pixels(observe(c, s, first))
        assert edited != baseline
        gui["rgba"] = sha256(edited).hexdigest()
        crop = c.call("observe", **key, request={"width": 256, "height": 256}, delivery={"encoding":"rgba"})
        assert base64.b64decode(crop["rgba"]) == b"".join(
            edited[line+512:line+1536] for line in range(0, PAGE, 2048))
        c.call("write", **key, revision=saved["revision"], values={"sun": 320})
        assert pixels(observe(c, s, first)) == baseline
        c.call("undo", space=s, revision=4)
        assert pixels(observe(c, s, first)) == edited
        c.call("env.flush", space=s)
        gui["savedRevision"] = c.call("env.status", space=s)["savedRevision"]
        assert gui["savedRevision"] == 5
    with Client(HOST, mode="isolated") as c:
        s = c.call("open", environment=ENVIRONMENT)["space"]
        assert pixels(observe(c, s, first)) == edited
        assert c.call("read", space=s, id=first)["value"] == {"sun": 200}


def verify(root):
    REPORT["sources"] = {p.relative_to(HERE).as_posix(): sha256(p.read_bytes()).hexdigest()
                         for p in sorted([*HERE.glob("horizon.*/*.zig"), *HERE.glob("horizon.*/*.json"),
                                          HERE / "print.zig", HERE / "verify.py", HERE / "first-draft.sha256"])}
    ids = install(root, build(root))
    baseline = resources(ids)
    budget_case(ids, baseline, 0)
    budget_case(ids, baseline, PAGE)
    desktop(root, ids[0], baseline)


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("复验依赖断言，请关闭 Python 优化模式")
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as work:
        root = Path(work).resolve()
        os.environ.update(CUTRANS_SCRATCH_DIR=str(root), TMPDIR=str(root), ZIG_LOCAL_CACHE_DIR=str(root / "local"),
                          ZIG_GLOBAL_CACHE_DIR=str(root / "global"))
        os.environ.pop("CUTRANS_PROVIDERS", None)
        os.environ.pop("CUTRANS_INSTANCE_BYTES", None)
        os.chdir(root)
        verify(root)
    (PROOF / "result.json").write_text(json.dumps(REPORT, ensure_ascii=False, indent=2) + "\n")
    print(PROOF / "result.json")
