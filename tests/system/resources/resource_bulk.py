"""Benchmark metadata discovery with 100 installed one-MiB data packages."""
import hashlib
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services
from resources.resource_choices import pack, packages, Client, disk


def resident(client):
    return int(subprocess.check_output(["/bin/ps", "-o", "rss=", "-p", str(client.process.pid)]))


def timed(fn):
    start = time.perf_counter_ns()
    value = fn()
    return value, round((time.perf_counter_ns() - start) / 1e6, 4)


def timing(values):
    return dict(n=len(values), firstMs=values[0], medianMs=statistics.median(values),
                p95Ms=statistics.quantiles(values, n=20, method="inclusive")[18], maxMs=max(values))


def bulk(tmp):
    # These are real packages with separate receipts, archives and attachments.
    payload = tmp / "payload"
    payload.mkdir()
    result = []
    for i in range(100):
        name = f"lab.samples{i:03d}"
        (payload / "samples").write_bytes(bytes([i]) * (1024 * 1024))
        manifest = dict(abi=46, name=name, title=f"样品 {i}", requires=["test.material"],
                        exports=dict(sample=dict(title=f"样品 {i}", path="samples", format="test.surface")))
        result.append(pack(tmp, manifest, deps=("test.material",), payload=payload))
    return result


def check(desktop, host, runtime, tmp):
    owner, tiles, _ = packages(tmp)
    installs = bulk(tmp)
    home = tmp / "profile"
    saved = home / "Environments/bulk"
    env = dict(os.environ, HOME=str(tmp), TMPDIR=str(tmp) + "/", CUTRANS_HOME=str(home), CUTRANS_RUNTIME=str(runtime))
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    report = dict(host=hashlib.sha256(host.read_bytes()).hexdigest(), desktop=hashlib.sha256(desktop.read_bytes()).hexdigest(),
                  addedPackages=len(installs), addedPayloadMiB=100, sample="ps RSS in KiB; point samples only",
                  timings="MCP request to parsed reply in ms; installation excludes fixture creation")
    prepare_services(host, home, env=env)
    client = Client(host, home=home, mode="isolated")
    client.env.update(env)
    selected = "test.tiles/red"
    with client as c:
        for p in (owner, tiles):
            c.call("install", path=p)
        c.call("env.create", environment="bulk")
        s = c.call("open", environment="bulk")["space"]
        target = c.call("create", space=s, plugin="test.material", values=dict(face=selected))["id"]
        c.call("env.flush", space=s)
        before = disk.stamp(saved)
        baseline = c.call("state", space=s)
        projection = c.call("observe", space=s, id=target)["value"]
        assert projection["face"] == selected
        assert set(baseline["packages"]) == {"test.material", "test.tiles"}
        report["revision"] = baseline["revision"]
        report["rssKiB"] = dict(before=resident(c))

        def query(count):
            values = []
            for _ in range(50):
                page, ms = timed(lambda: c.call("candidates", space=s, id=target, path="/face"))
                values.append(ms)
                assert page["revision"] == baseline["revision"]
                assert len(page["items"]) == count and page["items"][-1]["value"] == selected
            return timing(values)

        report["before"] = query(2)
        report["rssKiB"]["beforeInstall"] = resident(c)
        durations, memory = [], []
        for i, p in enumerate(installs):
            _, elapsed = timed(lambda: c.call("install", path=p))
            durations.append(elapsed)
            if (i + 1) % 10 == 0:
                memory.append(resident(c))
        report["install"] = dict(**timing(durations), sumMs=sum(durations))
        report["rssKiB"]["perTenInstalled"] = memory
        report["after"] = query(102)
        report["rssKiB"]["afterQuery"] = resident(c)
        assert c.call("state", space=s) == baseline
        assert c.call("observe", space=s, id=target)["value"] == projection
        c.call("env.flush", space=s)
        assert disk.stamp(saved) == before
    image = proof / "resource-bulk.png"
    args = [desktop, "--environment", "bulk", "--id", str(target), "--nanoui-dark",
            f"--nanoui-snapshot={image}", "--nanoui-script=id:field/face;live:0.1"]
    output = json.loads(subprocess.check_output(args, env=env, cwd=tmp, timeout=45))
    shown = [row["label"] for row in output["controls"]]
    assert "釉面" in shown and "样品 99" in shown, shown
    assert 2 <= len(shown) < 50, shown
    assert output["revision"] == baseline["revision"] and disk.stamp(saved) == before
    report["menu"] = shown
    report["unchanged"] = ["state", "projection", "pins", "disk", "revision"]
    data = json.dumps(report, ensure_ascii=False, indent=2)
    (proof / "resource-bulk.json").write_text(data + "\n")
    print(data)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as scratch:
        check(*(Path(p).resolve() for p in sys.argv[1:]), Path(scratch))
