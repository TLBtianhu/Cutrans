"""Compare a retained menu and a reopened menu after another editor renames a row."""
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

import check
from automation import Pause


def run(tmp):
    home = tmp / "user"
    packages = check.build(tmp)
    check.install_services(check.HOST, home, check.RELEASE / "Plugins", services=["gui", "mcp", "encode.png"])
    with check.Client(check.HOST, home=home, mode="isolated") as c:
        for package in packages:
            c.call("install", path=str(package))
        space, ids = check.setup(c, home)
        c.call("env.flush", space=space)
    gate, switch = Pause(tmp), Pause(tmp)
    steps = ["resize:760x560", f"id:composition/{ids['job']}", "id:tab/inspector", "id:field/lot",
             f"targets:{tmp}/initial.json", "id:filter/lot", "type:@fine", gate.step, "live:0.25", f"targets:{tmp}/during.json",
             f"snap:{check.PROOF}/during.png", "key:escape", "id:field/lot", f"targets:{tmp}/fresh.json",
             "id:filter/lot", "type:@heavy", switch.step, "live:0.25", f"targets:{tmp}/stale.json",
             "key:enter", "live:0.1"]
    proc = subprocess.Popen([check.BIN / "cutrans", "--studio", "--silent", "--environment", check.ENV,
                             f"--nanoui-snapshot={check.PROOF}/refresh.png", "--nanoui-script=" + ";".join(steps)],
                            env=dict(os.environ, CUTRANS_HOME=str(home)), stdout=subprocess.PIPE, text=True)
    try:
        gate.wait(proc)
        with check.Client(check.HOST, home=home, mode="attach") as c:
            space, = (item["space"] for item in c.call("env.list")["spaces"] if item["environment"] == check.ENV)
            rev = c.call("env.status", space=space)["revision"]
            rows = c.call("read", space=space, id=ids["left"], path="/rolls")["value"]
            rows[1]["paper"] = "云白"
            rows.reverse()
            c.call("patch", space=space, id=ids["left"], revision=rev, patches=[check.replace("/rolls", rows)])
            names = c.call("candidates", space=space, id=ids["job"], path="/lot")
            assert c.call("read", space=space, id=ids["job"], path="/lot")["value"] == "fine"
            gate.resume()
            switch.wait(proc)
            # Direct source and highlighted key stay identical. The actual
            # catalogue owner changes behind an intermediate operation.
            c.call("transaction", space=space, revision=rev + 1, steps=[
                {"op": "rebind", "id": ids["reserve"], "path": "/rack",
                 "from": ids["left"], "to": ids["right"]},
                dict(op="patch", id=ids["job"], patches=[check.replace("/lot", "fine")])])
            switch.resume()
        output, _ = proc.communicate(timeout=30)
        assert proc.returncode == 0 and json.loads(output)["revision"] == rev + 2, output
    except BaseException:
        proc.kill()
        proc.communicate()
        raise
    report = {"mcp": names}
    selected = f"option/lot:{names['scope']}/fine"
    for moment in ("initial", "during", "fresh"):
        targets = json.loads((tmp / (moment + ".json")).read_bytes())
        report[moment] = {r["id"]: r["label"] if r["id"].startswith("option/lot") else r["value"]
                          for r in targets if r["id"] == "field/lot" or r["id"].startswith("option/lot")}
        assert next(r for r in targets if r["id"] == selected)["selected"]
    assert report["initial"]["field/lot"] == report["initial"][selected] == "象牙白 · @fine"
    assert report["fresh"]["field/lot"] == report["fresh"][selected] == "云白"
    assert next(i for i in names["items"] if i["value"] == "fine")["label"] == "云白"
    report["consistentDuringGesture"] = report["during"]["field/lot"] == report["during"][selected]
    assert report["consistentDuringGesture"] and len(report["during"]) == 2, report
    assert list(report["fresh"])[1:] == [f"option/lot:{names['scope']}/{i['value']}" for i in names["items"]]
    stale = json.loads((tmp / "stale.json").read_bytes())
    assert not any(r["id"].startswith("option/lot") for r in stale)
    report["notice"] = next(r["label"] for r in stale if r["id"] == "inspector/problem")
    assert "来源" in report["notice"]
    with check.Client(check.HOST, home=home, mode="isolated") as c:
        space = c.call("open", environment=check.ENV)["space"]
        report["afterSwitch"] = check.check_job(c, space, ids["job"], "fine", 25)
    (check.PROOF / "live.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"Selected key retained. Labels agree during the gesture: {report['consistentDuringGesture']}")


if __name__ == "__main__":
    with TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as root:
        run(Path(root))
