"""Repeated cold-profile versus warm-profile launches of builds 89 and 90.

    python3 -B tools/dev_task.py run NAME -- python3 -B tests/performance/startup.py compare
    python3 -B tools/dev_task.py run NAME -- python3 -B tests/performance/startup.py verify

Use the identical bench.matrix C source and 100-row data as desktop_comparison.py.
Both starts launch new processes. Only the second reuses the profile that
has opened a desktop. Operating system caches are left alone throughout.
"""
import argparse
import base64
import ctypes as C
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

import desktop_comparison as perf
from desktop_comparison import BUILDS, PROOF, SCRATCH, bench, probe, sha, store

ROUNDS = 6
SERVICES = {"gui": "ct.gui", "schema": "ct.ui.schema", "canvas": "ct.ui.canvas"}
PHASES = ("cold", "warm")
REPORT = "startup90.json"


def sources():
    return dict(experiment=sha(Path(__file__)), **perf.sources())


def bitcode(path):
    package = json.loads(path.read_bytes())
    data = base64.b64decode(package["bitcode"], validate=True)
    assert data and bench.digest(package["manifest"].encode() + b"\0" + data) == package["sha256"]
    return dict(llvmBytes=len(data), packageBytes=path.stat().st_size, sha256=sha(path))


def service_inputs(release):
    return {kind: bitcode(release/"Plugins"/(name+".cti")) for kind, name in SERVICES.items()}


def profile_digest(root):
    files = [(p.relative_to(root).as_posix(), sha(p)) for p in sorted(root.rglob("*")) if p.is_file()]
    assert files
    return bench.digest(json.dumps(files).encode())


def libraries(root):
    # Count the files in this user's profile, not all libraries mapped by the OS.
    return sorted(sha(p) for p in root.rglob("*.dylib"))


def plan():
    versions = list(BUILDS)
    for i in range(ROUNDS):
        for abi in versions[::(-1 if i % 2 else 1)]:
            for phase in PHASES:
                yield i, abi, phase


def processor_ticks():
    # macOS HOST_CPU_LOAD_INFO has four counters over all cores. CPU_STATE_IDLE
    # is index 2. The result includes the measured process and system activity.
    counters = (C.c_uint32*4)()
    count = C.c_uint(4)
    host = bench.LIBC.mach_host_self()
    try:
        status = bench.LIBC.host_statistics(host, 3, C.byref(counters), C.byref(count))
        if status or count.value != 4:
            raise RuntimeError(("host_statistics", status, count.value))
        return list(counters)
    finally:
        task = C.c_uint.in_dll(bench.LIBC, "mach_task_self_")
        bench.LIBC.mach_port_deallocate(task, host)


def launch(app, base, iteration, phase):
    start_file, end_file, shot = [base/(phase+suffix) for suffix in ("-start.json", "-end.json", ".png")]
    cmd = app.command(100, [f"targets:{start_file}", "live:0.17", f"targets:{end_file}"], shot)
    env = bench.setup(base)
    before = libraries(base/"profile")
    outside = bench.background()
    cpu0 = processor_ticks()
    start = time.time_ns()
    with subprocess.Popen(cmd, env=env, cwd=base, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as p:
        try:
            bench.until(p, start_file.is_file, 25)
            usage = bench.memory(p.pid)
            cpu1 = processor_ticks()
            sampled = time.time_ns()
            state = bench.finish(p)
        finally:
            if p.poll() is None:
                p.kill()
                p.wait()
    after = bench.background()
    first, last = bench.timed_files((start_file, end_file))
    assert start < first < last and sampled < last
    ticks = [(b-a) % 2**32 for a, b in zip(cpu0, cpu1)]
    assert sum(ticks)
    assert not state["layoutIssue"] and state["windows"] == 1
    assert (state["zone"], state["id"], state["route"], state["revision"]) == ("space", 1, "stage", 1)
    for path in (start_file, end_file):
        tree = {row["id"]: row for row in json.loads(path.read_bytes())}
        assert tree["field/level"]["value"] == "31" and tree["tab/stage"]["selected"]
        assert tree["row/tracks/@r0"]["label"] or tree["row/tracks/@r0"]["value"]
        assert 4 <= sum(k.startswith("row/tracks/") for k in tree) <= 12
    visible = {key: tree[key]["visiblePixels"] for key in
               ("image/stage", "field/level", "transport/play", "transport/ruler")}
    assert all(r["w"] > 0 and r["h"] > 0 for r in visible.values())
    services = {name: state["services"][name] for name in SERVICES}
    assert all(s["calls"] > 0 and s["ns"] > 0 for s in services.values())
    ms = {name: value["ns"]/1e6 for name, value in services.items()}
    ms.update(total=sum(ms.values()), first=(first-start)/1e6, processCpu=usage["cpuNs"]/1e6)
    result = dict(abi=app.abi, iteration=iteration, phase=phase, services=services, ms=ms,
                  outside=outside, after=after, machineBusyPct=100*(sum(ticks)-ticks[2])/sum(ticks),
                  ticks=ticks, sampledAfterStartMs=(sampled-start)/1e6, revision=state["revision"],
                  visible=visible, level=tree["field/level"]["value"], shotSHA=sha(shot),
                  beforeLibs=before, afterLibs=libraries(base/"profile"))
    print(BUILDS[app.abi], iteration, phase, {k:round(v, 3) for k, v in ms.items()},
          "build processes", outside["build"], after["build"], flush=True)
    return result


def summary(rows):
    groups = {}
    for abi in BUILDS:
        runs = [r for r in rows if r["abi"] == abi]
        groups[str(abi)] = part = {}
        for phase in PHASES:
            matching = [r for r in runs if r["phase"] == phase]
            assert len(matching) == ROUNDS
            part[phase] = dict(
                timesMs={k: probe.stat(r["ms"][k] for r in matching) for k in matching[0]["ms"]},
                calls={k: probe.stat(r["services"][k]["calls"] for r in matching) for k in SERVICES},
                machineBusyPct=probe.stat(r["machineBusyPct"] for r in matching),
                overlap={k: sum(bool(r["outside"][k] or r["after"][k]) for r in matching)
                         for k in ("build", "otherEditors")})
        pairs = list(zip(runs[::2], runs[1::2]))
        part["coldMinusWarmMs"] = {k: probe.stat(c["ms"][k]-w["ms"][k] for c, w in pairs)
                                   for k in runs[0]["ms"]}
    return groups


def verify(proof):
    data = json.loads((proof/REPORT).read_bytes())
    assert data["sources"] == sources()
    rows = data["runs"]
    assert [(r["iteration"], r["abi"], r["phase"]) for r in rows] == list(plan())
    assert data["summary"] == summary(rows)
    for abi in BUILDS:
        release, _, signed = probe.frozen(abi)
        app = data["inputs"][str(abi)]
        assert all(app[k] == v for k, v in signed.items())
        assert app["services"] == service_inputs(release)
        assert app["datasets"]["Rows100"] == perf.REFERENCE_DATA["Rows100"]
        assert set(app["installed"]) == probe.FRONTENDS
    for cold, warm in zip(rows[::2], rows[1::2]):
        app = data["inputs"][str(cold["abi"])]
        assert cold["seedDigest"] == app["seedDigest"]
        assert cold["beforeLibs"] == app["seedLibs"]
        assert cold["afterLibs"] == warm["beforeLibs"]
        assert cold["visible"] == warm["visible"]
    for row in rows:
        assert row["revision"] == 1 and row["level"] == "31"
        assert row["ms"]["total"] == sum(row["services"][k]["ns"]/1e6 for k in SERVICES)
        assert row["ms"]["first"] > 0 and row["ms"]["processCpu"] > 0
        assert row["shotSHA"] == sha(proof/f'startup-{row["abi"]}.png')
    assert len({r["shotSHA"] for r in rows}) == 1
    print("Verified signed inputs, service bitcode sizes, cloned profiles, revisions, "
          "24 final screenshots, launch order and per-service statistics.")


def run():
    started = time.monotonic()
    with tempfile.TemporaryDirectory(dir=SCRATCH) as name:
        work = Path(name)
        apps = {a: probe.Signed(a, work) for a in BUILDS}
        data = dict(sources=sources(), inputs={}, runs=[])
        for abi, app in apps.items():
            seed = app.base/"profile"
            app.record.update(seedDigest=profile_digest(seed), seedLibs=libraries(seed),
                              services=service_inputs(app.release),
                              fixture=bitcode(app.base/(bench.PLUGIN+".cti")))
            data["inputs"][str(abi)] = app.record
        for i, abi, phase in plan():
            app = apps[abi]
            base = work/f"i{i}v{abi}"
            if phase == "cold":
                base.mkdir()
                profile = shutil.copytree(app.base/"profile", base/"profile")
                seed_digest = profile_digest(profile)
                assert seed_digest == app.record["seedDigest"]
            row = launch(app, base, i, phase)
            if phase == "cold":
                row["seedDigest"] = seed_digest
            data["runs"].append(row)
            store(SCRATCH/"startup90-partial.json", data)
        data["elapsedSeconds"] = time.monotonic()-started
        data["summary"] = summary(data["runs"])
        for abi, app in apps.items():
            assert profile_digest(app.base/"profile") == app.record["seedDigest"]
            shutil.copyfile(work/f"i0v{abi}/cold.png", PROOF/f"startup-{abi}.png")
        store(PROOF/REPORT, data)
    verify(PROOF)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("compare", "verify"))
    parser.add_argument("--verify-dir", type=Path, default=PROOF)
    args = parser.parse_args()
    if args.command == "verify":
        verify(args.verify_dir)
    else:
        run()
