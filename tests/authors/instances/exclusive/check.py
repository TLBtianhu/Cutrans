"""Exercise the public SDK and signed binaries from one release in a fresh profile."""
from base64 import b64decode
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from hashlib import sha256
from math import isqrt
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from threading import Barrier
from time import monotonic, perf_counter_ns, sleep
import argparse
import json
import os
import subprocess
import sys

SOURCE = Path(__file__).resolve().parent / "lab.ripples"
NAME = SOURCE.name
ENV = "水纹习作"
COST = 2 * 1024 * 1024
DEFAULT = dict(pitch=87, seed=53)
SHAPE = dict(width=37, height=23)
DELIVERY = dict(encoding="rgba")


def digest(data):
    return sha256(data).hexdigest()


def reference(width=37, height=23, phase=0, sources=7, pitch=87, seed=53):
    """Solve at the requested sample positions directly, without table or accumulation state."""
    points = []
    state = seed + 65537 * phase
    for _ in range(sources):
        state = (1664525 * state + 1013904223) % 2**32
        points.append((state >> 23, (state >> 14) % 512))
    data = bytearray()
    for j in range(height):
        y = j * 512 // height
        for i in range(width):
            x = i * 512 // width
            total = 0
            for a, b in points:
                radius = isqrt(16 * ((a - x) ** 2 + (b - y) ** 2))
                offset = (radius * 64 // pitch) % 256
                total += 64 - abs(offset - 128)
            v = max(0, min(255, 128 + total // 2))
            data.extend((max(0, v - 95), v, 250 - v // 2, 255))
    return bytes(data)


def image(c, obj, *, probe="borrow", observer="analyst", **params):
    req = dict(SHAPE, probe=probe, **params)
    start = perf_counter_ns()
    out = c.call("observe", **obj, request=req, stats=True, delivery=DELIVERY, observer=observer)
    ms = (perf_counter_ns() - start) / 1e6
    assert out["stats"]["renders"] == 1, out["stats"]
    pixels = b64decode(out["rgba"], validate=True)
    assert len(pixels) == req["width"] * req["height"] * 4
    if out["frame"] is not None:
        c.call("frame.release", space=obj["space"], frame=out["frame"])
    return pixels, round(ms, 3)


def memory(pid):
    # macOS ps reports the actual resident set in KiB.
    return int(subprocess.check_output(["ps", "-o", "rss=", "-p", str(pid)])) * 1024


def resources(c, op="runtime.resources"):
    r = c.call(op, instances="all")
    assert r["device"]["callbacks"] == r["device"]["starts"] == 0
    assert r["managedBytes"] == r["bytes"] <= r["budgetBytes"], r
    assert r["knownBytes"] == r["estimatedBytes"] == r["unknownCount"] == 0, r
    for row in r["entries"]:
        if row["provider"] == NAME:
            assert row["mode"] == "exclusive" and row["leases"] <= 1
            assert row["bytes"] == row["managedBytes"]
            if row["status"] in ("active", "idle"):
                assert row["bytes"] == COST, row
    return r


def counters(r):
    return {k: r[k] for k in (
        "requests", "creates", "hits", "failures", "rejected", "allocationDenied", "evictions", "destroys",
        "leases", "creating", "active", "idle", "destroying", "bytes", "peakBytes",
        "activeBytes", "idleBytes", "managedBytes", "budgetBytes", "scratch", "trimmed"
    ) if k in r}


@contextmanager
def running(command, **options):
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          text=True, **options) as p:
        try:
            yield p
        finally:
            p.stdin.close()
            p.stdin = None
            try:
                stdout, _ = p.communicate(timeout=30)
            except subprocess.TimeoutExpired:
                p.kill()
                p.communicate()
                raise
            assert p.returncode == 0, (p.returncode, stdout)


def setup(sdk, host, folder):
    from client import install_services
    for var in ("CUTRANS_PROVIDERS", "CUTRANS_RUNTIME", "CUTRANS_INSTANCE_BYTES",
                "CUTRANS_INSTANCE_IDLE_MS"):
        os.environ.pop(var, None)
    os.environ.update(CUTRANS_HOME=str(folder / "home"), TMPDIR=str(folder))
    services = install_services(host, folder / "home", sdk.parent / "Plugins",
                                services=["gui", "mcp", "encode.png"])
    package = folder / (NAME + ".cti")
    subprocess.run([sys.executable, "-B", sdk / "pack.py", SOURCE, package], check=True)
    return package, services


def parallel(c, clients, obj, pid, actors, phase):
    """Three workspaces are budgeted. A fourth concurrent caller must go private."""
    requests = [dict(width=13, height=9, phase=phase + j, sources=4096) for j in range(actors)]
    answers = [reference(**req) for req in requests]
    start = Barrier(actors)

    def run(j):
        start.wait(timeout=10)
        return image(clients[j], obj, observer=f"reader-{j}", **requests[j])

    prev = resources(c)
    wanted = min(actors, 3)
    temporary = COST * (actors - wanted)
    active = trimmed = rss = None
    with ThreadPoolExecutor(actors) as pool:
        jobs = [pool.submit(run, j) for j in range(actors)]
        while not all(job.done() for job in jobs):
            now = resources(c)
            if (now["active"] == wanted and now["requests"] == prev["requests"] + actors
                    and now["scratch"]["bytes"] == temporary):
                active = now
                trimmed = resources(c, "runtime.trim")
                rss = memory(pid)
                break
            sleep(.001)
        results = [job.result() for job in jobs]

    assert active and trimmed, counters(resources(c))
    assert active["leases"] == active["active"] == wanted
    assert active["activeBytes"] == COST * wanted
    assert active["scratch"]["bytes"] == temporary
    assert trimmed["trimmed"] == active["idle"] == 3 - wanted
    assert trimmed["active"] == wanted and trimmed["idle"] == 0
    assert [item[0] for item in results] == answers
    assert len(set(answers)) == actors
    end = resources(c)
    assert end["idle"] == wanted and end["leases"] == end["active"] == 0
    assert end["idleBytes"] == COST * wanted and end["scratch"]["bytes"] == 0
    # Each individual hint fits the budget. While all three leases are live,
    # the fourth allocation fails inside the constructor, after preflight.
    assert end["rejected"] == prev["rejected"]
    assert end["failures"] == prev["failures"] + actors - wanted
    assert end["allocationDenied"] == prev["allocationDenied"] + actors - wanted
    return dict(actors=actors, active=counters(active), trim=counters(trimmed),
                idle=counters(end), rssDuringBytes=rss, shots=[
                    dict(**req, sha256=digest(answer), ms=ms)
                    for req, (answer, ms) in zip(requests, results)])


def exercise(c, clients, obj, pid):
    from client import ToolError

    initial = c.call("read", **obj)
    assert initial["value"] == DEFAULT
    before = resources(c)
    assert before["entries"] == [] and before["requests"] == 0
    assert before["budgetBytes"] == 3 * COST
    rss = dict(initial=memory(pid))
    expected = reference()
    cold, cold_ms = image(c, obj)
    assert cold == expected
    first = resources(c)
    assert first["creates"] == first["idle"] == 1 and first["idleBytes"] == COST
    rss["firstIdle"] = memory(pid)

    # Interleave the two paths and deliberately change the input, including A-B-A.
    samples = dict(private=[], borrow=[])
    sequence = [0, 241, 0, 11, 65535, 44, 127, 0]
    distinct = set()
    for i, phase in enumerate(sequence):
        answer = reference(phase=phase)
        distinct.add(digest(answer))
        for probe in (["private", "borrow"] if i % 2 else ["borrow", "private"]):
            got, ms = image(c, obj, phase=phase, probe=probe)
            assert got == answer
            samples[probe].append(ms)
    assert len(distinct) == len(set(sequence))
    reused = resources(c)
    assert reused["requests"] == 1 + len(sequence) and reused["hits"] == len(sequence)
    freed = resources(c, "runtime.trim")
    assert freed["trimmed"] == 1 and freed["bytes"] == 0
    try:
        image(c, obj, probe="fail")
    except ToolError as exc:
        assert exc.payload["err"] == "PluginFailed" and "涟漪工作区构造失败" in str(exc), exc
    else:
        raise AssertionError("构造失败被私有计算掩盖")
    failed = resources(c)
    assert failed["failures"] == 1 and failed["bytes"] == failed["leases"] == 0
    assert failed["allocationDenied"] == 0 and failed["scratch"]["allocations"] == freed["scratch"]["allocations"]
    assert failed["scratch"]["peakBytes"] == COST and failed["scratch"]["bytes"] == 0
    rebuilt, rebuilt_ms = image(c, obj)
    recovered = resources(c)
    assert rebuilt == expected and recovered["creates"] == 2

    full = parallel(c, clients, obj, pid, 4, 80)
    partial = parallel(c, clients, obj, pid, 2, 410)
    assert partial["active"]["hits"] == full["idle"]["hits"] + 2
    assert c.call("read", **obj) == initial
    rss["afterParallel"] = memory(pid)

    # A new wave period changes the table key. Cycle beyond the three-slot budget.
    rotation = []
    # All four keys must be new. Which existing pitch the runtime evicts
    # is a policy decision, so returning to 87 could legitimately hit.
    for pitch in (17, 19, 41, 59):
        current = c.call("read", **obj)
        values = dict(DEFAULT, pitch=pitch)
        c.call("write", **obj, revision=current["revision"], values=values)
        assert image(c, obj)[0] == reference(**values)
        sample = counters(resources(c))
        assert sample["idleBytes"] == sample["budgetBytes"] and sample["idle"] == 3
        assert sample["creates"] == partial["idle"]["creates"] + len(rotation) + 1
        assert sample["evictions"] == partial["idle"]["evictions"] + len(rotation)
        rotation.append(dict(pitch=pitch, **sample))
    evicted = resources(c)
    assert evicted["evictions"] >= 3 and evicted["idle"] == 3, rotation
    last = resources(c, "runtime.trim")
    assert last["trimmed"] == 3 and last["bytes"] == 0
    assert last["creates"] == last["destroys"]
    assert last["scratch"]["allocations"] == last["scratch"]["releases"] == len(sequence) + 1
    assert last["scratch"]["bytes"] == last["scratch"]["leaks"] == 0
    rss["afterTrim"] = memory(pid)
    assert image(c, obj)[0] == reference(**values)
    saved = c.call("env.flush", space=obj["space"])
    assert saved["pending"] is False and saved["error"] is None
    assert saved["revision"] == saved["savedRevision"] == 5
    return dict(ok=True, revision=saved["revision"], shape=SHAPE, sha256=digest(expected),
                before=counters(before), cold=counters(first), warm=counters(reused),
                failed=counters(failed), recovered=counters(recovered), rssBytes=rss,
                pressure=full, partial=partial, rotation=rotation, eviction=counters(evicted), trim=counters(last),
                observeMs=dict(cold=cold_ms, phases=sequence, raw=samples, rebuilt=rebuilt_ms,
                               median={k: round(median(v), 3) for k, v in samples.items()}))


def headless(host, package):
    from client import Client
    os.environ["CUTRANS_INSTANCE_BYTES"] = str(3 * COST)
    with running([host, "serve"]) as p, ExitStack() as stack:
        p.stdin.write('{"op":"service.list","args":{}}\n')
        p.stdin.flush()
        assert json.loads(p.stdout.readline())["services"]
        c, *clients = [stack.enter_context(Client(host, mode="attach")) for _ in range(5)]
        assert c.call("install", path=str(package))["name"] == NAME
        c.call("env.create", environment=ENV)
        s = c.call("open", environment=ENV)["space"]
        i = c.call("create", space=s, plugin=NAME)["id"]
        return i, exercise(c, clients, dict(space=s, id=i), p.pid)


def capture(c, obj, folder, revision):
    deadline = monotonic() + 2
    while monotonic() < deadline:
        frames = c.call("frame.list", space=obj["space"])["frames"]
        found = [r for r in frames if r["desktop"] and r.get("surface") == "image/stage"
                 and r["id"] == obj["id"] and r["revision"] == revision]
        if found:
            break
        sleep(.01)
    else:
        raise AssertionError(frames)
    frame, = found
    path = folder / "desktop.rgba"
    baseline = folder / "private.rgba"
    c.call("frame.get", space=obj["space"], frame=frame["frame"],
           delivery=dict(encoding="file", path=str(path)))
    c.call("observe", **obj, request=dict(frame["request"], probe="private"), stats=True,
           delivery=dict(encoding="file", path=str(baseline)))
    rgba = path.read_bytes()
    assert len(rgba) == 4 * frame["sourceWidth"] * frame["sourceHeight"]
    assert rgba == baseline.read_bytes() and len(set(rgba)) > 128
    return dict(sha256=digest(rgba), revision=revision, observer=frame["observer"],
                surface=frame["surface"], request=frame["request"])


def desk(host, desktop, i, folder, proof):
    from client import Client
    ready = folder / "ready.json"
    pre = folder / "pre.json"
    post = folder / "post.json"
    details = folder / "details.json"
    memory_tab = folder / "memory.json"
    script = ";".join([
        f"id:composition/{i}", "id:tab/cut", "id:cut/text", "chord:cmd+a",
        'type:{"pitch":87,"seed":63}', "id:cut/commit", "id:tab/stage", "live:0.35",
        f"targets:{ready}", "live:3.0", f"snap:{proof / 'stage.png'}",
        "id:tab/tasks", "id:runtime/resources", "live:0.3", f"targets:{pre}",
        "id:runtime/instances", "live:0.2", f"targets:{details}", f"snap:{proof / 'instances.png'}",
        "id:runtime/memory", "live:0.2", f"targets:{memory_tab}", f"snap:{proof / 'memory.png'}",
        "id:runtime/overview", "id:runtime/trim", "live:0.3", f"targets:{post}",
    ])
    cmd = [desktop, "--studio", "--silent", "--environment", ENV,
           f"--nanoui-snapshot={proof / 'trim.png'}", f"--nanoui-script={script}"]
    with running(cmd) as p:
        deadline = monotonic() + 20
        while not ready.exists() and p.poll() is None and monotonic() < deadline:
            sleep(.01)
        assert ready.exists(), "桌面未在 20 秒内进入舞台"
        with Client(host, mode="attach") as c:
            row, = c.call("env.list")["spaces"]
            assert row["environment"] == ENV
            s = row["space"]
            obj = dict(space=s, id=i)
            at_gui = c.call("read", **obj)
            assert at_gui["value"] == dict(DEFAULT, seed=63) and at_gui["revision"] == 6
            first = resources(c)
            c.call("frame.watch", space=s, enabled=True)
            c.call("write", **obj, revision=6, values=dict(DEFAULT, seed=63, pitch=99))
            assert image(c, obj)[0] == reference(seed=63, pitch=99)
            c.call("undo", space=s, revision=7)
            saved = c.call("env.flush", space=s)
            assert saved["savedRevision"] == 8 and saved["pending"] is False and saved["error"] is None
            after = capture(c, obj, folder, 8)
            c.call("frame.watch", space=s, enabled=False)
            idle = resources(c)
            assert idle["idle"] >= 2 and idle["leases"] == 0
        p.wait(timeout=20)
        output = json.loads(p.stdout.readline())
        assert output["revision"] == 8 and output["callbacks"] == 0 and not output["layoutIssue"]

    def task_tab(path):
        return {t["id"]: t["value"] or t["label"] for t in json.loads(path.read_bytes())
                if t["id"].startswith("runtime/")}

    before, cleared = task_tab(pre), task_tab(post)
    instances, temporary = task_tab(details), task_tab(memory_tab)
    assert f"闲置 {idle['idle']}" in before["runtime/summary"]
    assert f"实例 {idle['idle'] * 2}.0MiB" in before["runtime/usage"]
    rows = [v for k, v in instances.items() if k.startswith("runtime/instance/")]
    assert len(rows) == idle["idle"]
    for row in rows:
        assert "闲置 · 独占" in row and "0 份借用" in row and "分配器 2.0MiB" in row
    assert idle["scratch"]["bytes"] == 0 and idle["scratch"]["peakBytes"] == COST
    assert "当前 0B" in temporary["runtime/scratch"] and "峰值 2.0MiB" in temporary["runtime/scratch"]
    assert "当前 0B" in temporary["runtime/detached"]
    assert f"释放了 {idle['idle']} 个实例" in cleared["runtime/result"]
    assert "闲置 0" in cleared["runtime/summary"] and "实例 0B" in cleared["runtime/usage"]
    return dict(ok=True, cut=at_gui["value"], desktopFrame=after, first=counters(first),
                afterUndo=counters(idle), beforeTrim=before, afterTrim=cleared,
                instances=instances, memory=temporary,
                screenshots=["stage.png", "instances.png", "memory.png", "trim.png"])


def disabled(host, i):
    from client import Client
    os.environ["CUTRANS_INSTANCE_BYTES"] = "0"
    with Client(host, mode="isolated") as c:
        s = c.call("open", environment=ENV)["space"]
        obj = dict(space=s, id=i)
        saved = c.call("read", **obj)
        assert saved["revision"] == 8 and saved["value"] == dict(DEFAULT, seed=63)
        pixels, ms = image(c, obj)
        assert pixels == reference(seed=63)
        no_budget = resources(c)
        assert no_budget["budgetBytes"] == no_budget["peakBytes"] == no_budget["bytes"] == no_budget["creates"] == 0
        assert no_budget["requests"] == no_budget["rejected"] == 1
        assert no_budget["scratch"]["peakBytes"] == COST and no_budget["scratch"]["bytes"] == 0
        assert no_budget["scratch"]["allocations"] == no_budget["scratch"]["releases"] == 1
        assert no_budget["scratch"]["leaks"] == 0
        return dict(revision=saved["revision"], ms=ms, sha256=digest(pixels), **counters(no_budget))


def main():
    if not __debug__:
        raise RuntimeError("验收需启用 Python 断言")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", required=True, type=Path)
    args = parser.parse_args()
    d = args.release.resolve()
    sdk = d / "SDK"
    sys.path.insert(0, str(sdk))
    desktop = d / "Cutrans 0.49.app/Contents/MacOS/cutrans"
    host = desktop.with_name("cutrans-headless")
    proof = Path(os.environ["CUTRANS_PROOF_DIR"]) / "exclusive"
    proof.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as root:
        folder = Path(root)
        package, services = setup(sdk, host, folder)
        i, results = headless(host, package)
        gui = desk(host, desktop, i, folder, proof)
        reopened = disabled(host, i)
        report = dict(ok=True, desktop=digest(desktop.read_bytes()), host=digest(host.read_bytes()),
                      services=services, package=digest(package.read_bytes()), gui=gui, mcp=results,
                      disabled=reopened, unitBytes=COST, timing="MCP observe 从发起到解析完 JSON，启用 stats，交付 RGBA，未计 Base64 解码",
                      checks=["独立整数算法逐像素比对小图", "私有计算与桌面实际显示帧逐字节比对",
                              "三个实例同时在用时清理，再复用其中两个并清理闲置的第三个",
                              "零预算改走私有计算，构造失败须报错，随后同键恢复"],
                      limits=["只测本机 macOS CPU、离屏桌面，未测 GPU 和音频",
                              "RSS 是进程常驻集采样，未单独测分配器或驱动占用",
                              "最多四路并发，未测后台长闲置计时和异常退出"])
    path = proof / "report.json"
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(path, results["observeMs"]["median"], gui["desktopFrame"], reopened["revision"])


if __name__ == "__main__":
    main()
