"""One release, one fresh user and one 40 s idle gap before the 0.3 s trial.

Apply only the experiment options in a temporary copy. The full device suite
retains the same source digest and the same success assertions across trials.
"""
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

if __name__ == "__main__":
    here = Path(__file__).resolve().parent
    sys.path.insert(0, str(here.parent))
    if "--wake" not in sys.argv and "--help" not in sys.argv:
        raise SystemExit("Choose --wake immediate or --wake ready.")
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as work:
        script = Path(work) / "device_reuse.py"
        subprocess.run(["patch", "-o", script, here / script.name, here / "device_wake.patch"],
                       cwd=work, check=True, stdout=subprocess.DEVNULL)
        runpy.run_path(str(script), run_name="__main__")
