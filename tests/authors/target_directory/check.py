"""Run with the frozen SDK, a matching macOS app and the matching service CTIs."""
import base64
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

root = Path(sys.argv[1]).resolve()
sdk = root / "SDK"
app = root / "Cutrans 0.46.app/Contents/MacOS"
host = app / "cutrans-headless"
sys.path.insert(0, str(sdk))
from client import Client, install_services

def check(scratch):
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    home = scratch / "home"
    os.environ.update(CUTRANS_HOME=str(home), TMPDIR=str(scratch))
    package = scratch / "hall.seats.cti"
    subprocess.run([sys.executable, "-B", sdk / "pack.py", Path(__file__).parent, package],
                   cwd=scratch, check=True)
    install_services(host, home, root / "Plugins", services=["mcp", "gui"])
    env = "礼堂"
    report = {}
    with Client(host, home=home, mode="isolated") as c:
        c.call("install", path=str(package))
        c.call("env.create", environment=env)
        s = c.call("open", environment=env)["space"]
        rows = [{"taken": i % 7 == 0} for i in range(480)]
        i = c.call("create", space=s, plugin="hall.seats", values={"seats": rows})["id"]
        obj = dict(space=s, id=i)
        editor = dict(**obj, editor="hall.seats/floor", request=dict(width=1080, height=660),
                      delivery={"encoding": "none"})
        frame = c.call("observe", **editor, targetQuery={"limit": 0})
        assert frame["targetCount"] == 480 and frame["targets"] == []
        assert "nextTargetOffset" not in frame and frame["frame"] and frame["pointer"]
        ref = dict(space=s, frame=frame["frame"])
        page = c.call("frame.targets", **ref, targetQuery=dict(action="toggle", offset=468, limit=3))
        assert page["targetCount"] == 480 and page["nextTargetOffset"] == 471
        left, target, right = page["targets"]
        assert len({t["key"] for t in page["targets"]}) == 3
        assert left["x"] < target["x"] < right["x"]
        query = dict(key=target["key"], action="toggle")
        assert c.call("frame.targets", **ref, targetQuery=query)["targets"] == [target]
        def read_seats(client, space):
            return [client.call("read", space=space, id=i, path=f"/seats/@{t['key']}/taken")["value"]
                    for t in page["targets"]]

        before = read_seats(c, s)
        assert before == [t["value"] for t in page["targets"]] == [False, True, False]
        crop = dict(x=math.floor(target["x"]), y=math.floor(target["y"]),
                    width=math.ceil(target["w"]) + 1, height=math.ceil(target["h"]) + 1)
        delivery = dict(crop=crop, maxWidth=16, encoding="rgba")
        eye = c.call("frame.get", **ref, delivery=delivery)
        assert eye["targets"] == [target] and eye["targetCount"] == 1
        assert eye["sourceId"] == page["sourceId"] and eye["width"] == 16
        assert len(base64.b64decode(eye["rgba"])) == eye["width"] * eye["height"] * 4
        point = c.call("frame.point", space=s, frame=eye["frame"],
                       x=eye["width"] // 2, y=eye["height"] // 2)
        assert point["targets"] == [target] and point["observation"] == frame["observation"]
        stroke = dict(space=s, observation=point["observation"], x=point["x"], y=point["y"])
        free = c.call("observe", **obj)["value"]["free"]
        assert free == sum(not row["taken"] for row in rows)
        assert "values" not in c.call("pointer", **stroke, phase="down")
        c.call("pointer", **stroke, phase="up")
        after = read_seats(c, s)
        assert after == [False, False, False]
        assert c.call("observe", **obj)["value"]["free"] == free + 1
        assert c.call("frame.targets", **ref, targetQuery=query)["targets"] == [target]
        fresh = c.call("observe", **editor, targetQuery=query)
        assert fresh["targets"] == [dict(target, value=False)]
        assert fresh["revision"] == frame["revision"] + 1
        for result in [eye, frame, fresh]:
            c.call("frame.release", space=s, frame=result["frame"])
        c.call("env.flush", space=s)
        report.update(total=frame["targetCount"], initial=len(frame["targets"]),
                      offset=468, returned=len(page["targets"]), nextOffset=page["nextTargetOffset"],
                      crop=crop, delivered=[eye["width"], eye["height"]], hit=[point["x"], point["y"]],
                      seatKey=target["key"], before=before, after=after, free=[free, free + 1],
                      revisions=[frame["revision"], fresh["revision"]])

    with Client(host, home=home, mode="isolated") as c:
        reopened = c.call("open", environment=env)["space"]
        report["reopened"] = read_seats(c, reopened)
        assert report["reopened"] == after

    targets = scratch / "controls.json"
    gui = [app / "cutrans", "--studio", "--silent", "--environment", env,
           f"--nanoui-snapshot={proof / 'seats.png'}",
           f"--nanoui-script=id:composition/{i};targets:{targets};live:3"]
    with subprocess.Popen(gui, stdout=subprocess.PIPE, text=True) as desktop:
        deadline = time.monotonic() + 15
        while not targets.exists():
            assert desktop.poll() is None and time.monotonic() < deadline
            time.sleep(0.03)
        with Client(host, home=home, mode="attach") as c:
            desk = next(e["space"] for e in c.call("env.list")["spaces"] if e["environment"] == env)
            c.call("frame.watch", space=desk, enabled=True)
            try:
                deadline = time.monotonic() + 2.5
                while True:
                    shown = [f for f in c.call("frame.list", space=desk)["frames"]
                             if f["desktop"] and f["id"] == i and f.get("editor") == editor["editor"]
                             and f["surface"] == "image/stage" and f["revision"] == fresh["revision"]]
                    if shown:
                        break
                    assert time.monotonic() < deadline, "未找到桌面座位图"
                    time.sleep(0.03)
                stage = shown[0]
                selected = c.call("frame.targets", space=desk, frame=stage["frame"], targetQuery=query)
                assert selected["targetCount"] == 1
                item, = selected["targets"]
                assert item["key"] == target["key"] and item["value"] is False
                report["desktop"] = dict(surface=stage["surface"], observer=stage["observer"],
                                         viewId=stage["viewId"], revision=stage["revision"],
                                         pixels=[stage["sourceWidth"], stage["sourceHeight"]],
                                         target=item)
            finally:
                c.call("frame.watch", space=desk, enabled=False)
        stdout, _ = desktop.communicate(timeout=10)
        assert desktop.returncode == 0
    status = json.loads(stdout)
    assert status["id"] == i and not status["layoutIssue"] and status["revision"] == fresh["revision"]
    assert any(t["id"] == "image/stage" and t["available"] for t in json.loads(targets.read_text()))
    print(report)
    (proof / "result.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as workspace:
    check(Path(workspace))
