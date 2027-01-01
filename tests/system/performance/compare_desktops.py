"""Apple Silicon comparison of two signed releases and their own published services.

    python3 -B tools/dev_task.py run NAME -- python3 -B tests/system/performance/compare_desktops.py baseline
    python3 -B tools/dev_task.py run NAME -- python3 -B tests/system/performance/compare_desktops.py compare
    python3 -B tools/dev_task.py run NAME -- python3 -B tests/system/performance/compare_desktops.py verify

Uses the preceding benchmark's user actions, process metrics and independent RGBA oracle.
Both releases start with clean temporary profiles. No window is shown on the user desktop.
"""
import argparse
import base64
from contextlib import ExitStack
import importlib.util
import json
import math
from pathlib import Path
from statistics import median
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from performance import desktop_actions as bench
from performance.desktop_actions import LEVELS, MB, NS, PLUGIN, PROOF, ROOT, SCRATCH, SIZES, digest, sha, store

BUILDS = {37: 88, 38: 89}
FRONTENDS = {"ct.gui", "ct.ui.schema", "ct.ui.canvas", "ct.mcp"}
ACCESS = ("scalar", "count", "at", "byKey", "missing", "select", "selectMissing")
PATHS = ("99", "@r99", "99999", "@r99999")
SHAPES = ("raw", "one", "two")
PROBE_ROUNDS = 40
SWITCHES = ("inspector", "stage") * 6
# A 1x1 request selects an assertion by time. The regular desktop image is
# unchanged. For each row count we check exactly the same object via at/byKey.
SOURCE = """
#include "Cutrans.h"
#include <string.h>
CTV ct_render(CT *c, CTV v) {
    const int w = c->number(c->get(c->request,"width"));
    const int h = c->number(c->get(c->request,"height"));
    int z = c->number(c->get(v,"level"));
    if (w == 1 && h == 1) {
        const int op = c->number(c->get(c->request,"t"));
        if (op >= 1 && op <= 4) {
            CTV rows = c->get(v, "tracks");
            if (op == 1 && c->count(rows) >= 100) z++;
            if (op == 2 || op == 3) {
                CTV row = op == 2 ? c->at(rows,99) : c->byKey(rows,"r99");
                const char *name = row ? c->text(c->get(row,"name")) : 0;
                if (name && !strcmp(name, "Track 000099")) z += op;
            }
            if (op == 4 && !c->byKey(rows,"missing")) z += 4;
        } else if (op == 5 || op == 6) {
            CTV q = c->object(c), keys = c->array(c);
            c->append(c, keys, c->str(c, op == 5 ? "r99" : "missing"));
            c->put(c, q, "keys", keys);
            CTV result = c->selectKeys(c, "/tracks", q);
            if (result && op == 6 && !c->count(result)) z += op;
            if (result && op == 5 && c->count(result) == 1) {
                const char *key = c->text(c->at(result, 0));
                if (key && !strcmp(key, "r99")) z += op;
            }
        }
    }
    void *out;
    CTV image = c->buffer(c,(size_t)w*h*4,&out);
    if (!image) return 0;
    uint8_t *p = out;
    for (int y = 0; y < h; ++y) for (int x = 0; x < w; ++x) {
        *p++ = z; *p++ = x * 255 / w; *p++ = y * 255 / h; *p++ = 255;
    }
    return image;
}
"""


def frozen(abi):
    release = ROOT / f"out/Cutrans 0.{abi} · 构建 {BUILDS[abi]}"
    app = release / f"Cutrans 0.{abi}.app"
    gui = app / "Contents/MacOS/cutrans"
    meta = json.loads((release/"frozen.json").read_bytes())
    assert meta["version"] == f"Cutrans 0.{abi}.0 ({BUILDS[abi]})"
    subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", app], check=True)
    assert sha(gui) == meta["binary"] and sha(gui.with_name("cutrans-headless")) == meta["headless"]
    assert sha(release/f"Cutrans-SDK-0.{abi}.zip") == meta["archive"]
    for path, expected in meta["sdk"].items():
        assert sha(release/"SDK"/path) == expected, path
    providers = {p: sha(release/"Plugins"/(p+".cti")) for p in sorted(FRONTENDS)}
    return release, gui, dict(banner=meta["version"], binary=meta["binary"], headless=meta["headless"],
                              sdk=meta["archive"], serviceSHA=providers)


class Signed(bench.Desktop):
    def __init__(self, abi, work):
        self.abi = abi
        self.release, self.gui, self.record = frozen(abi)
        self.cli = self.gui.with_name("cutrans-headless")
        self.sdk = self.release/"SDK"
        spec = importlib.util.spec_from_file_location("client"+str(abi), self.sdk/"client.py")
        sdk = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sdk)
        self.client = sdk.Client
        self.base = work/f"v{abi}"
        self.base.mkdir()
        self.env = bench.setup(self.base)
        start = NS()
        installed = sdk.install_services(self.cli, self.base/"profile", self.release/"Plugins",
                                         env=self.env.copy(), services=["gui", "mcp"])
        self.record.update(serviceInstallMs=(NS()-start)/1e6, installed=installed, datasets={})
        assert set(installed) == FRONTENDS
        with self.connect() as c:
            self.pack(c, self.sdk/"media")
            self.pack(c, self.base/PLUGIN, bench.manifest(abi))
            for size in SIZES:
                name = f"Rows{size}"
                c.call("env.create", environment=name)
                space = c.call("open", environment=name)["space"]
                data = bench.values(size)
                self.record["datasets"][name] = digest(json.dumps(data, sort_keys=True).encode())
                assert c.call("create", space=space, plugin=PLUGIN, values=data, title="Bench")["id"] == 1
                assert c.call("env.flush", space=space)["savedRevision"] == 1
                c.call("close", space=space)

    def pack(self, client, source, manifest=None):
        output = self.base/(source.name+".cti")
        args = [sys.executable, "-B", self.sdk/"pack.py", source, output]
        if manifest:
            source.mkdir()
            (source/"plugin.c").write_text(SOURCE)
            store(source/"plugin.json", manifest)
            args += ["--lib", self.sdk/"media"]
        subprocess.run(args, cwd=self.base, env=self.env, stdout=subprocess.DEVNULL, check=True)
        self.record.setdefault("fixtureSHA", {})[source.name] = sha(output)
        client.call("install", path=str(output))


def desktop(app, scene, label, proof):
    """Run an actual NanoUI window offscreen. Only CPU/memory are sampled while idle."""
    with tempfile.TemporaryDirectory(dir=app.base) as folder:
        tmp = Path(folder)
        markers, steps = {}, []

        def mark(name, *actions):
            markers[name] = tmp/(name+".json")
            steps.extend(actions)
            steps.append(f"targets:{markers[name]}")

        resize = scene in ("same", "vary")
        size = 100 if resize or scene == "switch" else None if scene == "home" else scene
        mark("start")
        mark("ready", "live:0.09")
        mark("rest", "live:0.19")
        mark("control")
        mark("settle", "wait:0")
        mark("frames", "wait:1.99166")
        if resize:
            widths = (1240, 1280) if scene == "vary" else (1280, 1280)
            mark("resized", *(f"resize:{w}x800" for w in widths*12))
        elif scene == "switch":
            for i, tab in enumerate(SWITCHES):
                mark(f"switch{i}", f"id:tab/{tab}")
        elif size:
            for value in LEVELS:
                mark(f"edit{value}", "id:field/level", f"type:{value}", "key:enter")
            for key in ("r2", "r3"):
                mark(key, f"id:row/tracks/@{key}")
        mark("done", "live:0.06")
        mark("capture", "live:0.04")
        snap = tmp/"last.png"
        cmd = app.command(size, steps, snap)
        env = app.env if size else bench.setup(tmp)
        outside = bench.background()
        start = time.time_ns()
        with subprocess.Popen(cmd, env=env, cwd=app.base, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as p:
            try:
                bench.until(p, markers["ready"].is_file, 25)
                time.sleep(.015)
                t0, m0 = NS(), bench.system_sample(p.pid)
                time.sleep(.12)
                m1, t1 = bench.system_sample(p.pid), NS()
                assert not markers["rest"].exists()
                bench.until(p, markers["done"].is_file, 35)
                m2 = bench.system_sample(p.pid)
                assert not markers["capture"].exists()
                state = bench.finish(p)
            finally:
                if p.poll() is None:
                    p.kill()
                    p.wait()
        ts = dict(zip(markers, bench.timed_files(markers.values())))
        assert 0 < ts["start"] - start < ts["capture"] - start
        assert m0["n"] == m1["n"] == m2["n"] == state["windows"] == 1

        def between(a, b):
            return (ts[b]-ts[a])/1e6

        result = dict(abi=app.abi, scene=scene, label=label, firstMs=(ts["start"]-start)/1e6,
                      beforeMiB=m1["charge"]/MB, afterMiB=m2["charge"]/MB, rssMiB=m2["rss"]/MB,
                      peakMiB=m2["peakCharge"]/MB, stampMs=between("rest", "control"),
                      idleCorePct=(m1["cpuNs"]-m0["cpuNs"])*100/(t1-t0), idleWindowMs=(t1-t0)/1e6,
                      settleMs=between("control", "settle"), forced120Ms=between("settle", "frames"),
                      route=state["route" if app.abi == 38 else "tab"], services=state["services"],
                      viewReads=state["viewReads"], viewWrites=state["viewWrites"],
                      shotSHA=sha(snap), revision=state["revision"], outside=outside)
        for svc in ("gui", "schema", "canvas"):
            assert (state["services"][svc]["calls"] > 0) == bool(size), state
        if size:
            assert state["id"] == 1 and state["zone"] == "space"
            rows = {k: json.loads(path.read_bytes()) for k, path in markers.items()}

            def target(marker, name):
                match, = [row for row in rows[marker] if row["id"] == name]
                return match

            assert target("start", "field/level")["value"] == "31"
            result["rowCount"] = sum(r["id"].startswith("row/tracks/") for r in rows["frames"])
            assert 4 <= result["rowCount"] <= 12
            if resize:
                result["resizeMs"] = between("frames", "resized")
            elif scene == "switch":
                prev = "frames"
                result.update(inspectorMs=[], stageMs=[])
                for i, tab in enumerate(SWITCHES):
                    marker = f"switch{i}"
                    assert target(marker, "tab/"+tab)["selected"]
                    assert target(marker, "field/level")["value"] == "31"
                    result[tab+"Ms"].append(between(prev, marker))
                    prev = marker
            else:
                prev, edits = "frames", []
                for value in LEVELS:
                    marker = f"edit{value}"
                    assert target(marker, "field/level")["value"] == str(value)
                    edits.append(between(prev, marker))
                    prev = marker
                for key in ("r2", "r3"):
                    assert target(key, "row/tracks/@"+key)["selected"]
                result.update(editsMs=edits, selectMs=[between(prev, "r2"), between("r2", "r3")])
                with app.connect() as c:
                    space = c.call("open", environment=f"Rows{size}")["space"]
                    level = c.call("read", space=space, id=1, path="/level")
                    assert level["revision"] == state["revision"] and level["value"] == LEVELS[-1]
                    tail = c.call("read", space=space, id=1, path=f"/tracks/@r{size-1}/name")
                    assert tail["value"] == f"Track {size-1:06d}"
        else:
            assert state["zone"] == "home" and state["revision"] == -1 and state["packages"] == 0
        if label == "r0":
            (proof/f"v{app.abi}-{scene}.png").write_bytes(snap.read_bytes())
        print(app.abi, scene, label, f"first {result['firstMs']:.2f} ms",
              f"edits {median(result.get('editsMs', [0])):.2f} ms", f"charge {result['afterMiB']:.1f} MiB",
              flush=True)
        return result


def targets(app, client):
    # Keep this additional schema out of the desktop process entirely.
    manifest = bench.manifest(app.abi)
    manifest["name"] = "bench.shapes"
    fields = manifest["schema"]["fields"]
    del fields["tracks"]
    item = dict(type="integer")
    for name in SHAPES:
        fields[name] = dict(type="array", items=item)
        item = dict(type="object", fields={"value": item})
    app.pack(client, app.base/manifest["name"], manifest)
    cases = {n: (client.call("open", environment=f"Rows{n}")["space"], 1) for n in SIZES}
    space = client.call("blank")["space"]
    inputs = list(range(SIZES[-1]))
    for name in SHAPES:
        values = dict(level=31, raw=[], one=[], two=[])
        values[name] = inputs
        app.record["datasets"][name] = digest(json.dumps(values, sort_keys=True).encode())
        x = client.call("create", space=space, plugin=manifest["name"], title=name, values=values)
        cases[name] = (space, x["id"])
        if name != SHAPES[-1]:
            inputs = [{"value": v} for v in inputs]
    return cases


def probe(apps, rounds):
    # One MCP process per version. Alternate order per pair, reverse table order,
    # and rotate the first access mode between rounds.
    runs, reads = [], []
    with ExitStack() as stack:
        clients = {a: stack.enter_context(app.connect()) for a, app in apps.items()}
        cases = {a: targets(app, clients[a]) for a, app in apps.items()}
        keys = [*SIZES, *SHAPES]
        versions = list(apps)
        for i in range(rounds+1):
            for key in keys[::(-1 if i % 2 else 1)]:
                operations = list(range(len(ACCESS))) if key in SIZES else [0]
                offset = i % len(operations)
                for op in operations[offset:] + operations[:offset]:
                    for abi in versions[::(-1 if (i+op) % 2 else 1)]:
                        client, (space, number) = clients[abi], cases[abi][key]
                        request = dict(t=op, width=1, height=1)
                        start = NS()
                        r = client.call("observe", id=number, space=space, request=request, stats=True,
                                        delivery=dict(encoding="rgba"))
                        elapsed = (NS()-start)/1e6
                        pixel = base64.b64decode(r["rgba"], validate=True)
                        assert pixel == bytes([31+op, 0, 0, 255]), (key, op, pixel)
                        assert r["stats"]["renders"] == 1 and r["stats"]["memoHits"] == 0
                        if r.get("frame") is not None:
                            client.call("frame.release", space=space, frame=r["frame"])
                        runs.append(dict(abi=abi, iteration=i, table=key, mode=ACCESS[op],
                                         ms=elapsed, rgba=pixel.hex()))
            # Public read has a separate request path from the C callback.
            for j, suffix in enumerate(PATHS):
                index = int(suffix.lstrip("@r"))
                path = f"/tracks/{suffix}/name"
                for abi in versions[::(-1 if (i+j) % 2 else 1)]:
                    client, (space, number) = clients[abi], cases[abi][100000]
                    start = NS()
                    response = client.call("read", id=number, space=space, path=path)
                    elapsed = (NS()-start)/1e6
                    assert response["value"] == f"Track {index:06d}"
                    assert response["stablePath"] == f"/tracks/@r{index}/name"
                    reads.append(dict(abi=abi, iteration=i, suffix=suffix, ms=elapsed,
                                      revision=response["revision"], value=response["value"]))
    return runs, reads


def stat(series):
    values = sorted(series)
    return dict(n=len(values), median=round(median(values), 5), p95=round(values[math.ceil(.95*len(values))-1], 5))


def summary(info, abi):
    result = bench.measurements(info["runs"], abi)
    for key in ("home", *SIZES, "same", "vary"):
        rows = [r for r in info["runs"] if r["abi"] == abi and r["label"] != "cold" and
                r["scene"] == key and "seen" not in r]
        result[str(key)]["servicesMs"] = stat(sum(r["services"][s]["ns"] for s in ("gui", "schema", "canvas"))
                                               / 1e6 for r in rows)
    switching = [r for r in info["runs"] if r["abi"] == abi and r["scene"] == "switch"]
    result["switch"] = {key: stat(t for r in switching for t in r[key]) for key in ("inspectorMs", "stageMs")}
    result["switch"]["guiCalls"] = stat(r["services"]["gui"]["calls"] for r in switching)
    history = [r for r in info["history"] if r["abi"] == abi]
    result["history"] = {key: stat(h["points"][key]["charge"]/MB for h in history)
                         for key in ("0", "68", "closed")}
    result["history"]["patchMs"] = stat(t for h in history for t in h["patchMs"])
    samples = [r for r in info["probe"] if r["abi"] == abi and r["iteration"] > 0]
    result["probe"] = {
        str(key): {name: stat(r["ms"] for r in samples if r["table"] == key and r["mode"] == name)
                   for name in (ACCESS if key in SIZES else ("scalar",))} for key in (*SIZES, *SHAPES)}
    result["read"] = {suffix: stat(r["ms"] for r in info["reads"]
                                  if r["abi"] == abi and r["iteration"] > 0 and r["suffix"] == suffix)
                      for suffix in PATHS}
    return result


def sources():
    return dict(benchmarkSHA=sha(Path(__file__)), harnessSHA=sha(Path(bench.__file__)), source=digest(SOURCE.encode()))


def verify(proof):
    info = json.loads((proof/"compare.json").read_bytes())
    assert info["sources"] == sources() and info["rounds"] >= 4
    for abi in BUILDS:
        app = info["apps"][f"v{abi}"]
        for name, expected in frozen(abi)[2].items():
            assert app[name] == expected, (abi, name)
        assert set(app["installed"]) == FRONTENDS
        assert app["datasets"] == info["apps"]["v37"]["datasets"]
        stats = summary(info, abi)
        assert stats == info["summary"][f"v{abi}"]
        for key in ("home", *SIZES, "same", "vary"):
            assert stats[str(key)]["firstMs"]["n"] == info["rounds"]
            for service in ("guiCalls", "canvasCalls", "schemaCalls"):
                counts = stats[str(key)][service]
                assert counts["high"] == 0 if key == "home" else counts["low"] > 0
        assert stats["vary"]["guiCalls"]["low"] > stats["same"]["guiCalls"]["high"]
        assert stats["exchange"]["displayMs"]["n"] == len(LEVELS)*info["rounds"]
        assert stats["switch"]["guiCalls"]["median"] >= len(SWITCHES)
        for tab in ("inspector", "stage"):
            assert stats["switch"][tab+"Ms"]["n"] == SWITCHES.count(tab)*info["rounds"]
        revisions = dict.fromkeys(SIZES, 1)
        for run in info["runs"]:
            if run["abi"] != abi:
                continue
            scene = run["scene"]
            if "seen" in run:
                assert [f["level"] for f in run["seen"]] == list(LEVELS)
                for frame in run["seen"]:
                    revisions[scene] += 1
                    assert frame["revision"] == revisions[scene]
                    w, h = frame["width"], frame["height"]
                    assert frame["rgbaSHA"] == bench.expected_hash(w, h, frame["level"])
            else:
                if scene in SIZES:
                    assert len(run["editsMs"]) == len(LEVELS) and len(run["selectMs"]) == 2
                    revisions[scene] += len(LEVELS)
                    assert run["revision"] == revisions[scene]
                elif scene != "home":
                    assert run["revision"] == revisions[100]
                if run["label"] == "r0":
                    assert sha(proof/f"v{abi}-{scene}.png") == run["shotSHA"]
        assert stats["history"]["patchMs"]["n"] == 68*4
        assert all(m["n"] == PROBE_ROUNDS for m in stats["read"].values())
        assert all(m["n"] == PROBE_ROUNDS for group in stats["probe"].values() for m in group.values())
    for r in info["reads"]:
        assert r["value"] == f"Track {int(r['suffix'].lstrip('@r')):06d}"
        assert r["revision"] == 1 + len(LEVELS)*(info["rounds"]+1) + 4*(68+2)
    for r in info["probe"]:
        assert r["rgba"] == bytes([31+ACCESS.index(r["mode"]), 0, 0, 255]).hex()
    print("Verified both signed releases, official service packages, input hashes, measurements, revisions, "
          "retained screenshots and every RGBA result.")


def run(command, rounds, abi):
    versions = list(BUILDS) if command == "compare" else [abi]
    started = time.time()
    with tempfile.TemporaryDirectory(dir=SCRATCH) as folder:
        work = Path(folder)
        proof = PROOF if command == "compare" else SCRATCH
        apps = {a: Signed(a, work) for a in versions}
        info = dict(machine=subprocess.check_output(["sysctl", "-n", "machdep.cpu.brand_string"], text=True).strip(),
                    platform=subprocess.check_output(["sw_vers", "-productVersion"], text=True).strip(),
                    sources=sources(), apps={f"v{a}": v.record for a, v in apps.items()},
                    runs=[], history=[], start=started, rounds=rounds)
        for i in range(-1, rounds):
            label = "cold" if i == -1 else f"r{i}"
            order = versions[::-1] if i % 2 else versions
            scenes = ["home", *SIZES]
            if i >= 0:
                if (i//2) % 2:
                    scenes.reverse()
                scenes += ["same", "vary", "switch"] if i % 2 else ["switch", "vary", "same"]
            for scene in scenes:
                for version in order:
                    info["runs"].append(desktop(apps[version], scene, label, proof))
            for version in order:
                info["runs"].append(bench.cross(apps[version], label))
            store(SCRATCH/"desktop-partial.json", info)
        for i in range(4):
            for version in versions[::(-1 if i % 2 else 1)]:
                info["history"].append(bench.history(apps[version]))
        info["beforeProbe"] = bench.background()
        info["probe"], info["reads"] = probe(apps, PROBE_ROUNDS)
        info["afterProbe"] = bench.background()
        info["summary"] = {f"v{a}": summary(info, a) for a in versions}
        info["elapsed"] = time.time()-started
        store(proof/f"{command}.json", info)
        print("Completed", len(info["runs"]), "desktop launches and", len(info["probe"]), "single-pixel reads in",
              round(info["elapsed"], 1), "seconds")
    if command == "compare":
        verify(proof)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("baseline", "compare", "verify"))
    parser.add_argument("--abi", type=int, choices=list(BUILDS), default=37, help="single-version rehearsal only")
    parser.add_argument("--verify-dir", type=Path, default=PROOF)
    parser.add_argument("--rounds", type=int, default=6)
    args = parser.parse_args()
    if args.command == "verify":
        verify(args.verify_dir)
    elif args.command == "compare" and args.rounds < 4:
        parser.error("need at least 4 measured pairs")
    else:
        run(args.command, 1 if args.command == "baseline" else args.rounds, args.abi)

