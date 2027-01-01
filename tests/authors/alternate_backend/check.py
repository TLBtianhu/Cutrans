#!/usr/bin/env python3
"""Replace only loom.lifts in a four-package installation, using the public SDK."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
CHAIN = ("loom.lifts", "loom.draft", "loom.swatch", "loom.cloth")
BASE, *UPPER = CHAIN
TOP = UPPER[-1]
A = (0, 2, 4, 6, 1, 3, 5, 7)
B = (7, 5, 3, 1, 6, 4, 2, 0)
WORK = "反向提综"
COUNTERS = ("requests", "creates", "hits", "destroys", "failures", "rejected")


def digest(data):
    return sha256(data).hexdigest()


def projection(table, pick):
    return dict(pick=pick, lift=table[pick], mask=1 << table[pick])


def build(sdk, tmp):
    # The stand-alone probe can exercise values rejected by the composition schema.
    probe = [sys.executable, "-B", sdk / "mock.py", HERE / "probe", "--lib", HERE / BASE,
             "--service", "probe.bounds", "--input", "{}"]
    checks = {}
    for budget in (0, 7, 8):
        r = json.loads(subprocess.check_output([*probe, "--memory-budget", str(budget)], cwd=tmp))
        assert r["result"] == [*B, -1, -1], r
        counts = (dict(creates=1, hits=7, destroys=1) if budget == 8
                  else dict(creates=0, hits=0, destroys=0))
        if budget == 7:
            counts.update(allocationDenied=8, failures=8)
        assert r["instances"] == counts, r
        assert r["memory"]["current"]["bytes"] == 0 and r["memory"]["peak"]["managedBytes"] == (8 if budget == 8 else 0)
        checks[budget] = dict(result=r["result"], instances=r["instances"], denied=r["memory"]["denied"])
    file = tmp / (BASE + ".cti")
    subprocess.run([sys.executable, "-B", sdk / "pack.py", HERE / BASE, file], cwd=tmp, check=True)
    return file, checks


def signed_probe(sdk, tmp, host, file):
    from client import Client, install_services

    home = tmp / "probe-user"
    probe = tmp / "probe.bounds.cti"
    subprocess.run([sys.executable, "-B", sdk / "pack.py", HERE / "probe", probe, "--lib", file],
                   cwd=tmp, check=True)
    install_services(host, home, sdk.parent / "Plugins", services="mcp")
    with Client(host, home=home, mode="isolated") as c:
        install(c, file, BASE)
        install(c, probe, "probe.bounds")
    result = {}
    for budget in (0, 7, 8):
        os.environ["CUTRANS_INSTANCE_BYTES"] = str(budget)
        with Client(host, home=home, mode="isolated") as c:
            output = c.call("service.call", service="probe.bounds", input={})["value"]
            assert output == [*B, -1, -1], output
            stats = counters(c)
            assert stats["requests"] == 8
            assert stats["rejected"] == (8 if budget == 0 else 0)
            assert stats["failures"] == (8 if budget == 7 else 0)
            assert stats["hits"] == (7 if budget == 8 else 0)
            assert stats["creates"] == (1 if budget == 8 else 0)
            result[budget] = dict(output=output, stats=stats, plans=instances(c))
    os.environ.pop("CUTRANS_INSTANCE_BYTES")
    return result


def install(c, path, name):
    file = path / (name + ".cti") if path.is_dir() else path
    data = file.read_bytes()
    installed = c.call("install", path=str(path))
    assert installed == json.loads(json.loads(data)["manifest"]) and installed["name"] == name
    index = CHAIN.index(name) if name in CHAIN else 0
    if name in CHAIN:
        assert installed.get("requires", []) == list(CHAIN[max(index - 1, 0):index])
        assert installed.get("link", []) == ([CHAIN[index - 1]] if index in (1, 3) else [])
    version = (json.loads((path / "package.json").read_bytes())["digest"] if path.is_dir()
               else json.loads(data)["sha256"])
    return data, version


def confirm(c, home, expected):
    # A CTI's file hash and the version digest stored in the receipt differ.
    library = c.call("library")
    assert not library["broken"], library
    rows = [row for row in library["packages"] if row["name"] in expected]
    assert len(rows) == sum(map(len, expected.values())), rows
    result = {}
    for name, originals in expected.items():
        files = list((home / "Packages" / name).glob("*/*.cti"))
        copies = [f.read_bytes() for f in files]
        assert sorted(copies) == sorted(data for data, _ in originals), name
        versions = [version for _, version in originals]
        actual = [row for row in rows if row["name"] == name]
        assert sorted(r["digest"] for r in actual) == sorted(versions)
        assert [r["digest"] for r in actual if r["newest"]] == [versions[-1]]
        result[name] = [dict(fileSHA256=digest(data), digest=version)
                        for data, version in originals]
    return result


def counters(c):
    r = c.call("runtime.resources")
    return {k: r[k] for k in COUNTERS}


def sample(c, item, table, pick, mode=None):
    before = counters(c)
    out = c.call("observe", **item, request={}, stats=True)
    assert out["value"] == projection(table, pick), out
    stats = out["stats"]
    assert any(s["id"] == item["id"] and not s["memoHit"] for s in stats["samples"]), stats
    resources = c.call("runtime.resources")
    delta = {k: resources[k] - before[k] for k in COUNTERS}
    if mode:
        assert delta == {k: len(CHAIN) if k in ("requests", mode) else 0 for k in COUNTERS}, delta
    return dict(output=out["value"], renders=stats["renders"], delta=delta)


def instances(c):
    rows = c.call("runtime.resources", instances="all")["entries"]
    fields = ("provider", "digest", "kind", "mode", "managedBytes", "leases", "hits")
    return [{field: r[field] for field in fields} for r in rows if r["provider"] in CHAIN]


def by_package(rows, hits):
    chosen = [r for r in rows if r["hits"] == hits]
    assert len(chosen) == len(CHAIN) and {r["provider"] for r in chosen} == set(CHAIN), rows
    assert all(r["mode"] == "shared" and r["leases"] == 0 for r in chosen), rows
    return {r["provider"]: r["digest"] for r in chosen}


def run_swap(c, home, original, alternate):
    packages = {BASE: [install(c, original / BASE, BASE)]}
    for name in UPPER:
        packages[name] = [install(c, original / (name + ".cti"), name)]
    result = dict(initial=confirm(c, home, packages))
    old_space = c.call("blank")["space"]
    a = dict(space=old_space, id=c.call("create", space=old_space, plugin=TOP)["id"])
    result["coldA"] = sample(c, a, A, 2, "creates")
    result["warmA"] = sample(c, a, A, 2, "hits")
    first = by_package(instances(c), 1)

    # Leave A live, install just the alternative and choose it in a fresh environment.
    packages[BASE].append(install(c, alternate, BASE))
    result["both"] = confirm(c, home, packages)
    assert packages[BASE][0][0] != packages[BASE][1][0]
    c.call("env.create", environment=WORK)
    space = c.call("open", environment=WORK)["space"]
    b = dict(space=space, id=c.call("create", space=space, plugin=TOP)["id"])
    result["coldB"] = sample(c, b, B, 2, "creates")
    result["retainedA"] = sample(c, a, A, 2, "hits")
    result["warmB"] = sample(c, b, B, 2, "hits")
    rows = instances(c)
    assert len(rows) == 2 * len(CHAIN) and by_package(rows, 2) == first, rows
    second = by_package(rows, 1)
    assert all(first[name] != second[name] for name in CHAIN)
    assert first[BASE] == result["initial"][BASE][0]["digest"]
    assert second[BASE] == result["both"][BASE][-1]["digest"]
    new, = [r for r in rows if r["digest"] == second[BASE]]
    assert new["kind"] == "reverse-lifts/1" and new["managedBytes"] == 8, new
    result["coexisting"] = rows
    for item, table, key in ((a, A, "allA"), (b, B, "allB")):
        result[key] = []
        for pick in (*range(8), 2):
            revision = c.call("read", **item)["revision"]
            c.call("write", **item, values={"pick": pick}, revision=revision)
            result[key].append(sample(c, item, table, pick, "hits")["output"])

    saved = c.call("env.flush", space=space)
    assert not saved["pending"] and saved["savedRevision"] == saved["revision"]
    result["revision"] = saved["revision"]
    index = json.loads((home / "Environments" / WORK / "environment.json").read_bytes())
    expected = {name: versions[-1]["digest"] for name, versions in result["both"].items()}
    assert index["plugins"] == expected, index
    result["selected"] = expected

    before = counters(c)
    c.call("close", space=old_space)
    c.call("uninstall", plugin=BASE, digest=result["initial"][BASE][0]["digest"])
    surviving = instances(c)
    assert len(surviving) == len(CHAIN) and by_package(surviving, 10) == second, surviving
    result["destroyedOnRemoval"] = counters(c)["destroys"] - before["destroys"]
    assert result["destroyedOnRemoval"] == len(CHAIN)
    packages[BASE].pop(0)
    result["afterRemoval"] = confirm(c, home, packages)
    result["survivingB"] = sample(c, b, B, 2, "hits")
    for level in ("warning", "critical", None):
        trimmed = c.call("runtime.trim", **({"level": level} if level else {}))
        keep = level == "warning"
        assert trimmed["trimmed"] == (0 if keep else len(CHAIN)), trimmed
        assert len(instances(c)) == (len(CHAIN) if keep else 0)
        result[level or "trim"] = dict(trimmed=trimmed["trimmed"],
                                       next=sample(c, b, B, 2, "hits" if keep else "creates"))
    return result, packages, b["id"]


def desktop(host, home, tmp, proof, number, revision):
    from automation import Pause
    from client import Client

    pause = Pause(tmp, timeout=60)
    steps = ["resize:1000x680", f"id:composition/{number}", "snap:" + str(proof / "before.png"),
             "id:tab/cut", "id:cut/text",
             "chord:cmd+a", 'type:{"pick":6}', "id:cut/commit", pause.step,
             "id:tab/stage"]
    cmd = [host.parent / "cutrans", "--studio", "--silent", "--environment", WORK,
           "--nanoui-script=" + ";".join(steps), "--nanoui-snapshot=" + str(proof / "stage.png")]
    proc = subprocess.Popen(cmd, env=dict(os.environ, CUTRANS_HOME=str(home)), stdout=subprocess.PIPE)
    try:
        pause.wait(proc)
        try:
            with Client(host, home=home, mode="attach") as c:
                row, = [s for s in c.call("env.list")["spaces"] if s["environment"] == WORK]
                item = dict(space=row["space"], id=number)
                read = c.call("read", **item)
                assert read["value"] == {"pick": 6} and read["revision"] == revision + 1, read
                result = sample(c, item, B, 6)
                saved = c.call("env.flush", space=item["space"])
                assert saved["savedRevision"] == revision + 1
        finally:
            pause.resume()
        stdout, _ = proc.communicate(timeout=60)
        assert proc.returncode == 0, stdout
        assert all((proof / f).read_bytes().startswith(b"\x89PNG") for f in ("before.png", "stage.png"))
        return dict(revision=saved["savedRevision"], observed=result)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def verify(release, original, tmp, proof):
    sdk = release / "SDK"
    sys.path.insert(0, str(sdk))
    from client import Client, install_services

    host = release / "Cutrans 0.49.app" / "Contents" / "MacOS" / "cutrans-headless"
    home = tmp / "user"
    os.environ.update(CUTRANS_SCRATCH_DIR=str(tmp), TMPDIR=str(tmp))
    os.environ.pop("CUTRANS_INSTANCE_BYTES", None)
    source = {p.name: digest(p.read_bytes()) for p in sorted((HERE / BASE).glob("plugin.*"))}
    print("Before compiling", source, flush=True)
    file, tests = build(sdk, tmp)
    probe = signed_probe(sdk, tmp, host, file)
    services = install_services(host, home, release / "Plugins", services=["gui", "mcp"])
    service_sha = {name: digest((release / "Plugins" / (name + ".cti")).read_bytes()) for name in services}
    with Client(host, home=home, mode="isolated") as c:
        saved, packages, number = run_swap(c, home, original, file)
    gui = desktop(host, home, tmp, proof, number, saved["revision"])
    with Client(host, home=home, mode="isolated") as c:
        reopened = confirm(c, home, packages)
        assert reopened == saved["afterRemoval"]
        item = dict(space=c.call("open", environment=WORK)["space"], id=number)
        assert c.call("read", **item)["revision"] == gui["revision"]
        cold = sample(c, item, B, 6, "creates")
        warm = sample(c, item, B, 6, "hits")
    os.environ["CUTRANS_INSTANCE_BYTES"] = "0"
    with Client(host, home=home, mode="isolated") as c:
        item = dict(space=c.call("open", environment=WORK)["space"], id=number)
        no_budget = sample(c, item, B, 6, "rejected")
        assert not instances(c)
    report = dict(release=release.name, source=source, mock=tests, signedProbe=probe,
                  services=service_sha, swap=saved, gui=gui,
                  reopened=reopened, cold=cold, warm=warm, zeroBudget=no_budget)
    (proof / "result.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print("OK", saved["coldA"], saved["coldB"], gui, cold, warm, no_budget)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, required=True)
    parser.add_argument("--packages", type=Path, required=True)
    parser.add_argument("--record", help="Optional subdirectory under the managed proof directory")
    args = parser.parse_args()
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    if args.record:
        if not args.record.isalnum():
            parser.error("--record must be an alphanumeric name")
        proof = proof / args.record
        proof.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as folder:
        verify(args.release.resolve(), args.packages.resolve(), Path(folder), proof)
