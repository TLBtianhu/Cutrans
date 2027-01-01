"""Rebuild the six action, call and instance examples with one signed release.

Pass --baseline with another suite's result.json to compare author inputs,
raw CTI hashes and reproducible GUI and MCP results across builds.
"""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import time


AUTHORS = Path(__file__).resolve().parents[2] / "authors"
SHOTS = {
    "free_speech": ("choice", "adopted", "reopen"),
    "voice_options": ("options", "reopened"),
    "choice_domain": ("cell", "twill", "first", "second", "reopened"),
    "typed_tree": ("gui", "updated"),
    "instance_pages": tuple(f"{theme}-{part}" for theme in ("light", "dark")
                            for part in ("overview", "second", "shrunk")),
    "delayed_source": ("desktop", "narrow"),
}


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def release_identity(root):
    frozen = root / "frozen.json"
    seal = json.loads(frozen.read_bytes())
    assert seal["version"] == seal["acceptance"]["version"]
    app = root / "Cutrans 0.49.app"
    subprocess.run(["codesign", "--verify", "--strict", "--deep", app], check=True)
    binaries = {}
    for name, key in (("cutrans", "binary"), ("cutrans-headless", "headless")):
        binaries[name] = digest(app / "Contents/MacOS" / name)
        assert binaries[name] == seal[key] == seal["acceptance"][key], name
    sdk = root / "SDK"
    assert {str(p.relative_to(sdk)): digest(p) for p in sdk.rglob("*") if p.is_file()} == seal["sdk"]
    archive, = root.glob("Cutrans-SDK-*.zip")
    assert digest(archive) == seal["archive"]
    index = root / "Plugins/index.json"
    plugins = json.loads(index.read_bytes())
    for name, entry in plugins.items():
        assert digest(index.parent / (name + ".cti")) == entry["sha256"], name
    return dict(version=seal["version"], executables=binaries, frozenSHA256=digest(frozen),
                sdkSHA256=seal["archive"], indexSHA256=digest(index), ttsSHA256=plugins["ct.tts"]["sha256"])


def summarize(case, proof, release):
    path = proof / "result.json"
    data = json.loads(path.read_bytes())
    if case == "free_speech":
        source = {"solo.mandarin/" + k: v for k, v in data["source"].items() if not k.endswith(".cti")}
        cti = {"solo.mandarin": data["provider"]["cti"]}
        assert cti["solo.mandarin"] == data["source"]["solo.mandarin.cti"]
        assert data["ct_tts"]["cti"] == release["ttsSHA256"]
        for row in data["checks"]:
            assert digest(proof / row["file"]) == row["wav_sha256"]
        gui = dict(recipe=data["GUI"]["recipe"], text=data["GUI"]["text"])
        mcp = dict(assets=len(data["MCP"]["createdAssets"]), revision=data["revision"],
                   pcm={row["file"]: row["pcm_sha256"] for row in data["checks"]})
    elif case == "voice_options":
        source = data["sources"]
        cti = {k: v for k, v in data["cti"].items() if k.startswith("atelier.")}
        assert data["cti"]["ct.tts"] == release["ttsSHA256"]
        gui = dict(recipe=data["recipe"], pcm=data["samples"]["desktop"]["pcm"])
        mcp = dict(revision=data["revision"], pcm={k: v["pcm"] for k, v in data["samples"].items()},
                   receipts={k: data["installed"][k] for k in cti})
    elif case == "choice_domain":
        assert data["executables"] == release["executables"]
        source, cti = data["sources"], data["archives"]
        assert cti["textile.swatch"] == data["consumer"]["sha256"]
        gui = dict(forms=data["forms"], cell=data["cell"], twill=data["twill"])
        mcp = dict(samples=data["mcp"], reopened=data["withoutProviders"])
    elif case == "typed_tree":
        source = data["authorSha256"]
        versions = data["versions"]
        files = {k: {name: f["cti"] for name, f in v["files"].items()} for k, v in versions.items()}
        assert files["Base"] == files["Weight"]
        assert [k for k in files["Curve"] if files["Curve"][k] != files["Base"][k]] == ["typed.kernel"]
        cti = {**files["Base"], "typed.kernel/Curve": files["Curve"]["typed.kernel"]}
        gui = dict(original=data["desktop"]["gui"]["answer"], updated=data["desktop"]["mcp"]["answer"])
        mcp = dict(answers={k: v["output"]["answer"] for k, v in versions.items()},
                   reopened=data["afterRestart"]["answer"], revision=data["restartRevision"])
    elif case == "instance_pages":
        assert digest(proof / "sources.json") == data["sourceSHA256"]
        source, cti = json.loads((proof / "sources.json").read_bytes()), data["ctiSHA256"]
        gui = {name: data[name]["ranges"] for name in ("light", "dark")}
        mcp = dict(values=data["light"]["values"], hits=data["light"]["combined"]["hits"],
                   bytes=[data["light"][stage]["bytes"] for stage in ("combined", "reduced", "cleared")])
    elif case == "delayed_source":
        source, cti = data["source"], {"author.late": data["ctiSHA256"]}
        gui = dict(light=data["desktop"]["gui"]["audio"]["consumed_frames"],
                   dark=data["narrow"]["audio"]["consumed_frames"])
        mcp = dict(cold=data["cold"]["consumedFrames"], warm=data["prepared"]["stream"]["consumedFrames"],
                   reopened=data["reopen"]["stream"]["consumedFrames"], pcm=data["shared"]["pcmSHA256"])
    else:
        raise ValueError(case)
    pictures = {}
    for shot in SHOTS[case]:
        image = proof / (shot + ".png")
        assert image.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"), image
        pictures[image.name] = digest(image)
    return dict(sourceSHA256=source, ctiSHA256=cti, GUI=gui, MCP=mcp,
                reportSHA256=digest(path), screenshots=pictures)


def author_inputs(directory):
    # The native PCM reference belongs to the verifier, outside the plugin inputs.
    return {str(p.relative_to(directory)): digest(p) for p in sorted(directory.rglob("*"))
            if p.is_file() and (p.name in {"plugin.json", "build.json", "weight", "build.py"}
                                or p.suffix == ".zig" and p.name != "reference.zig")}


def run(case, root, release, previous):
    directory = AUTHORS / case
    verifier = directory / "verify.py"
    verifier_hash = digest(verifier)
    inputs = author_inputs(directory)
    if previous is not None:
        assert inputs == previous["sourceSHA256"], (case, "author inputs changed")
    proof = Path(os.environ["CUTRANS_PROOF_DIR"]) / case
    proof.mkdir(exist_ok=True)
    env = dict(os.environ, CUTRANS_PROOF_DIR=str(proof))
    for key in ("CUTRANS_HOME", "CUTRANS_RUNTIME", "CUTRANS_PROVIDERS", "CUTRANS_INSTANCE_BYTES"):
        env.pop(key, None)
    args = [sys.executable, "-B", verifier]
    if case == "typed_tree":
        args.append("--release")
    print("Testing", case, flush=True)
    start = time.monotonic_ns()
    subprocess.run([*args, root], cwd=directory, env=env, check=True, timeout=300)
    elapsed = time.monotonic_ns() - start
    row = summarize(case, proof, release)
    assert digest(verifier) == verifier_hash, case
    assert author_inputs(directory) == inputs == row["sourceSHA256"], case
    if previous is not None:
        for key in ("ctiSHA256", "GUI", "MCP"):
            assert row[key] == previous[key], (case, key, row[key], previous[key])
    print(f"Passed {case} in {elapsed / 1e9:.2f} s", flush=True)
    return dict(row, durationNs=elapsed, report=f"{case}/result.json", verifierSHA256=verifier_hash,
                compared=previous is not None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, required=True)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("cases", nargs="*", help=", ".join(SHOTS))
    args = parser.parse_args()
    if set(args.cases) - SHOTS.keys() or len(set(args.cases)) != len(args.cases):
        parser.error("choose distinct cases from " + ", ".join(SHOTS))
    if not __debug__:
        parser.error("assertions must be enabled")
    root = args.release.resolve(strict=True)
    out = Path(os.environ["CUTRANS_PROOF_DIR"]) / "result.json"
    release = release_identity(root)
    result = dict(release=release, cases={})
    baseline = None
    if args.baseline:
        baseline = json.loads(args.baseline.read_bytes())
        result["baseline"] = dict(release=baseline["release"], reportSHA256=digest(args.baseline))
        if not args.cases or {"free_speech", "voice_options"}.intersection(args.cases):
            assert release["ttsSHA256"] == baseline["release"]["ttsSHA256"], "ct.tts archive changed"
    start = time.monotonic_ns()
    for case in args.cases or SHOTS:
        previous = baseline["cases"][case] if baseline is not None else None
        result["cases"][case] = run(case, root, release, previous)
    result["durationNs"] = time.monotonic_ns() - start
    assert release_identity(root) == release
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print("Verified", len(result["cases"]), "author trials", out)


if __name__ == "__main__":
    main()
