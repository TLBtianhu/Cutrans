"""Use a standalone SDK. Build fixture data only under the task's scratch directory."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parent
FORMAT = "atelier.vocal"
ENGINE = "atelier.patter"
CONTROL = "atelier.taps"
# (format suffix, displayed name, one-byte value)
BANKS = {
    "atelier.copper": {"reed": ("grain", "短簧", 2)},
    "atelier.brass": {"reed": ("grain", "短簧", 7)},
    "atelier.tails": {"clip": ("gate", "早收", 3), "hold": ("gate", "晚收", 9)},
    "atelier.broken": {"bad": ("grain", "越界样本", 10)},
}


def hashes():
    return {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted([ROOT / "build.py", *ROOT.glob("atelier.*/plugin.*")])}


def build(sdk, out):
    def pack(name, *deps, files=None):
        src = ROOT / name if files is None else out / "sources" / name
        dst = out / (name + ".cti" if files is None else name)
        cmd = [sys.executable, "-B", sdk / "pack.py", src, dst]
        for dep in deps:
            cmd.extend(["--lib", dep])
        if files is not None:
            cmd.extend(["--files", files])
        subprocess.run(cmd, cwd=out, check=True)
        return dst

    packages = {FORMAT: pack(FORMAT)}
    packages[ENGINE] = pack(ENGINE, sdk / "deps" / "ct.speech", packages[FORMAT])
    packages[CONTROL] = pack(CONTROL, sdk / "deps" / "ct.speech")
    for name, exports in BANKS.items():
        src = out / "sources" / name
        files = src / "data"
        files.mkdir(parents=True)
        spec = dict(abi=49, name=name, title=name, requires=[FORMAT], exports={})
        for key, (suffix, label, value) in exports.items():
            path = key + ".bin"
            (files / path).write_bytes(bytes([value]))
            spec["exports"][key] = dict(format=FORMAT + "." + suffix, title=label, path=path)
        (src / "plugin.json").write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
        packages[name] = pack(name, packages[FORMAT], files=files)
    return packages


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        build(Path(sys.argv[1]).resolve(), Path(tmp))
        print(json.dumps(hashes(), indent=2))
