"""Exercise two independently packaged consumers of a compiled MLX provider."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

ROOT = Path(__file__).resolve().parent
RELEASE = Path(sys.argv[1]).resolve()
SDK = RELEASE / "SDK"
sys.path.insert(0, str(SDK))
from client import Client, ToolError, install_services

BIN = RELEASE / "Cutrans 0.49.app/Contents/MacOS"
HEAD = BIN / "cutrans-headless"
LIB = RELEASE / "Plugins/ct.mlx.cti"
PACKAGE, = (RELEASE / "Packages/ct.mlx").glob("*")
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"])
NAMES = ("lab.rms", "lab.phase")


def install(work, home):
    sources = [ROOT / "mlx.zig", *sorted(ROOT.glob("lab.*/*"))]
    report["sources"] = {str(p.relative_to(ROOT)): sha256(p.read_bytes()).hexdigest() for p in sources}
    files = []
    for name in NAMES:
        package = work / (name + ".cti")
        subprocess.run([sys.executable, "-B", SDK / "pack.py", ROOT / name, package,
                        "--lib", LIB], check=True, cwd=work, stdout=subprocess.DEVNULL)
        files.append(package)
    install_services(HEAD, home, RELEASE / "Plugins", services={"mcp", "gui", "canvas", "schema"})
    with Client(HEAD, home=home, mode="isolated") as c:
        for path in [PACKAGE, *files]:
            c.call("install", path=str(path))
        for name in NAMES:
            c.call("env.create", environment=name)
            space = c.call("open", environment=name)["space"]
            row = c.call("create", space=space, plugin=name)
            assert row == {"id": 1, "revision": 1}, row
            c.call("env.flush", space=space)
            c.call("close", space=space)
    report["library"] = sha256(LIB.read_bytes()).hexdigest()
    report["packages"] = {p.name: sha256(p.read_bytes()).hexdigest() for p in files}


report = {}


def snapshot(c, tag, trim=None):
    r = (c.call("runtime.resources", instances="all") if trim is None else
         c.call("runtime.trim", instances="all", **({"level": trim} if trim else {})))
    row = {k: r[k] for k in ("budgetBytes", "entries", "leases", "creates", "hits", "requests",
                              "destroys", "rejected", "scratch", "pressure", "shrunk", "trimmed",
                              "cache", "detached", "shrunkBytes") if k in r}
    report[tag] = row
    print(tag, {k: row[k] for k in ("creates", "hits", "leases", "shrunk", "trimmed") if k in row})
    return row


def level(c, space, expected, **request):
    start = time.perf_counter()
    result = c.call("observe", space=space, id=1, request=request, stats=True)
    ms = (time.perf_counter() - start) * 1000
    assert result["stats"]["renders"] == 1 and math.isclose(
        result["value"]["level"], expected, abs_tol=1e-6), result
    return round(ms, 3)


def probe(c, space, tag):
    try:
        c.call("observe", space=space, id=1, request={"probe": True})
    except ToolError as e:
        assert e.payload["err"] == "PluginFailed", e.payload
        row = re.search(r"mlx bytes (\d+) (\d+) -> (\d+) (\d+)", str(e))
        assert row, str(e)
        usage = dict(zip(("beforeActive", "beforeCache", "afterActive", "afterCache"), map(int, row.groups())))
        report[tag] = usage
        print(tag, usage)
        assert c.call("runtime.resources")["leases"] == 0
        return usage
    raise AssertionError("Expected a diagnostic failure")


def run_shared(home):
    with Client(HEAD, home=home, mode="isolated") as c:
        a, b = (c.call("open", environment=name)["space"] for name in NAMES)
        rms = math.sqrt(5 / 16)
        times = {"coldRms": level(c, a, rms), "coldPhase": level(c, b, 0.5)}
        samples = [(level(c, a, rms), level(c, b, 0.5)) for _ in range(9)]
        times["warmRms"], times["warmPhase"] = map(median, zip(*samples))
        report["interleavedMs"] = samples
        report["ms"] = times
        r = snapshot(c, "both")
        assert r["creates"] == 1 and r["hits"] == 19, r
        pool, = r["entries"]
        assert (pool["provider"], pool["kind"], pool["mode"]) == ("ct.mlx", "allocator/1", "shared")
        level(c, a, rms, pairs=524288)
        before = probe(c, b, "nativeBeforeClose")
        c.call("close", space=a)
        level(c, b, 0.5)
        after = probe(c, b, "nativeAfterClose")
        assert after["beforeCache"] >= before["beforeCache"] > 0
        assert snapshot(c, "afterClose")["creates"] == 1
        assert snapshot(c, "warningIdle", "warning")["shrunk"] == 1
        assert probe(c, b, "nativeAfterWarning")["beforeCache"] == 0
        for key, mode in (("plain", ""), ("critical", "critical")):
            assert snapshot(c, key, mode)["trimmed"] == 1
            times[key + "Rebuild"] = level(c, b, 0.5)
            rebuilt = snapshot(c, key + "Rebuilt")
            assert rebuilt["leases"] == rebuilt["scratch"]["bytes"] == rebuilt["scratch"]["leaks"] == 0
        c.call("close", space=b)


def simultaneous(home):
    env = dict(os.environ, CUTRANS_HOME=str(home))
    with subprocess.Popen([HEAD, "serve"], env=env, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, text=True) as p:
        p.stdin.write('{"op":"service.list","args":{}}\n')
        p.stdin.flush()
        assert "services" in json.loads(p.stdout.readline())
        with Client(HEAD, home=home, mode="attach") as c, Client(HEAD, home=home, mode="attach") as d:
            a = c.call("open", environment=NAMES[0])["space"]
            b = c.call("open", environment=NAMES[1])["space"]
            shared = dict(space=a, observer="test", viewId="first")
            c.call("view.create", id=1, **shared)
            d.call("view.attach", **shared)

            def slow():
                try:
                    d.call("observe", id=1, demand="latest", request=dict(passes=4096), **shared)
                except ToolError as e:
                    return e.payload["err"]

            with Client(HEAD, home=home, mode="attach") as other, ThreadPoolExecutor(2) as pool:
                future = pool.submit(slow)
                until = time.monotonic() + 5
                while not c.call("runtime.resources")["leases"]:
                    assert not future.done() and time.monotonic() < until, future
                warning = snapshot(c, "warningBusy", "warning")
                assert warning["shrunk"] == 0 and warning["leases"] == 1
                second = pool.submit(level, other, b, 0.5, passes=256)
                until = time.monotonic() + 5
                while c.call("runtime.resources")["leases"] < 2:
                    assert not second.done() and time.monotonic() < until, second
                for tag, mode in (("plainBusy", ""), ("criticalBusy", "critical")):
                    busy = snapshot(c, tag, mode)
                    assert busy["trimmed"] == 0 and busy["leases"] == 2
                    assert len(busy["entries"]) == 1 and busy["entries"][0]["leases"] == 2
                report["twoConsumersMs"] = second.result(timeout=10)
                both = snapshot(c, "sharedWhileBusy")
                assert both["creates"] == 1 and both["leases"] == 1 and both["hits"] == 1
                latest = c.call("observe", id=1, demand="latest", **shared)
                assert math.isclose(latest["value"]["level"], math.sqrt(5 / 16))
                report["cancel"] = future.result(timeout=10)
                assert report["cancel"] == "Superseded", report["cancel"]
                until = time.monotonic() + 3
                while c.call("runtime.resources")["leases"]:
                    assert time.monotonic() < until
                assert snapshot(c, "afterCancel")["scratch"]["bytes"] == 0
                # Test an open environment during a calculation and again after it returns.
                busy = pool.submit(level, other, b, 0.5, passes=1024)
                until = time.monotonic() + 5
                while not c.call("runtime.resources")["leases"]:
                    assert not busy.done() and time.monotonic() < until
                reject_removal(c, "busyRemoval")
                assert snapshot(c, "duringRemoval")["leases"] == 1
                report["duringRemovalMs"] = busy.result(timeout=10)
                assert snapshot(c, "afterRemoval")["leases"] == 0
                reject_removal(c, "openIdleRemoval")
        p.stdin.close()
        assert p.wait(timeout=10) == 0


def reject_removal(c, key):
    try:
        c.call("uninstall", plugin="ct.mlx", force=True)
    except ToolError as exc:
        report[key] = exc.payload["err"]
        assert report[key] == "PackageInUse", exc.payload
    else:
        raise AssertionError("Expected the open space to protect its provider")


def desktop(home, key, value, dark):
    env = dict(os.environ, CUTRANS_HOME=str(home))
    name = NAMES[0] if key == "rms" else NAMES[1]
    script = "resize:980x680;id:composition/1;"
    if key == "change":
        script += ('id:tab/cut;id:cut/text;chord:cmd+a;type:{"delay":' + str(value) +
                   '};id:cut/commit;id:tab/stage;')
    script += "live:0.5"
    png = PROOF / (key + ".png")
    cmd = [BIN / "cutrans", "--studio", "--silent", "--environment", name,
           f"--nanoui-snapshot={png}", f"--nanoui-script={script}"]
    if dark:
        cmd.append("--nanoui-dark")
    r = subprocess.run(cmd, env=env, text=True, capture_output=True, timeout=60)
    assert r.returncode == 0 and png.stat().st_size > 10000, r.stderr[-1000:]
    gui = json.loads(r.stdout.splitlines()[-1])
    print("desktop", key, gui["id"], gui["revision"])
    with Client(HEAD, home=home, mode="isolated") as c:
        space = c.call("open", environment=name)["space"]
        read = c.call("read", space=space, id=1)
        if key == "rms":
            assert read["value"] == {"high": 0.75, "low": -0.25}, read
            expected = math.sqrt(5 / 16)
        else:
            assert read["value"] == {"delay": value}, read
            expected = 1 - 2 * value / 65536
        level(c, space, expected)
        assert gui["id"] == 1 and gui["revision"] == read["revision"]
        report[key] = {"read": read, "level": expected, "png": png.name, "revision": gui["revision"]}
        c.call("env.flush", space=space)
        c.call("close", space=space)
        return read["revision"]


def edit(home):
    assert desktop(home, "rms", None, False) == 1
    rev = desktop(home, "change", 32768, False)
    assert rev == 2
    path = home / "Environments" / NAMES[1] / "Compositions/1.cut"
    cut = json.loads(path.read_bytes())
    assert cut["values"] == {"delay": 32768}
    cut["values"]["delay"] = 49152
    path.write_text(json.dumps(cut, ensure_ascii=False))
    assert desktop(home, "reopened", 49152, True) == rev + 1


def zero(home):
    old = os.environ.get("CUTRANS_INSTANCE_BYTES")
    os.environ["CUTRANS_INSTANCE_BYTES"] = "0"
    try:
        with Client(HEAD, home=home, mode="isolated") as c:
            a, b = (c.call("open", environment=name)["space"] for name in NAMES)
            level(c, a, math.sqrt(5 / 16))
            level(c, b, 0.5)
            times = report["ms"]
            samples = [(level(c, a, math.sqrt(5 / 16)), level(c, b, 0.5)) for _ in range(9)]
            times["zeroRms"], times["zeroPhase"] = map(median, zip(*samples))
            report["zeroInterleavedMs"] = samples
            r = snapshot(c, "zero")
            assert r["budgetBytes"] == r["creates"] == r["leases"] == r["scratch"]["bytes"] == 0
    finally:
        if old is None:
            del os.environ["CUTRANS_INSTANCE_BYTES"]
        else:
            os.environ["CUTRANS_INSTANCE_BYTES"] = old


def uninstall(home, work):
    with Client(HEAD, home=home, mode="isolated") as c:
        a, b = (c.call("open", environment=name)["space"] for name in NAMES)
        level(c, a, math.sqrt(5 / 16))
        level(c, b, -0.5)
        c.call("close", space=a)
        report["removeA"] = c.call("uninstall", plugin=NAMES[0], force=True)
        level(c, b, -0.5)
        keep = snapshot(c, "afterAUninstalled")
        assert keep["creates"] == 1 and keep["hits"] == 2
        c.call("close", space=b)
        try:
            c.call("uninstall", plugin="ct.mlx")
        except ToolError as e:
            report["inUse"] = e.payload["err"]
            assert report["inUse"] == "PackageInEnvironments"
        else:
            raise AssertionError("Disk environment did not protect its dependency")
        report["removeLibrary"] = c.call("uninstall", plugin="ct.mlx", force=True)
        r = snapshot(c, "afterProviderUninstalled")
        assert r["entries"] == [] and r["leases"] == 0
        c.call("install", path=str(PACKAGE))
        c.call("install", path=str(work / "lab.rms.cti"))
        a, b = (c.call("open", environment=name)["space"] for name in NAMES)
        level(c, a, math.sqrt(5 / 16))
        level(c, b, -0.5)
        restored = snapshot(c, "restored")
        assert len(restored["entries"]) == 1 and restored["creates"] == 2


if __name__ == "__main__":
    with TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as temp:
        work = Path(temp)
        home = work / "user"
        try:
            install(work, home)
            run_shared(home)
            simultaneous(home)
            zero(home)
            print(report["ms"])
            edit(home)
            uninstall(home, work)
            report["success"] = True
        finally:
            (PROOF / "shared.json").write_text(json.dumps(report, indent=2) + "\n")
