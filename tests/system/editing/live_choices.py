"""Exercise a local menu against a concurrent row deletion while an action is in progress."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from editing.local import Client, fixtures, track
from automation import Pause
from client import install_services


def test(release, tmp, proof):
    home = tmp / "user"
    desk, = release.glob("*.app/Contents/MacOS/cutrans")
    host = desk.with_name("cutrans-headless")
    install_services(host, home, release / "Plugins", services=["mcp", "gui"])
    with Client(host, home=home, mode="isolated") as c:
        for package in fixtures(tmp):
            c.call("install", path=str(package))
        c.call("env.create", environment="draft")
        space = c.call("open", environment="draft")["space"]
        target = c.call("create", space=space, plugin="test.timeline", values=dict(tracks=[track("a"), track("b")]))["id"]
        rev = c.call("env.flush", space=space)["revision"]
    gate = Pause(tmp)
    steps = ["resize:860x660", f"id:composition/{target}", "id:tab/inspector", "id:action/inspect",
             "id:argument/inspect/field/track", "type:保留这段", "key:enter",
             "click:pick / track", "click:Track · @a", "click:pick / clip", "click:Clip · @same",
             "click:pick / note", "id:argument/inspect/filter/pick/note", "type:other",
             f"targets:{tmp}/before.json", gate.step, "live:0.2", f"targets:{tmp}/after.json"]
    proc = subprocess.Popen([desk, "--studio", "--silent", "--environment", "draft",
                             f"--nanoui-snapshot={proof}/draft.png", "--nanoui-script=" + ";".join(steps)],
                            env=dict(os.environ, CUTRANS_HOME=str(home)), stdout=subprocess.PIPE, text=True)
    try:
        gate.wait(proc)
        with Client(host, home=home, mode="attach") as c:
            space, = (row["space"] for row in c.call("env.list")["spaces"] if row["environment"] == "draft")
            c.call("patch", space=space, id=target, revision=rev, patches=[
                dict(op="remove", path="/tracks/@a/clips/@same/notes/@other")])
        gate.resume()
        out, _ = proc.communicate(timeout=30)
        assert proc.returncode == 0 and json.loads(out)["revision"] == rev + 1, out
    except BaseException:
        proc.kill()
        proc.communicate()
        raise
    def read(name):
        return {x["id"]: x for x in json.loads((tmp / name).read_bytes())}

    before, after = read("before.json"), read("after.json")
    assert any(k.startswith("argument/inspect/option/pick/note") and k.endswith("/other") for k in before)
    assert not any(k.startswith("argument/inspect/option/pick/note") for k in after)
    retained = {k: v["value"] for k, v in after.items() if k.startswith("argument/inspect/field/")}
    assert retained["argument/inspect/field/track"] == "保留这段", retained
    assert retained["argument/inspect/field/pick/clip"] == "Clip · @same"
    assert retained["argument/inspect/field/pick/note"] == "请选择"
    notice = after["inspector/problem"]["label"]
    assert "失效" in notice
    (proof / "draft.json").write_text(json.dumps(dict(notice=notice, retained=retained),
                                                indent=2, ensure_ascii=False))
    print("Passed deletion during a filtered menu with unsaved action fields")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as folder:
        test(Path(sys.argv[1]).resolve(), Path(folder), Path(os.environ["CUTRANS_PROOF_DIR"]))
