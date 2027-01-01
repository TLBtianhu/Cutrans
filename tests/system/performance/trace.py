"""Inspect the 4K per-frame RSS step on macOS. Run from tools/dev_task.py run.

Use tests/system/playback/prerender.py --width 3840 --cache-split for actual timing.
Here the driver pauses after forward tick 36, after both revisions, after
live refreshes and after worker destruction.
Only the driver's temporary source changes. No app code is patched.
"""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services

HERE = Path(__file__).resolve().parents[1]
ROOT = HERE.parents[1]
MIB = 1024**2


def compile_driver(work, edits):
    # Match prerender33.build flags. Record the extra code in this file only.
    source = (HERE / "playback/prerender.zig").read_text()
    if edits:
        source = source.replace("    try b.run();", """
    b.input.mode = .manual;
    try b.sample("cold", 49, null);
    for (2..23) |step| {
        try b.edit(b.input.id, "/amount", j.int(@intCast(step % 5)));
        try b.sample("edit", 49, null);
    }
    try b.edit(b.source, "/offset", .{ .float = 0.1 });
    try b.sample("upstream", 49, null);""")
        source = source.replace("    try b.refresh();", "")
    else:
        checkpoint = '    _ = raise(' + str(int(signal.SIGSTOP)) + ');'
        source = source.replace('const sec = std.time.ns_per_s;',
                                'const sec = std.time.ns_per_s;\nextern "c" fn raise(c_int) c_int;')
        for anchor in ('for (1..37) |i| try b.sample("forward", @intCast(i), forward + (i * sec) / 30);',
                       'try b.sample("upstream", 49, null);',
                       'const during = try residentBytes();',
                       'const after_close = try residentBytes();'):
            if source.count(anchor) != 1:
                raise RuntimeError("请核对取帧顺序和暂停点 " + anchor)
            source = source.replace(anchor, anchor + "\n" + checkpoint)
    driver = work / "paused"
    path = work / "paused.zig"
    path.write_text(source)
    subprocess.run(["zig", "build-exe", "-O", "safe", "--dep", "session",
                    "-Mroot=" + str(path), "-O", "safe", "-lc", "-framework", "AudioToolbox",
                    "-Msession=src/host/session.zig", f"-femit-bin={driver}"], cwd=ROOT, check=True)
    return driver


def history_summary(text, addresses):
    # Check actual malloc/free calls, not VM_ALLOC, which can predate the latest user.
    events = {int(a, 16): [] for a in addresses}
    for block in re.split(r"(?m)(?=^(?:VM_ALLOC|VM_FREE|ALLOC|FREE)\s+0x)", text):
        match = re.match(r"(ALLOC|FREE)\s+(0x[\da-fA-F]+).*?\[size=(\d+)\]", block)
        if not match:
            continue
        event, address, size = match.groups()
        points = events.get(int(address, 16))
        if points is None:
            continue
        origin = next((tag for tag in ("projection_cache.transfer", "projection_cache.Entry.release",
                                      "CGContextDrawImage") if tag + " " in block), "other")
        points.append((event, origin, int(size)))
    reused = 0
    for points in events.values():
        if [p[:2] for p in points[-3:]] == [("ALLOC", "projection_cache.transfer"),
                                             ("FREE", "projection_cache.Entry.release"),
                                             ("ALLOC", "CGContextDrawImage")]:
            reused += 1
    return dict(addresses=len(events), reused_by_graphics=reused,
                histories=Counter(json.dumps(v) for v in events.values()))


def snapshot(pid, label, stack_log, proof):
    def capture(*args):
        return subprocess.run(args, text=True, capture_output=True, timeout=40, check=True).stdout

    vm = capture("vmmap", "-wide", str(pid)).splitlines()
    fp = capture("footprint", "-f", "bytes", "--noCategories", "-p", str(pid))
    rows = [s for s in vm if s.startswith("Malloc Large ") and "MallocZone" in s and "[" in s]
    purge = [s for s in rows if "DefaultPurgeableMallocZone" in s and s.startswith("Malloc Large  ")]
    ranges = Counter(s.split("[")[1].split("]")[0].strip() + (" volatile" if "PURGE=V" in s else "")
                     for s in purge)
    out = dict(name=label, counts=ranges, blocks=rows,
               footprint=int(re.search(r"phys_footprint: (\d+) B", fp)[1]),
               peak_footprint=int(re.search(r"phys_footprint_peak: (\d+) B", fp)[1]))
    print(label, ranges, "footprint MiB", round(out["footprint"]/MIB, 2), flush=True)
    if stack_log and purge:
        addresses = ["0x" + s.split()[2].split("-")[0] for s in purge]
        stack = capture("malloc_history", str(pid), "-fullStacks", *addresses)
        out["history"] = history_summary(stack, addresses)
        (proof / (label + "-stack.txt")).write_text(stack)
    return out


def paused_trial(work, driver, ids, env, shared, stacks, proof):
    prefix = ("stacks" if stacks else "foot") + str(shared)
    profile = shutil.copytree(work / "seed", work / prefix)
    options = dict(env, CUTRANS_HOME=str(profile), CUTRANS_PROJECTION_STATS="1",
                   CUTRANS_PROJECTION_CACHE=str(shared))
    if stacks:
        options.update(MallocStackLogging="full", MallocStackLoggingDirectory=str(work))
    cmd = [driver, "cache", *map(str, ids), "3840", "2160"]
    with subprocess.Popen(cmd, cwd=work, env=options, text=True, stderr=subprocess.PIPE,
                          stdout=subprocess.PIPE) as proc:
        snapshots = []
        try:
            for stage in ("frame36", "edited", "refresh", "closed"):
                start = time.monotonic()
                while time.monotonic() - start < 90:
                    pid, status = os.waitpid(proc.pid, os.WNOHANG | os.WUNTRACED)
                    if pid:
                        break
                    time.sleep(.05)
                else:
                    raise TimeoutError(stage)
                if not os.WIFSTOPPED(status):
                    raise RuntimeError(proc.stderr.read())
                try:
                    snapshots.append(snapshot(pid, prefix + "-" + stage, stacks and stage == "frame36", proof))
                finally:
                    os.kill(pid, signal.SIGCONT)
            stdout, stderr = proc.communicate(timeout=90)
        except BaseException:
            if proc.poll() is None:
                proc.kill()
            raise
        if proc.returncode:
            raise RuntimeError(stderr[-1200:])
    data = json.loads(stdout)
    samples = data["samples"]
    assert samples[36]["name"] == "forward" and samples[36]["tick"] == 36
    rss = [round(r["resident_bytes"]/MIB, 3) for r in samples]
    digest = hashlib.sha256(json.dumps([r["rgba"] for r in samples]).encode()).hexdigest()
    report = dict(shared=shared, stacks=stacks, rss=rss, digest=digest, release=data["release"],
                  snapshots=snapshots, stderr=stderr[-1500:])
    (proof / (prefix + ".json")).write_text(json.dumps(report, indent=2))
    return report


def edits_trial(work, driver, info, env, proof, host):
    """Rotate both conditions. Count render time only, then check each distinct picture via MCP."""
    from playback import prerender as p
    from client import Client
    by_mode = {"local": [], "shared": []}
    rows = []
    expected = None
    src, dst = info["ids"]
    command = [driver, "cache", str(src), str(dst), "3840", "2160"]
    for i in range(4):
        for mode in list(by_mode)[::1 if i % 2 == 0 else -1]:
            profile = shutil.copytree(work / "seed", work / f"{mode}{i}")
            options = dict(env, CUTRANS_HOME=str(profile), CUTRANS_PROJECTION_STATS="1",
                           CUTRANS_PROJECTION_CACHE="1" if mode == "shared" else "0")
            data, cost, _ = p.timed(command, work, options)
            samples = data["samples"]
            assert len(samples) == 23 and data["counters"]["hits"] == 0
            hashes = [s["rgba"] for s in samples]
            expected = expected or hashes
            assert expected == hashes and len(set(hashes[:-1])) == 5 and hashes[-1] != hashes[-2]
            assert all(hashes[k] == hashes[k%5] for k in range(22))
            if mode == "shared":
                assert cost["projection_cache"][0]["hits"] > 0
            # Exclude the cold decode, the first reuse and the upstream invalidation.
            hot = samples[2:-1]
            by_mode[mode].extend(hot)
            row = dict(mode=mode, round=i+1, process=cost, times=p.summarize(hot),
                       wait_ns=[s["wait_ns"] for s in samples])
            print(mode, row["times"], cost["projection_cache"], flush=True)
            rows.append(row)
    prepare_services(host, work / "seed", env=env)
    client = Client(host, mode="isolated")
    client.env = dict(env, CUTRANS_HOME=str(work / "seed"), CUTRANS_PROJECTION_CACHE="0")
    with client as c:
        space = c.call("open", environment="video")["space"]
        for k, amount in enumerate((1, 2, 3, 4, 0, 2)):
            if k:
                c.call("patch", space=space, id=dst,
                       patches=[dict(op="replace", path="/amount", value=amount)])
            if k == 5:
                c.call("patch", space=space, id=src,
                       patches=[dict(op="replace", path="/offset", value=.1)])
            image = c.call("observe", space=space, id=dst, request=dict(t=49/30, width=3840, height=2160))
            assert p.sha(p.pixels(image)) == expected[k if k < 5 else -1]
    summary = {mode:p.summarize(samples) for mode,samples in by_mode.items()}
    print(summary, flush=True)
    report = dict(info, hot=summary, trials=rows, hashes=expected, mcp_checked=6)
    (proof / "edits.json").write_text(json.dumps(report, indent=2))


def measure(work, proof, with_stacks, edits):
    sys.path.insert(0, str(ROOT / "tools"))
    from freeze import verify, release, app, headless, embedded, compiler, sha
    from playback import prerender as p
    frozen = verify()
    sdk = release / "SDK"
    sys.path.insert(0, str(sdk))
    from client import Client
    runtime = release / embedded / compiler
    setup = work / "setup"
    setup.mkdir()
    host, packages = p.build(setup, sdk, setup / "plain", runtime, release / app / headless)
    env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work),
               TMPDIR=str(work)+"/", CUTRANS_RUNTIME=str(runtime), LC_ALL="C")
    prepare_services(host, work / "seed", env=env)
    client = Client(host, mode="isolated")
    client.env = dict(env, CUTRANS_HOME=str(work / "seed"), CUTRANS_PROJECTION_CACHE="0")
    src, dst, movie = p.seed(setup, shutil.which("ffmpeg"), client, packages, 3840)
    driver = compile_driver(work, edits)
    info = dict(version=frozen["version"], host=sha(host), driver=sha(driver),
                fixture={k:sha(v) for k, v in packages.items()}, movie=movie, ids=[src, dst])
    if edits:
        edits_trial(work, driver, info, env, proof, host)
        verify()
        return
    (proof / "seed.json").write_text(json.dumps(info, indent=2))
    digest = None
    for stacks in ([False, True] if with_stacks else [False]):
        results = [paused_trial(work, driver, info["ids"], env, i, stacks, proof) for i in (0, 1)]
        digest = digest or results[0]["digest"]
        assert all(r["digest"] == digest for r in results), "逐帧像素不一致"
        print("tick 36 RSS delta (MiB)", round(results[1]["rss"][36]-results[0]["rss"][36], 3))
    verify()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--stacks", action="store_true", help="再开完整 malloc 历史复测并保存地址调用栈")
    mode.add_argument("--zones", action="store_true", help="只执行独立的双分配区对照")
    mode.add_argument("--edits", action="store_true", help="固定在同一 4K 时刻，反复编辑下游并核对上游失效")
    args = parser.parse_args()
    if sys.platform != "darwin":
        parser.error("需要 macOS 的 vmmap 和 footprint")
    proof = Path(os.environ["CUTRANS_PROOF_DIR"]) / "memory"
    proof.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        work = Path(tmp)
        if args.zones:
            exe = work / "zones"
            subprocess.run(["clang", "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-O0",
                            HERE / "performance/trace_zones.c", "-o", exe], check=True)
            for mode in range(5):
                with (proof / f"realzone-{mode}.csv").open("w") as file:
                    subprocess.run([exe, str(mode)], check=True, stdout=file)
        else:
            measure(work, proof, args.stacks, args.edits)


if __name__ == "__main__":
    main()
