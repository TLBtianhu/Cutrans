"""Exercise portable integral images through the release SDK only."""
import argparse
from functools import lru_cache
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import statistics
import struct
import subprocess
import sys
import tempfile
import time

SOURCE = Path(__file__).resolve().parent
KERNEL = "lab.integral"
LIB = "lab.table"
LIGHT = "lab.light"
EDGE = "lab.contrast"
SIZE = 3073 * 3073 * 4
ENV = "环纹测量"


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def build(sdk, tmp):
    def pack(src, name, *flags):
        path = tmp / (name + ".cti")
        subprocess.run([sys.executable, "-B", sdk / "pack.py", src, path, *flags],
                       check=True, timeout=180, cwd=tmp)
        return path

    for name in (KERNEL, LIB, LIGHT, EDGE):
        shutil.copytree(SOURCE / name, tmp / name)
    shutil.copyfile(SOURCE / "table.zig", tmp / "table.zig")

    def variant(package, bias):
        path = tmp / f"{package}-{bias}"
        shutil.copytree(tmp / package, path)
        kernel = path / "plugin.zig"
        original = kernel.read_text()
        edited = original.replace("const bias: u32 = 0;", f"const bias: u32 = {bias};")
        assert original != edited
        kernel.write_text(edited)
        return path

    kernel = ("--lib", tmp / KERNEL)
    deps = ("--lib", tmp / LIB, *kernel)
    return {KERNEL: pack(tmp / KERNEL, KERNEL),
            LIB: pack(tmp / LIB, LIB, *kernel),
            LIGHT: pack(tmp / LIGHT, LIGHT, *deps),
            EDGE: pack(tmp / EDGE, EDGE, *deps),
            "provider17": pack(variant(LIB, 17), "provider17", *kernel),
            "kernel91": pack(variant(KERNEL, 91), "kernel91")}


@lru_cache(maxsize=64)
def reference(plugin, phase, x, y, bias):
    # No integral image. Sum every source pixel, including both halves
    # independently for signed horizontal differences.
    def cell(col, row):
        result = 0
        for j in range(row, row + 8):
            for i in range(col, col + 8):
                n = (((i - 1664)**2 + (j - 1600)**2) // 32 + phase + bias) % 256
                result += -n if plugin == EDGE and i < col + 4 else n
        return result

    return [cell(x + i * 8, y + j * 8) for j in range(16) for i in range(32)]


def observe(c, space, item, plugin, x=1536, y=1536, phase=23, bias=0, probe="none"):
    start = time.perf_counter_ns()
    reply = c.call("observe", space=space, id=item, request=dict(x=x, y=y, probe=probe), stats=True)
    elapsed = (time.perf_counter_ns() - start) / 1e6
    assert reply["stats"]["renders"] == 1, reply["stats"]
    cells = reply["value"]["cells"]
    assert cells == reference(plugin, phase, x, y, bias), (plugin, phase, x, y, bias, cells[:3])
    return dict(ms=round(elapsed, 4), cells=len(cells),
                sha256=sha256(struct.pack("<512i", *map(int, cells))).hexdigest())


def rss(pid):
    return int(subprocess.check_output(["ps", "-o", "rss=", "-p", str(pid)])) * 1024


def snapshot(c, count, op="runtime.resources"):
    r = c.call(op, instances="all")
    assert len(r["entries"]) == r["idle"] == count, r
    assert r["active"] == r["leases"] == r["destroying"] == r["creating"] == 0, r
    assert r["idleBytes"] == r["bytes"] == r["managedBytes"] == count * SIZE, r
    assert r["knownBytes"] == r["estimatedBytes"] == r["unknownCount"] == 0, r
    assert r["device"]["callbacks"] == r["failures"] == 0, r
    for row in r["entries"]:
        assert row["provider"] == LIB and row["mode"] == "shared" and row["bytes"] == row["managedBytes"] == SIZE, row
    return {k: r[k] for k in ("requests", "creates", "hits", "destroys", "rejected", "idle",
                              "leases", "bytes", "managedBytes", "peakBytes", "budgetBytes", "waits",
                              "entries", "trimmed") if k in r}


def trim(c, n):
    r = snapshot(c, 0, "runtime.trim")
    assert r["trimmed"] == n and r["destroys"] == r["creates"], r
    return r


def same_table(before, after, hits):
    first, = before["entries"]
    last, = after["entries"]
    assert first["digest"] == last["digest"] and first["createNs"] == last["createNs"]
    assert last["hits"] == first["hits"] + hits, (first, last)


def measure(c, s, a, b):
    initial = snapshot(c, 0)
    assert initial["requests"] == 0, initial
    pid = c.process.pid
    memory = dict(beforeFirstCall=rss(pid))
    first = observe(c, s, a, LIGHT)
    prepared = snapshot(c, 1)
    memory["firstIdle"] = rss(pid)
    assert prepared["creates"] == 1 and prepared["hits"] == 0
    second = observe(c, s, b, EDGE)
    shared = snapshot(c, 1)
    assert shared["creates"] == 1 and shared["hits"] == 1
    same_table(prepared, shared, 1)
    memory["bothConsumers"] = rss(pid)
    trim(c, 1)

    # Take the first call of each package out of this comparison. Now both
    # consumers are loaded, but there is no reusable instance left.
    memory["beforeRebuild"] = rss(pid)
    rounds = []
    for i in range(7):
        before = snapshot(c, 0)
        cold = observe(c, s, a, LIGHT)
        warm = observe(c, s, a, LIGHT)
        assert cold["sha256"] == warm["sha256"] == first["sha256"]
        different = observe(c, s, b, EDGE, x=2816, y=2944)
        after = snapshot(c, 1)
        assert after["creates"] == before["creates"] + 1
        assert after["hits"] == before["hits"] + 2
        if i == 0:
            memory["idle"] = rss(pid)
        freed = trim(c, 1)
        if i == 0:
            memory["trimmed"] = rss(pid)
        rounds.append(dict(cold=cold["ms"], warm=warm["ms"], other=different["ms"]))
    medians = {k: statistics.median(row[k] for row in rounds) for k in rounds[0]}
    # Change only the composition input while retaining the query window.
    # Undo must find the first phase again.
    rebuilt = observe(c, s, b, EDGE)
    assert rebuilt["sha256"] == second["sha256"]
    revision = c.call("env.status", space=s)["revision"]
    c.call("write", space=s, id=b, revision=revision, values=dict(phase=0))
    changed = observe(c, s, b, EDGE, phase=0)
    assert changed["sha256"] != second["sha256"]
    keyed = snapshot(c, 2)
    memory["twoPhases"] = rss(pid)
    assert keyed["creates"] == freed["creates"] + 2
    assert len({r["digest"] for r in keyed["entries"]}) == 1
    c.call("undo", space=s, revision=revision + 1)
    restored = observe(c, s, b, EDGE)
    assert restored["sha256"] == second["sha256"]
    assert snapshot(c, 2)["hits"] == keyed["hits"] + 1
    trim(c, 2)
    memory["bothTrimmed"] = rss(pid)
    return dict(initial=initial, firstLight=first, firstContrast=second, prepared=prepared,
                shared=shared, roundsMs=rounds, mediansMs=medians, rssBytes=memory,
                afterRebuild=rebuilt, changed=changed, restored=restored, keyed=keyed)


def versions(c, s, a, cti, changed, bias):
    def pinned(space, name):
        folder = cti.parent / f"{name}-{bias}"
        c.call("env.export", space=space, path=str(folder))
        return json.loads((folder / "environment.json").read_bytes())["plugins"]

    old = observe(c, s, a, LIGHT)
    original = pinned(s, "original")
    before = snapshot(c, 1)
    assert c.call("install", path=str(cti))["name"] == changed
    other = c.call("blank")["space"]
    item = c.call("create", space=other, plugin=LIGHT)["id"]
    c.call("create", space=other, plugin=EDGE)
    new = observe(c, other, item, LIGHT, bias=bias)
    updated = pinned(other, "updated")
    # When KERNEL changes the provider and both consumer CTIs stay identical.
    assert updated.keys() == original.keys()
    assert {k for k in updated if updated[k] != original[k]} == {changed}, (updated, original)
    assert old["sha256"] != new["sha256"]
    assert observe(c, s, a, LIGHT)["sha256"] == old["sha256"]
    both = snapshot(c, 2)
    assert len({r["digest"] for r in both["entries"]}) == 2
    assert both["creates"] == before["creates"] + 1 and both["hits"] == before["hits"] + 1
    c.call("close", space=other)
    closed = snapshot(c, 2)
    assert closed["destroys"] == both["destroys"]
    c.call("uninstall", plugin=changed, digest=json.loads(cti.read_text())["sha256"])
    left = snapshot(c, 1)
    assert left["destroys"] == closed["destroys"] + 1, left
    same_table(before, left, 1)
    assert observe(c, s, a, LIGHT)["sha256"] == old["sha256"]
    restored = snapshot(c, 1)
    same_table(left, restored, 1)
    assert restored["creates"] == both["creates"] and restored["hits"] == both["hits"] + 1
    trim(c, 1)
    return dict(old=old, newer=new, changed=changed, original=original, updated=updated,
                simultaneous=both, closed=closed, afterUninstall=left, restored=restored)


def disabled(Client, host, home, a, b, measured):
    client = Client(host, home=home, mode="isolated")
    client.env["CUTRANS_INSTANCE_BYTES"] = "0"
    with client as c:
        s = c.call("open", environment=ENV)["space"]
        assert snapshot(c, 0)["budgetBytes"] == 0
        left = observe(c, s, a, LIGHT)
        right = observe(c, s, b, EDGE)
        assert left["sha256"] == measured["firstLight"]["sha256"]
        assert right["sha256"] == measured["firstContrast"]["sha256"]
        observe(c, s, b, EDGE, x=0, y=0)
        r = snapshot(c, 0)
        assert r["creates"] == r["peakBytes"] == 0 and r["rejected"] == 3, r
        return dict(light=left, contrast=right, resources=r)


def concurrent(Client, host, home, a, b):
    from concurrent.futures import ThreadPoolExecutor
    import threading
    with subprocess.Popen([host, "serve"], env=dict(os.environ, CUTRANS_HOME=str(home)),
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as server:
        def query(op, **args):
            server.stdin.write(json.dumps(dict(op=op, args=args)) + "\n")
            server.stdin.flush()
            return json.loads(server.stdout.readline())

        assert query("runtime.resources")["requests"] == 0
        with Client(host, home=home, mode="attach") as c, Client(host, home=home, mode="attach") as d:
            s = c.call("open", environment=ENV)["space"]
            assert d.call("open", environment=ENV)["space"] == s
            observe(c, s, a, LIGHT)
            observe(d, s, b, EDGE)
            gate = threading.Barrier(2, timeout=10)

            def submit(client, item, plugin):
                gate.wait()
                return observe(client, s, item, plugin, x=17, y=103, probe="verify")

            with ThreadPoolExecutor(2) as pool:
                for _ in range(4):
                    before = trim(c, 1)
                    workers = [pool.submit(submit, c, a, LIGHT), pool.submit(submit, d, b, EDGE)]
                    transit = overlap = None
                    while not any(f.done() for f in workers):
                        r = query("runtime.resources")
                        if not transit and r["creating"] and r["waiting"] and r["managedBytes"] == SIZE:
                            transit = query("runtime.trim")
                        if r["active"] == 1 and r["leases"] == 2:
                            overlap = query("runtime.trim", instances="all")
                            break
                    outputs = [f.result() for f in workers]
                    end = snapshot(c, 1)
                    assert end["creates"] == before["creates"] + 1
                    assert end["hits"] == before["hits"] + 1
                    if (transit and transit["creating"] and transit["waiting"]
                            and overlap and overlap["leases"] == 2):
                        break
            assert transit and transit["creating"] == 1 and transit["waiting"] == 1, transit
            assert transit["trimmed"] == 0 and transit["bytes"] == transit["managedBytes"] == SIZE, transit
            assert overlap and overlap["trimmed"] == 0 and overlap["leases"] == 2, overlap
            assert overlap["active"] == 1 and overlap["bytes"] == overlap["activeBytes"] == SIZE
            row, = overlap["entries"]
            assert row["leases"] == 2 and row["managedBytes"] == SIZE and row["mode"] == "shared"
            assert end["waits"] > before["waits"], end
            # Leave one idle table at shutdown to exercise the runtime owner.
        server.stdin.close()
        assert server.wait(timeout=20) == 0
        return dict(exit=server.returncode, outputs=outputs, final=end,
                    overlap={k: overlap[k] for k in ("active", "leases", "activeBytes", "trimmed", "entries")},
                    during={k: transit[k] for k in ("creating", "waiting", "trimmed", "bytes", "managedBytes", "leases")})


def gui(Client, host, desktop, home, tmp, proof, a, b, rev):
    def rows(key):
        return {r["id"]: r for r in json.loads((tmp / (key + ".json")).read_text())}

    # The running desktop owns this profile. Attach an independent MCP
    # session after both stage images are displayed but before the GUI trim.
    script = [
        "resize:1040x700", f"id:composition/{a}", "live:0.4",
        f"targets:{tmp}/light.json", f"snap:{tmp}/light.png",
        f"id:composition/{b}", "live:0.4",
        f"targets:{tmp}/contrast.json", f"snap:{tmp}/contrast.png",
        "id:tab/tasks", "id:runtime/resources", "live:0.2",
        f"snap:{tmp}/idle.png", f"targets:{tmp}/idle.json", "live:1.6",
        "id:runtime/trim", "live:0.25", f"targets:{tmp}/empty.json",
    ]
    cmd = [desktop, "--studio", "--silent", "--environment", ENV, "--nanoui-dark",
           f"--nanoui-snapshot={tmp}/empty.png", "--nanoui-script=" + ";".join(script)]
    with subprocess.Popen(cmd, env=dict(os.environ, CUTRANS_HOME=str(home)),
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as proc:
        deadline = time.monotonic() + 60
        while not (tmp / "idle.json").is_file():
            if proc.poll() is not None:
                raise RuntimeError(proc.communicate())
            if time.monotonic() > deadline:
                proc.kill()
                raise TimeoutError("桌面未进入运行资源页")
            time.sleep(.01)
        with Client(host, home=home, mode="attach") as c:
            s = c.call("open", environment=ENV)["space"]
            attached = snapshot(c, 1)
            assert attached["creates"] == 1 and attached["hits"] >= 1, attached
            assert c.call("env.status", space=s)["revision"] == rev
            current = observe(c, s, b, EDGE)
            assert snapshot(c, 1)["hits"] == attached["hits"] + 1
        try:
            stdout, stderr = proc.communicate(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            raise
        assert proc.returncode == 0, (stdout, stderr)
    result = json.loads(stdout)
    assert result["id"] == b and result["revision"] == rev and result["route"] == "tasks"
    assert not result["layoutIssue"] and result["device"]["callbacks"] == 0
    for key, title in (("light", "格点亮度"), ("contrast", "左右反差")):
        stage = rows(key)
        assert stage["stage/views"]["value"] == title
        assert stage["image/stage"]["visiblePixels"]["w"] > 0
        assert stage["field/phase"]["value"] == "23"
    idle, empty = rows("idle"), rows("empty")
    assert "闲置 1" in idle["runtime/summary"]["value"] and "36.0MiB" in idle["runtime/usage"]["value"]
    assert "闲置 0" in empty["runtime/summary"]["value"] and "实例 0B" in empty["runtime/usage"]["value"]
    hashes = {}
    for name in ("light.png", "contrast.png", "idle.png", "empty.png"):
        assert (tmp / name).read_bytes().startswith(b"\x89PNG")
        hashes[name] = digest(tmp / name)
        shutil.copyfile(tmp / name, proof / name)
    assert len(set(hashes.values())) == 4
    return dict(ok=True, id=b, revision=rev, screenSha256=hashes, attached=attached, observed=current,
                idle=idle["runtime/usage"]["value"], trimmed=empty["runtime/usage"]["value"],
                callbacks=result["device"]["callbacks"])


def run(release, tmp, proof):
    proof.mkdir(exist_ok=True)
    os.environ["TMPDIR"] = str(tmp)
    os.environ["CUTRANS_INSTANCE_BYTES"] = str(2 * SIZE)
    sdk = release / "SDK"
    sys.path.insert(0, str(sdk))
    from client import Client, install_services
    app = release / "Cutrans 0.49.app/Contents/MacOS"
    host, desktop = app / "cutrans-headless", app / "cutrans"
    home = tmp / "profile"
    cti = build(sdk, tmp)
    installed = install_services(host, home, release / "Plugins", services=["gui", "mcp"])
    with Client(host, home=home, mode="isolated") as c:
        for name in (KERNEL, LIB, LIGHT, EDGE):
            assert c.call("install", path=str(cti[name]))["name"] == name
        c.call("env.create", environment=ENV)
        space = c.call("open", environment=ENV)["space"]
        a = c.call("create", space=space, plugin=LIGHT)["id"]
        b = c.call("create", space=space, plugin=EDGE)["id"]
        measured = measure(c, space, a, b)
        print("cold, warm, other", measured["mediansMs"], flush=True)
        switched = versions(c, space, a, cti["provider17"], LIB, 17)
        dependency = versions(c, space, a, cti["kernel91"], KERNEL, 91)
        saved = c.call("env.flush", space=space)
        assert saved["revision"] == saved["savedRevision"] and not saved["pending"] and not saved["error"]
    fallback = disabled(Client, host, home, a, b, measured)
    race = concurrent(Client, host, home, a, b)
    print("concurrent", race["during"], flush=True)
    screenshots = gui(Client, host, desktop, home, tmp, proof, a, b, saved["revision"])
    summary = dict(ok=True, desktop=digest(desktop), host=digest(host),
                   gui={k: screenshots[k] for k in ("ok", "revision", "idle", "trimmed", "callbacks")},
                   mcp=dict(ok=True, cells=512, bytes=SIZE, initialCreates=measured["shared"]["creates"],
                            initialHits=measured["shared"]["hits"], mediansMs=measured["mediansMs"],
                            idleAfterRemoval={r["changed"]: r["afterUninstall"]["idle"] for r in (switched, dependency)},
                            zeroBudgetRejects=fallback["resources"]["rejected"],
                            concurrent=race["during"], concurrentLeases=race["overlap"]["leases"]))
    report = dict(summary=summary, **summary, installed=installed,
                  method="每次 observe(stats=true) 都验证 512 格。冷暖时间包含 MCP 往返和解析，首次加载单列。RSS 为整个宿主进程的采样。",
                  packages={k: digest(v) for k, v in cti.items()}, measured=measured,
                  switched=switched, dependency=dependency, fallback=fallback, race=race, screens=screenshots)
    (proof / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    print(json.dumps(summary, ensure_ascii=False), proof / "report.json")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("验收需启用 Python 断言")
    parser = argparse.ArgumentParser()
    parser.add_argument("--release", type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as scratch:
        run(args.release.resolve(), Path(scratch), Path(os.environ["CUTRANS_PROOF_DIR"]) / "shared")
