"""Observe the same small CPU projection from independent users, without frame.get."""
from argparse import ArgumentParser
from base64 import b64decode
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sdk_fixture import dependency
from desktop.gui_frames import PLUGIN, SOURCE


def run(work, host, sdk, image, services=None, runtime=None):
    work.mkdir()
    spec = spec_from_file_location("client_" + work.name, sdk / "client.py")
    client = module_from_spec(spec)
    spec.loader.exec_module(client)
    home = work / "user"
    env = dict(HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work)+"/",
               CUTRANS_HOME=str(home), CUTRANS_PROJECTION_CACHE="1", PATH="/no-tools")
    if runtime:
        env["CUTRANS_RUNTIME"] = str(runtime.resolve())
    if services:
        client.install_services(host, home, services, env=env, services="mcp")
    abi = json.loads((image / "plugin.json").read_text())["abi"]
    source = work / PLUGIN
    source.mkdir()
    manifest = dict(abi=abi, name=PLUGIN, title="分色时钟", requires=["ct.media"],
                    projection="ct.video", icon="shape", schema=dict(
                        type="object", fields=dict(
                            bands=dict(type="integer", title="色带数", min=1, max=20, default=7))))
    (source / "plugin.json").write_text(json.dumps(manifest))
    (source / "plugin.c").write_text(SOURCE)
    cli = client.Client(host, mode="isolated")
    cli.env = env
    out = dict(host=sha256(host.read_bytes()).hexdigest(), abi=abi, samples=[])
    with cli as c:
        for src in (image, source):
            pkg = work / (src.name + ".cti")
            subprocess.run([sys.executable, "-B", sdk / "pack.py", src, pkg,
                            *(["--lib", image] if src == source else [])], check=True, cwd=work)
            c.call("install", path=str(pkg))
        s = c.call("blank")["space"]
        n = c.call("create", space=s, plugin=PLUGIN)["id"]
        for w, h in ((1, 1), (64, 24), (127, 129), (128, 128)):
            length = w*h*4
            before = c.call("frame.stats", space=s)["process"]["copiedBytes"]
            reads = [c.call("observe", id=n, space=s, observer="AB"[i%2], viewId="stage",
                            request=dict(t=1.25, width=w, height=h), delivery=dict(encoding="rgba"))
                     for i in range(8)]
            data = b64decode(reads[0]["rgba"])
            assert len(data) == length and data[:4] == bytes((226, 4, 83, 1))
            assert len({r["rgba"] for r in reads}) == 1 and len({r["frame"] for r in reads}) == 8
            pool = c.call("frame.stats", space=s)
            sources = sorted({r["sourceId"] for r in reads})
            copied = pool["process"]["copiedBytes"] - before
            row = dict(bytes=length, copied=copied, width=w, height=h,
                       dataHash=sha256(data).hexdigest(), sources=sources, pool=pool)
            out["samples"].append(row)
            print(abi, length, copied, pool["blocks"], pool["pixelBytes"], sources, flush=True)
            if services:
                assert pool["blocks"] == len(sources) == 1, row
                assert copied == (length if length < 65536 else 0), row
            for r in reads:
                c.call("frame.release", space=s, frame=r["frame"])
            assert c.call("frame.stats", space=s)["chargedBytes"] == 0
    return out


if __name__ == "__main__":
    parser = ArgumentParser()
    parser.add_argument("--bin", type=Path, required=True)
    parser.add_argument("--sdk", type=Path, required=True)
    parser.add_argument("--services", type=Path, required=True)
    parser.add_argument("--runtime", type=Path)
    parser.add_argument("--reference", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as temp:
        p = Path(temp)
        report = dict(candidate=run(p/"candidate", args.bin.resolve()/"cutrans-headless",
                                    args.sdk.resolve(), dependency(args.sdk.resolve(), "ct.media"),
                                    args.services.resolve(), args.runtime))
        if args.reference:
            base = args.reference.resolve()
            report["reference"] = run(p/"reference", base/"Cutrans 0.36.app/Contents/MacOS/cutrans-headless",
                                      base/"SDK", base/"SDK/media")
            assert len({tuple(row["dataHash"] for row in r["samples"]) for r in report.values()}) == 1
        path = Path(os.environ["CUTRANS_PROOF_DIR"]) / "tiny37.json"
        path.write_text(json.dumps(report, indent=2)+"\n")
