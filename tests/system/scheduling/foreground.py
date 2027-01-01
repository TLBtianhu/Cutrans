"""Barrier-driven foreground admission and dispatch test. Use dev_task.py run."""
import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sdk_fixture import dependency
from scheduling.schedule import HERE, ROOT, sha


def exercise(runtime, lane, packages, folder):
    exe = folder/"bin/cutrans-pressure"
    subprocess.run(["zig", "build", "-j2", "--build-file", HERE/"desktop/build.zig", "--prefix", folder,
                    "-Doptimize=ReleaseSafe", "-Dpressure-lane="+str(lane.resolve()), "pressure"],
                   cwd=ROOT, check=True)
    parent, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
    with parent, child:
        parent.settimeout(15)
        env = dict(os.environ, CUTRANS_HOME=str(folder/"profile"), HOME=str(folder), TMPDIR=str(folder)+"/",
                   CUTRANS_RUNTIME=str(runtime), CUTRANS_PROBE_FD=str(child.fileno()))
        proc = subprocess.Popen([exe, *packages], stdin=subprocess.PIPE, stderr=subprocess.PIPE,
                                env=env, cwd=folder, pass_fds=(child.fileno(),))
        try:
            def marker(edge):
                line = parent.recv(512).decode().split()
                assert line[:2] == ["ct_render", edge], line
                return int(line[2])
            begins = [marker("begin") for _ in range(5)]
            proc.stdin.write(b"5")
            proc.stdin.flush()
            ends = [marker("end") for _ in range(5)]
            draining = []
            for signal in (b"1", b"2"):
                draining.append(marker("begin"))
                proc.stdin.write(signal)
                proc.stdin.flush()
            drained = [marker("end") for _ in range(2)]
            _, err = proc.communicate(timeout=15)
            assert proc.returncode == 0, err
        except Exception:
            proc.kill()
            print(proc.communicate()[-1].decode(), file=sys.stderr)
            raise
    lines = [line for line in err.decode().splitlines() if line.startswith("timing ")]
    start, sent, done, refused, workers, shared_done = map(int, lines[-1].split()[1:])
    assert max(begins) <= start <= sent < min(ends), (begins, sent, done, ends)
    replacement = [line for line in err.decode().splitlines() if line.startswith("replace ")]
    entered, delivered = map(int, replacement[-1].split()[1:])
    assert max(draining) <= entered < min(drained), (draining, entered, delivered, drained)
    return dict(ordinary_queued=512, active=5, rejected_513th=True, workers=workers,
                superseded_before_drain=delivered < min(drained), superseded_ms=(delivered-entered)/1e6,
                refused_latest=bool(refused), before_first_return=shared_done < min(ends),
                shared_gui_lane_ms=None if refused else (shared_done-done)/1e6,
                command_ms=(sent-start)/1e6, latest_including_retry_ms=(done-sent)/1e6,
                overlap_ms=(min(ends)-max(begins))/1e6, lane_sha256=sha(lane), driver_sha256=sha(exe))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument("--sdk", type=Path, default=ROOT/"sdk")
    parser.add_argument("--baseline", type=Path, help="Optional unmodified desktop queue source for comparison")
    args = parser.parse_args()
    sdk = args.sdk.resolve()
    report = dict(runtime_sha256=sha(args.runtime))
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        root = Path(tmp)

        def pack(folder, *extra):
            out = root/(folder.name+".cti")
            subprocess.run([sys.executable, "-B", sdk/"pack.py", folder, out, *extra],
                           check=True, cwd=root, stdout=subprocess.DEVNULL)
            return out

        packages = [pack(dependency(sdk, "ct.media")), pack(HERE/"parallel", "--lib", dependency(sdk, "ct.media"))]
        if args.baseline:
            baseline = root/"baseline.zig"
            baseline.write_bytes(args.baseline.read_bytes())
            (root/"before").mkdir()
            report["before"] = exercise(args.runtime.resolve(), baseline, packages, root/"before")
        (root/"after").mkdir()
        report["after"] = exercise(args.runtime.resolve(), ROOT/"src/desktop/observation.zig", packages, root/"after")
        assert not report["after"]["refused_latest"] and report["after"]["before_first_return"], report
        assert report["after"]["superseded_before_drain"], report
    print(json.dumps(report))
    (Path(os.environ["CUTRANS_PROOF_DIR"])/"pressure37.json").write_text(json.dumps(report, indent=2)+"\n")


if __name__ == "__main__":
    main()
