"""Independent pool author test. Run via dev_task.py with a frozen release path."""

import base64
import concurrent.futures
import contextlib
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
APP = RELEASE / "Cutrans 0.49.app" / "Contents" / "MacOS"
GUI = APP / "cutrans"
HOST = APP / "cutrans-headless"
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"])
sys.path.insert(0, str(SDK))
from client import Client, ToolError, install_services

SHEET, CURVE = "glass.sheet", "glass.curve"
ART = ("glass.wash", "glass.orbit")
SIZE = 65536 * 4 + 16  # one RGBA slab and one Zig slice on a 64-bit target
W, H = 47, 31


def digest(data):
    return hashlib.sha256(data).hexdigest()


def pack(root):
    packages = {}
    for dirname, libraries in (
        (CURVE, []), ("square", []), (SHEET, [CURVE]), ("mirror", [CURVE]),
        (ART[0], [SHEET, CURVE]), (ART[1], [SHEET, CURVE]),
    ):
        target = root / dirname / (json.loads((HERE / dirname / "plugin.json").read_text())["name"] + ".cti")
        target.parent.mkdir()
        command = [sys.executable, "-B", SDK / "pack.py", HERE / dirname, target]
        for lib in libraries:
            command.extend(["--lib", HERE / lib])
        subprocess.run(command, check=True, cwd=root, stdout=subprocess.DEVNULL)
        packages[dirname] = target
    return packages


def install(c, packages, names):
    for dirname in names:
        target = packages[dirname]
        manifest = c.call("install", path=str(target))
        assert manifest["name"] == target.stem, manifest


def create(c, name):
    c.call("env.create", environment=name)
    space = c.call("open", environment=name)["space"]
    ids = tuple(c.call("create", space=space, plugin=p)["id"] for p in ART)
    c.call("env.flush", space=space)
    return space, ids


def lookup(c, space, i, ms=0):
    res = c.call("observe", space=space, id=i, stats=True, delivery={"encoding": "rgba"},
                 request={"width": W, "height": H, "holdMs": ms})
    assert res["stats"]["renders"] == 1, res["stats"]
    pixels = base64.b64decode(res["rgba"], validate=True)
    if res.get("frame"):
        c.call("frame.release", space=space, frame=res["frame"])
    return pixels


def expected(orbit, width=W, height=H, tone=48, mirror=False, square=False):
    result = bytearray()
    for y in range(height):
        for x in range(width):
            if orbit:
                a = abs(2*x+1-width) * 256 // width
                b = abs(2*y+1-height) * 256 // height
                ring = ((a*a + b*b) // 32) % 512
                u, v = (ring if ring < 256 else 511-ring), 255-b
            else:
                u, v = x*255 // max(1, width-1), y*255 // max(1, height-1)
            if square:
                u, v = u*u//255, v*v//255
            r = 18 + (210*u + 22*v)//255
            g = 13 + (v*(216-tone//4) + 21*u)//255
            b = 53 + (104*(255-u) + 90*v)//255
            result.extend((b,g,r,255) if mirror else (r,g,b,255))
    return bytes(result)


def sample(c, pair, index, ms=0, **style):
    raw = lookup(c, pair[0], pair[1][index], ms)
    assert raw == expected(index, **style), (index, style, digest(raw))
    return digest(raw)

@contextlib.contextmanager
def serving(home):
    with subprocess.Popen([HOST, "serve"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          env=dict(os.environ, CUTRANS_HOME=str(home)), text=True) as proc:
        try:
            proc.stdin.write('{"op":"service.list","args":{}}\n')
            proc.stdin.flush()
            assert "services" in json.loads(proc.stdout.readline())
            yield
        finally:
            proc.stdin.close()
            try:
                status = proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                raise
            assert status == 0, status


def inspect(c, op="runtime.resources"):
    r = c.call(op, instances="all")
    return {key:r[key] for key in (
        "requests", "creates", "hits", "destroys", "rejected", "failures", "allocationDenied", "trimmed", "bytes",
        "activeBytes", "idleBytes", "budgetBytes", "managedBytes", "leases", "entries",
        "scratch", "detached", "cache",
    ) if key in r}


def wait_for(read, predicate, timeout=4):
    end = time.monotonic() + timeout
    while True:
        value = read()
        if predicate(value):
            return value
        if time.monotonic() > end:
            raise TimeoutError(str(value)[:1500])
        time.sleep(.015)

def concurrent_reads(home, c, pair, fallback):
    with Client(HOST, home=home, mode="attach") as wash, \
            Client(HOST, home=home, mode="attach") as orbit, \
            concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        left = pool.submit(sample, wash, pair, 0, 500)
        right = pool.submit(sample, orbit, pair, 1, 1500)
        def loading(r):
            return r["scratch"]["bytes"] >= 2*(SIZE-16) if fallback else r["leases"] == 2
        active = wait_for(lambda: inspect(c), loading, timeout=1.5)
        while_busy = inspect(c, "runtime.trim")
        assert while_busy["trimmed"] == 0, while_busy
        out = [left.result(timeout=3)]
        one = inspect(c, "runtime.trim")
        out.append(right.result(timeout=3))
        idle = inspect(c)
        reclaimed = inspect(c, "runtime.trim")
        if fallback:
            assert not active["entries"] and active["bytes"] == 0
            assert [m["scratch"]["bytes"] for m in (active, one, idle)] == [524288, 262144, 0]
        else:
            for r, loans in [(active, 2), (while_busy, 2), (one, 1), (idle, 0)]:
                assert len(r["entries"]) == 1 and r["entries"][0]["leases"] == loans, r
                assert r["managedBytes"] == r["bytes"] == SIZE
                assert r["activeBytes" if loans else "idleBytes"] == SIZE and not r["scratch"]["bytes"]
            assert one["trimmed"] == 0 and reclaimed["trimmed"] == 1
            assert reclaimed["bytes"] == 0
    return dict(both=active, trimBoth=while_busy, trimOne=one, returned=idle, reclaimed=reclaimed, sha256=out)

def slices(c, pair, **style):
    return dict(zip(ART, [sample(c, pair, j, **style) for j in range(2)]))


def instance_digests(metrics):
    rows = metrics["entries"]
    assert all(e["mode"] == "shared" and e["provider"] == SHEET and
               e["kind"] == "rgba-sheet/1" and e["bytes"] == SIZE for e in rows)
    assert metrics["managedBytes"] == metrics["bytes"] == SIZE * len(rows)
    return {e["digest"] for e in rows}


def keyed(c, pair):
    # A different parameter must create a second entry under the same provider digest.
    space, (first, _) = pair
    old = inspect(c)
    original = sample(c, pair, 0)
    revision = c.call("state", space=space)["revision"]
    c.call("write", space=space, id=first, revision=revision, values={"tint":197})
    changed = sample(c, pair, 0, tone=197)
    assert changed != original
    second = inspect(c)
    assert len(second["entries"]) == 2 and instance_digests(second) == instance_digests(old)
    c.call("write", space=space, id=first, revision=revision+1, values={"tint":48})
    assert sample(c, pair, 0) == original
    third = inspect(c)
    assert third["hits"] == second["hits"]+1
    c.call("env.flush", space=space)
    status = c.call("env.status", space=space)
    assert not status["pending"] and status["revision"] == status["savedRevision"] == revision+2
    after = inspect(c,"runtime.trim")
    assert after["trimmed"] == 2 and not after["entries"]
    return dict(initial=old, changed=second, restored=third, cleared=after,
                initialSha256=original, changedSha256=changed, flush=status)

def replace(c, packages, pair, base):
    # All three installations share the same kind and key. Only installed bits vary.
    install(c, packages, ["mirror"])
    mirrored = create(c, "Mirror")
    flipped = slices(c, mirrored, mirror=True)
    after_swap = inspect(c)
    before = instance_digests(base)
    both = instance_digests(after_swap)
    assert len(before) == 1 and before < both and len(both) == 2
    install(c, packages, ["square"])
    squared = create(c, "Square")
    variant = slices(c, squared, mirror=True, square=True)
    after_curve = inspect(c)
    three = instance_digests(after_curve)
    assert both < three and len(three) == 3
    assert slices(c, mirrored, mirror=True) == flipped
    original = slices(c, pair)
    assert all(len({original[p], flipped[p], variant[p]}) == 3 for p in ART)
    rows = [row for row in c.call("library")["packages"] if row["name"] in (SHEET, CURVE, *ART)]
    assert all(len([p for p in rows if p["name"]==name]) == 1 for name in ART)
    curve = next(p["digest"] for p in rows if p["name"] == CURVE and p["newest"])
    sheet = next(p["digest"] for p in rows if p["name"] == SHEET and p["newest"])
    # Remove and repair only these new releases, in the disposable test profile.
    c.call("close", space=squared[0])
    c.call("uninstall", plugin=CURVE, digest=curve, force=True)
    curve_gone = inspect(c)
    assert instance_digests(curve_gone) == both
    assert slices(c, mirrored, mirror=True) == flipped
    install(c, packages, ["square"])
    restored = c.call("open", environment="Square")["space"], squared[1]
    assert slices(c, restored, mirror=True, square=True) == variant
    assert instance_digests(inspect(c)) == three
    c.call("close", space=restored[0])
    c.call("close", space=mirrored[0])
    c.call("uninstall", plugin=SHEET, digest=sheet, force=True)
    sheet_gone = inspect(c)
    assert instance_digests(sheet_gone) == before and slices(c, pair) == original
    install(c, packages, ["mirror"])
    reloaded = c.call("open", environment="Square")["space"], squared[1]
    assert slices(c, reloaded, mirror=True, square=True) == variant
    final = inspect(c)
    assert instance_digests(final) == before | (three - both)
    return dict(installed=rows, original=original, mirrored=flipped, squared=variant,
                afterProvider=after_swap, afterDependency=after_curve, removedDependency=curve_gone,
                removedProvider=sheet_gone, reinstalled=final, squareIds=squared[1])

def read_stage(c, space, ident, raw):
    def visible_stage():
        frames = c.call("frame.list", space=space)["frames"]
        return next((f for f in frames if f["desktop"] and f["surface"] == "image/stage"
                     and f["id"] == ident), None)
    frame = wait_for(visible_stage, bool, 3)
    output = c.call("frame.get", space=space, frame=frame["frame"],
                    delivery={"encoding":"file", "path":str(raw)})
    assert output["sourceId"] == frame["sourceId"]
    if output["frame"]:
        c.call("frame.release", space=space, frame=output["frame"])
    return frame


def desktop(root, home, name, ids, revision, wanted, *, dark=False, **style):
    # Capture the actual two desktop frames through frame.watch, without an extra observe.
    start, table, clear = [root / f"{name}-{part}.json" for part in ("start","table","clear")]
    raw = [root / f"{name}-{n}.rgba" for n in ids]
    detail = root / f"{name}-instances.png"
    size = "870x650" if dark else "1090x750"
    script = ";".join([
        f"resize:{size}", f"id:composition/{ids[0]}", f"targets:{start}", "live:2",
        f"id:composition/{ids[1]}", "live:1.4", "id:tab/tasks", "id:runtime/resources",
        "id:runtime/instances", "live:0.2", f"targets:{table}", f"snap:{detail}",
        "live:0.5", "id:runtime/trim", "live:0.2", f"targets:{clear}", "live:1",
    ])
    args = [GUI, "--studio", "--silent", "--environment", name, f"--nanoui-script={script}",
            f"--nanoui-snapshot={root / (name + '-after.png')}"]
    if dark:
        args.append("--nanoui-dark")
    with subprocess.Popen(args, env=dict(os.environ, CUTRANS_HOME=str(home)),
                          stdout=subprocess.PIPE, text=True) as gui:
        try:
            wait_for(lambda:start.is_file() or gui.poll() is not None, bool, 45)
            assert start.exists(), "desktop failed to reach the stage"
            with Client(HOST, home=home, mode="attach") as c:
                spaces = c.call("env.list")["spaces"]
                space = next(s["space"] for s in spaces if s["environment"] == name)
                c.call("frame.watch", space=space, enabled=True)
                first = read_stage(c, space, ids[0], raw[0])
                warm = inspect(c)
                last = read_stage(c, space, ids[1], raw[1])
                c.call("frame.watch", space=space, enabled=False)
                wait_for(table.is_file, bool)
                reused = inspect(c)
                wait_for(clear.is_file, bool)
                after = inspect(c)
                status = c.call("env.status", space=space)
        finally:
            try:
                stdout, _ = gui.communicate(timeout=25)
            except subprocess.TimeoutExpired:
                gui.kill()
                raise
    assert gui.returncode == 0, stdout[-500:]
    log = json.loads(stdout)
    assert log["id"] == ids[1] and log["revision"] == status["savedRevision"] == revision
    assert not status["pending"] and not log["layoutIssue"] and log["route"] == "tasks"
    assert instance_digests(warm) == instance_digests(reused) == {wanted}
    assert reused["creates"] == warm["creates"] == 1 and reused["hits"] > warm["hits"]
    assert not after["entries"] and after["bytes"] == 0 and after["destroys"] == 1
    def labels(path):
        return [{k:r[k] for k in ("id","label","value")} for r in json.loads(path.read_text())
                if r["id"].startswith("runtime/instance/")]
    entry, = labels(table)
    assert SHEET in entry["label"] and wanted in entry["label"] and not labels(clear)
    assert "共享" in entry["value"] and "256.0KiB" in entry["value"]
    for j, frame in enumerate((first, last)):
        pixels = raw[j].read_bytes()
        assert pixels == expected(j, frame["sourceWidth"], frame["sourceHeight"], **style)
        frame["sha256"] = digest(pixels)
        frame["checkedBytes"] = len(pixels)
    (PROOF / detail.name).write_bytes(detail.read_bytes())
    return dict(size=size, theme="dark" if dark else "light", snapshot=detail.name,
                stage=[first,last], initial=warm, reused=reused, row=entry, afterButton=after,
                status=status, window={k:log[k] for k in ("route","revision","id","layoutIssue")})

def exercise(root, home, packages, report):
    mcp = report["mcp"]
    mcp.update(request={"width":W,"height":H}, perSheetBytes=SIZE)
    with serving(home), Client(HOST, home=home, mode="attach") as c:
        install(c, packages, [CURVE,SHEET,*ART])
        assert not inspect(c)["entries"]
        pair = create(c,"Glass")
        ids = pair[1]
        assert not inspect(c)["entries"]
        first = sample(c, pair, 0)
        cold = inspect(c)
        second = sample(c, pair, 1)
        hot = inspect(c)
        assert cold["creates"] == hot["creates"] == 1 and hot["hits"] == 1
        assert instance_digests(cold) == instance_digests(hot) and cold["bytes"] == SIZE
        mcp.update(cold=cold, hit=hot, rgbaSha256=[first,second], keyed=keyed(c,pair))
        mcp["concurrent"] = concurrent_reads(home,c,pair,False)
        assert mcp["concurrent"]["sha256"] == [first, second]
        assert slices(c,pair) == dict(zip(ART,[first,second]))
        mcp["rebuilt"] = inspect(c)
        mcp["versions"] = replace(c,packages,pair,mcp["rebuilt"])
        revision = c.call("env.status",space=pair[0])["savedRevision"]
        mcp["shutdown"] = inspect(c, "runtime.trim")
        assert not mcp["shutdown"]["entries"]
    for budget in [0, SIZE-1]:
        os.environ["CUTRANS_INSTANCE_BYTES"] = str(budget)
        with serving(home), Client(HOST,home=home,mode="attach") as c:
            pair = c.call("open",environment="Glass")["space"], ids
            assert slices(c,pair) == dict(zip(ART,[first,second]))
            denied = concurrent_reads(home,c,pair,True)
            assert denied["sha256"] == [first,second]
            done = denied["returned"]
            assert done["scratch"]["leaks"] == 0 and done["bytes"] == done["leases"] == 0
            assert done["budgetBytes"] == budget
            # A zero budget blocks borrowing altogether. One byte short reaches the constructor.
            counter = "rejected" if budget == 0 else "failures"
            assert done[counter] == done["requests"] == 4 and done["creates"] == 0
            assert done["allocationDenied"] == (0 if budget == 0 else 4)
            mcp[f"budget{budget}"] = denied
    os.environ["CUTRANS_INSTANCE_BYTES"] = str(SIZE*8)
    original, = instance_digests(cold)
    versions = mcp["versions"]
    square, = instance_digests(versions["afterDependency"]) - instance_digests(versions["afterProvider"])
    report["gui"]["Glass"] = desktop(root, home, "Glass", ids, revision, original)
    report["gui"]["Square"] = desktop(root, home, "Square", versions["squareIds"], 2, square,
                                       dark=True, mirror=True, square=True)

def main():
    if not __debug__:
        raise RuntimeError("Run without -O to enable the checks.")
    report = {"ok": False, "host": digest(HOST.read_bytes()), "desktop": digest(GUI.read_bytes()),
              "mcp": {}, "gui": {}}
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        root = Path(tmp).resolve()
        home = root / "profile"
        os.environ.update(TMPDIR=tmp, TMP=tmp, TEMP=tmp, CUTRANS_HOME=str(home),
                          CUTRANS_INSTANCE_BYTES=str(SIZE*8))
        tempfile.tempdir = tmp
        packages = pack(root)
        report["archives"] = {name: digest(p.read_bytes()) for name, p in packages.items()}
        report["services"] = install_services(HOST, home, RELEASE / "Plugins", services=["mcp", "gui"])
        exercise(root, home, packages, report)
    report["ok"] = True
    (PROOF / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print("Verified", PROOF / "report.json")


if __name__ == "__main__":
    main()
