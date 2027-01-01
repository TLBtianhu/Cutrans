"""Replay one delivered shot on two frozen products, each with its own packages.

The three treatments are the previous application, the current application
with instance storage disabled, and the current default. No process reads a
different release's works, kit or plugin files.
"""
import argparse
from collections import defaultdict
import ctypes
from hashlib import sha256
import importlib.util
import json
import os
from pathlib import Path
from statistics import median
import sys
import tempfile
from time import monotonic_ns

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/system"))
from works.production import observation_hash
from performance.desktop_actions import background

libc = ctypes.CDLL(None, use_errno=True)
REQUEST = dict(t=36, width=320, height=180, frames=1024, rate=48000)


def measure(pid):
    # On macOS, rusage_info_v4 includes shared mappings in RSS. Keep the
    # kernel's physical charge separate from RSS and from plugin declarations.
    values = (ctypes.c_uint64 * 37)()
    if libc.proc_pid_rusage(pid, 4, ctypes.byref(values)):
        raise OSError(ctypes.get_errno(), "proc_pid_rusage")
    return dict(resident=values[8], physical=values[9], peak=values[30])


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def product(folder):
    seal = json.loads((folder / "frozen.json").read_bytes())
    app, = folder.glob("*.app")
    host = app / "Contents/MacOS/cutrans-headless"
    source = folder / "SDK/client.py"
    assert seal["headless"] == digest(host) and seal["sdk"]["client.py"] == digest(source)
    loader = importlib.util.spec_from_file_location("client", source)
    sdk = importlib.util.module_from_spec(loader)
    loader.loader.exec_module(sdk)
    return sdk, host, {k: seal[k] for k in ("version", "headless", "archive", "compiler")}


def trial(directory, installation, work, treatment):
    before = background()
    sdk, host, info = installation
    profile = directory / "user"
    client = sdk.Client(host, home=profile, mode="isolated")
    env = {k: v for k, v in os.environ.items() if not k.startswith("CUTRANS_")}
    env.update(HOME=str(directory), CFFIXED_USER_HOME=str(directory), TMPDIR=str(directory) + "/",
               CUTRANS_HOME=str(profile))
    if treatment == "private":
        env["CUTRANS_INSTANCE_BYTES"] = "0"
    client.env = env
    sdk.install_services(host, profile, host.parents[3] / "Plugins", env=env,
                         services=["mcp", "encode.png", "encode.wav"])
    rows = []
    memory = {}
    with client as c:
        # Fresh users include the cost of LLVM compilation at first use.
        # No result is accepted unless both upstream paths actually ran.
        for name in ("A", "B"):
            imported = c.call("env.import", environment=name, path=str(work))
            assert imported["revision"] == 18
        pid = c.process.pid
        memory["empty"] = measure(pid)

        def open_space(name):
            return c.call("open", environment=name)["space"]

        def read(space, phase):
            start = monotonic_ns()
            result = c.call("observe", space=space, id=1, stats=True, request=REQUEST)
            duration = monotonic_ns() - start
            sampled = {item["id"] for item in result["stats"]["samples"] if not item["memoHit"]}
            assert {1, 6, 8} <= sampled, sampled
            output = observation_hash(result, "1", REQUEST["t"])
            assert set(output) == {"audio", "image"}
            rows.append(dict(phase=phase, ms=duration / 1e6, **output))
            if result.get("frame"):
                c.call("frame.release", space=space, frame=result["frame"])

        a, b = open_space("A"), open_space("B")
        read(a, "first")
        memory["one"] = measure(pid)
        read(b, "peer")
        memory["two"] = measure(pid)
        for space in (a, b, a, b):
            read(space, "repeat")
        for space in (a, b):
            c.call("close", space=space)
        memory["closed"] = measure(pid)
        for name in ("A", "B", "B", "A"):
            space = open_space(name)
            read(space, "reopen")
            assert c.call("env.status", space=space)["revision"] == 18
            c.call("close", space=space)
        memory["last"] = measure(pid)
    assert not client.process or client.process.returncode == 0
    return dict(treatment=treatment, product=info, observations=rows, memory=memory,
                background=[before, background()])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("old", "new", "old-work", "new-work"):
        parser.add_argument("--" + key, type=lambda value: Path(value).resolve(strict=True), required=True)
    args = parser.parse_args()
    old, new = product(args.old), product(args.new)
    assert old[2]["version"] != new[2]["version"]
    # Every treatment appears twice in each ordinal position.
    orders = ("abc", "bca", "cab", "cba", "acb", "bac")
    plans = dict(a=(old, args.old_work, "previous"), b=(new, args.new_work, "private"),
                 c=(new, args.new_work, "shared"))
    runs = []
    samples = defaultdict(lambda: defaultdict(list))
    for index, name in enumerate("".join(orders)):
        with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as temp:
            run = trial(Path(temp), *plans[name])
        for row in run["observations"]:
            samples[run["treatment"]][row["phase"]].append(row["ms"])
        runs.append(run)
        print(index + 1, run["treatment"], flush=True)
    hashes = {(row["image"], row["audio"]) for run in runs for row in run["observations"]}
    assert len(hashes) == 1
    timings = {k: {phase: median(v) for phase, v in groups.items()} for k, groups in samples.items()}
    memory = {k: {label: median(t["memory"][label]["physical"] for t in runs if t["treatment"] == k)
                  for label in runs[0]["memory"]} for k in timings}
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    result = dict(request=REQUEST, medianMs=timings, medianPhysicalBytes=memory, orders=orders,
                  samples=sum(len(r["observations"]) for r in runs), trials=runs)
    (proof / "compare-instances.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(timings, memory)


if __name__ == "__main__":
    main()
