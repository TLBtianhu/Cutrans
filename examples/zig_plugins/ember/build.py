"""Build once and extract each delivery using only the public Cutrans SDK."""
import argparse
import base64
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
TARGETS = ("aarch64-linux-gnu", "x86_64-linux-gnu", "aarch64-macos", "x86_64-windows-msvc")
LIB = "ember.xcorr"
APP = "ember.align"


def hashes(path):
    raw = path.read_bytes()
    package = json.loads(raw)
    bc = base64.b64decode(package["bitcode"], validate=True)
    assert sha256(package["manifest"].encode() + b"\0" + bc).hexdigest() == package["sha256"]
    return {"cti": sha256(raw).hexdigest(), "bitcode": sha256(bc).hexdigest()}


def build(sdk, output, scratch):
    if output.exists():
        raise FileExistsError("请指定尚不存在的输出目录")
    def run(tool, *args):
        subprocess.run([sys.executable, "-B", sdk / tool, *args], cwd=scratch, check=True)

    library = scratch / f"{LIB}.cti"
    run("pack.py", HERE / LIB, library, "--target", "portable64")
    result = {LIB: hashes(library), APP: {}}
    callers = []
    for target in TARGETS:
        path = scratch / f"{target}.cti"
        run("pack.py", HERE / APP, path, "--target", target, "--lib", HERE / LIB)
        callers.append(path)
    store = scratch / "bundle"
    run("bundle.py", "create", store, library, *callers)
    assert len(list((store / "objects").glob("*.cti"))) == 5
    output.mkdir()
    for target in TARGETS:
        folder = output / target
        run("bundle.py", "extract", store, folder, "--target", target, APP)
        assert hashes(folder / f"{LIB}.cti") == result[LIB]
        result[APP][target] = hashes(folder / f"{APP}.cti")
    (output / "hashes.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sdk", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=os.environ.get("CUTRANS_SCRATCH_DIR")) as tmp:
        os.environ["TMPDIR"] = tmp
        build(args.sdk.resolve(), args.output.resolve(), Path(tmp))
