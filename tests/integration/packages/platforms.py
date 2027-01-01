"""Compile platform entry points and check the host-to-SDK scheduling hint."""
from hashlib import sha256
import json
from pathlib import Path
import os
import subprocess
import tempfile

def test():
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        tmp = Path(tmp)
        out = {}
        for name, prefix in [("aarch64-macos", b"\xcf\xfa\xed\xfe"),
                             ("x86_64-windows-msvc", b"d\x86"),
                             ("aarch64-linux-gnu", b"\x7fELF"),
                             ("x86_64-linux-gnu", b"\x7fELF")]:
            obj = tmp / "platform.o"
            subprocess.run(["zig", "build-obj", "-lc", "-target", name, "--dep", "loader", "--dep", "target",
                            "-Mroot=tests/integration/packages/loader.zig", "-Mloader=src/host/platform/loader.zig",
                            "-Mtarget=src/host/platform/target.zig", "-femit-bin=" + str(obj)], check=True)
            b = obj.read_bytes()
            assert b.startswith(prefix) and (b"LoadLibraryW" if "windows" in name else b"dlopen") in b
            out[name] = dict(bytes=len(b), object=sha256(b).hexdigest())
        api = tmp / "header.zig"
        with api.open("wb") as out_api:
            subprocess.run(["zig", "translate-c", "--cache-dir", tmp/"translate", "-lc", "-target", "aarch64-macos",
                            str(Path("sdk/api/Timeline.h").resolve())], stdout=out_api, check=True, timeout=20)
        subprocess.run(["zig", "test", "-lc", "--dep", "bridge", "--dep", "api",
                        "-Mroot=tests/integration/packages/hints.zig", "-Mbridge=src/host/test.zig", "-Mapi="+str(api)], check=True)
        subprocess.run(["zig","test","src/host/platform/target.zig"],check=True)
        proof = Path(os.environ["CUTRANS_PROOF_DIR"]) / "platform.json"
        proof.write_text(json.dumps(dict(crossCompile=out,nativeHints=True),indent=2)+"\n")

if __name__ == "__main__":
    test()
