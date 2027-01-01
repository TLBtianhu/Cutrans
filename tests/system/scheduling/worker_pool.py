"""Stress the real desktop worker pool with nested pending reads and silent device output.

Use tools/dev_task.py run NAME -- python3 -B tests/system/scheduling/worker_pool.py.
--dev-runtime PATH allows pre-freeze verification of the same driver.
"""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services
from scheduling.pending import TILES, RELAY, package, events, sequence, patch, observe, poll
from playback.playback import fixture, ROOT

sys.path.insert(0, str(ROOT / "tools"))
from freeze import app, binary, compiler, embedded, headless, release, sha, verify


def build(exe):
    subprocess.run(["zig", "build-exe", "-j2", "-O", "safe", "--dep", "session", "--dep", "lane",
                    "-Mroot=tests/system/scheduling/worker_pool.zig", "-O", "safe", "--dep", "session",
                    "--dep", "nanoui", "-Mlane=src/desktop/observation.zig",
                    "-O", "safe", "-lc", "-framework", "AudioToolbox",
                    "-Msession=src/host/session.zig", "-O", "safe",
                    "-Mnanoui=vendor/nanoui/src/nanoui.zig", "-femit-bin="+str(exe)],
                   cwd=ROOT, check=True)


def probe(work, runtime, packages, exe):
    log = work/"trace.log"
    env = dict(os.environ, CUTRANS_RUNTIME=str(runtime), CUTRANS_HOME=str(work/"profile"),
               CFFIXED_USER_HOME=str(work), HOME=str(work), TMPDIR=str(work)+"/",
               CT_PENDING_TEST_LOG=str(log), CUTRANS_PROJECTION_STATS="1")
    env.pop("CUTRANS_PROJECTION_CACHE", None)
    result = subprocess.run([exe, *packages], env=env, cwd=work, timeout=45, capture_output=True)
    if result.returncode:
        raise AssertionError(result.stderr.decode(errors="replace"))
    report = json.loads(result.stdout)
    stats = [json.loads(m) for m in re.findall(rb"CUTRANS_PROJECTION_STATS (\{.*?\})", result.stderr)]
    assert sum(s["handoffs"] for s in stats) >= 5, stats
    assert sum(s["transient_bytes"] for s in stats) == 2 * 3840 * 2160 * 4, stats
    assert max(s["peak_bytes"] for s in stats) <= 96 * 1024 * 1024, stats
    report["cache"] = stats
    for hue in range(40, 49):
        sequence(log, hue)
    sequence(log, 70, "direct", repeats=2)
    sequence(log, 71)
    sequence(log, 72, "cancel")
    report["upstream"] = dict(nested_first=sequence(log, 101),
                              direct_first=sequence(log, 102),
                              all_cancelled=sequence(log, 103, "cancel"),
                              early_readers=3, late_readers=1, size=[3840,2160],
                              same_original_and_display_storage=True,
                              checked_nested_retarget=True, checked_completed_inputs=True)
    ids = {thread for hue in range(40, 49) for op, thread, _ in events(log,hue) if op=="render"}
    assert len(ids) <= report["workers"] - 1
    report.update(nested_producers=9, producing_threads=len(ids), shared_followers=2,
                  cancelled_follower=True, stale_rejected=True, reserve_under_overflow=True,
                  shutdown_cancelled=True, checked_join_release=True, driver_sha256=sha(exe))
    return report


def desktop_trial(work, sdk, packages, proof):
    """Wait on the nested read in a real NanoUI canvas, not an MCP worker."""
    sys.path.insert(0, str(sdk))
    from client import Client

    desktop, host = release/app/binary, release/app/headless
    env_name = "挂起期间编辑"
    log = work/"trace.log"
    home = work/"profile"
    env = dict(os.environ, HOME=str(work), TMPDIR=str(work)+"/", CFFIXED_USER_HOME=str(work),
               CUTRANS_HOME=str(home), CT_PENDING_TEST_LOG=str(log))
    env.pop("CUTRANS_RUNTIME", None)
    env.pop("CUTRANS_PROJECTION_CACHE", None)

    prepare_services(host, env['CUTRANS_HOME'], env=env)
    def connect(mode):
        client = Client(host, mode=mode)
        client.env = env.copy()
        return client

    with connect("isolated") as setup:
        for file in packages:
            setup.call("install", path=str(file))
        setup.call("env.create", environment=env_name)
        s = setup.call("open", environment=env_name)["space"]
        tile = setup.call("create", space=s, plugin=TILES, values=dict(hue=84, delay=1700))["id"]
        relay = setup.call("create", space=s, plugin=RELAY, values=dict(source=tile))["id"]
        fast = setup.call("create", space=s, plugin=TILES, values=dict(hue=85, mode="direct"))["id"]
        tone = setup.call("create", space=s, plugin="test.tone")["id"]
        setup.call("env.flush", space=s)

    shot = proof/"yield35.png"
    steps = f"resize:1024x700;live:0.4;id:composition/{relay};id:tab/stage;live:4.5"
    proc = subprocess.Popen([desktop, "--studio", "--silent", "--environment", env_name,
                             "--id", str(fast), "--nanoui-script="+steps,
                             "--nanoui-snapshot="+str(shot)], env=env, cwd=work,
                            stdout=subprocess.PIPE)
    try:
        def painting():
            assert proc.poll() is None, proc.returncode
            return any(event=="paint" for event, _, _ in events(log,84))

        poll(painting)
        with connect("attach") as c:
            space = c.call("open", environment=env_name)["space"]
            start = c.call("playback.start", space=space, id=tone, silent=True)
            then = time.monotonic_ns()
            digest = observe(c,space,fast)
            seen = time.monotonic_ns()
            revision = patch(c,space,tone,gain=.07)
            assert c.call("read", space=space, id=tone, path="/gain")["value"] == .07
            edited = time.monotonic_ns()
            time.sleep(.25)
            state = c.call("playback.stop", session=start["session"])
            assert state["outputFrames"] > start["outputFrames"] and state["peak"]>.05, state
            assert state["underruns"] == state["missingFrames"] == 0, state
            assert not any(e in ("done","cancel") for e,_,_ in events(log,84))
        raw = proc.communicate(timeout=15)[0]
        assert proc.returncode == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        proc.stdout.close()
    result = json.loads(raw)
    assert result["id"] == relay and result["revision"] == revision and not result["message"], result
    assert shot.stat().st_size > 10_000
    trace = sequence(log,84)
    with connect("isolated") as reopen:
        s = reopen.call("open", environment=env_name)["space"]
        assert reopen.call("read", space=s, id=tone, path="/gain")["value"] == .07
    return dict(screenshot_sha256=sha(shot), result=result, events=trace, reopened=True,
                observed_sha256=digest, observe_ns=seen-then, patch_read_ns=edited-seen,
                silent_frames=state["outputFrames"], missing_frames=state["missingFrames"],
                peak=state["peak"], completed_while_waiting=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dev-runtime", type=Path)
    parser.add_argument("--repeat", type=int, default=1)
    flags = parser.parse_args()
    if flags.dev_runtime:
        runtime, sdk = flags.dev_runtime.resolve(), ROOT/"sdk"
        report = {"test": "development"}
    else:
        verify(release)
        runtime, sdk = release/embedded/compiler, release/"SDK"
        report = {"test": "desktop pool driver on frozen inputs",
                  "desktop_sha256": sha(release/app/binary), "headless_sha256": sha(release/app/headless)}
    report.update(runtime_sha256=sha(runtime), sdk_sha256=sha(sdk/"api/Cutrans.h"), trials=[])
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        driver = Path(tmp)/"driver"
        build(driver)
        env = dict(os.environ, HOME=tmp, CFFIXED_USER_HOME=tmp, TMPDIR=tmp+"/")
        packages = fixture(Path(tmp), env, sdk) + package(sdk, Path(tmp), env)
        for _ in range(flags.repeat):
            with tempfile.TemporaryDirectory(dir=tmp) as trial:
                result=probe(Path(trial),runtime,packages,driver)
                print(json.dumps(result), flush=True)
                report["trials"].append(result)
        if not flags.dev_runtime:
            with tempfile.TemporaryDirectory(dir=tmp) as trial:
                report["gui_mcp"] = desktop_trial(Path(trial),sdk,packages,proof)
                print(json.dumps(report["gui_mcp"]), flush=True)
    out = "yield35-dev.json" if flags.dev_runtime else "yield35.json"
    (proof/out).write_text(json.dumps(report, indent=2)+"\n")


if __name__=="__main__":
    main()
