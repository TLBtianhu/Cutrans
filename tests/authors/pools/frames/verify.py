"""Build a private CTI from the supplied SDK and test the signed applications."""
import argparse
import base64
import concurrent.futures
import contextlib
import hashlib
import json
import os
from pathlib import Path
import select
import shutil
import subprocess
import sys
import tempfile
import time

NAME = "prism.layers"
ENV = "Prism"
W, H = 257, 163
SIZE = W * H * 4
GATES = ["PRISM_BORROWED", "PRISM_RETURNED", "PRISM_ONE_LEFT", "PRISM_COPY_ONLY", "PRISM_PUBLISHED"]
HERE = Path(__file__).resolve().parent


def sha(data):
    return hashlib.sha256(data).hexdigest()


def subset(d, *keys):
    return {k: d[k] for k in keys if k in d}


def check_pixels(image, keys="abc", region=None):
    w, h = image["width"], image["height"]
    x0, y0, rw, rh = region or (0, 0, w, h)
    pixels = base64.b64decode(image["rgba"], validate=True)
    expected = bytearray(w * h * 4)
    for y in range(y0, y0 + rh):
        for x in range(x0, x0 + rw):
            part = "abc"[(x // 32 - y // 32) % 3]
            if part in keys:
                rgb = ((3*x+y+17) % 256, (x+2*y+29) % 256, (x ^ y ^ 197) % 256)
                if part == "c":
                    rgb = tuple(255-v for v in rgb)
                offset = (y * w + x) * 4
                expected[offset:offset+4] = bytes((*rgb, 255))
    assert len(pixels) == len(expected)
    if pixels != expected:
        i = next(i for i, pair in enumerate(zip(pixels, expected)) if pair[0] != pair[1])
        raise AssertionError((i//4 % w, i//4//w, i % 4, pixels[i], expected[i]))
    return dict(width=w, height=h, checked=w*h, rgba=sha(pixels), frame=image["frame"])


def observe(client, target, **request):
    return client.call("observe", **target, player=NAME, stats=True, delivery={"encoding": "rgba"},
                       request=dict(width=W, height=H, **request))


def sample(client, pid, op="runtime.resources"):
    obj = client.call(op, instances="all")
    result = subset(obj, "creates", "hits", "leases", "requests", "rejected", "trimmed", "destroys",
                    "entries", "active", "idle", "activeBytes", "idleBytes", "managedBytes", "bytes",
                    "peakBytes", "budgetBytes", "scratch", "detached", "cache")
    result["rssBytes"] = int(subprocess.check_output(["ps", "-o", "rss=", "-p", str(pid)])) * 1024
    return result


@contextlib.contextmanager
def serve(host, home, **overrides):
    with subprocess.Popen([host, "serve"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                          env=dict(os.environ, CUTRANS_HOME=str(home), **overrides)) as owner:
        print('{"op":"service.list","args":{}}', file=owner.stdin, flush=True)
        assert "providers" in json.loads(owner.stdout.readline())
        try:
            yield owner
        finally:
            owner.stdin.close()
            if owner.wait(timeout=20) != 0:
                raise RuntimeError("运行时没有正常退出")


def verify_ledger(ledger):
    # Two slices point at one allocation. Plane contains a slice and a memory
    # pointer, so the instance includes its three 64-bit words as well.
    for stage in ("twoLeases", "activeTrim"):
        r = ledger[stage]
        assert r["creates"] == r["hits"] == r["active"] == 1
        assert r["leases"] == 2 and r["activeBytes"] == r["bytes"] == SIZE + 24
        entry, = r["entries"]
        assert entry["provider"] == NAME and entry["mode"] == "shared"
        assert entry["leases"] == 2 and entry["managedBytes"] == SIZE + 24
        assert r["scratch"]["bytes"] == SIZE and r["detached"]["bytes"] == 0
    assert ledger["activeTrim"]["trimmed"] == 0
    assert ledger["idle"]["idleBytes"] == SIZE + 24
    assert ledger["idle"]["leases"] == 0
    assert ledger["trimmed"]["trimmed"] == ledger["trimmed"]["destroys"] == 1
    for stage, copies in (("idle", 1), ("trimmed", 2), ("lastReader", 2), ("copyOnly", 1),
                          ("published", 0), ("after", 0)):
        r = ledger[stage]
        assert r["detached"]["bytes"] == r["detached"]["managedBytes"] == SIZE * copies
        assert r["scratch"]["bytes"] == 0
        if stage != "idle":
            assert r["bytes"] == 0 and r["entries"] == []
    assert ledger["after"]["detached"]["allocations"] == ledger["after"]["detached"]["releases"] == 2
    assert ledger["after"]["scratch"]["allocations"] == ledger["after"]["scratch"]["releases"] == 1
    assert ledger["lastReader"]["cache"]["outputBytes"] >= SIZE
    assert ledger["published"]["cache"]["outputBytes"] >= SIZE*2 + 3*W*H
    for r in ledger.values():
        assert not r["scratch"]["leaks"] and not r["detached"]["leaks"]


def frame_aliases(a, b, s, shot):
    frames = {}

    def snap(label, expected):
        current = a.call("frame.stats", space=s)
        listing = a.call("frame.list", space=s)["frames"]
        frames[label] = dict(stats=current, sources=[row["sourceId"] for row in listing])
        assert len(listing) == current["frames"] == expected
        assert current["blocks"] == int(expected > 0)
        if expected:
            assert len(set(frames[label]["sources"])) == 1
            assert current["pixelBytes"] >= SIZE
        else:
            assert current["pixelBytes"] == 0
        return current

    first = snap("one", 1)
    clone = b.call("frame.get", space=s, frame=shot["frame"], delivery={"encoding":"none"})
    crop = a.call("frame.get", space=s, frame=clone["frame"],
                  delivery={"encoding":"none", "crop":dict(x=19, y=23, width=111, height=43)})
    assert snap("three", 3)["pixelBytes"] == first["pixelBytes"]
    assert a.call("frame.release", space=s, frame=shot["frame"])["released"]
    assert b.call("frame.release", space=s, frame=clone["frame"])["released"]
    assert snap("oneLeft", 1)["pixelBytes"] == first["pixelBytes"]
    restored = b.call("frame.get", space=s, frame=crop["frame"], delivery={"encoding":"rgba"})
    frames["restored"] = check_pixels(restored)
    assert restored["rgba"] == shot["rgba"]
    for image in (crop, restored):
        assert a.call("frame.release", space=s, frame=image["frame"])["released"]
    snap("released", 0)
    return frames


def repeat(a, target, mcp):
    tests = mcp["renders"] = {}
    for name, keys, area in (("rebuilt","abc",None), ("warm","abc",None), ("original","a",None),
                             ("alias","b",None), ("negative","c",None),
                             ("region","abc",(23,31,113,76))):
        req = {} if keys == "abc" else {"layerKeys": list(keys)}
        if area:
            req["region"] = dict(zip(("x","y","width","height"), area))
        shot = observe(a, target, **req)
        tests[name] = dict(**check_pixels(shot, keys, area), stats=shot["stats"])
        assert shot["stats"]["renders"] == 1
        assert shot["stats"]["bytes"] == len(keys) * 5 * (area[2]*area[3] if area else W*H)
        a.call("frame.release", space=target["space"], frame=shot["frame"])
        r = a.call("runtime.resources")
        tests[name].update(subset(r, "creates", "hits", "requests", "idleBytes", "bytes"))
        assert r["detached"]["bytes"] == r["scratch"]["bytes"] == 0
    assert tests["rebuilt"]["creates"] == tests["warm"]["creates"] == 2
    assert tests["warm"]["hits"] == tests["rebuilt"]["hits"] + 2
    assert tests["rebuilt"]["rgba"] == tests["warm"]["rgba"] == mcp["cold"]["rgba"]


def wait_gate(owner, ready, gate):
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        if ready.done():
            ready.result()
            raise AssertionError("未到达 " + gate)
        if select.select([owner.stderr], [], [], .02)[0]:
            marker = owner.stderr.readline().strip()
            if marker == gate:
                break
            print(marker)
    else:
        raise TimeoutError(gate)


def compare_outputs(a, b, owner, gates, target):
    # Equal count and layout. Only the number of unique RGBA planes changes.
    pairs = {}
    gate = "PRISM_PUBLISHED"
    with concurrent.futures.ThreadPoolExecutor(1) as workers:
        for name, keys in (("alias", "ba"), ("copy", "ca")):
            gates[gate].unlink()
            before = b.call("runtime.resources")["cache"]["outputBytes"]
            ready = workers.submit(observe, a, target, layerKeys=list(keys))
            try:
                wait_gate(owner, ready, gate)
                during = sample(b, owner.pid)
            finally:
                gates[gate].touch()
            shot = ready.result(timeout=12)
            amount = during["cache"]["outputBytes"] - before
            pairs[name] = dict(**check_pixels(shot, keys), stats=shot["stats"], outputBytes=amount)
            assert a.call("frame.release", space=target["space"], frame=shot["frame"])["released"]
    assert pairs["alias"]["stats"]["bytes"] == pairs["copy"]["stats"]["bytes"] == W * H * 10
    difference = pairs["copy"]["outputBytes"] - pairs["alias"]["outputBytes"]
    print("extra output bytes for one RGBA copy", difference, flush=True)
    assert difference >= SIZE
    pairs["extraBytes"] = difference
    return pairs


def exercise(host, home, tmp, mcp):
    gates = {k: tmp/k for k in GATES}
    with serve(host, home, **gates) as owner, Client(host, home=home, mode="attach") as a, \
            Client(host, home=home, mode="attach") as b:
        a.call("env.create", environment=ENV)
        s = a.call("open", environment=ENV)["space"]
        created = a.call("create", plugin=NAME, space=s)
        target = dict(id=created["id"], space=s)
        mcp["composition"] = a.call("read", **target)
        assert a.call("env.flush", space=s)["savedRevision"] == created["revision"]
        ledger = mcp["resources"] = {}

        def record(label, op="runtime.resources"):
            ledger[label] = r = sample(b, owner.pid, op)
            print(label, r["bytes"], r["scratch"]["bytes"], r["detached"]["bytes"], r["cache"]["outputBytes"], flush=True)
            return r

        record("before")
        with concurrent.futures.ThreadPoolExecutor(1) as workers:
            ready = workers.submit(observe, a, target)
            try:
                for gate, label in zip(gates, ["twoLeases", "idle", "lastReader", "copyOnly", "published"]):
                    wait_gate(owner, ready, gate)
                    record(label)
                    if label in ("twoLeases", "idle"):
                        record("activeTrim" if label == "twoLeases" else "trimmed", "runtime.trim")
                    gates[gate].touch()
            finally:
                for gate in gates.values():
                    gate.touch()
            shot = ready.result(timeout=12)
        mcp["cold"] = dict(**check_pixels(shot), stats=shot["stats"])
        assert shot["stats"]["renders"] == 1 and shot["stats"]["bytes"] == 15 * W * H
        record("after")
        verify_ledger(ledger)
        mcp["frames"] = frame_aliases(a, b, s, shot)
        repeat(a, target, mcp)
        mcp["outputPairs"] = compare_outputs(a, b, owner, gates, target)
        record("reused")
        assert record("end", "runtime.trim")["bytes"] == 0
        assert b.call("read", **target) == mcp["composition"]
        return target["id"]


def zero_budget(host, home, identifier, mcp):
    with serve(host, home, CUTRANS_INSTANCE_BYTES="0") as owner, Client(host, home=home, mode="attach") as a:
        s = a.call("open", environment=ENV)["space"]
        target = dict(space=s, id=identifier)
        assert a.call("read", **target)["value"] == mcp["composition"]["value"]
        shot = observe(a, target)
        fallback = check_pixels(shot)
        assert fallback["rgba"] == mcp["cold"]["rgba"]
        a.call("frame.release", space=s, frame=shot["frame"])
        r = sample(a, owner.pid)
        mcp["zeroBudget"] = dict(**fallback, resources=r)
        assert r["budgetBytes"] == r["creates"] == r["bytes"] == 0 and r["rejected"] > 0
        assert r["scratch"]["peakBytes"] == 2*SIZE
        assert r["scratch"]["bytes"] == r["detached"]["bytes"] == 0


def desktop(desktop_app, host, home, tmp, identifier, gui):
    script = ";".join(["resize:1100x760", f"targets:{tmp}/start.json", "live:1",
                       f"id:composition/{identifier}", "live:4", f"targets:{tmp}/stage.json",
                       f"snap:{tmp}/stage.png", "id:tab/tasks", "id:runtime/resources",
                       f"targets:{tmp}/tasks.json", f"snap:{tmp}/tasks.png",
                       "id:runtime/trim", "live:0.2", f"snap:{tmp}/trim.png", f"targets:{tmp}/trim.json", "live:1.8",
                       "id:tab/stage", "live:0.6"])
    args = [desktop_app, "--studio", "--silent", "--environment", ENV,
            f"--nanoui-snapshot={tmp}/end.png", "--nanoui-script="+script]
    with subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                          env=dict(os.environ, CUTRANS_HOME=str(home))) as proc:
        def wait_file(name):
            deadline = time.monotonic() + 35
            while not (tmp/(name+".json")).exists():
                if time.monotonic() >= deadline or proc.poll() is not None:
                    raise TimeoutError(name)
                time.sleep(.02)
        try:
            wait_file("start")
            with Client(host, home=home, mode="attach") as client:
                spaces = client.call("env.list")["spaces"]
                print("attached", spaces, flush=True)
                s, = [x["space"] for x in spaces if x["environment"] == ENV]
                client.call("frame.watch", space=s, enabled=True)
                deadline = time.monotonic() + 4
                while time.monotonic() < deadline:
                    frames = client.call("frame.list", space=s)["frames"]
                    matches = [r for r in frames if r["desktop"] and r["id"] == identifier]
                    if matches:
                        break
                    time.sleep(.025)
                assert matches, frames
                gui["displayed"] = matches[0]
                gui["stage"] = sample(client, proc.pid)
                image = client.call("frame.get", space=s, frame=matches[0]["frame"], delivery={"encoding":"rgba"})
                wait_file("trim")
                gui["trim"] = sample(client, proc.pid)
                print("gui ledgers", gui["stage"]["bytes"], gui["trim"]["bytes"], flush=True)
                kept = client.call("frame.get", space=s, frame=image["frame"], delivery={"encoding":"rgba"})
                client.call("frame.watch", space=s, enabled=False)
                for x in (kept, image):
                    client.call("frame.release", space=s, frame=x["frame"])
        finally:
            out, err = proc.communicate(timeout=30)
            if proc.returncode:
                print(err[-1000:])
            for name in ("stage", "tasks", "trim", "end"):
                path = tmp/(name+".png")
                if path.exists():
                    shutil.copyfile(path, Path(os.environ["CUTRANS_PROOF_DIR"])/path.name)
            assert proc.returncode == 0
    gui["first"] = check_pixels(image)
    gui["afterTrim"] = check_pixels(kept)
    gui["summary"] = subset(json.loads(out), "services", "space", "route", "id", "revision", "message", "layoutIssue")
    for name in ("stage", "tasks"):
        items = json.loads((tmp/(name+".json")).read_text())
        gui[name+"Controls"] = [row for row in items if row["id"] in ("runtime/trim", "runtime/resources", "image/stage")]
    assert gui["summary"]["id"] == identifier and gui["summary"]["route"] == "stage"
    assert not gui["summary"]["message"] and not gui["summary"]["layoutIssue"]
    assert gui["displayed"]["player"] == NAME and gui["displayed"]["surface"] == "image/stage"
    assert gui["displayed"]["revision"] == gui["summary"]["revision"]
    assert gui["first"]["rgba"] == gui["afterTrim"]["rgba"]
    assert gui["stage"]["idleBytes"] > 0 and gui["trim"]["bytes"] == 0
    assert gui["trim"]["destroys"] > gui["stage"]["destroys"]
    assert gui["stageControls"][0]["pixels"]["w"] == gui["first"]["width"]
    assert gui["stageControls"][0]["pixels"]["h"] == gui["first"]["height"]
    assert any(row["available"] and row["id"] == "runtime/trim" for row in gui["tasksControls"])
    print("desktop", gui["first"], flush=True)


def run(release, tmp, result):
    sdk = release/"SDK"
    exe = release/"Cutrans 0.49.app"/"Contents"/"MacOS"
    host, desktop_app = exe/"cutrans-headless", exe/"cutrans"
    result.update(host=sha(host.read_bytes()), desktop=sha(desktop_app.read_bytes()))
    sys.path.insert(0, str(sdk))
    global Client
    from client import Client, install_services
    pkg, home = tmp/(NAME+".cti"), tmp/"home"
    subprocess.run([sys.executable, "-B", sdk/"pack.py", HERE/NAME, pkg,
                    "--lib", sdk/"deps"/"ct.layers"], cwd=tmp, check=True)
    result["package"] = sha(pkg.read_bytes())
    result["services"] = install_services(host, home, release/"Plugins", services=["gui", "mcp"])
    with Client(host, home=home, mode="isolated") as client:
        for path in (release/"Plugins"/"ct.layers.cti", pkg):
            client.call("install", path=str(path))
    identifier = exercise(host, home, tmp, result["mcp"])
    zero_budget(host, home, identifier, result["mcp"])
    desktop(desktop_app, host, home, tmp, identifier, result["gui"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--release", type=Path, required=True)
    args = parser.parse_args()
    if not __debug__:
        parser.error("复验需要开启 Python 断言")
    result = dict(ok=False, mcp={}, gui={})
    try:
        with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as work:
            run(args.release.resolve(), Path(work), result)
        result["ok"] = True
    finally:
        (Path(os.environ["CUTRANS_PROOF_DIR"])/"report.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n")
