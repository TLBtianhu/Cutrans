"""Build and test typed_tree exclusively through a matched public SDK and app."""
import argparse
import base64
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
KERNEL, BIAS, MIX, PANEL = CHAIN = ("typed.kernel", "typed.bias", "typed.mix", "typed.panel")
FIELDS = {PANEL: "panelDigest", MIX: "mixDigest", BIAS: "biasDigest"}


def source_hashes():
    return {str(path.relative_to(HERE)): sha256(path.read_bytes()).hexdigest()
            for path in sorted(HERE.rglob("*"))
            if path.is_file() and (path.suffix in (".zig", ".json") or path.name == "weight")}


def load(path):
    return json.loads(path.read_bytes())


def build(root):
    import pack
    libs, packages = [], {}
    for name in CHAIN:
        code = pack.build(HERE / name, libraries=libs)
        path = root / name
        if name == KERNEL:
            path = root / (name + ".cti")
            path.write_bytes(code)
            libs.append(path)
        else:
            pack.folder(code, HERE / name / "files", path)
            libs.append(path / (name + ".cti"))
        packages[name] = path
    variant = root / "weight-seven"
    pack.folder(libs[1].read_bytes(), HERE / BIAS / "replacement", variant, release=2)
    kernel_b = root / "kernel-b.cti"
    kernel_b.write_bytes(pack.build(HERE / "kernel_b"))
    return packages, variant, kernel_b


def receipt(path):
    return load(path / "package.json")["digest"] if path.is_dir() else load(path)["sha256"]


def calculate(digests, x=4, phase=1, bias=5, variant=False):
    argument = (x + 2 + phase) * 3
    curve = argument * (argument + int(variant))
    return dict(offset=2, factor=3, bias=bias, mixPhase=phase, biasPhase=phase,
                dynamicCurve=curve, answer=curve + bias,
                **{field: digests[name] for name, field in FIELDS.items()})


def simulate(sdk, packages):
    args = [sys.executable, "-B", sdk / "mock.py", HERE / PANEL]
    for name in CHAIN[:-1]:
        args.extend(["--lib", HERE / name])
    args.extend(["--request", '{"phase":1}', "--warmup", "{}"])
    mock = json.loads(subprocess.check_output(args))
    assert mock["result"] == calculate({name: receipt(path) for name, path in packages.items()})
    assert mock["instances"] == dict(creates=3, hits=3, destroys=3)
    assert {row["provider"] for row in mock["entries"]} == set(FIELDS)
    return dict(output=mock["result"], counts=mock["instances"])


def snapshot(c):
    data = c.call("runtime.resources", instances="all")
    return {key: data[key] for key in ("creates", "hits", "requests", "destroys", "entries")}


def sample(c, ref, expected):
    reply = c.call("observe", **ref, stats=True, request={"phase": expected["mixPhase"]})
    assert reply["stats"]["renders"] == 1, reply
    assert reply["value"] == expected, (reply["value"], expected)
    return reply["value"]


def cti(name, path):
    return (path / (name + ".cti") if path.is_dir() else path).read_bytes()


def installed(home, packages):
    """Compare the installed files, including receipt hashes, with the frozen archives."""
    table = {}
    for name, path in packages.items():
        digest = receipt(path)
        matches = [p.parent for p in (home / "Packages" / name).glob("*/package.json")
                   if load(p)["digest"] == digest]
        assert len(matches) == 1, (name, digest, matches)
        package, = matches
        code = cti(name, package)
        assert code == cti(name, path), name
        for row in load(package / "package.json")["files"]:
            assert sha256((package / row["path"]).read_bytes()).hexdigest() == row["sha256"]
        table[name] = dict(digest=digest, cti=sha256(code).hexdigest(),
                           bitcode=sha256(base64.b64decode(json.loads(code)["bitcode"])).hexdigest())
    return table


def extract_call(path):
    """A call in the pre-link bitcode rules out a source-level multiply."""
    import pack
    code = base64.b64decode(json.loads(cti(BIAS, path))["bitcode"])
    triple, = set(pack.TRIPLES.findall(code))
    ir = subprocess.check_output([pack.ZIG, "-cc1", "-triple", triple.decode(), "-emit-llvm",
                                  "-x", "ir", "-", "-o", "-"], input=code).decode()
    body = re.search(r"(?ms)^define [^\n]*@typed_bias\(.*?^}", ir).group()
    call, = [line.strip() for line in body.splitlines() if "call " in line and "@typed_curve(" in line]
    return call


def images(home):
    """Inspect only author-generated code, in this test profile's own native cache."""
    result = {}
    for file in (home / "Cache").glob("*.dylib"):
        raw = file.read_bytes()
        if b"_typed_mix" not in raw:
            continue
        asm = subprocess.check_output(["otool", "-tvV", file], text=True)
        if "\n_typed_mix:" not in asm:
            continue
        lines = asm.split("\n_typed_bias:\n", 1)[1].splitlines()
        start = next(i for i, line in enumerate(lines) if '"typed_curve"' in line)
        body = []
        for line in lines[start:]:
            if line.endswith(":"):
                break
            body.append(line)
        assert not any(re.search(r"\bb(?:l)?\s+_typed_curve", line) for line in body), body
        mul = next(i for i, line in enumerate(body) if re.search(r"\b(?:mul|madd)\s+w", line))
        assert sum("\tblr\t" in line for line in body[:mul]) == 2, body
        assert "\tcmp\t" in body[mul + 1], body
        result[file.name] = dict(sha256=sha256(raw).hexdigest(), symbol="_typed_bias",
                                 instructions=body[:mul + 6])
    return result


def count_calls(before, after, *, cold):
    delta = {k: after[k] - before[k] for k in ("requests", "creates", "hits")}
    assert delta == dict(requests=3, creates=3 if cold else 0, hits=0 if cold else 3), delta
    return delta


def test_version(c, home, label, packages, bias, variant):
    digests = {name: receipt(path) for name, path in packages.items()}
    c.call("env.create", environment=label)
    space = c.call("open", environment=label)["space"]
    ref = dict(space=space, id=c.call("create", space=space, plugin=PANEL)["id"])
    expected = calculate(digests, bias=bias, variant=variant)
    before = snapshot(c)
    actual = sample(c, ref, expected)
    cold = snapshot(c)
    prior_ids = {row["instance"] for row in before["entries"]}
    new = [row for row in cold["entries"] if row["instance"] not in prior_ids]
    assert {row["provider"] for row in new} == set(FIELDS), new
    warm_value = sample(c, ref, calculate(digests, phase=3, bias=bias, variant=variant))
    warm = snapshot(c)
    new_ids = {row["instance"] for row in new}
    rows = {row["provider"]: row for row in warm["entries"]
            if row["instance"] in new_ids}
    assert set(rows) == set(FIELDS)
    for row in rows.values():
        assert row["kind"] == "weight/1" and row["mode"] == "shared" and row["status"] == "idle"
        assert row["bytes"] == 4 and row["hits"] == 1 and row["leases"] == 0, row
    saved = c.call("env.flush", space=space)
    assert saved["revision"] == saved["savedRevision"]
    env = load(home / "Environments" / label / "environment.json")
    assert env["plugins"] == digests, (env["plugins"], digests)
    evidence = dict(files=installed(home, packages), pinned=env["plugins"], request={"phase": 1},
                    output=actual, warmOutput=warm_value, cold=count_calls(before, cold, cold=True),
                    warm=count_calls(cold, warm, cold=False), instances=rows)
    return ref, evidence


def check_old(c, rows):
    for ref, evidence in rows:
        before = snapshot(c)
        sample(c, ref, evidence["output"])
        after = snapshot(c)
        count_calls(before, after, cold=False)
        previous = {row["instance"]: row["hits"] for row in before["entries"]}
        reused = {v["instance"] for v in after["entries"] if v["hits"] > previous[v["instance"]]}
        assert reused == {r["instance"] for r in evidence["instances"].values()}


def exercise(root, release, proof, report):
    from client import Client, ToolError, install_services
    bins = release / "Cutrans 0.49.app" / "Contents/MacOS"
    host = bins / "cutrans-headless"
    home = root / "user"
    packages, seven, kernel_b = build(root)
    report["mock"] = simulate(release / "SDK", packages)
    report["beforeLink"] = extract_call(packages[BIAS])
    assert cti(BIAS, seven) == cti(BIAS, packages[BIAS])
    first_bias, first_kernel = receipt(packages[BIAS]), receipt(packages[KERNEL])
    install_services(host, home, release / "Plugins", services=["mcp"])
    versions = report["versions"] = {}
    bundle = root / "transfer"
    with Client(host, home=home, mode="isolated") as c:
        for name, path in packages.items():
            assert c.call("install", path=str(path))["name"] == name
        runs = []
        for label, change, bias, variant in [
                ("Base", None, 5, False), ("Weight", (BIAS, seven), 7, False),
                ("Curve", (KERNEL, kernel_b), 7, True)]:
            if change:
                name, path = change
                assert c.call("install", path=str(path))["name"] == name
                packages[name] = path
                check_old(c, runs)
            ref, evidence = test_version(c, home, label, packages, bias, variant)
            versions[label] = evidence
            runs.append((ref, evidence))
            print(label, evidence["output"]["answer"], flush=True)
            evidence["native"] = images(home)
            current = evidence["native"]
            if label == "Base":
                assert len(current) == 1
                assert any("\tmul\t" in line for line in next(iter(current.values()))["instructions"])
            if label == "Weight":
                assert versions["Base"]["native"] == current
            if label == "Curve":
                added, = set(current) - set(versions["Base"]["native"])
                assert any("\tmadd\t" in line for line in current[added]["instructions"])

        check_old(c, runs)
        for provider in FIELDS:
            assert len({v["instances"][provider]["digest"] for v in versions.values()}) == 3
        assert len(snapshot(c)["entries"]) == 9
        c.call("env.export", space=ref["space"], path=str(bundle), includePackages=True)
        try:
            c.call("uninstall", plugin=KERNEL, digest=first_kernel, force=True)
            raise AssertionError("a selected, open version was uninstalled")
        except ToolError as error:
            report["openRefusal"] = error.payload["err"]
        for old, _ in runs[:2]:
            c.call("close", space=old["space"])
        for name, digest in [(KERNEL, first_kernel), (BIAS, first_bias)]:
            c.call("uninstall", plugin=name, digest=digest, force=True)
            assert all(row["digest"] != digest for row in c.call("library")["packages"])
        report["retired"] = snapshot(c)
        assert report["retired"]["destroys"] == 6 and len(report["retired"]["entries"]) == 3
        assert report["openRefusal"] == "PackageInUse"
        check_old(c, runs[-1:])
        trimmed = c.call("runtime.trim", instances="all")
        assert not trimmed["entries"]
        report["trimmed"] = trimmed["trimmed"]
        assert trimmed["trimmed"] == 3
        before = snapshot(c)
        sample(c, ref, evidence["output"])
        report["rebuild"] = count_calls(before, snapshot(c), cold=True)
        c.call("close", space=ref["space"])
    copy = root / "empty"
    install_services(host, copy, release / "Plugins", services=["gui", "mcp", "canvas", "schema"])
    with Client(host, home=copy, mode="isolated") as c:
        assert not any(p["name"] in CHAIN for p in c.call("library")["packages"])
        c.call("env.import", path=str(bundle), environment="Reopened")
        assert installed(copy, packages) == evidence["files"]
        imported = dict(space=c.call("open", environment="Reopened")["space"], id=ref["id"])
        before = snapshot(c)
        report["import"] = sample(c, imported, evidence["output"])
        report["importCold"] = count_calls(before, snapshot(c), cold=True)
        c.call("close", space=imported["space"])
    report["desktop"] = desktop(root, copy, proof, bins, ref["id"], evidence["pinned"])
    with Client(host, home=copy, mode="isolated") as c:
        again = dict(space=c.call("open", environment="Reopened")["space"], id=ref["id"])
        expected = calculate(evidence["pinned"], x=9, phase=0, bias=7, variant=True)
        report["afterRestart"] = sample(c, again, expected)
        final = c.call("read", **again)
        assert final["value"] == {"input": 9}
        assert final["revision"] == report["desktop"]["revision"]
        report["restartRevision"] = final["revision"]
        assert installed(copy, packages) == evidence["files"]
        c.call("close", space=again["space"])
    assert load(copy / "Environments/Reopened/environment.json")["plugins"] == evidence["pinned"]


def desktop(root, home, proof, bins, cid, digests):
    from automation import Pause
    from client import Client
    pause = Pause(root, timeout=45)
    script = [
        "resize:1080x720", f"id:composition/{cid}", "id:tab/cut",
        'id:cut/text', 'chord:cmd+a', 'type:{"input":6}', 'id:cut/commit',
        "id:tab/inspector", "live:0.5", "id:result/expand", "live:0.3",
        f"targets:{root / 'gui.json'}", f"snap:{root / 'gui.png'}", pause.step,
        "live:0.5", f"targets:{root / 'updated.json'}",
    ]
    cmd = [bins / "cutrans", "--studio", "--silent", "--environment", "Reopened",
           "--nanoui-script=" + ";".join(script), f"--nanoui-snapshot={root / 'updated.png'}"]
    env = dict(os.environ, CUTRANS_HOME=str(home))
    proc = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, text=True)
    try:
        pause.wait(proc)
        try:
            with Client(bins / "cutrans-headless", home=home, mode="attach") as c:
                space, = [v["space"] for v in c.call("env.list")["spaces"] if v["environment"] == "Reopened"]
                ref = dict(space=space, id=cid)
                original = c.call("read", **ref)
                assert original["value"] == {"input": 6}, original
                from_gui = sample(c, ref, calculate(digests, x=6, phase=0, bias=7, variant=True))
                c.call("write", **ref, revision=original["revision"], values={"input": 9})
                from_mcp = sample(c, ref, calculate(digests, x=9, phase=0, bias=7, variant=True))
                flushed = c.call("env.flush", space=space)
                assert flushed["savedRevision"] == flushed["revision"] == original["revision"] + 1
        finally:
            pause.resume()
        stdout, _ = proc.communicate(timeout=45)
        assert proc.returncode == 0, stdout
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    for tag, expected in [("gui", from_gui), ("updated", from_mcp)]:
        targets = load(root / (tag + ".json"))
        lines = [row["value"] for row in targets if row["id"].startswith("result/line/")]
        assert lines and json.loads("\n".join(lines)) == expected, lines
        print(tag, expected["answer"])
        (proof / (tag + ".png")).write_bytes((root / (tag + ".png")).read_bytes())
    return dict(gui=from_gui, mcp=from_mcp, revision=flushed["revision"])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--release", type=Path, required=True)
    args = parser.parse_args()
    release = args.release.resolve()
    sys.path.insert(0, str(release / "SDK"))
    report = {"authorSha256": source_hashes()}
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    baseline = proof / "author-sha256.json"
    if baseline.exists():
        assert load(baseline) == report["authorSha256"], "author sources changed"
    else:
        baseline.write_text(json.dumps(report["authorSha256"], indent=2)+"\n")
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as temp:
        root = Path(temp).resolve()
        previous = Path.cwd()
        try:
            os.chdir(root)
            exercise(root, release, proof, report)
        finally:
            os.chdir(previous)
    assert source_hashes() == report["authorSha256"]
    (proof / "result.json").write_text(json.dumps(report, indent=2, ensure_ascii=False)+"\n")
    print("PASS", proof / "result.json")


if __name__ == "__main__":
    main()
