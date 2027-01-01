"""Check service declarations in a standalone SDK and optionally in a clean host."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]
NAME = "author.surfaces"
ENTRY = dict(name=NAME, title="双入口", abi=49, services=["demo.panel", "demo.frame"])
VALID = dict(ENTRY, uses=["demo.geometry", "demo.style"])
CODE = r"""
#include "Cutrans.h"
CTV ct_service(CT *c, CTV input) {
    if (c->abi != 49 || c->abi != CT_ABI_VERSION) return c->fail(c, "WrongAbi");
    return input;
}
"""


def invalid():
    yield dict(VALID, abi=48), "abi", "WrongAbi"
    yield dict(VALID, services=[]), "services", "EmptyServices"
    yield dict(VALID, services=["demo.panel", "demo.panel"]), "services[1]", "DuplicateName"
    yield dict(VALID, services=["demo.panel", "!"]), "services[1]", "InvalidName"
    yield dict(VALID, uses="demo.geometry"), "uses", "ExpectedNameList"
    yield dict(VALID, uses=[]), "uses", "EmptyUses"
    yield dict(VALID, uses=["demo.geometry", 0]), "uses[1]", "ExpectedString"
    yield dict(VALID, uses=["demo.geometry", "?"]), "uses[1]", "InvalidName"
    yield dict(VALID, uses=["demo.geometry"] * 2), "uses[1]", "DuplicateName"
    yield dict(VALID, uses=["demo.geometry", "demo.frame"]), "uses[1] (demo.frame)", "SelfServiceDependency"
    yield {k: v for k, v in VALID.items() if k != "services"}, "uses", "UsesWithoutServices"
    yield dict(VALID, link=["demo.style"]), "link", "UndeclaredLink"


def check(config, tmp):
    sdk = shutil.copytree(config.sdk, tmp / "独立 SDK")
    env = dict(os.environ, CUTRANS_SCRATCH_DIR=str(tmp), CUTRANS_HOME=str(tmp / "profile"),
               HOME=str(tmp), CFFIXED_USER_HOME=str(tmp), TMPDIR=str(tmp) + "/")
    for key in ("PYTHONPATH", "CUTRANS_RUNTIME", "CUTRANS_PROVIDERS"):
        env.pop(key, None)
    source = tmp / NAME
    source.mkdir()
    (source / "plugin.c").write_text(CODE)

    def run(manifest, tool, *args, reject=False):
        (source / "plugin.json").write_text(json.dumps(manifest))
        job = subprocess.run([sys.executable, "-B", sdk / tool, source, *args],
                             cwd=tmp, env=env, capture_output=True, timeout=180, text=True)
        assert (job.returncode != 0) == reject, (manifest, tool, job.stdout, job.stderr)
        return job.stderr if reject else job.stdout

    for spec in (ENTRY, VALID):
        checks = json.loads(run(spec, "pack.py", "--check"))
        assert checks == dict(name=NAME, status="checked", missing=[]), checks
    # Even if the strings match, requiring a package still needs a package.
    checks = json.loads(run(dict(VALID, requires=["demo.style"]), "pack.py", "--check"))
    assert checks == dict(name=NAME, status="incomplete",
                          missing=[dict(package=NAME, dependency="demo.style")]), checks
    mock = ["mock.py", "--service", "demo.frame", "--input", '{"value":7}']
    response = json.loads(run(VALID, *mock))
    assert response == dict(entry="ct_service", result=dict(value=7)), response
    files = tmp / "files"
    files.mkdir()
    (files / "sample").write_bytes(b"ok")
    bundle = tmp / "bundle"
    run(VALID, "pack.py", bundle, "--files", files)
    receipt = json.loads((bundle / "package.json").read_bytes())
    assert receipt["requires"] == [], receipt
    archive = bundle / (NAME + ".cti")
    box = json.loads(archive.read_bytes())
    code = base64.b64decode(box["bitcode"], validate=True)
    assert code and json.loads(box["manifest"]) == VALID
    report = dict(manifest=VALID, receiptRequires=receipt["requires"], mock=response,
                  validator=hashlib.sha256((sdk / "validator/manifest.zig").read_bytes()).hexdigest(),
                  rejected=[])
    requests = []
    for index, (spec, path, error) in enumerate(invalid()):
        for invocation in (["pack.py", "--check"], mock):
            message = run(spec, *invocation, reject=True)
            assert all(s in message for s in (NAME, path, error)), message
        report["rejected"].append(dict(path=path, error=error))
        if config.host:
            # Keep the same executable code, so installation tests the declaration.
            payload = json.dumps(spec, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
            digest = hashlib.sha256(payload.encode() + b"\0" + code).hexdigest()
            candidate = tmp / f"invalid{index}.cti"
            candidate.write_text(json.dumps(dict(box, manifest=payload, sha256=digest)))
            requests.append(dict(op="install", args=dict(path=str(candidate))))

    if config.host:
        if config.runtime:
            env["CUTRANS_RUNTIME"] = str(config.runtime)
        requests.extend([dict(op="plugins", args={}), dict(op="install", args=dict(path=str(archive)))])
        job = subprocess.run([config.host, "run", "--isolated"], env=env, cwd=tmp, check=True,
                             input="".join(json.dumps(r) + "\n" for r in requests),
                             text=True, capture_output=True, timeout=90)
        answers = [json.loads(line) for line in job.stdout.splitlines()]
        assert len(answers) == len(requests), (answers, job.stderr)
        for answer, expected in zip(answers, report["rejected"]):
            assert answer.get("err") == expected["error"], (answer, expected)
            assert all(s in answer["message"] for s in (NAME, expected["path"])), answer
        assert answers[-2].get("plugins") == [] and answers[-1] == VALID, answers[-2:]
        report["host"] = hashlib.sha256(config.host.read_bytes()).hexdigest()
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk", type=lambda p: Path(p).resolve(), default=ROOT / "sdk")
    parser.add_argument("--host", type=lambda p: Path(p).resolve())
    parser.add_argument("--runtime", type=lambda p: Path(p).resolve())
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as folder:
        result = check(args, Path(folder).resolve())
    proof = Path(os.environ["CUTRANS_PROOF_DIR"]) / ("contracts38.json" if args.host else "contracts38-sdk.json")
    proof.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(len(result["rejected"]), "invalid service manifests and two valid declarations verified", proof)
