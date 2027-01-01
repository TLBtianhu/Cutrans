"""Verify the same named selection from a NanoUI inspector and MCP, both ways."""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from hashlib import sha256
from pathlib import Path

from check import EDITOR, HERE, NAME, VALUES, sample


def rows(path):
    targets = json.loads(path.read_text())
    if isinstance(targets, dict):
        targets = targets["targets"]
    return {t["id"]: t["selected"] for t in targets if t["id"] in ("row/beds/@east", "row/beds/@west")}


def verify_view(client, scope, item, bed):
    shared = client.call("view.attach", **scope)
    assert shared["id"] == item and shared["connections"] >= 2, shared
    assert shared["focus"]["path"] == "/beds" and shared["focus"]["keys"] == [bed], shared
    settings = client.call("state", **scope)["view"]
    assert settings["editor"] == EDITOR and settings["settings"]["bed"] == bed, settings
    image = sample(client, scope, item)
    assert image["view"] == settings["settings"]
    return dict(selection=shared["focus"]["keys"], path=shared["focus"]["path"], generation=shared["generation"],
                revision=image["revision"], settings=image["view"], highlighted=[
                    t["key"] for t in image["targets"] if t["value"]])


def desktop(tmp, home, host, item):
    from client import Client

    script = [
        "resize:1080x720", f"id:composition/{item}", "id:tab/stage", "live:0.15",
        "id:tab/inspector", "id:row/beds/@east", "live:0.15",
        "snap:" + str(tmp / "east.png"), "targets:" + str(tmp / "east.json"),
        "live:2", "targets:" + str(tmp / "west.json"), "snap:" + str(tmp / "west.png"),
        "id:tab/stage", "live:0.3",
    ]
    proc = subprocess.Popen([host.with_name("cutrans"), "--studio", "--environment", "garden", "--silent",
                             "--nanoui-snapshot=" + str(tmp / "stage.png"),
                             "--nanoui-script=" + ";".join(script)],
                            env=dict(os.environ, CUTRANS_HOME=str(home)), text=True,
                            stdout=subprocess.PIPE)
    try:
        deadline = time.monotonic() + 30
        while not (tmp / "east.json").exists():
            if proc.poll() is not None:
                raise RuntimeError(proc.stdout.read())
            if time.monotonic() >= deadline:
                raise TimeoutError("NanoUI did not reach the east row")
            time.sleep(0.02)
        with Client(host, home=home, mode="attach") as c:
            [space] = [r["space"] for r in c.call("env.list")["spaces"] if r["environment"] == "garden"]
            [view] = [v for v in c.call("view.list", space=space)["views"] if v["id"] == item]
            scope = dict(space=space, observer=view["observer"], viewId=view["viewId"])
            report = dict(scope=scope, east=verify_view(c, scope, item, "east"))
            c.call("view.update", **scope, generation=report["east"]["generation"],
                   focus=dict(path="/beds", keys=["west"]))
            report["west"] = verify_view(c, scope, item, "west")
            assert report["east"]["revision"] == report["west"]["revision"]
            assert report["east"]["generation"] < report["west"]["generation"]
            assert c.call("read", space=space, id=item)["value"] == VALUES
    finally:
        try:
            output, _ = proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            raise
        print(output[-1200:])
    assert proc.returncode == 0
    for key in ("east", "west"):
        selected = rows(tmp / (key + ".json"))
        report[key]["gui"] = selected
        assert selected == {f"row/beds/@{k}": k == key for k in ("east", "west")}, selected
    return report


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("release", type=Path)
    release = args.parse_args().release.resolve()
    sdk = release / "SDK"
    host = release / "Cutrans 0.46.app/Contents/MacOS/cutrans-headless"
    sys.path.insert(0, str(sdk))
    from client import Client, install_services

    proof = Path(os.environ["CUTRANS_PROOF_DIR"]) / "desktop"
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as directory:
        tmp = Path(directory)
        os.environ["TMPDIR"] = directory
        home = tmp / "home"
        package = tmp / (NAME + ".cti")
        subprocess.run([sys.executable, "-B", sdk / "pack.py", HERE / NAME, package], check=True)
        services = install_services(host, home, release / "Plugins", services=["gui", "mcp", "encode.png"])
        with Client(host, home=home, mode="isolated") as c:
            c.call("install", path=str(package))
            c.call("env.create", environment="garden")
            space = c.call("open", environment="garden")["space"]
            item = c.call("create", space=space, plugin=NAME, values=VALUES)["id"]
            saved = c.call("env.flush", space=space)
            assert not saved["pending"] and not saved["error"]
        report = desktop(tmp, home, host, item)
        assert report["east"]["revision"] == saved["savedRevision"]
        report.update(release=release.name, services=services, packageSHA256=sha256(package.read_bytes()).hexdigest())
        proof.mkdir(exist_ok=True)
        for name in ("east.png", "west.png", "stage.png"):
            shutil.copyfile(tmp / name, proof / name)
        (proof / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
        print(proof, report)


if __name__ == "__main__":
    main()
