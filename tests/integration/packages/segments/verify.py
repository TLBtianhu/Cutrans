"""Exercise an independent value plugin via the supplied SDK and signed macOS app."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time


PLUGIN = "blind.segments"
ENVIRONMENT = "数码计数"
TABLE_BYTES = 65536 * 4
FIELDS = ("budgetBytes", "bytes", "creates", "requests", "hits", "destroys", "idle",
          "shrinks", "shrinkBytes", "shrunk", "shrunkBytes", "trimmed", "rejected",
          "failures", "allocationDenied", "pressure")


def file_digest(path):
    digest = sha256()
    with path.open("rb") as data:
        for chunk in iter(lambda: data.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def count_segments(first, last):
    # Count the individual segments using a character mask for each decimal glyph.
    glyphs = ("abcdef", "bc", "abdeg", "abcdg", "bcfg", "acdfg", "acdefg", "abc", "abcdefg", "abcdfg")
    return sum(len(glyphs[int(d)]) for n in range(first, last + 1) for d in str(n))


def check_sample(client, space, row, last):
    sample = client.call("observe", space=space, id=row, request={"last": last}, stats=True)
    expected = count_segments(0, last)
    assert sample["value"] == {"lit": expected} and sample["revision"] == 1, sample
    stats = sample["stats"]
    assert stats["renders"] == 1 and not stats["samples"][0]["memoHit"], stats
    assert stats["samples"][0]["request"] == {"last": last}
    return {"last": last, "expected": expected, "actual": sample["value"]["lit"],
            "renders": stats["renders"], "memoHits": stats["memoHits"]}


def verify_mock(sdk, source, work):
    common = [sys.executable, "-B", sdk / "mock.py", source, "--values", '{"first":37}',
              "--request", '{"last":103}', "--shrink", "--warmup"]

    def warmup(override):
        return subprocess.run([*common, json.dumps(override)], cwd=work, text=True,
                              capture_output=True, timeout=120)

    def check(override):
        run = warmup(override)
        assert run.returncode == 0, (run.stdout, run.stderr)
        payload = json.loads(run.stdout)
        assert payload["result"] == {"lit": count_segments(37, 103)}, payload
        assert payload["instances"]["hits"] == payload["instances"]["creates"] == 1
        assert payload["shrunk"] == 1 and payload["shrunkBytes"] == TABLE_BYTES
        assert payload["instances"]["destroys"] == 1 and payload["memory"]["current"]["bytes"] == 0
        assert payload["memory"]["allocations"] == payload["memory"]["releases"] == 3
        return payload

    changed = check({"last": 49})
    illegal = warmup({"t": 0})
    assert illegal.returncode != 0 and "UnknownRequestField" in illegal.stdout + illegal.stderr
    assert "request/t" in illegal.stdout + illegal.stderr
    same = check({})
    assert changed["result"] == same["result"]
    # A range error is possible only during preheating. Check that the override was applied.
    invalid = warmup({"last": 36})
    assert invalid.returncode != 0 and "结束编号小于起始编号" in invalid.stdout + invalid.stderr
    scalar = warmup(0)
    assert scalar.returncode != 0 and "--warmup" in scalar.stderr and "{}" in scalar.stderr
    return dict(nonTemporal=True, rejectsTime=True, unchanged=True, checksOverride=True,
                shrunkBytes=changed["shrunkBytes"], hits=changed["instances"]["hits"],
                lit=changed["result"]["lit"], unchangedLit=same["result"]["lit"],
                errorTime=json.loads(illegal.stderr)["error"], errorRange=json.loads(invalid.stderr)["error"],
                errorScalar=json.loads(scalar.stderr)["error"])


def snapshot(data):
    assert data["leases"] == data["scratch"]["bytes"] == data["detached"]["bytes"] == 0
    for entry in data["entries"]:
        assert entry["provider"] == PLUGIN and entry["status"] == "idle" and entry["canShrink"]
    return {key: data[key] for key in FIELDS if key in data}


def verify_isolated(client, package):
    assert client.call("install", path=str(package))["name"] == PLUGIN
    client.call("env.create", environment=ENVIRONMENT)
    space = client.call("open", environment=ENVIRONMENT)["space"]
    row = client.call("create", space=space, plugin=PLUGIN)["id"]
    samples = [check_sample(client, space, row, 1234)]
    initial = snapshot(client.call("runtime.resources", instances="all"))
    assert initial["idle"] == initial["creates"] == 1 and initial["hits"] == 0
    warning = snapshot(client.call("runtime.trim", level="warning", instances="all"))
    assert warning["shrunk"] == 1 and warning["trimmed"] == 0 and warning["idle"] == 1
    assert warning["shrunkBytes"] == initial["bytes"] - warning["bytes"] == TABLE_BYTES
    assert warning["bytes"] > 0 and warning["pressure"]["lastLevel"] == "warning"
    repeat = snapshot(client.call("runtime.trim", level="warning", instances="all"))
    assert repeat["shrunkBytes"] == 0 and repeat["bytes"] == warning["bytes"]
    samples.append(check_sample(client, space, row, 65534))
    reused = snapshot(client.call("runtime.resources", instances="all"))
    assert reused["hits"] == reused["creates"] == 1 and reused["destroys"] == 0
    assert reused["bytes"] == initial["bytes"] and reused["requests"] == 2
    critical = snapshot(client.call("runtime.trim", level="critical", instances="all"))
    assert critical["trimmed"] == critical["destroys"] == 1
    assert critical["bytes"] == critical["idle"] == 0 and critical["pressure"]["lastLevel"] == "critical"
    samples.append(check_sample(client, space, row, 0))
    rebuilt = snapshot(client.call("runtime.resources", instances="all"))
    assert rebuilt["creates"] == 2 and rebuilt["bytes"] == initial["bytes"]
    idle = snapshot(client.call("runtime.trim", instances="all"))
    assert idle["trimmed"] == 1 and idle["bytes"] == idle["idle"] == 0
    saved = client.call("env.flush", space=space)
    assert saved["revision"] == saved["savedRevision"] == 1 and not saved["pending"] and not saved["error"]
    return row, dict(samples=samples, initial=initial, warning=warning, repeat=repeat, reused=reused,
                     critical=critical, rebuilt=rebuilt, idle=idle, savedRevision=saved["savedRevision"])


def budgets(Client, exe, home, row):
    results = {}
    # Distinguish a refused lease, failed constructor and refused table allocation.
    for limit, counters in [(0, (1, 0, 0, 0)), (1, (0, 1, 1, 0)), (64, (0, 0, 1, 1))]:
        connection = Client(exe, home=home, mode="isolated")
        connection.env["CUTRANS_INSTANCE_BYTES"] = str(limit)
        with connection as client:
            space = client.call("open", environment=ENVIRONMENT)["space"]
            result = check_sample(client, space, row, 65534)
            state = snapshot(client.call("runtime.resources", instances="all"))
            assert state["budgetBytes"] == limit and state["bytes"] <= limit
            assert tuple(state[k] for k in ("rejected", "failures", "allocationDenied", "creates")) == counters
            results[limit] = dict(sample=result, state=state)
            assert client.call("runtime.trim")["bytes"] == 0
    return results


def desktop(Client, exe, home, row, proof, *, dark):
    presentation = "dark" if dark else "light"
    target = home.parent / f"controls-{presentation}.json"
    settled = home.parent / f"trimmed-{presentation}.json"
    shrunken = home.parent / f"shrunken-{presentation}.png"
    shot = home.parent / f"trimmed-{presentation}.png"
    size = "resize:920x650;" if dark else ""
    ui = (f"{size}id:composition/{row};live:0.3;id:tab/tasks;id:runtime/resources;"
          f"id:runtime/shrink;snap:{shrunken};targets:{target};live:2.5;"
          f"id:runtime/trim;targets:{settled};live:1.5")
    command = [str(exe.with_name("cutrans")), "--studio", "--silent", "--environment", ENVIRONMENT,
               f"--nanoui-snapshot={shot}", f"--nanoui-script={ui}"]
    if dark:
        command.append("--nanoui-dark")
    with subprocess.Popen(command, env=dict(os.environ, CUTRANS_HOME=str(home)),
                          text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        def wait_for(path):
            deadline = time.monotonic() + 15
            while proc.poll() is None and time.monotonic() < deadline:
                if path.exists() and path.stat().st_size:
                    return
                time.sleep(0.02)
            raise RuntimeError(f"未等到桌面控件 {path.name}")

        try:
            wait_for(target)
            with Client(exe, home=home, mode="attach") as client:
                space, = client.call("env.list")["spaces"]
                assert space["environment"] == ENVIRONMENT
                warning = snapshot(client.call("runtime.resources", instances="all"))
                # Overlapping desktop previews may have borrowed separate exclusive objects.
                count = warning["idle"]
                assert count > 0 and warning["shrinkBytes"] == TABLE_BYTES * count, warning
                assert warning["pressure"]["lastLevel"] == "warning"
                sample = check_sample(client, space["space"], row, 785)
                reused = snapshot(client.call("runtime.resources", instances="all"))
                assert reused["creates"] == warning["creates"] and reused["hits"] == warning["hits"] + 1
                assert reused["bytes"] == warning["bytes"] + TABLE_BYTES
                wait_for(settled)
                idle = snapshot(client.call("runtime.resources", instances="all"))
                assert idle["bytes"] == idle["idle"] == 0 and idle["destroys"] == reused["destroys"] + count
            out, err = proc.communicate(timeout=10)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()
    assert proc.returncode == 0, err
    status = json.loads(out)
    assert status["route"] == "tasks" and status["revision"] == 1 and status["id"] == row

    def controls(path):
        return {b["id"]: b["value"] for b in json.loads(path.read_text())
                if b["id"] in ("runtime/summary", "runtime/pressure", "runtime/usage")}

    assert f"闲置 {count} {warning['bytes']}B" in controls(target)["runtime/summary"]
    assert "闲置 0 0B" in controls(settled)["runtime/summary"]
    proof.joinpath(f"segments-{presentation}-warning.png").write_bytes(shrunken.read_bytes())
    if not dark:
        proof.joinpath("segments-idle.png").write_bytes(shot.read_bytes())
    return dict(warning=warning, sample=sample, reused=reused, idle=idle,
                afterShrink=controls(target), afterTrim=controls(settled), revision=status["revision"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", required=True, type=Path)
    release = parser.parse_args().release.resolve()
    sdk = release / "SDK"
    sys.path.insert(0, str(sdk))
    from client import Client, install_services

    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    work = Path(tempfile.mkdtemp(dir=os.environ["CUTRANS_SCRATCH_DIR"])).resolve()
    source = Path(__file__).resolve().parent
    mock = verify_mock(sdk, source, work)
    app, home, package = release / "Cutrans 0.49.app", work / "home", work / (PLUGIN + ".cti")
    exe = app / "Contents/MacOS/cutrans-headless"
    subprocess.run(["codesign", "--verify", "--strict", app], check=True)
    subprocess.run([sys.executable, "-B", sdk / "pack.py", source, package],
                   cwd=work, check=True)
    services = install_services(exe, home, release / "Plugins", services=["gui", "mcp"])
    with Client(exe, home=home, mode="isolated") as client:
        row, isolated = verify_isolated(client, package)
    report = dict(release=release.name, services=services, sha256=file_digest(package),
                  desktopSha256=file_digest(exe.with_name("cutrans")), headlessSha256=file_digest(exe),
                  sdkSha256=file_digest(release / "Cutrans-SDK-0.49.zip"),
                  mock=mock, isolated=isolated, budgets=budgets(Client, exe, home, row),
                  desktop=desktop(Client, exe, home, row, proof, dark=False),
                  darkNarrow=desktop(Client, exe, home, row, proof, dark=True))
    path = proof / "segments.json"
    pending = path.with_suffix(".tmp")
    pending.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    pending.replace(path)
    print("通过模拟器预热、独立实例收缩、预算退路及桌面重开验证", proof / "segments.json")


if __name__ == "__main__":
    main()

