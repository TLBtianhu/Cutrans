"""验证展馆通道串联、反查与桌面重开。"""
import json
import os
import time
from pathlib import Path
import subprocess
import sys
import tempfile

release = Path(sys.argv[1]).resolve()
sdk = release / "SDK"
sys.path.insert(0, str(sdk))
from client import Client, install_services

program = release / "Cutrans 0.46.app/Contents/MacOS"
host = program / "cutrans-headless"
source = Path(__file__).resolve().parent
proof = Path(os.environ["CUTRANS_PROOF_DIR"])
name = "转角展馆"
plugin = "atlas.route"


def create(c):
    s = c.call("blank")["space"]

    def room(title, **refs):
        return c.call("create", space=s, title=title, plugin=plugin, values=refs)["id"]

    end = room("陶瓷厅")
    mid = room("双门厅", left=end, right=end)
    root = room("大厅", right=mid)
    c.call("env.save", space=s, environment=name)
    return root, mid, end


def navigate(c, s, root, mid, end):
    original = c.call("observe", space=s, id=root, request={"wall": "北"})
    rev = original["revision"]
    assert "t" not in original["request"]
    assert original["value"] == {"wall": "北", "right": {
        "wall": "东", "left": {"wall": "北"}, "right": {"wall": "南"}}}, original
    for invalid in ({"wall": "顶"}, {"wall": 1}):
        reply = c.call("locate", space=s, id=root, path="/right", request={"position": invalid})
        assert reply["positions"] == [], reply
    records = []
    for side, arrival, after, final in (("left", "北", "北", "西"), ("right", "南", "南", "东")):
        key = dict(space=s, observer="guest", viewId=side)
        c.call("view.create", **key, id=root, position={"wall": "北"})

        def check(op, target, direction, depth, **args):
            r = c.call(op, **key, **args)
            assert (r["id"], r["position"], r["revision"], r["depth"]) == (
                target, {"wall": direction}, rev, depth), r
            assert r["linked"], r
            records.append(dict(op=op, side=side, result=r))

        check("nav.enter", mid, "东", 1, id=root, path="/right")
        for sync in (False, True):
            check("nav.enter", end, arrival, 2, id=mid, path="/" + side)
            shot = c.call("observe", **key, id=end, editor=plugin + "/bearing", delivery={"encoding": "none"})
            assert shot["request"]["position"] == {"wall": arrival}
            assert [t["key"] for t in shot["targets"] if t["value"]] == [arrival]
            west, = [t for t in shot["targets"] if t["key"] == "西"]
            for phase in ("down", "up"):
                c.call("pointer", **key, phase=phase, observation=shot["observation"],
                       x=west["x"] + west["w"]/2, y=west["y"] + west["h"]/2)
            assert c.call("view.attach", **key)["position"] == {"wall": "西"}
            check("nav.back", mid, after if sync else "东", 1, request={"sync": sync})
        check("nav.back", root, final, 0, request={"sync": True})
    return dict(revision=rev, value=original["value"], navigation=records)


def desktop(home, folder, root, mid, end, rev):
    env = dict(os.environ, CUTRANS_HOME=str(home))
    command = [program / "cutrans", "--studio", "--silent", "--environment", name]
    probe = folder / "probe.json"
    enter = f"id:composition/{root};id:source/right;id:source/left;live:0.15"
    subprocess.run(command + [f"--nanoui-script={enter};targets:{probe}",
                              f"--nanoui-snapshot={folder / 'probe.png'}"],
                   env=env, check=True, stdout=subprocess.PIPE, timeout=30)
    controls = {t["id"]: t for t in json.loads(probe.read_text()) if t["available"]}
    assert {"stage/back", "stage/syncBack"} <= controls.keys()
    image = controls["image/stage"]
    r = image["pixels"]
    x = r["x"] + r["w"]/2 - 0.34 * min(r["w"], r["h"])
    y = r["y"] + r["h"]/2

    def inside(box):
        return box["x"] <= x < box["x"] + box["w"] and box["y"] <= y < box["y"] + box["h"]

    assert inside(image["visiblePixels"]) and not any(map(inside, image["occludedPixels"]))
    west = f'at:{round(x/image["deviceScale"])},{round(y/image["deviceScale"])}'
    stages = [
        (enter, end, "北"),
        (west, end, "西"),
        ("id:stage/back", mid, "东"),
        ("id:source/right", end, "南"),
        (west, end, "西"),
        ("id:stage/syncBack", mid, "南"),
        ("id:stage/syncBack", root, "东"),
    ]
    script = ";".join(f"{event};targets:{folder / str(i)};live:{1.5 if i == 0 else 0.55}"
                      for i, (event, _, _) in enumerate(stages))
    result = []
    with subprocess.Popen(command + [f"--nanoui-snapshot={proof / 'hall.png'}", f"--nanoui-script={script}"],
                          env=env, stdout=subprocess.PIPE, text=True) as gui:
        def wait(i):
            deadline = time.monotonic() + 12
            while not (folder / str(i)).exists():
                if gui.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError(f"桌面未到达第 {i+1} 步")
                time.sleep(0.02)

        wait(0)
        with Client(host, home=home, mode="attach") as c:
            space, = c.call("env.list")["spaces"]
            s = space["space"]
            for i, (event, target, wall) in enumerate(stages):
                wait(i)
                v, = c.call("view.list", space=s)["views"]
                assert (v["id"], v["position"]) == (target, {"wall": wall}), (i, v)
                result.append(dict(action=event, id=v["id"], position=v["position"]))
        report, _ = gui.communicate(timeout=15)
        state = json.loads(report)
        assert gui.returncode == 0 and state["depth"] == 0 and state["revision"] == rev, state
        assert state["id"] == root and not state["layoutIssue"], state
    return dict(steps=result, revision=state["revision"], depth=state["depth"])


def main(folder):
    home = folder / "user"
    package = folder / f"{plugin}.cti"
    subprocess.run([sys.executable, "-B", sdk / "pack.py", source, package], check=True)
    install_services(host, home, release / "Plugins", services=["mcp", "gui", "schema", "canvas"])
    with Client(host, home=home, mode="isolated") as c:
        c.call("install", path=str(package))
        ids = create(c)
        s = c.call("open", environment=name)["space"]
        mcp = navigate(c, s, *ids)
    gui = desktop(home, folder, *ids, mcp["revision"])
    with Client(host, home=home, mode="isolated") as c:
        s = c.call("open", environment=name)["space"]
        reopened = c.call("observe", space=s, id=ids[0], request={"wall": "北"})
        assert reopened["value"] == mcp["value"] and reopened["revision"] == mcp["revision"]
    report = dict(mcp=mcp, gui=gui, reopened=reopened)
    (proof / "route.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(gui)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as scratch:
        main(Path(scratch))
