"""Compare builds 89 and 90 on Apple Silicon with the original signed-app probe.

    python3 -B tools/dev_task.py run NAME -- python3 -B tests/performance/desktop_comparison.py inputs
    python3 -B tools/dev_task.py run NAME -- python3 -B tests/performance/desktop_comparison.py compare
    python3 -B tools/dev_task.py run NAME -- python3 -B tests/performance/desktop_comparison.py verify

Each desktop uses its own signed binaries, SDK, service archive set, and private
profile. Measurements use silent offscreen NanoUI windows. A desktop frame is
observed when the application registers it, before any physical scanout.
"""
import argparse
import json
from pathlib import Path
from statistics import median
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "system"))
from performance import desktop_actions as bench
from performance import compare_desktops as probe
from performance.desktop_actions import LEVELS, MB, NS, PROOF, SCRATCH, SIZES, digest, sha, store

# Reuse the previous experiment's signer checks, C source, input builder, SDK
# packer, and headless tests. Only the pair of published releases changes.
BUILDS = {38: 89, 39: 90}
probe.BUILDS = BUILDS
SWITCHES = probe.SWITCHES
HISTORY_ROUNDS = 4

# Frozen in the original build-89 measurement. Keep these independent of the
# input generator so a changed fixture cannot silently redefine the benchmark.
REFERENCE_SOURCE = "3e2208cf702c93efef92340f1dd367896f4ab4ff5789afb9aa6dfff1f00b35b8"
REFERENCE_DATA = {
    "Rows100": "1f6912eb6973a7946b1fef90dc671db426aec7ac9a84035d9e6d6ef0047a30b7",
    "Rows10000": "fa433de122c75fe99adb1ace17667f2ec9512f0a1989eb4a2c38e7186076beab",
    "Rows100000": "ce3a93dda1bcef264796425707f0baa5628a0bfb851015df2f5f13fdaac9d81c",
    "raw": "6799ac6be476d9133efb3e33c537d6bae4d26a63e4f9f68eaab6236ce12d6f9c",
    "one": "922027008dd38402247f36513591e987b907f02aa1464457249c32bbc2f4ccaf",
    "two": "4efa65efe4f90c856e2b9e56c243fc4be93378588fe2c17d25e78d679e8a883d",
}


def sources():
    inputs = probe.sources()
    assert inputs["source"] == REFERENCE_SOURCE and LEVELS == (72, 95, 127, 31)
    return dict(driver=sha(Path(__file__)), **inputs)


def check_inputs():
    """Check the published reference and row digests without running any timing workload."""
    record = dict(reference=probe.frozen(38)[2], sources=sources(), rows={})
    for size in SIZES:
        data = bench.values(size)
        name = f"Rows{size}"
        fingerprint = digest(json.dumps(data, sort_keys=True).encode())
        assert fingerprint == REFERENCE_DATA[name]
        record["rows"][name] = fingerprint
    store(PROOF/"inputs90.json", record)
    print("Checked release 89, the original C probe and all three input row sets.")


def script(scene, tmp):
    markers, steps = {}, []

    def mark(name, *actions):
        markers[name] = tmp / (name + ".json")
        steps.extend(actions)
        steps.append(f"targets:{markers[name]}")

    mark("start")
    mark("ready", "live:0.09")
    mark("rest", "live:0.19")
    mark("control")
    mark("settle", "wait:0")
    mark("frames", "wait:1.99166")
    if scene in ("same", "vary"):
        widths = (1240, 1280) if scene == "vary" else (1280, 1280)
        mark("resized", *(f"resize:{w}x800" for w in widths*12))
    elif scene == "switch":
        for i, tab in enumerate(SWITCHES):
            mark(f"switch{i}", f"id:tab/{tab}")
    elif scene in SIZES:
        for value in LEVELS:
            mark(f"edit{value}", "id:field/level", f"type:{value}", "key:enter")
        for key in ("r2", "r3"):
            mark(key, f"id:row/tracks/@{key}")
    mark("done", "live:0.06")
    mark("capture", "live:0.04")
    return markers, steps


def sample_process(app, cmd, env, markers):
    """Read CPU usage during an idle interval and resident bytes before PNG export."""
    start = time.time_ns()
    with subprocess.Popen(cmd, env=env, cwd=app.base, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as p:
        try:
            bench.until(p, markers["ready"].is_file, 25)
            time.sleep(.015)
            t0, m0 = NS(), bench.system_sample(p.pid)
            time.sleep(.12)
            m1, t1 = bench.system_sample(p.pid), NS()
            assert not markers["rest"].exists(), "idle sampling fell outside the idle interval"
            bench.until(p, markers["done"].is_file, 35)
            m2 = bench.system_sample(p.pid)
            assert not markers["capture"].exists(), "memory sampling overlapped PNG export"
            state = bench.finish(p)
        finally:
            if p.poll() is None:
                p.kill()
                p.wait()
    ts = dict(zip(markers, bench.timed_files(markers.values())))
    assert 0 < ts["start"] - start < ts["capture"] - start
    assert m0["n"] == m1["n"] == m2["n"] == state["windows"] == 1
    assert not state["layoutIssue"], state
    sample = dict(firstMs=(ts["start"]-start)/1e6, beforeMiB=m1["charge"]/MB, afterMiB=m2["charge"]/MB,
                  rssMiB=m2["rss"]/MB, peakMiB=m2["peakCharge"]/MB, idleWindowMs=(t1-t0)/1e6,
                  idleCorePct=(m1["cpuNs"]-m0["cpuNs"])*100/(t1-t0),
                  route=state["route"], services=state["services"], revision=state["revision"],
                  viewReads=state["viewReads"], viewWrites=state["viewWrites"])
    if app.abi == 39:
        sample["properties"] = state["properties"]
    return ts, state, sample


def desktop(app, scene, label, proof):
    with tempfile.TemporaryDirectory(dir=app.base) as folder:
        tmp = Path(folder)
        markers, steps = script(scene, tmp)
        size = None if scene == "home" else scene if scene in SIZES else 100
        env = app.env if size else bench.setup(tmp)
        snap = tmp/"last.png"
        cmd = app.command(size, steps, snap)
        outside = bench.background()
        ts, state, result = sample_process(app, cmd, env, markers)

        def between(a, b):
            return (ts[b]-ts[a])/1e6

        result.update(abi=app.abi, scene=scene, label=label, outside=outside, shotSHA=sha(snap),
                      stampMs=between("rest", "control"), settleMs=between("control", "settle"),
                      forced120Ms=between("settle", "frames"))
        for svc in ("gui", "schema", "canvas"):
            assert (state["services"][svc]["calls"] > 0) == bool(size), state
        if size is None:
            assert state["zone"] == "home" and state["revision"] == -1 and state["packages"] == 0
        else:
            assert state["id"] == 1 and state["zone"] == "space" and state["route"] == "stage"
            rows = {k: json.loads(path.read_bytes()) for k, path in markers.items()}

            def target(marker, name):
                match, = [row for row in rows[marker] if row["id"] == name]
                return match

            assert target("start", "field/level")["value"] == "31"
            result["rowCount"] = sum(r["id"].startswith("row/tracks/") for r in rows["frames"])
            assert 4 <= result["rowCount"] <= 12
            # The C probe only paints. Its image has no editing gesture.
            result["visible"] = {}
            for key in ("transport/play", "transport/ruler", "image/stage", "field/level"):
                pixels = target("capture", key)["visiblePixels"]
                assert pixels["w"] > 0 and pixels["h"] > 0, (key, pixels)
                result["visible"][key] = pixels
            previous = "frames"
            if scene in ("same", "vary"):
                result["resizeMs"] = between("frames", "resized")
            elif scene == "switch":
                result.update(inspectorMs=[], stageMs=[])
                for i, tab in enumerate(SWITCHES):
                    marker = f"switch{i}"
                    assert target(marker, "tab/"+tab)["selected"]
                    assert target(marker, "field/level")["value"] == "31"
                    result[tab+"Ms"].append(between(previous, marker))
                    previous = marker
            else:
                edits = []
                for value in LEVELS:
                    marker = f"edit{value}"
                    assert target(marker, "field/level")["value"] == str(value)
                    edits.append(between(previous, marker))
                    previous = marker
                for key in ("r2", "r3"):
                    assert target(key, "row/tracks/@"+key)["selected"]
                result.update(editsMs=edits, selectMs=[between(previous, "r2"), between("r2", "r3")])
                with app.connect() as c:
                    space = c.call("open", environment=f"Rows{size}")["space"]
                    level = c.call("read", space=space, id=1, path="/level")
                    assert level["revision"] == state["revision"] and level["value"] == LEVELS[-1]
                    tail = c.call("read", space=space, id=1, path=f"/tracks/@r{size-1}/name")
                    assert tail["value"] == f"Track {size-1:06d}"
        if label == "r0":
            (proof/f"v{app.abi}-{scene}.png").write_bytes(snap.read_bytes())
        print(app.abi, scene, label, f"first {result['firstMs']:.2f} ms",
              f"edits {median(result.get('editsMs', [0])):.2f} ms", f"charge {result['afterMiB']:.1f} MiB",
              flush=True)
        return result


def summary(info, abi):
    stats = probe.summary(info, abi)
    runs = [r for r in info["runs"] if r["abi"] == abi]
    stats["firstLaunch"] = {str(r["scene"]): dict(firstMs=r["firstMs"], services=r["services"])
                            for r in runs if r["label"] == "cold" and "seen" not in r}
    for key in ("switch", "same", "vary", *SIZES):
        group = [r for r in runs if r["scene"] == key and "seen" not in r and r["label"] != "cold"]
        data = stats[str(key)]
        data["mountedRows"] = probe.stat(r["rowCount"] for r in group)
        if key == "switch":
            for svc in ("canvas", "schema"):
                data[svc+"Calls"] = probe.stat(r["services"][svc]["calls"] for r in group)
    stats["overlap"] = {key: sum(r["outside"][key] > 0 for r in runs if r["label"] != "cold")
                        for key in ("build", "otherEditors")}
    return stats


def run_plan(versions, rounds):
    """The order of scenes and versions is identical to the build-89 experiment."""
    for i in range(-1, rounds):
        order = versions[::-1] if i % 2 else versions
        label = "cold" if i == -1 else f"r{i}"
        scenes = ["home", *SIZES]
        if i >= 0:
            if (i//2) % 2:
                scenes.reverse()
            scenes += ["same", "vary", "switch"] if i % 2 else ["switch", "vary", "same"]
        for scene in [*scenes, "exchange"]:
            for version in order:
                yield version, label, scene


def verify(proof):
    info = json.loads((proof/"compare.json").read_bytes())
    assert info["sources"] == sources() and info["rounds"] >= 4
    expected_order = list(run_plan(list(BUILDS), info["rounds"]))
    actual_order = [(r["abi"], r["label"], "exchange" if "seen" in r else r["scene"]) for r in info["runs"]]
    assert expected_order == actual_order
    frames = {}
    for abi in BUILDS:
        app = info["apps"][f"v{abi}"]
        for key, value in probe.frozen(abi)[2].items():
            assert app[key] == value, (abi, key)
        assert set(app["installed"]) == probe.FRONTENDS and app["datasets"] == REFERENCE_DATA
        stats = summary(info, abi)
        assert stats == info["summary"][f"v{abi}"]
        for key in ("home", *SIZES, "same", "vary"):
            assert stats[str(key)]["firstMs"]["n"] == info["rounds"]
            for service in ("guiCalls", "canvasCalls", "schemaCalls"):
                counts = stats[str(key)][service]
                assert counts["high"] == 0 if key == "home" else counts["low"] > 0
        assert stats["vary"]["guiCalls"]["low"] > stats["same"]["guiCalls"]["high"]
        assert stats["exchange"]["displayMs"]["n"] == len(LEVELS)*info["rounds"]
        for tab in ("inspector", "stage"):
            assert stats["switch"][tab+"Ms"]["n"] == SWITCHES.count(tab)*info["rounds"]
        revisions = dict.fromkeys(SIZES, 1)
        pixels = set()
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
                    pixels.add((frame["level"], w, h, frame["rgbaSHA"]))
                continue
            if scene in SIZES:
                assert len(run["editsMs"]) == len(LEVELS) and len(run["selectMs"]) == 2
                revisions[scene] += len(LEVELS)
                assert run["revision"] == revisions[scene]
            elif scene != "home":
                assert run["revision"] == revisions[100]
            if scene != "home":
                assert 4 <= run["rowCount"] <= 12 and run["route"] == "stage"
                assert all(p["w"] > 0 and p["h"] > 0 for p in run["visible"].values())
            if run["label"] == "r0":
                assert sha(proof/f"v{abi}-{scene}.png") == run["shotSHA"]
        assert len(pixels) == len(LEVELS)
        frames[abi] = pixels
        assert stats["history"]["patchMs"]["n"] == 68*HISTORY_ROUNDS
        assert all(m["n"] == probe.PROBE_ROUNDS for m in stats["read"].values())
        assert all(m["n"] == probe.PROBE_ROUNDS for group in stats["probe"].values() for m in group.values())
    for r in info["reads"]:
        assert r["value"] == f"Track {int(r['suffix'].lstrip('@r')):06d}"
        assert r["revision"] == 1 + len(LEVELS)*(info["rounds"]+1) + HISTORY_ROUNDS*(68+2)
    for r in info["probe"]:
        assert r["rgba"] == bytes([31+probe.ACCESS.index(r["mode"]), 0, 0, 255]).hex()
    print("Verified both signatures and SDKs, packages, input hashes, alternating order, revisions, "
          "pixel oracles, screenshots and summaries. Matching frame sizes and hashes:", frames[38] == frames[39])


def run(compare, rounds, abi):
    versions = list(BUILDS) if compare else [abi]
    started = time.time()
    with tempfile.TemporaryDirectory(dir=SCRATCH) as folder:
        proof = PROOF if compare else SCRATCH
        apps = {a: probe.Signed(a, Path(folder)) for a in versions}
        info = dict(machine=subprocess.check_output(["sysctl", "-n", "machdep.cpu.brand_string"], text=True).strip(),
                    platform=subprocess.check_output(["sw_vers", "-productVersion"], text=True).strip(),
                    sources=sources(), apps={f"v{a}": v.record for a, v in apps.items()},
                    runs=[], history=[], start=started, rounds=rounds)
        for version, label, scene in run_plan(versions, rounds):
            app = apps[version]
            result = bench.cross(app, label) if scene == "exchange" else desktop(app, scene, label, proof)
            info["runs"].append(result)
            if scene == "exchange":
                store(SCRATCH/"desktop-partial.json", info)
        for i in range(HISTORY_ROUNDS):
            for version in versions[::(-1 if i % 2 else 1)]:
                info["history"].append(bench.history(apps[version]))
        info["beforeProbe"] = bench.background()
        info["probe"], info["reads"] = probe.probe(apps, probe.PROBE_ROUNDS)
        info["afterProbe"] = bench.background()
        info["summary"] = {f"v{a}": summary(info, a) for a in versions}
        info["elapsed"] = time.time()-started
        store(proof/("compare.json" if compare else "baseline.json"), info)
        print("Completed", len(info["runs"]), "desktop launches and", len(info["probe"]), "single-pixel reads in",
              round(info["elapsed"], 1), "seconds")
    if compare:
        verify(proof)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("inputs", "baseline", "compare", "verify"))
    parser.add_argument("--abi", type=int, choices=list(BUILDS), default=38, help="single-version rehearsal")
    parser.add_argument("--verify-dir", type=Path, default=PROOF)
    parser.add_argument("--rounds", type=int, default=6)
    args = parser.parse_args()
    if args.command == "inputs":
        check_inputs()
    elif args.command == "verify":
        verify(args.verify_dir)
    elif args.command == "compare" and args.rounds < 4:
        parser.error("need at least 4 measured pairs")
    else:
        run(args.command == "compare", 1 if args.command == "baseline" else args.rounds, args.abi)
