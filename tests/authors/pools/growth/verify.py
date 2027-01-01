"""Verify the four-channel plugin with a frozen, public Cutrans release."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import lru_cache
from itertools import accumulate
from statistics import median
from time import monotonic, sleep
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

SRC = Path(__file__).resolve().parent / "grain.growth"
parser = argparse.ArgumentParser()
parser.add_argument("--release", type=Path, required=True)
root = parser.parse_args().release.resolve()
sdk = root / "SDK"
desktop = root / "Cutrans 0.49.app/Contents/MacOS/cutrans"
host = desktop.with_name("cutrans-headless")
sys.path.insert(0, str(sdk))
from client import Client, ToolError, install_services


PROOF = Path(os.environ["CUTRANS_PROOF_DIR"])
MIB = 1 << 20
NORMAL = 96 * MIB
SMALL = (65536, 9)
LARGE = (MIB, 513)
LONG = (4 * MIB, 8192)
ENVIRONMENT = "Grain"
DEFAULT_SEED = 17
EDITED_SEED = 34


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


@lru_cache(None)
def reference(count, span, seed):
    # Independent calculation over the 2048-position period using prefix sums.
    total = maximum = 0
    cycles, rest = divmod(count, 2048)
    for lane in range(4):
        data = [(i * (17 + 2 * lane) + ((i // 8) ^ seed) * 13 + seed * 31 + lane * 7) % 256
                for i in range(2048)]
        prefix = list(accumulate(data * (2 + span // 2048), initial=0))
        amplitudes = [abs((prefix[i + span] - prefix[i]) // span - 128)
                      for i in range(min(count, 2048))]
        maximum = max(maximum, max(amplitudes))
        total += sum(v * v * (cycles + (i < rest)) for i, v in enumerate(amplitudes))
    return dict(energy=total, peak=maximum)


def capacity(pair):
    return 80 + 4 * (sum(pair) - 1)  # 16-byte Allocator + 4 pointer/length pairs


def observe(c, target, pair, *, seed=DEFAULT_SEED, **kw):
    count, span = pair
    query = dict(count=count, span=span)
    begin = monotonic()
    result = c.call("observe", **target, request=query, stats=not kw, **kw)
    elapsed = round((monotonic() - begin) * 1000, 3)
    assert result["value"] == reference(count, span, seed), result
    if kw:
        return dict(ms=elapsed, request=query, value=result["value"])
    sample, = result["stats"]["samples"]
    assert sample["id"] == target["id"] and not sample["memoHit"] and sample["request"] == query
    return dict(request=query, value=result["value"], ms=elapsed, revision=result["revision"],
                renders=result["stats"]["renders"])


def rss(pid):
    return int(subprocess.check_output(["ps", "-o", "rss=", "-p", str(pid)])) * 1024


def state(c, trim=False, **args):
    r = c.call("runtime.trim" if trim else "runtime.resources", **args)
    return {k: v for k, v in r.items() if k not in ("device", "deviceTrimRequested")}


def idle(c, nbytes, count=1):
    r = state(c, instances="all")
    assert r["active"] == r["leases"] == r["creating"] == r["destroying"] == 0, r
    assert r["managedBytes"] == r["bytes"] == r["idleBytes"] == nbytes, r
    assert r["idle"] == len(r["entries"]) == count, r
    assert all(e["provider"] == "grain.growth" and e["mode"] == "exclusive" and
               e["status"] == "idle" and e["bytes"] == e["managedBytes"] for e in r["entries"])
    assert not r["knownBytes"] and not r["estimatedBytes"] and not r["unknownCount"]
    assert r["scratch"]["bytes"] == r["detached"]["bytes"] == r["scratch"]["leaks"] == 0, r
    assert r["scratch"]["allocations"] == r["scratch"]["releases"], r
    return r


@contextmanager
def server(home, budget, record):
    env = dict(os.environ, CUTRANS_HOME=str(home), CUTRANS_INSTANCE_BYTES=str(budget))
    with subprocess.Popen([host, "serve"], text=True, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, env=env) as owner:
        try:
            owner.stdin.write('{"op":"service.list","args":{}}\n')
            owner.stdin.flush()
            assert "services" in json.loads(owner.stdout.readline())
            with Client(host, home=home, mode="attach") as c:
                assert state(c)["budgetBytes"] == budget
                space = c.call("open", environment=ENVIRONMENT)["space"]
                yield c, space, owner
        finally:
            begin = record.pop("shutdownStart", monotonic())
            owner.stdin.close()
            try:
                record["exitCode"] = owner.wait(timeout=20)
            except subprocess.TimeoutExpired:
                owner.kill()
                raise
            record["exitMs"] = round((monotonic() - begin) * 1000, 3)
            assert record["exitCode"] == 0


def until(c, condition, timeout=8, **args):
    end = monotonic() + timeout
    while monotonic() < end:
        r = state(c, **args)
        if condition(r):
            return r
        sleep(0.001)
    raise AssertionError(r)


def simultaneous(home, c, pid, target):
    results = {}
    a, b = (2 * MIB, 3073), LONG
    with Client(host, home=home, mode="attach") as first, \
            Client(host, home=home, mode="attach") as second, ThreadPoolExecutor(2) as executor:
        # Both worker groups use an independent exclusive instance of the same key.
        results["rssBefore"] = rss(pid)
        one = executor.submit(observe, first, target, a)
        two = executor.submit(observe, second, target, b)
        results["during"] = until(c, lambda r: r["leases"] == 2 and r["scratch"]["bytes"] == 4 * (a[0] + b[0]))
        r = results["trimDuring"] = state(c, trim=True)
        assert not r["trimmed"] and r["leases"] == 2 and r["activeBytes"] == capacity(a) + capacity(b), r
        results["rssDuring"] = rss(pid)
        results["shorter"] = one.result()
        r = results["afterFirst"] = state(c)
        assert r["leases"] == r["idle"] == 1 and r["idleBytes"] == capacity(a), r
        results["longer"] = two.result()
        results["returned"] = idle(c, capacity(a) + capacity(b), 2)
        r = results["trimAfter"] = state(c, trim=True)
        assert r["trimmed"] == 2
        idle(c, 0, 0)
    return results


def cancel(home, c, target, seed):
    latest = dict(observer="growth", viewId="main", demand="latest")
    results = {"prefix": observe(c, target, SMALL, seed=seed)}
    results["initial"] = idle(c, capacity(SMALL))
    with Client(host, home=home, mode="attach") as first, ThreadPoolExecutor(1) as executor:
        future = executor.submit(observe, first, target, LONG, seed=seed, **latest)
        results["running"] = until(c, lambda r: r["leases"] >= 1 and r["scratch"]["bytes"] >= 4 * LONG[0])
        start = monotonic()
        results["replacement"] = observe(c, target, (1023, 13), seed=seed, **latest)
        try:
            future.result()
        except ToolError as exc:
            results["interrupted"] = exc.payload
            results["bothRepliesMs"] = round((monotonic() - start) * 1000, 3)
            assert exc.payload["err"] == "Superseded" and "frame" not in exc.payload, exc
        else:
            raise AssertionError(("retired observation completed", future.result()))
        r = results["settled"] = until(c, lambda v: not v["leases"] and not v["scratch"]["bytes"],
                                         instances="all")
        results["reclaimMs"] = round((monotonic() - start) * 1000, 3)
        sizes = sorted(e["bytes"] for e in r["entries"])
        assert sizes in ([capacity(SMALL)], [capacity((1023, 13)), capacity(SMALL)]), r
        assert r["scratch"]["leaks"] == 0, r
        assert r["scratch"]["allocations"] == r["scratch"]["releases"]
        results["trimmed"] = state(c, trim=True)["trimmed"]
        idle(c, 0, 0)
    return results


def window(work, home, identifier, report):
    gui = report["gui"]
    steps = [
        f"id:composition/{identifier}", "id:tab/cut", "id:cut/text", "chord:cmd+a",
        "type:" + json.dumps({"seed": EDITED_SEED}), "id:cut/commit",
        "id:tab/stage", "live:0.3", "id:tab/tasks", "id:runtime/resources", "id:runtime/trim",
        f"targets:{work}/ready.json", "live:3",
        f"targets:{work}/summary.json", "id:runtime/instances", "live:0.2",
        f"targets:{work}/instances.json", f"snap:{work}/instances.png",
        "id:runtime/memory", "live:0.2", f"targets:{work}/memory.json", "id:runtime/overview",
        "id:runtime/trim", "live:0.2", f"targets:{work}/after.json"
    ]
    command = [desktop, "--studio", "--environment", ENVIRONMENT, "--silent",
               f"--nanoui-snapshot={work}/after.png", "--nanoui-script=" + ";".join(steps)]
    env = dict(os.environ, CUTRANS_HOME=str(home), CUTRANS_INSTANCE_BYTES=str(NORMAL))
    with subprocess.Popen(command, text=True, stdout=subprocess.PIPE, env=env) as process:
        try:
            end = monotonic() + 30
            while not (work / "ready.json").exists():
                assert process.poll() is None and monotonic() < end
                sleep(0.01)
            with Client(host, home=home, mode="attach") as c:
                space, = c.call("env.list")["spaces"]
                assert space["environment"] == ENVIRONMENT
                target = dict(space=space["space"], id=identifier)
                gui["read"] = c.call("read", **target)
                assert gui["read"]["value"]["seed"] == EDITED_SEED
                report["mcp"]["cancellation"] = cancel(home, c, target, EDITED_SEED)
                print("desktopLatest", report["mcp"]["cancellation"]["reclaimMs"], flush=True)
                gui["observe"] = observe(c, target, LARGE, seed=EDITED_SEED)
                gui["before"] = idle(c, capacity(LARGE))
                gui["saved"] = c.call("env.flush", space=space["space"])
                assert gui["saved"]["savedRevision"] == gui["read"]["revision"]
        finally:
            output, _ = process.communicate(timeout=30)
    gui["exitCode"] = process.returncode
    assert not process.returncode, output[:500]
    summary = json.loads(output)
    gui["window"] = {k: summary[k] for k in ("id", "revision", "layoutIssue", "route", "services", "windows")}
    assert summary["id"] == identifier and summary["route"] == "tasks" and not summary["layoutIssue"]
    assert summary["revision"] == gui["read"]["revision"]
    for prefix in ("summary", "instances", "memory", "after"):
        rows = json.loads((work / (prefix + ".json")).read_text())
        gui[prefix] = {r["id"]: (r["label"], r["value"]) for r in rows if r["scope"] == "runtime"}
    label, value = gui["instances"]["runtime/instance/0"]
    instance, = gui["before"]["entries"]
    assert instance["digest"] in label and instance["kind"] in label and instance["provider"] in label
    assert "分配器 4.0MiB" in value and "闲置 1 4.0MiB" in gui["summary"]["runtime/summary"][1]
    assert "当前 0B" in gui["memory"]["runtime/scratch"][1]
    assert "释放了 1 个实例" in gui["after"]["runtime/result"][0]
    assert "闲置 0 0B" in gui["after"]["runtime/summary"][1]
    for picture in ("instances.png", "after.png"):
        assert (work / picture).read_bytes().startswith(b"\x89PNG")
        shutil.copyfile(work / picture, PROOF / picture)
        gui[picture] = digest(work / picture)


def main(work):
    package = work / "grain.growth.cti"
    subprocess.run([sys.executable, "-B", sdk / "pack.py", SRC, package], check=True)
    home = work / "user"
    services = install_services(host, home, root / "Plugins", services=["mcp", "gui"])
    report = dict(ok=False, desktop=digest(desktop), host=digest(host), package=digest(package),
                  sdkApi=digest(sdk / "api" / "Cutrans.zig"), source=digest(SRC / "plugin.zig"),
                  services=services, mcp={}, gui={})
    mcp = report["mcp"]
    with Client(host, home=home, mode="isolated") as c:
        mcp["server"] = c.server["serverInfo"]
        manifest = c.call("install", path=str(package))
        assert manifest["name"] == SRC.name
        c.call("env.create", environment=ENVIRONMENT)
        space = c.call("open", environment=ENVIRONMENT)["space"]
        created = c.call("create", space=space, plugin=SRC.name)
        identifier = created["id"]
        mcp["saved"] = c.call("env.flush", space=space)
        assert mcp["saved"]["savedRevision"] == created["revision"]
    normal = mcp["normal"] = {}
    with server(home, NORMAL, normal) as (c, space, owner):
        target = dict(space=space, id=identifier)
        normal["cold"] = observe(c, target, SMALL)
        normal["initial"] = idle(c, capacity(SMALL))
        normal["growth"] = observe(c, target, LARGE)
        r = normal["grown"] = idle(c, capacity(LARGE))
        assert r["hits"] == 1 and r["peakBytes"] == capacity(SMALL) + capacity(LARGE) - 80
        normal["warm"] = [observe(c, target, LARGE)["ms"] for _ in range(5)]
        normal["warmMedianMs"] = median(normal["warm"])
        normal["prefix"] = observe(c, target, SMALL)
        assert idle(c, capacity(LARGE))["hits"] == 7
        assert state(c, trim=True)["trimmed"] == 1
        idle(c, 0, 0)
        normal["rebuilt"] = observe(c, target, LARGE)
        assert idle(c, capacity(LARGE))["creates"] == 2
        state(c, trim=True)
        print("normal", normal["cold"], normal["growth"], normal["warm"], flush=True)
        mcp["concurrent"] = simultaneous(home, c, owner.pid, target)
        print("concurrent", mcp["concurrent"]["shorter"], mcp["concurrent"]["longer"], flush=True)
        mcp["headlessLatest"] = cancel(home, c, target, DEFAULT_SEED)
        print("headlessLatest", mcp["headlessLatest"]["reclaimMs"], flush=True)
        normal["beforeExit"] = observe(c, target, SMALL)
        idle(c, capacity(SMALL))

    partial = mcp["partial"] = {}
    budget = capacity(SMALL) + 2 * (sum(LARGE) - 1)
    with server(home, budget, partial) as (c, space, _):
        target = dict(space=space, id=identifier)
        partial["small"] = observe(c, target, SMALL)
        before = partial["before"] = idle(c, capacity(SMALL))
        partial["fallback"] = observe(c, target, LARGE)
        r = partial["rolledBack"] = idle(c, capacity(SMALL))
        assert r["peakBytes"] == budget and r["hits"] == 1, r
        assert r["scratch"]["allocations"] - before["scratch"]["allocations"] == 6, r
        partial["original"] = observe(c, target, SMALL)
        assert idle(c, capacity(SMALL))["hits"] == 2
        print("partial", partial["fallback"], flush=True)

    disabled = mcp["zero"] = {}
    with server(home, 0, disabled) as (c, space, _):
        target = dict(space=space, id=identifier)
        disabled["direct"] = observe(c, target, LARGE)
        r = disabled["state"] = idle(c, 0, 0)
        assert r["scratch"]["allocations"] == 8 and r["creates"] == 0
        disabled["warm"] = [observe(c, target, LARGE)["ms"] for _ in range(5)]
        disabled["warmMedianMs"] = median(disabled["warm"])
        assert idle(c, 0, 0)["scratch"]["allocations"] == 48
        print("zero", disabled["direct"], disabled["warm"], flush=True)

    # Request shutdown only after seeing all four live output rows.
    shutdown = mcp["shutdown"] = {}
    with server(home, NORMAL, shutdown) as (c, space, owner):
        target = dict(space=space, id=identifier)
        with Client(host, home=home, mode="attach") as worker, ThreadPoolExecutor(1) as executor:
            future = executor.submit(observe, worker, target, LONG)
            shutdown["during"] = until(c, lambda r: r["leases"] == 1 and r["scratch"]["bytes"] == 4 * LONG[0])
            shutdown["shutdownStart"] = monotonic()
            owner.stdin.close()
            try:
                shutdown["result"] = future.result(timeout=5)
            except (ConnectionError, ToolError) as exc:
                shutdown["disconnected"] = str(exc)
    print("shutdown", shutdown["exitCode"], shutdown["exitMs"], shutdown.get("disconnected"), flush=True)


    window(work, home, identifier, report)
    with Client(host, home=home, mode="isolated") as c:
        space = c.call("open", environment=ENVIRONMENT)["space"]
        target = dict(space=space, id=identifier)
        mcp["reopened"] = c.call("read", **target)
        assert mcp["reopened"] == report["gui"]["read"]
        mcp["afterDesktop"] = observe(c, target, LARGE, seed=EDITED_SEED)
        assert mcp["afterDesktop"]["value"] == report["gui"]["observe"]["value"]
        idle(c, capacity(LARGE))
    report["ok"] = True
    (PROOF / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print("OK", PROOF / "report.json")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as temp:
        main(Path(temp))
