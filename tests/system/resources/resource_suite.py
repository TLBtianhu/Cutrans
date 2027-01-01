"""Check the signed host and resource selection with its own public SDK.

Run with python3 -B tools/dev_task.py run TASK -- python3 -B tests/system/resources/resource_suite.py
"""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tools"))
from freeze import app, binary, compiler, embedded, headless, release, save, sha, verify


def main():
    verify()
    sdk = release / "SDK"
    desktop = release / app / binary
    host = release / app / headless
    runtime = release / embedded / compiler
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    sys.path.insert(0, str(sdk))
    import client
    from editing import local
    local.SDK = sdk
    from resources import resource_choices
    from resources import resource_bulk
    from resources import resource_busy
    assert Path(client.__file__).resolve().parent == sdk and resource_choices.SDK == sdk
    os.environ["CUTRANS_RUNTIME"] = str(runtime)
    files = (desktop, host, runtime, sdk / "pack.py", sdk / "client.py")
    meta = dict(files={str(file.relative_to(release)): sha(file) for file in files},
                banner=subprocess.check_output([desktop, "--version"], text=True).strip())
    for suite in (resource_choices, resource_busy, resource_bulk):
        with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as scratch:
            suite.check(desktop, host, runtime, Path(scratch))
        meta[suite.__name__] = "passed"
    save(proof / "resource-frozen.json", meta)


if __name__ == "__main__":
    main()
