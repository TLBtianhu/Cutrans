"""Measure the ordinary desktop test while another isolated output is active.

Use a separate managed task for this comparison. It does not certify the
first start on an idle device. The reference stream is muted at the device.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from freeze import app, compiler, headless, release, save, verify
sys.path.insert(0, str(release / "SDK"))
sys.path.insert(0, str(ROOT / "tests/system"))
from client import Client
from service_fixture import install_packages, prepare_services


def compare(work, proof):
    seal = verify()
    host, sdk = release / app / headless, release / "SDK"
    home = work / "home"
    env = dict(os.environ, HOME=str(work), TMPDIR=str(work) + "/", CFFIXED_USER_HOME=str(work),
               CUTRANS_HOME=str(home), CUTRANS_RUNTIME=str(release / "Runtime" / compiler))
    prepare_services(host, home, env=env)
    tone = work / "tone.cti"
    subprocess.run([sys.executable, "-B", sdk / "pack.py", ROOT / "tests/system/playback_tone", tone,
                    "--lib", sdk / "deps/ct.media"], env=env, cwd=work, check=True)
    client = Client(host, home=home, mode="isolated")
    client.env.update(env)
    result = dict(desktop=seal["binary"], headless=seal["headless"], condition="independent-muted-output")
    with client as c:
        install_packages(c, release / "Plugins", "ct.media")
        c.call("install", path=str(tone))
        space = c.call("blank")["space"]
        wave = c.call("create", space=space, plugin="test.tone")["id"]
        session = dict(session="measurement")
        c.call("playback.start", **session, space=space, id=wave, t=0, silent=True)
        try:
            deadline = time.monotonic() + 5
            while True:
                first = c.call("playback.status", **session)
                if first["callbacks"] and first["peak"] > 0:
                    break
                if time.monotonic() >= deadline:
                    raise RuntimeError(first)
                time.sleep(.02)
            result["before"] = first
            assert first["silent"] and first["playing"]
            print("Measuring with an independent output active", flush=True)
            result["returncode"] = subprocess.call(
                [sys.executable, "-B", ROOT / "tests/system/regression.py", "--current-plugins", "accept"],
                cwd=ROOT)
            sample = proof / "workspace/playback.json"
            if sample.exists():
                result["desktopSample"] = json.loads(sample.read_bytes())
        finally:
            result["after"] = c.call("playback.stop", **session)
            save(proof / "active-output.json", result)
    if result["returncode"]:
        raise SystemExit(result["returncode"])
    assert result["after"]["outputFrames"] > first["outputFrames"] and result["after"]["silent"]


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        compare(Path(tmp).resolve(), Path(os.environ["CUTRANS_PROOF_DIR"]))
