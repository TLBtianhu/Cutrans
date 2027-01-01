"""Usage: python3 -B check.py <frozen release folder> in a managed task."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from acceptance import ENV, EDITOR, exercise, reopen, snapshot, window

if len(sys.argv) != 2:
    raise SystemExit("用法为 python3 -B check.py <发行目录>")
RELEASE = Path(sys.argv[1]).resolve()
SDK = RELEASE / "SDK"
sys.path.insert(0, str(SDK))
from client import Client, install_services

HERE = Path(__file__).resolve().parent
BIN = RELEASE / "Cutrans 0.46.app" / "Contents" / "MacOS"
HOST = BIN / "cutrans-headless"
DESKTOP = BIN / "cutrans"
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"])


def digest(file):
    return hashlib.sha256(file.read_bytes()).hexdigest()


def build(work):
    for name in ("orbit.world", "orbit.editor"):
        cmd = [sys.executable, "-B", SDK / "pack.py", HERE / name, work / (name + ".cti")]
        if name == "orbit.editor":
            cmd += ["--lib", HERE / "orbit.world"]
        subprocess.run(cmd, cwd=work, check=True)


def run(work):
    os.environ.update(TMPDIR=str(work))
    tempfile.tempdir = str(work)
    build(work)
    home = work / "home"
    services = install_services(HOST, home, RELEASE / "Plugins", services=["mcp", "gui", "encode.png"])
    report = dict(host=digest(HOST), desktop=digest(DESKTOP), client=digest(SDK / "client.py"),
                  release=RELEASE.name, services=services, packages={})

    def isolated():
        return Client(HOST, home=home, mode="isolated")

    with isolated() as c:
        report["initialProcess"] = c.process.pid
        for name in ("orbit.world", "orbit.editor"):
            cti = work / (name + ".cti")
            c.call("install", path=str(cti))
            report["packages"][name] = digest(cti)
        c.call("env.create", environment=ENV)
        s = c.call("open", environment=ENV)["space"]
        i = c.call("create", space=s, plugin="orbit.world")["id"]
        cut = home / "Environments" / ENV / "Compositions" / f"{i}.cut"
        snapshot(c, s, i)
        report["cutBefore"] = digest(cut)
        first, baseline = exercise(c, s, i, PROOF, report)

    assert digest(cut) == report["cutBefore"]
    window(Client, DESKTOP, work, home, PROOF, i, report, baseline)
    with isolated() as c:
        report["resume"] = reopen(c, i, first, baseline, 0, PROOF)

    # Only change the document with all owners shut down.
    path = home / "Views" / "desk.view"
    document = json.loads(path.read_text())
    document["entries"][first]["editors"][EDITOR]["azimuth"] = 19
    path.write_text(json.dumps(document, indent=2, ensure_ascii=False) + "\n")
    with isolated() as c:
        report["textEdit"] = reopen(c, i, first, baseline, 19, PROOF)

    with isolated() as c:
        c.call("uninstall", plugin="orbit.editor")
        s = c.call("open", environment=ENV)["space"]
        assert c.call("editors", space=s, id=i)["editors"] == []
        assert snapshot(c,s,i) == baseline
        report["withoutEditor"] = dict(revision=baseline[0], projectionEqual=True)
    report["cutAfter"] = digest(cut)
    assert report["cutBefore"] == report["cutAfter"]
    report["result"] = "PASS"
    (PROOF / "orbit.json").write_text(json.dumps(report, indent=2, ensure_ascii=False)+"\n")
    print("Orbit passed", RELEASE.name, PROOF / "orbit.json")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as root:
        run(Path(root))
