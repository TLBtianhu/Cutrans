"""Measure a sampled insertion and two ways to compare exactly the same media over MCP."""
import argparse
import base64
import contextlib
from hashlib import sha256
import importlib.util
import json
import os
from pathlib import Path
from statistics import median
import sys
import tempfile
import time
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from desktop.review_content import build, PLUGIN, SOURCE


@contextlib.contextmanager
def session(path, root):
    root.mkdir()
    host, = path.glob("*.app/Contents/MacOS/cutrans-headless")
    archive, = path.glob("Cutrans-SDK-*.zip")
    seal = json.loads((path/"frozen.json").read_bytes())
    assert sha256(host.read_bytes()).hexdigest() == seal["headless"]
    assert sha256(archive.read_bytes()).hexdigest() == seal["archive"]
    with zipfile.ZipFile(archive) as z:
        z.extractall(root)
    sdk = root/"SDK"
    abi = json.loads((sdk/"example/demo.dial/plugin.json").read_bytes())["abi"]
    package = build(sdk, root, abi=abi)
    spec = importlib.util.spec_from_file_location("release_client", sdk/"client.py")
    api = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(api)
    home = root/"user"
    env = {k:v for k,v in os.environ.items() if not k.startswith("CUTRANS_")}
    env.update(CUTRANS_HOME=str(home), HOME=str(root), CFFIXED_USER_HOME=str(root), TMPDIR=str(root)+"/")
    api.install_services(host, home, path/"Plugins", env=env, services=["mcp", "encode.png", "encode.wav"])
    client = api.Client(host, mode="isolated")
    client.env = env
    with client as c:
        c.call("install", path=str(package))
        s = c.call("blank")["space"]
        assert c.call("create", space=s, plugin=PLUGIN)["id"] == 1
        rev = c.call("create", space=s, plugin=PLUGIN, values={"source":1})["revision"]
        request = {"beat":2, "width":640, "height":360, "frames":4096, "rate":48000}
        args = dict(space=s, revision=rev, request=request)
        patch = dict(args, id=1, target=2, patches=[dict(op="replace", path="/gain", value=.25)],
                     compare=True)
        steps = [{"op":"create", "as":"amp", "plugin":PLUGIN, "values":{"source":1}},
                 {"op":"rebind", "id":2, "from":1, "to":"amp", "path":"/source"}]
        trial = dict(space=s, revision=rev, preview=True, steps=steps)

        def measure(mode):
            start = time.perf_counter_ns()
            if mode == "separate":
                before = c.call("observe", **args, id=2)
                after = c.call("preview", **patch)
            elif mode == "paired":
                after = c.call("preview", **patch, includeBefore=True)
                before = after["comparison"]["original"]
            elif mode == "insertion":
                after = c.call("transaction", **trial, target=2, request=request, includeBefore=True)["sample"]
                before = after["comparison"]["original"]
            elif mode == "summary":
                before, after = None, c.call("preview", **patch)
            else:
                assert mode == "structure"
                result = c.call("transaction", **trial)
                elapsed = time.perf_counter_ns()-start
                assert "sample" not in result and result["ids"]["amp"] == 3
                return elapsed, {}
            elapsed = time.perf_counter_ns()-start
            comparison = after["comparison"]
            assert comparison["changed"] and (mode == "summary") == (before is None)
            assert ("original" in comparison) == (mode in ("paired","insertion"))
            digests = {"projection_"+k:comparison[k] for k in ("before","after")}
            for name, output in (("before",before),("after",after)):
                if output is None:
                    continue
                assert output["revision"] == rev and output["request"] == request
                for field in ("image", "audio"):
                    data = base64.b64decode(output[field], validate=True)
                    digests[name+"_"+field] = sha256(data).hexdigest()
                if output.get("frame") is not None:
                    c.call("frame.release", space=s, frame=output["frame"])
            return elapsed, digests

        yield dict(version=seal["version"], host=seal["headless"], sdk=seal["archive"],
                   package=sha256(package.read_bytes()).hexdigest(), request=request), measure
        assert c.call("read", space=s, id=2, path="/source")["revision"] == rev


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", required=True, type=Path)
    parser.add_argument("--release", required=True, type=Path)
    parser.add_argument("--rounds", default=40, type=int)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp, contextlib.ExitStack() as stack:
        runs = {}
        versions = {}
        for name, path in [("old",args.baseline),("new",args.release)]:
            versions[name], runs[name] = stack.enter_context(session(path.resolve(), Path(tmp)/name))
        cases = [(v,m) for m in ("structure","summary","separate") for v in runs]
        cases += [("new","paired"),("new","insertion")]
        samples = {v+"_"+m: [] for v,m in cases}
        reference = {}
        for i in range(-3,args.rounds):
            first = i%len(cases)
            batch = cases[first:]+cases[:first]
            if i//len(cases)%2:
                batch.reverse()
            for version, mode in batch:
                elapsed, digests = runs[version](mode)
                if i >= 0:
                    samples[version+"_"+mode].append(elapsed)
                for key, digest in digests.items():
                    assert digest == reference.setdefault(key, digest), (version,mode,key)
        assert len(reference)==6 and reference["before_image"] != reference["after_image"]
        assert reference["before_audio"] != reference["after_audio"]
        summary = {k:dict(median_ms=round(median(v)/1e6,4), p90_ms=round(sorted(v)[(9*len(v)-1)//10]/1e6,4))
                   for k,v in samples.items()}
        report = dict(builds=versions, source=sha256(SOURCE.encode()).hexdigest(), outputs=reference,
                      summary=summary, timings_ns=samples)
        (Path(os.environ["CUTRANS_PROOF_DIR"])/"review-timing.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2))
        print(summary)


if __name__ == "__main__":
    main()
