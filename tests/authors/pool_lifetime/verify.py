"""Build from the released SDK, then test a signed desktop and headless runtime."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
RELEASE = Path(sys.argv[1]).resolve()
SDK = RELEASE / "SDK"
APP = RELEASE / "Cutrans 0.49.app"
HOST = APP / "Contents/MacOS/cutrans-headless"
GUI = HOST.with_name("cutrans")
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"])
sys.path.insert(0, str(SDK))
from client import Client, install_services, ToolError
from automation import Pause

PACKAGES = ("lease.srgb", "lease.blend", "lease.contrast")
TABLE = 65536 * 8
INITIAL = {"a": 8192, "b": 49152}
EDITED = {"a": 0, "b": 65535}
ENV = "GrayLab"
REPORT = {"draft": (HERE / "draft.sha256").read_text().splitlines(), "samples": {}, "resources": {}}


def reference(values, kind):
    def decode(n):
        v = n / 65535
        return v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4
    a, b = [decode(values[k]) for k in ("a", "b")]
    if kind == "blend":
        m = (a + b) / 2
        v = 12.92 * m if m <= .0031308 else 1.055 * m ** (1 / 2.4) - .055
        return dict(values, mixed16=round(65535 * v))
    return dict(values, michelson=abs(a - b) / (a + b) if a + b else 0)


def observe(c, item, kind, name, values=INITIAL, **request):
    result = c.call("observe", **item, request=request, stats=True)
    actual = result["value"]
    expected = reference(values, kind)
    assert actual.keys() == expected.keys(), result
    for key, value in expected.items():
        assert math.isclose(actual[key], value, rel_tol=1e-12, abs_tol=1e-13), (actual, expected)
    REPORT["samples"][name] = actual
    return actual


def wait_for(query, check, timeout=10):
    end = time.monotonic() + timeout
    while True:
        r = query()
        if check(r):
            return r
        if time.monotonic() > end:
            raise AssertionError(r)
        time.sleep(.01)


def info(c, label, *, count=None, check=lambda r: True):
    r = wait_for(lambda: c.call("runtime.resources", instances="all"),
                 lambda r: (count is None or r["leases"] == count) and check(r))
    keys = ("entries", "creates", "hits", "requests", "leases", "failures", "rejected",
            "allocationDenied", "shrinks", "shrinkBytes", "destroys", "bytes", "activeBytes",
            "idleBytes", "budgetBytes", "pressure", "scratch", "detached", "cache")
    REPORT["resources"][label] = {k: r[k] for k in keys}
    print(label, r["leases"], r["creates"], r["hits"], r["bytes"], flush=True)
    return r


def check_table(r, readers):
    entry, = r["entries"]
    assert entry["provider"] == PACKAGES[0] and entry["kind"] == "srgb16/1"
    assert entry["mode"] == "shared" and entry["leases"] == readers
    assert entry["bytes"] == entry["managedBytes"] == r["bytes"]
    assert TABLE <= entry["bytes"] < TABLE + 1024
    pool = entry["pool"]
    assert pool["activeBytes"] == (TABLE if readers else 0)
    assert pool["idleBytes"] == pool["reclaimableBytes"] == (0 if readers else TABLE)


def setup(tmp, home):
    archive = {}
    for pkg in PACKAGES:
        path = tmp / (pkg + ".cti")
        cmd = [sys.executable, "-B", SDK / "pack.py", HERE / pkg, path]
        if pkg != PACKAGES[0]:
            cmd.extend(["--lib", archive[PACKAGES[0]]])
        subprocess.run(cmd, cwd=tmp, check=True, timeout=180)
        archive[pkg] = path
    REPORT["packages"] = {p: sha256(f.read_bytes()).hexdigest() for p, f in archive.items()}
    subprocess.run(["codesign", "--verify", "--deep", "--strict", APP], check=True)
    REPORT["services"] = install_services(HOST, home, RELEASE / "Plugins", services=["mcp", "gui"])
    with Client(HOST, home=home, mode="isolated") as c:
        for pkg, file in archive.items():
            assert c.call("install", path=str(file))["name"] == pkg
        c.call("env.create", environment=ENV)
        s = c.call("open", environment=ENV)["space"]
        ids = [c.call("create", space=s, plugin=p)["id"] for p in PACKAGES[1:]]
        saved = c.call("env.flush", space=s)
        assert saved["savedRevision"] == saved["revision"]
        REPORT["createdRevision"] = saved["revision"]
        return ids


@contextmanager
def runtime(home):
    with subprocess.Popen([HOST, "serve"], env=dict(os.environ, CUTRANS_HOME=str(home)),
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as p:
        try:
            p.stdin.write('{"op":"service.list","args":{}}\n')
            p.stdin.flush()
            assert json.loads(p.stdout.readline())["services"]
            yield
        finally:
            p.stdin.close()
            assert p.wait(timeout=20) == 0


def scenario(home, ids):
    with runtime(home), Client(HOST, home=home, mode="attach") as c, \
            Client(HOST, home=home, mode="attach") as a, Client(HOST, home=home, mode="attach") as b, \
            ThreadPoolExecutor(max_workers=2) as threads:
        s = c.call("open", environment=ENV)["space"]
        left, right = [dict(space=s, id=i) for i in ids]
        assert not info(c, "cold")["entries"]
        observe(c, left, "blend", "first")
        observe(c, right, "contrast", "second")
        warm = info(c, "warm", count=0)
        assert warm["creates"] == 1 and warm["hits"] == 1
        check_table(warm, 0)

        # One job cancels after entering the table. The other reader must still finish.
        slow = threads.submit(observe, b, right, "contrast", "survivor", holdMs=2200)
        info(c, "working", count=1)
        job = c.call("runtime.prepare", **left, request={"holdMs": 7000})["job"]
        shared = info(c, "shared", count=2)
        check_table(shared, 2)
        assert shared["creates"] == 1 and shared["hits"] == 3
        c.call("job.cancel", space=s, job=job)
        cancelled = wait_for(lambda: c.call("job.status", space=s, job=job),
                             lambda j: j["status"] == "cancelled")
        REPORT["cancelled"] = cancelled["status"]
        c.call("job.discard", space=s, job=job)
        check_table(info(c, "afterCancel", count=1), 1)
        assert not slow.done()
        for level in ("warning", "critical", None):
            trim = c.call("runtime.trim", **({"level": level} if level else {}))
            assert trim["trimmed"] == trim["shrunk"] == 0
            check_table(info(c, "busy-" + str(level), count=1), 1)
        slow.result(timeout=10)
        check_table(info(c, "returned", count=0), 0)

        warning = c.call("runtime.trim", level="warning")
        assert warning["shrunk"] == 1 and warning["shrunkBytes"] == TABLE
        small = info(c, "warning")
        assert small["bytes"] == warm["bytes"] - TABLE and small["entries"][0]["pool"]["idleBytes"] == 0
        # Two genuine MCP observations, one returns and the other still owns its lease.
        slow = threads.submit(observe, a, left, "blend", "long", holdMs=2000)
        info(c, "regrown", count=1)
        fast = threads.submit(observe, b, right, "contrast", "short", holdMs=300)
        check_table(info(c, "overlap", count=2), 2)
        fast.result(timeout=10)
        check_table(info(c, "oneLeft", count=1), 1)
        assert not slow.done()
        slow.result(timeout=10)
        check_table(info(c, "bothReturned", count=0), 0)
        idle = info(c, "autoShrink", check=lambda r: r["shrinks"] == 2)
        assert idle["creates"] == 1 and idle["shrinkBytes"] == 2 * TABLE
        observe(c, right, "contrast", "afterIdle")
        check_table(info(c, "afterIdle", count=0), 0)

        try:
            c.call("observe", **left, request={"broken": True}, stats=True)
        except ToolError as err:
            REPORT["broken"] = str(err)
            assert err.payload["err"] == "PluginFailed" and "灰阶表构造失败" in str(err), err
        else:
            raise AssertionError("Broken calibration produced a valid projection")
        bad = info(c, "failed", count=0)
        assert bad["failures"] == 1 and bad["allocationDenied"] == bad["rejected"] == 0
        check_table(bad, 0)
        for i, level in enumerate(("critical", None), start=2):
            assert c.call("runtime.trim", **({"level": level} if level else {}))["trimmed"] == 1
            cleared = info(c, f"cleared{i}")
            assert not cleared["entries"] and cleared["bytes"] == 0
            observe(c, left, "blend", f"rebuilt{i}")
            new = info(c, f"rebuilt{i}", count=0)
            assert new["creates"] == i and new["destroys"] == i - 1
        assert c.call("env.status", space=s)["revision"] == REPORT["createdRevision"]


def desktop(tmp, home, ids):
    gate = Pause(tmp, timeout=60)
    steps = [f"id:composition/{ids[0]}", "id:tab/cut", "id:cut/text", "chord:cmd+a",
             "type:" + json.dumps(EDITED, separators=(",", ":")), "id:cut/commit",
             "id:tab/stage", "live:0.35", gate.step, "live:0.25"]
    cmd = [GUI, "--studio", "--silent", "--environment", ENV,
           "--nanoui-script=" + ";".join(steps), "--nanoui-snapshot=" + str(PROOF / "blend.png")]
    with subprocess.Popen(cmd, env=dict(os.environ, CUTRANS_HOME=str(home)), stdout=subprocess.PIPE,
                          text=True) as p:
        gate.wait(p)
        try:
            with Client(HOST, home=home, mode="attach") as c:
                s = c.call("open", environment=ENV)["space"]
                left = dict(space=s, id=ids[0])
                observe(c, left, "blend", "desktop", EDITED)
                assert c.call("read", **left)["value"] == EDITED
                saved = c.call("env.flush", space=s)
                assert saved["savedRevision"] == saved["revision"] == REPORT["createdRevision"] + 1
                REPORT["desktopRevision"] = saved["revision"]
                info(c, "desktop")
        finally:
            gate.resume()
        stdout, _ = p.communicate(timeout=30)
        assert p.returncode == 0, stdout
    assert (PROOF / "blend.png").stat().st_size > 1000
    # Open the other projection in a new desktop process. Selection alone must not edit the CUT.
    subprocess.run([GUI, "--studio", "--silent", "--environment", ENV, "--nanoui-dark",
                    f"--nanoui-script=resize:1000x680;id:composition/{ids[1]};live:0.6",
                    "--nanoui-snapshot=" + str(PROOF / "contrast.png")],
                   env=dict(os.environ, CUTRANS_HOME=str(home)), check=True, timeout=30,
                   stdout=subprocess.PIPE)
    assert (PROOF / "contrast.png").stat().st_size > 1000


def uninstall(c, s, ids, tmp, before):
    # Only this throwaway profile is in use. Blend created the table, contrast still needs it.
    try:
        c.call("uninstall", plugin=PACKAGES[1], force=True)
    except ToolError as err:
        assert err.payload["err"] == "PackageInUse", err
        REPORT["inUse"] = str(err)
    else:
        raise AssertionError("Uninstalled a dependency of an open environment")
    c.call("close", space=s)
    c.call("uninstall", plugin=PACKAGES[1], force=True)
    assert not any(p["name"] == PACKAGES[1] for p in c.call("library")["packages"])
    fresh = c.call("blank")["space"]
    contrast = dict(space=fresh, id=c.call("create", space=fresh, plugin=PACKAGES[2])["id"])
    observe(c, contrast, "contrast", "survivingConsumer")
    after = info(c, "survivingConsumer", count=0)
    check_table(after, 0)
    assert after["hits"] == before["hits"] + 1 and after["creates"] == before["creates"]
    assert after["entries"][0]["digest"] == before["entries"][0]["digest"]
    c.call("close", space=fresh)
    c.call("uninstall", plugin=PACKAGES[0], force=True)
    cleared = info(c, "removedProvider", count=0, check=lambda r: not r["entries"])
    assert cleared["destroys"] == after["destroys"] + 1 and cleared["bytes"] == 0
    for pkg in PACKAGES[:2]:
        assert c.call("install", path=str(tmp / (pkg + ".cti")))["name"] == pkg
    s = c.call("open", environment=ENV)["space"]
    blend, contrast = [dict(space=s, id=i) for i in ids]
    observe(c, contrast, "contrast", "reinstalledContrast")
    observe(c, blend, "blend", "reinstalledBlend", EDITED)
    restored = info(c, "restored", count=0)
    check_table(restored, 0)
    assert restored["creates"] == after["creates"] + 1 and restored["hits"] == after["hits"] + 1
    assert restored["entries"][0]["digest"] == before["entries"][0]["digest"]
    assert c.call("env.status", space=s)["revision"] == REPORT["desktopRevision"]


def reopen(tmp, home, ids):
    for budget in (0, 1024, 2097152):
        os.environ["CUTRANS_INSTANCE_BYTES"] = str(budget)
        with Client(HOST, home=home, mode="isolated") as c:
            s = c.call("open", environment=ENV)["space"]
            assert c.call("env.status", space=s)["revision"] == REPORT["desktopRevision"]
            before = info(c, f"open{budget}")
            assert not before["entries"] and before["budgetBytes"] == budget
            observe(c, dict(space=s, id=ids[0]), "blend", f"mix{budget}", EDITED)
            observe(c, dict(space=s, id=ids[1]), "contrast", f"contrast{budget}")
            after = info(c, f"post{budget}", count=0)
            if not budget:
                assert after["bytes"] == 0 and after["rejected"] == 2
            elif budget < TABLE:
                assert after["bytes"] == 0 and after["failures"] == after["allocationDenied"] == 2
            else:
                check_table(after, 0)
                assert after["creates"] == 1 and after["hits"] == 1
                uninstall(c, s, ids, tmp, after)


def main():
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as td:
        tmp = Path(td).resolve()
        home = tmp / "profile"
        os.environ.update(HOME=str(tmp), TMPDIR=str(tmp), CUTRANS_INSTANCE_BYTES=str(2**21),
                          ZIG_LOCAL_CACHE_DIR=str(tmp / "local"), ZIG_GLOBAL_CACHE_DIR=str(tmp / "global"))
        ids = setup(tmp, home)
        REPORT["ids"] = ids
        scenario(home, ids)
        desktop(tmp, home, ids)
        reopen(tmp, home, ids)
        REPORT["sources"] = {p: sha256((HERE / p).read_bytes()).hexdigest()
                             for p in (line.split("  ", 1)[1] for line in REPORT["draft"])}
        REPORT["passed"] = True
        (PROOF / "result.json").write_text(json.dumps(REPORT, ensure_ascii=False, indent=2) + "\n")
        print(PROOF / "result.json")


if __name__ == "__main__":
    main()
