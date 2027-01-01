"""Measure the heap of the signed GSV process separately from instance charges.

Run in dev_task on macOS. Supply --release and --models (the local attachment
directory containing speech/). Each case starts a new signed process. Only
the child receives allocator environment variables. Full dumps stay in scratch.
"""
import argparse
import base64
from collections import Counter, defaultdict
import ctypes
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time


def prepare(root, release, models, connect, relief):
    import pack
    from client import install_services
    plugins = release / "Plugins"
    init = connect()
    install_services(init.command[0], root / "profile", plugins, env=init.env,
                     services=["mcp", "encode.wav"])
    source = root / "models"
    api = source / "api"
    api.mkdir(parents=True)
    provider = json.loads((plugins / "ct.speech.cti").read_bytes())["manifest"]
    (api / "plugin.json").write_text(provider)
    exports = {key: dict(format="ct.speech.gsv5", title="GSV5", path="speech")
               for key in ("turbo", "dev")}
    name = "ct.speech.models"
    manifest = dict(abi=json.loads(provider)["abi"], name=name, title=name,
                    requires=["ct.speech"], exports=exports)
    (source / "plugin.json").write_bytes(pack.encode(manifest))
    library = root / name
    pack.folder(pack.build(source, libraries=[api]), models, library)
    installed = {}
    with init as c:
        if relief:
            # Standalone probe for the platform operation. This disposable
            # process has no real projects or other users. The application,
            # package set and the system's global settings remain untouched.
            probe = root / "probe"
            probe.mkdir()
            fmt = "bench.count"
            (probe / "plugin.json").write_bytes(pack.encode(dict(
                abi=manifest["abi"], name="bench.relief", title="测量进程回收",
                projection=fmt, formats={fmt: dict(present="value")},
                schema=dict(type="object", fields=dict(enabled=dict(type="number"))))))
            (probe / "plugin.c").write_text("""
#include "Cutrans.h"
extern size_t malloc_zone_pressure_relief(void *, size_t);
CTV ct_render(CT *c, CTV v) {
    CTV out = c->object(c);
    double result = c->number(c->get(v, "enabled")) ? (double)malloc_zone_pressure_relief(NULL, 0) : -1;
    c->put(c, out, "reported", c->num(c, result));
    return out;
}
""")
            artifact = root / "bench.relief.cti"
            artifact.write_bytes(pack.build(probe, target="aarch64-macos"))
            c.call("install", path=str(artifact))
            installed["bench.relief"] = sha256(artifact.read_bytes()).hexdigest()
        for package in ("ct.media", "ct.speech", "ct.speech.samples", "ct.tts", name):
            folder = library if package == name else next((release / "Packages" / package).glob("*/package.json")).parent
            c.call("install", path=str(folder))
            installed[package] = json.loads((folder / "package.json").read_bytes())["digest"]
    return installed


def capture(root, label, binary, *args):
    path = root / (label + "-" + binary + ".txt")
    with path.open("wb") as sink:
        result = subprocess.run(["/usr/bin/" + binary, *args], stdout=sink, stderr=subprocess.PIPE,
                                text=True, errors="replace", timeout=90)
    if result.returncode:
        raise RuntimeError((binary, result.returncode, result.stderr[:300]))
    return path


def snapshot(c, root, events, label, *, trim=False, stacks=False, critical=False):
    kwargs = dict(level="critical") if trim and critical else {}
    state = c.call("runtime.trim" if trim else "runtime.resources", **kwargs)
    pid = c.process.pid
    assert not state["leases"] and not state["device"]["creates"]
    usage = (ctypes.c_uint64 * 37)()
    if ctypes.CDLL(None, use_errno=True).proc_pid_rusage(pid, 4, ctypes.byref(usage)):
        raise OSError(ctypes.get_errno(), "proc_pid_rusage")
    event = dict(label=label, rss=usage[8], footprint=usage[9],
                 instances=state["bytes"], scratch=state["scratch"]["bytes"],
                 detached=state["detached"]["bytes"], cache=state["cache"]["currentBytes"],
                 output=state["cache"]["outputBytes"], unknown=state["unknownCount"],
                 creates=state["creates"], destroys=state["destroys"])
    if "pressure" in state:
        event["pressure"] = state["pressure"]
    if trim:
        assert not state["entries"] and not state["unknownCount"] and not state["bytes"]
        assert not event["scratch"] and not event["detached"]
        for key in ("allocatorReleasedBytes", "trimmed", "evictedResults", "shrunk", "shrunkBytes"):
            if key in state:
                event[key] = state[key]
    pid = str(pid)
    categories = capture(root, label, "footprint", "-f", "bytes", "-p", pid).read_text()
    event["categories"] = {}
    for line in categories.splitlines():
        match = re.fullmatch(r"\s*(\d+) B\s+(\d+) B\s+(\d+) B\s+(\d+)\s+(.+?)\s*", line)
        if match and (match[5] == "TOTAL" or "Malloc" in match[5] or int(match[1]) > 4 << 20):
            event["categories"][match[5]] = dict(zip(
                ("dirty", "clean", "reclaimable", "regions"), map(int, match.groups()[:4])))
    assert "TOTAL" in event["categories"]
    heap = capture(root, label, "heap", "-s", "-q", "--noContent", pid).read_text()
    match = re.search(r"All zones: (\d+) nodes \((\d+) bytes\)", heap)
    if not match:
        raise ValueError(heap[:360])
    event["nodes"], event["liveBytes"] = map(int, match.groups())
    images = capture(root, label, "vmmap", "-wide", pid).read_text()
    event["images"] = {name: name in images for name in ("libonnxruntime.dylib", "libcutrans-voice.dylib")}
    event["vmSummary"] = [line for line in images.splitlines()
                          if re.match(r"(?:Malloc (?:Large|Small).*see MALLOC ZONE|DefaultMallocZone_)", line)]
    event["largeEmptySizes"] = sorted(int(b, 16) - int(a, 16) for a, b in
                                      re.findall(r"Malloc Large \(empty\)\s+([a-f0-9]+)-([a-f0-9]+)", images))
    if stacks:
        # Full symbol traces can exceed 150 MiB. Stream the log from scratch
        # to avoid creating extra transient memory pressure on the child.
        history = capture(root, label, "malloc_history", pid, "-allBySize", "-quiet")
        read_stacks(event, history)
    events.append(event)
    print(label, "charge/live/instances MiB", *(round(event[k]/2**20, 2)
          for k in ("footprint", "liveBytes", "instances")), event["images"], flush=True)


def read_stacks(event, history):
    by_library = Counter()
    examples = defaultdict(list)
    with history.open(errors="replace") as stream:
        for row in stream:
            m = re.match(r"([\d,]+) calls? for ([\d,]+) bytes: (.*)", row)
            if not m or "(libsystem_malloc.dylib)" not in m[3].rsplit(" | ", 1)[-1]:
                continue
            # Skip mmap, thread stacks and other VM bookkeeping in the trace.
            # These are grouped stack labels, not an exclusive ownership tree.
            library = ("onnx" if "(libonnxruntime.dylib)" in m[3] else
                       "voice" if "(libcutrans-voice.dylib)" in m[3] else "other")
            size = int(m[2].replace(",", ""))
            by_library[library] += size
            if len(examples[library]) < 2:
                stack = re.sub(r"0x[0-9a-fA-F]+ ", "", m[3])
                examples[library].append(dict(count=int(m[1].replace(",", "")), size=size, stack=stack))
    event["stackBytes"] = by_library
    event["largestStacks"] = examples
    assert by_library, "malloc_history returned no allocation records"


def run(c, root, report, args):
    key = report["name"]
    c.call("env.create", environment=root.name)
    space = c.call("open", environment=root.name)["space"]
    target = c.call("create", space=space, plugin="ct.tts",
                    values=dict(segments=[{"$id": "one", "text": "大家好，欢迎来到海边。"}]))["id"]
    options = dict(segment="one", model="ct.speech.models/turbo", adapter="",
                   sample="ct.speech.samples/aishell3_0011")
    events = report["events"] = []

    def snap(label, trim=False, stack=False):
        snapshot(c, root, events, label, trim=trim, stacks=stack and key.startswith("stacks"),
                 critical=args.critical)

    if args.relief:
        probe = c.call("create", space=space, plugin="bench.relief", values=dict(enabled=0))["id"]
        assert c.call("observe", space=space, id=probe, stats=True)["value"]["reported"] == -1
    snap("opened", stack=True)
    for i in range(args.rounds):
        job = c.call("job.start", space=space, id=target, name="synthesize", args=options)["job"]
        limit = time.monotonic() + 180
        while (state := c.call("job.status", space=space, job=job))["status"] in ("queued", "running"):
            if time.monotonic() >= limit:
                raise TimeoutError(key)
            time.sleep(.025)
        assert state["status"] == "ready", state
        snap(f"ready{i}")
        snap(f"clean{i}", trim=True, stack=i == 0)
        if i < args.rounds - 1:
            c.call("job.discard", space=space, job=job)
            snap(f"discarded{i}")
    c.call("job.commit", space=space, job=job)
    c.call("env.flush", space=space)
    snap("accepted")
    wav = base64.b64decode(c.call("observe", space=space, id=target, stats=True,
                                request=dict(t=0, frames=288000, rate=48000))["audio"], validate=True)
    raw = wav[wav.index(b"data") + 8:]
    assert len(raw) == 288000 * 4 and any(raw)
    report["pcm"] = sha256(raw).hexdigest()
    snap("observed")
    if args.relief:
        c.call("patch", space=space, id=probe, revision=c.call("read", space=space, id=probe)["revision"],
               patches=[dict(op="replace", path="/enabled", value=1)])
        snap("preRelief")
        report["pressureReturn"] = c.call("observe", space=space, id=probe, stats=True)["value"]["reported"]
        assert report["pressureReturn"] >= 0
        snap("postRelief")
    c.call("close", space=space)
    snap("closed", trim=True, stack=True)
    if args.delay:
        time.sleep(args.delay)
        snap("idle")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, required=True)
    parser.add_argument("--models", type=Path, required=True)
    parser.add_argument("--rounds", type=int, default=2)
    parser.add_argument("--delay", type=float, default=0)
    parser.add_argument("--label", default="voice-heap")
    parser.add_argument("--relief", action="store_true", help="test macOS pressure relief after the final trim")
    parser.add_argument("--critical", action="store_true", help="request critical pressure at each trim")
    parser.add_argument("--cases", nargs="+", choices=["normal", "largeOff", "stacks", "stacksOff"],
                        default=["normal", "largeOff", "stacks"])
    args = parser.parse_args()
    if args.rounds < 1 or args.delay < 0 or not re.fullmatch(r"[A-Za-z0-9_-]+", args.label):
        parser.error("expected positive rounds, nonnegative delay, and a filename stem")
    release = args.release.resolve()
    sys.path.insert(0, str(release / "SDK"))
    from client import Client
    host, = release.glob("*.app/Contents/MacOS/cutrans-headless")
    digest = sha256(host.read_bytes()).hexdigest()
    assert digest == json.loads((release / "frozen.json").read_bytes())["headless"]
    subprocess.run(["/usr/bin/codesign", "--verify", str(host)], check=True)
    report = dict(host=digest, runs=[], rounds=args.rounds, delay=args.delay, critical=args.critical,
                  script=sha256(Path(__file__).read_bytes()).hexdigest())
    proof = Path(os.environ["CUTRANS_PROOF_DIR"]) / (args.label + ".json")
    scratch = Path(os.environ["CUTRANS_SCRATCH_DIR"])
    with tempfile.TemporaryDirectory(dir=scratch, prefix="heap-") as tmp:
        execute(Path(tmp), args, release, host, Client, report, proof)


def execute(root, args, release, host, Client, report, proof):

    def connect():
        client = Client(host, home=root / "profile", mode="isolated")
        for k in list(client.env):
            if k.startswith("Malloc") or k in ("CUTRANS_RUNTIME", "CUTRANS_INSTANCE_BYTES", "CUTRANS_INSTANCE_IDLE_MS"):
                client.env.pop(k)
        client.env.update(HOME=str(root), TMPDIR=str(root) + "/", CFFIXED_USER_HOME=str(root))
        return client

    report["packages"] = prepare(root, release, args.models.resolve(), connect, args.relief)
    for i, key in enumerate(args.cases):
        folder = root / (str(i) + "-" + key)
        folder.mkdir()
        print("trial", folder.name, flush=True)
        client = connect()
        if key.startswith("stacks"):
            client.env.update(MallocStackLogging="1", MallocStackLoggingDirectory=str(folder))
        if key.endswith("Off"):
            client.env["MallocLargeCache"] = "0"
        entry = dict(name=key, env={k: v for k, v in client.env.items() if k in ("MallocStackLogging", "MallocLargeCache")})
        report["runs"].append(entry)
        with client as c:
            process = c.process
            run(c, folder, entry, args)
        assert process.returncode == 0
        assert entry["pcm"] == report["runs"][0]["pcm"]
        proof.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
