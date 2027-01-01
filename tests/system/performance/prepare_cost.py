"""Compare signed applications using identical time-free calculation and changing requests.

The old process receives its own SDK, service and manifest. Every trial uses a
new profile. The measured interval starts after tool discovery and creation.
"""
import argparse
from hashlib import sha256
import importlib.util
import json
from math import ceil
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
import tempfile
import time
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from evaluation.preparation import MANIFEST, NAME, SOURCE

NS = time.monotonic_ns


def digest(file):
    return sha256(file.read_bytes()).hexdigest()


def prepare(release, work):
    work.mkdir()
    snapshot = json.loads((release / "frozen.json").read_bytes())
    host = next(release.glob("Cutrans *.app/Contents/MacOS/cutrans-headless")).resolve()
    archive = next(release.glob("Cutrans-SDK-*.zip"))
    assert digest(host) == snapshot["headless"] and digest(archive) == snapshot["archive"]
    with zipfile.ZipFile(archive) as frozen:
        frozen.extractall(work)
    sdk = work / "SDK"
    abi = json.loads((sdk / "example/demo.dial/plugin.json").read_bytes())["abi"]
    spec = importlib.util.spec_from_file_location("bench_client", sdk / "client.py")
    api = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(api)
    src = work / NAME
    src.mkdir()
    (src / "plugin.zig").write_text(SOURCE)
    (src / "plugin.json").write_text(json.dumps(dict(MANIFEST, abi=abi)))
    package = work / (NAME + ".cti")
    subprocess.run([sys.executable, "-B", sdk / "pack.py", src, package], cwd=work, check=True,
                   timeout=120, stdout=subprocess.DEVNULL)
    services = release / "Plugins"
    info = dict(host=snapshot["headless"], sdk=snapshot["archive"], version=snapshot["version"],
                source=digest(src / "plugin.zig"), package=digest(package),
                service=digest(services / "ct.mcp.cti"))

    def trial(index, mode):
        base = work / str(index)
        base.mkdir()
        profile = base / "user"
        env = {k: v for k, v in os.environ.items() if not k.startswith("CUTRANS_")}
        env.update(HOME=str(base), CFFIXED_USER_HOME=str(base), TMPDIR=str(base) + "/",
                   CUTRANS_HOME=str(profile))
        api.install_services(host, profile, services, env=env, services=["mcp"])
        client = api.Client(host, mode="isolated")
        client.env = env
        with client as c:
            assert "observe" in {tool["name"] for tool in c.tools()}
            assert c.call("install", path=str(package))["name"] == NAME
            space = c.call("blank")["space"]
            target = dict(space=space, id=c.call("create", space=space, plugin=NAME)["id"])
            request = dict(step=5)
            before = c.call("runtime.resources")
            assert before["creates"] == 0
            cached = set((profile / "Cache").glob("*.dylib"))
            start = NS()
            extra = {}
            if mode:
                options = dict(request=request) if mode == "sample" else {}
                job = c.call("runtime.prepare", **target, **options)
                submitted = NS()
                while job["status"] in ("queued", "running"):
                    assert NS() - start < 10_000_000_000
                    time.sleep(.0002)
                    job = c.call("job.status", space=space, job=job["job"])
                assert job["status"] == "prepared", job
                extra = dict(submitUs=(submitted-start)/1000, codeUs=job["codeNs"]/1000,
                             sampleUs=job["sampleNs"]/1000)
            demand = NS()
            answer = c.call("observe", **target, request=request)
            returned = NS()
            assert answer["value"] == {"n": 20} and answer["revision"] == 1
            after = c.call("runtime.resources")
            assert after["creates"] == 1 and after["leases"] == 0
            new_files = set((profile / "Cache").glob("*.dylib")) - cached
            assert len(new_files) == 1, new_files
            times = []
            for step in range(10, 58):
                t = NS()
                result = c.call("observe", **target, request=dict(step=step))
                duration = NS() - t
                assert result["value"] == {"n": step*3+5}
                times.append(duration / 1000)
            final = c.call("runtime.resources")
            assert final["creates"] == 1 and final["hits"] >= len(times) and final["leases"] == 0
            samples = dict(firstUs=(returned-demand)/1000, totalUs=(returned-start)/1000,
                           readyUs=(demand-start)/1000, measuredProcessBytes=after["pressure"]["processBytes"],
                           liveInstanceBytes=after["bytes"], firstHits=after["hits"],
                           totalHits=final["hits"], steadyUs=times, **extra)
            return samples
    return trial, info


def stats(data):
    def summary(values):
        return dict(n=len(values), median=median(values), p95=sorted(values)[ceil(.95*len(values))-1])
    metrics = {key:summary([trial[key] for trial in data]) for key in data[0]
               if key != "steadyUs" and all(trial[key] is not None for trial in data)}
    metrics["steadyUs"] = summary([v for trial in data for v in trial["steadyUs"]])
    return metrics


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--baseline", type=Path, required=True)
    p.add_argument("--release", type=Path, required=True)
    p.add_argument("--rounds", type=int, default=12)
    args = p.parse_args()
    assert args.rounds >= 4
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as folder:
        work = Path(folder)
        old, old_info = prepare(args.baseline.resolve(), work/"baseline")
        new, new_info = prepare(args.release.resolve(), work/"current")
        assert old_info["source"] == new_info["source"]
        cases = [("baseline", old, ""), ("direct", new, ""), ("code", new, "code"), ("sample", new, "sample")]
        trials = {name: [] for name, *_ in cases}
        order = []
        for index in range(args.rounds):
            # Balance first and last positions; no simultaneous processes.
            shift = index % len(cases)
            batch = cases[shift:] + cases[:shift]
            if index // len(cases) % 2:
                batch.reverse()
            order.append([name for name, *_ in batch])
            for i, (name, run, mode) in enumerate(batch):
                trials[name].append(run(index*len(cases)+i, mode))
        metrics = {name: stats(records) for name, records in trials.items()}
        report = dict(baseline=old_info, current=new_info, cases=metrics, order=order, trials=trials)
    path = Path(os.environ["CUTRANS_PROOF_DIR"]) / "prepare-cost.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(path)
    for case, counts in metrics.items():
        print(case, {k: round(v["median"], 3) for k, v in counts.items()})


if __name__ == "__main__":
    main()
