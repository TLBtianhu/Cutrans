"""Verify frame limits, volatile samples and cancellation under tools/dev_task.py run."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scheduling.pending import sequence

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools"))
from freeze import compiler, embedded, release, save, sha, verify

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--dev-runtime", type=Path)
parser.add_argument("--pressure-only", action="store_true", help="exercise trim and recovery without cadence benchmarks")
args = parser.parse_args()
if args.dev_runtime:
    runtime = args.dev_runtime.resolve()
    sdk = ROOT / "sdk"
    name = "stream-dev.json"
else:
    verify()
    runtime = release / embedded / compiler
    sdk = release / "SDK"
    name = "stream.json"

with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
    work = Path(tmp)
    exe = work / "stream"
    package = work / "demo.tiles34.cti"
    log = work / "events.log"
    env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work),
               TMPDIR=str(work) + "/", CUTRANS_RUNTIME=str(runtime),
               CUTRANS_HOME=str(work / "profile"), CT_PENDING_TEST_LOG=str(log))
    subprocess.run(["zig", "build-exe", "-j2", "--dep", "session", "-Mroot=tests/system/playback/forecast.zig",
                    "-lc", "-framework", "AudioToolbox", "-Msession=src/host/session.zig",
                    f"-femit-bin={exe}"], check=True, cwd=ROOT)
    subprocess.run([sys.executable, "-B", sdk / "pack.py", ROOT / "examples/async_delivery/demo.tiles34", package],
                   cwd=work, check=True, env=env)
    command = [exe, package]
    if args.pressure_only:
        name = name.replace("stream", "stream-pressure")
        command.append("--pressure-only")
    data = json.loads(subprocess.check_output(command, env=env, timeout=40, cwd=work))
    pressure = data["pressure"]
    assert pressure["renders"] == 5 and pressure["prefetched"] == 3, pressure
    data.update(driver=sha(exe), package=sha(package), runtime=sha(runtime),
                pressure_events=sequence(log, 98, repeats=8))
    if not args.pressure_only:
        data.update(transient=sequence(log, 91, repeats=3), manual=sequence(log, 92, repeats=5),
                    discarded_failure=sequence(log, 96, path="fail", repeats=3),
                    cancellations=sequence(log, 93, path="cancel", repeats=2))
        print("three ephemeral samples, shared hit held through eviction and close, one unsubmitted prediction, two real cancellations",
              "seek_ms", data["seek_to_new_worker_ns"]/1e6, "close_ms", data["close_ns"]/1e6)
    save(Path(os.environ["CUTRANS_PROOF_DIR"]) / name, data)
    print("Frame cache under pressure", pressure)
