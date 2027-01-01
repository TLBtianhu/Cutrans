"""用冻结 SDK 验证星环片头和独立工作区。

在托管任务内执行 python3 -B verify.py <含 SDK 和签名应用的目录> <预编服务目录>。
只从预编服务目录安装 MCP。手动体验时先分别打包并安装 orbit.ident 和 orbit.desk，
在 CUTRANS_PROVIDERS 中将 gui、schema、canvas 都指向 orbit.desk。
在「合成」里新建「星环片头」，从「星球定位」拖动星球，在「参数」调整公转周期。
「对版」显示无安全框的投影。两处对版图共用一个游标，和主监看的游标独立。
MCP 可用 view.attach 挂接 orbit / proof-合成编号，随后用 view.update 修改两幅图的共同时间。
"""
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import time

src = Path(__file__).resolve().parent
bundle, services = [Path(p).resolve() for p in sys.argv[1:]]
sdk = bundle / "SDK"
bin_dir = bundle / "Cutrans 0.49.app/Contents/MacOS"
host, desktop = bin_dir / "cutrans-headless", bin_dir / "cutrans"
sys.path.insert(0, str(sdk))
from client import Client, install_services

proof = Path(os.environ["CUTRANS_PROOF_DIR"])
editor = "orbit.ident/place"
pair = ("image/square", "image/vertical")
start = "resize:1220x756;id:orbit.place;live:0.3;"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def install(tmp, report):
    profile = tmp / "home"
    os.environ["CUTRANS_HOME"] = str(profile)
    os.environ["TMPDIR"] = str(tmp)
    tempfile.tempdir = str(tmp)
    os.environ["CUTRANS_PROVIDERS"] = json.dumps(dict.fromkeys(("gui", "schema", "canvas"), "orbit.desk"))
    report["services"] = install_services(host, profile, services, services="mcp")
    with Client(host, mode="isolated") as c:
        for pkg in ["orbit.desk", "orbit.ident"]:
            out = tmp / (pkg + ".cti")
            subprocess.run([sys.executable, "-B", sdk / "pack.py", src / pkg, out], check=True, cwd=tmp)
            assert c.call("install", path=str(out))["name"] == pkg
            report[pkg] = digest(out)
        selected = {p["service"]:p["name"] for p in c.call("service.list")["providers"] if p["selected"]}
        assert selected == dict(gui="orbit.desk", canvas="orbit.desk", schema="orbit.desk", mcp="ct.mcp")
        report["selected"] = selected
        c.call("env.create", environment="ORBIT")
        space = c.call("open", environment="ORBIT")["space"]
        for title, values in (("冰洋", {}), ("奔月", {"size":0.14, "x":0.32})):
            c.call("create", space=space, plugin="orbit.ident", title=title, values=values)
        assert c.call("env.flush", space=space)["savedRevision"] == 2
        report["initial"] = c.call("read", space=space, id=1)


def until(probe, seconds=2):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        result = probe()
        if result:
            return result
        time.sleep(0.025)
    raise TimeoutError(probe)


def targets(path):
    def read():
        try:
            return {v["id"]:v for v in json.loads(path.read_bytes())}
        except (FileNotFoundError, json.JSONDecodeError):
            return None
    return until(read, 15)


def window(tmp, script, name, check=None, dark=False):
    args = [desktop, "--studio", "--silent", "--environment", "ORBIT",
            f"--nanoui-snapshot={tmp}/{name}.png", "--nanoui-script=" + script]
    if dark:
        args.append("--nanoui-dark")
    with subprocess.Popen(args, stdout=subprocess.PIPE, text=True) as p:
        if check:
            check()
        stdout, _ = p.communicate(timeout=30)
        assert p.returncode == 0, stdout
        result = json.loads(stdout)
    assert not result["layoutIssue"] and not result["message"], result
    print(name, result["id"], result["revision"], result["route"])
    return result


def latest(m, space, view_id, num, t, revision, xy=None):
    def read():
        frames = m.call("frame.list", space=space)["frames"]
        result = {f["surface"]:f for f in frames if f["desktop"] and f.get("surface") in pair
                  and f["observer"] == "orbit" and f["viewId"] == view_id and f.get("editor") == editor
                  and (f["id"], f["request"]["t"], f["revision"]) == (num, t, revision)}
        if len(result) != 2:
            return None
        for key, f in result.items():
            g = m.call("frame.get", space=space, frame=f["frame"], delivery={"encoding":"none"})
            assert g["sourceId"] == f["sourceId"]
            m.call("frame.release", space=space, frame=g["frame"])
            f["planet"] = planet(g)
            if xy and any(abs(a / n - b) > 1e-5 for a, n, b in zip(
                    f["planet"], (f["sourceWidth"], f["sourceHeight"]), xy)):
                return None
        return result
    return until(read)


def planet(frame):
    g, = [g for g in frame["targets"] if g["key"] == "planet" and g["action"] == "move"]
    return [g["x"] + g["w"] / 2, g["y"] + g["h"] / 2]


def map_point(item, frame, dx, dy):
    assert item["available"] and item["role"] == "image" and item["label"] == editor
    p = item["pixels"]
    scale = item["deviceScale"]
    x, y = frame["planet"]
    u = p["x"] + p["w"] * (x / frame["sourceWidth"] + dx)
    v = p["y"] + p["h"] * (y / frame["sourceHeight"] + dy)

    def inside(r):
        return r["x"] <= u < r["x"] + r["w"] and r["y"] <= v < r["y"] + r["h"]

    assert inside(item["visiblePixels"]) and not any(map(inside, item["occludedPixels"]))
    return [u / scale, v / scale]


def attach(m):
    space, = [r["space"] for r in m.call("env.list")["spaces"] if r["environment"] == "ORBIT"]
    m.call("frame.watch", space=space, enabled=True)
    return space


def observe(m, key, size):
    return m.call("observe", **key, id=1, editor=editor,
                  request=dict(width=size[0], height=size[1], t=1.5), delivery={"encoding":"none"})


def probe(tmp, report):
    path = tmp / "probe.json"

    def check():
        items = targets(path)
        with Client(host, mode="attach") as m, Client(host, mode="attach") as other:
            s = attach(m)
            views = m.call("view.list", space=s)["views"]
            stage, = [v for v in views if v["viewId"] == "stage"]
            proof_view, = [v for v in views if v["viewId"] == "proof-1"]
            assert proof_view["connections"] == 2 and stage["connections"] == 1
            assert stage["position"].get("t", 0) == 0 and proof_view["position"] == {"t":1.5}
            scope = dict(space=s, observer="orbit", viewId="proof-1")
            separate = dict(space=s, observer="orbit", viewId="audit")
            m.call("view.create", **separate, id=1, position={"t":6})
            m.call("view", **separate, id=1, editor=editor, settings={"safe":False})
            assert m.call("view.attach", **scope)["connections"] == 3
            assert other.call("view.attach", **scope)["connections"] == 4
            frames = latest(m, s, "proof-1", 1, 1.5, 2, (0.5,0.5))
            assert frames[pair[0]]["sourceWidth"] == frames[pair[0]]["sourceHeight"]
            assert abs(frames[pair[1]]["sourceWidth"] - frames[pair[1]]["sourceHeight"] * 9/16) < 1
            report["frames"] = frames
            report["views"] = views
            report["points"] = {}
            for key in pair:
                report["points"][key] = dict(
                    scale=items[key]["deviceScale"], pixels=items[key]["pixels"],
                    down=map_point(items[key], frames[key], 0, 0),
                    up=map_point(items[key], frames[key], 0.05, -0.10))

            # Repoint both proof surfaces twice. The stage and a private audit view remain independent.
            v = m.call("view.update", **scope, generation=proof_view["generation"], id=2, position={"t":3.25})
            report["switch"] = latest(m, s, "proof-1", 2, 3.25, 2, (0.32,0.5))
            m.call("view.update", **scope, generation=v["generation"], id=1, position={"t":1.5})
            latest(m, s, "proof-1", 1, 1.5, 2, (0.5,0.5))
            assert m.call("view.attach", **separate)["position"] == {"t":6}
            assert m.call("view.list", space=s, viewId="stage")["views"][0] == stage
            m.call("view", **scope, id=1, editor=editor, settings={"safe":True})
            assert not m.call("state", **separate)["view"]["settings"]["safe"]
            assert other.call("state", **scope)["view"]["settings"]["safe"]
            assert m.call("read", space=s, id=1) == report["initial"]
            for phase in ["cancel","up"]:
                obs = observe(m, scope, (400, 300))
                assert obs["pointer"] and not obs["preview"] and obs["observation"]
                x, y = planet(obs)
                stroke = dict(scope, observation=obs["observation"])
                m.call("pointer", **stroke, phase="down", x=x, y=y)
                m.call("pointer", **stroke, phase="drag", x=x+24, y=y-45)
                shared = observe(other, scope, (240, 300))
                independent = observe(other, dict(space=s, observer="guest", viewId="other"), (240, 300))
                assert shared["preview"] and not shared["pointer"] and not independent["preview"]
                assert abs(planet(shared)[0] - 0.56 * shared["sourceWidth"]) < 0.001
                assert planet(independent) == [120, 150]
                assert m.call("read", space=s, id=1) == report["initial"]
                if phase == "cancel":
                    m.call("pointer", **stroke, phase=phase)
                    assert m.call("read", space=s, id=1) == report["initial"]
                else:
                    m.call("pointer", **stroke, phase=phase, x=x+24, y=y-45)
            report["mcpEdit"] = other.call("read", space=s, id=1)
            assert report["mcpEdit"]["revision"] == 3
            latest(m, s, "proof-1", 1, 1.5, 3, (0.56,0.35))
            m.call("undo", space=s)
            assert m.call("read", space=s, id=1)["value"] == report["initial"]["value"]
            latest(m, s, "proof-1", 1, 1.5, 4, (0.5,0.5))
            m.call("frame.watch", space=s, enabled=False)
    result = window(tmp, start + f"targets:{path};live:5", "first", check)
    assert result["revision"] == 4


def edit(tmp, report):
    def drag(key):
        (x, y), (x1, y1) = [report["points"][key][k] for k in ["down","up"]]
        return f"down:{x},{y};move:{x1},{y1};"

    script = (start + f"targets:{tmp}/ready;live:1.4;" +
              drag(pair[0]) + f"targets:{tmp}/draft;live:0.6;key:escape;up;live:0.2;" +
              drag(pair[1]) + f"up;live:0.2;targets:{tmp}/done;live:1.0;" +
              f"id:orbit.undo;live:0.2;targets:{tmp}/undo;live:0.7;" +
              f"id:orbit.redo;live:0.2;id:orbit.ruler;targets:{tmp}/ruler;" +
              f"id:orbit.transport;targets:{tmp}/transport;id:orbit.side;id:transport/seek;type:2.75;key:enter;live:0.3;targets:{tmp}/side;live:1.4")
    def check():
        items = targets(tmp / "ready")
        with Client(host, mode="attach") as m:
            s = attach(m)
            frames = latest(m, s, "proof-1", 1, 1.5, 4, (0.5,0.5))
            for key in pair:
                assert map_point(items[key], frames[key], 0, 0) == report["points"][key]["down"]
                assert map_point(items[key], frames[key], 0.05, -0.10) == report["points"][key]["up"]
            targets(tmp / "draft")
            scope = dict(space=s, observer="orbit", viewId="proof-1")
            assert m.call("view.attach", **scope)["busy"] == "gesture"
            draft = observe(m, scope, (400,300))
            assert draft["preview"] and not draft["pointer"]
            report["preview"] = planet(draft)
            assert abs(planet(draft)[1] / draft["sourceHeight"] - 0.4) < 0.005
            assert m.call("read", space=s, id=1)["revision"] == 4
            targets(tmp / "done")
            edit = m.call("read", space=s, id=1)
            assert edit["revision"] == 5, edit
            x, y = edit["value"]["x"], edit["value"]["y"]
            assert abs(x - 0.55) < 0.005 and abs(y - 0.4) < 0.005
            report["guiEdit"] = edit
            latest(m, s, "proof-1", 1, 1.5, 5, (x,y))
            targets(tmp / "undo")
            undo = m.call("read", space=s, id=1)
            assert undo["revision"] == 6 and undo["value"] == report["initial"]["value"]
            report["guiUndo"] = undo
            moved = targets(tmp / "side")
            frames = latest(m, s, "proof-1", 1, 1.5, 7, (x,y))
            assert m.call("read", space=s, id=1)["value"] == edit["value"]
            for key in pair:
                frames[key]["window"] = map_point(moved[key], frames[key], 0, 0)
            report["reordered"] = frames
            v, = m.call("view.list", space=s, viewId="stage")["views"]
            assert v["position"]["t"] == 2.75, v
            report["stageAfterSeek"] = v
            m.call("frame.watch", space=s, enabled=False)
            steps = {}
            for key in ["ready", "ruler", "transport", "side"]:
                visible = targets(tmp / key)
                steps[key] = {k:visible[k]["rect"] for k in
                              ["transport/ruler", "transport/play", "image/stage", *pair]}
            def vertical(k):
                return [name for name, rect in sorted(steps[k].items(), key=lambda item:item[1]["y"])
                        if name not in pair]
            assert vertical("ready") == ["image/stage","transport/ruler","transport/play"]
            assert vertical("ruler") == ["transport/ruler","image/stage","transport/play"]
            assert vertical("transport") == ["transport/play","transport/ruler","image/stage"]
            assert steps["ready"]["image/stage"]["x"] < steps["ready"][pair[0]]["x"]
            assert steps["side"]["image/stage"]["x"] > steps["side"][pair[1]]["x"]
            report["layouts"] = steps
    result = window(tmp, script, "reordered", check, dark=True)
    assert result["revision"] == 7 and result["route"] == "e111"


def reopen(tmp, report):
    script = (start + f"id:orbit.browse;id:composition/2;id:orbit.place;live:0.2;targets:{tmp}/two;live:1.2;"
              f"id:orbit.browse;id:composition/1;id:orbit.place;resize:670x740;live:0.3;"
              f"targets:{tmp}/narrow;live:1.3;snap:{tmp}/narrow.png;"
              f"id:orbit.form;live:0.2;targets:{tmp}/form")
    def check():
        targets(tmp / "two")
        with Client(host, mode="attach") as m:
            s = attach(m)
            latest(m, s, "proof-2", 2, 1.5, 7, (0.32,0.5))
            assert m.call("view.list", space=s, viewId="proof-1")["views"][0]["connections"] == 0
            items = targets(tmp / "narrow")
            edit = report["guiEdit"]["value"]
            frames = latest(m, s, "proof-1", 1, 1.5, 7, (edit["x"], edit["y"]))
            assert m.call("view.list", space=s, viewId="proof-2")["views"][0]["connections"] == 0
            assert m.call("view.list", space=s, viewId="proof-1")["views"][0]["connections"] == 2
            for key in pair:
                assert items[key]["pixels"]["y"] > items["image/stage"]["pixels"]["y"]
                frames[key]["window"] = map_point(items[key], frames[key], 0, 0)
            report["narrow"] = frames
            m.call("frame.watch", space=s, enabled=False)
            status = m.call("env.status", space=s)
            assert status["savedRevision"] == 7 and not status["pending"]
            report["reopened"] = m.call("read", space=s, id=1)
            assert report["reopened"]["value"] == edit
    result = window(tmp, script, "form", check)
    form = targets(tmp / "form")
    assert all(form["field/" + field]["available"] for field in ("x","y","size","period"))
    report["properties"] = result["properties"]
    assert result["services"]["schema"]["calls"] and result["revision"] == 7
    assert result["properties"]["overflowX"] == 0 and result["properties"]["overflowY"] == 0


def projection(m, space):
    result = m.call("observe", space=space, id=1, request=dict(width=480,height=270,t=1.5),
                    delivery=dict(encoding="rgba"))
    rgba = base64.b64decode(result["rgba"])
    assert len(rgba) == 480 * 270 * 4
    return hashlib.sha256(rgba).hexdigest()


def detach(tmp, report):
    with Client(host, mode="isolated") as m:
        s = m.call("open", environment="ORBIT")["space"]
        image = projection(m, s)
        m.call("env.export", space=s, path=str(tmp / "with"))
        m.call("close", space=s)
        m.call("uninstall", plugin="orbit.desk")
    os.environ.pop("CUTRANS_PROVIDERS")
    with Client(host, mode="isolated") as m:
        assert all(row["name"] != "orbit.desk" for row in m.call("service.list")["providers"])
        s = m.call("open", environment="ORBIT")["space"]
        assert projection(m, s) == image
        m.call("env.export", space=s, path=str(tmp / "without"))
        for name in ["environment.json", "Compositions/1.cut", "Compositions/2.cut"]:
            assert digest(tmp / "with" / name) == digest(tmp / "without" / name)
        plugins = json.loads((tmp/"without/environment.json").read_bytes())["plugins"]
        assert list(plugins) == ["orbit.ident"]
        report["withoutDesk"] = dict(projectionSHA256=image, plugins=plugins)


with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as root:
    tmp = Path(root).resolve()
    report = dict(host=digest(host), desktop=digest(desktop), sdk=digest(bundle / "Cutrans-SDK-0.49.zip"))
    install(tmp, report)
    probe(tmp, report)
    edit(tmp, report)
    reopen(tmp, report)
    detach(tmp, report)
    report["screenshots"] = {}
    report["sourceSHA256"] = {
        str(p.relative_to(src)):digest(p)
        for p in [src / "verify.py", *sorted(src.glob("orbit.*/plugin.*"))]
    }
    for name in ("first.png", "reordered.png", "narrow.png", "form.png"):
        image = tmp / name
        width, height = struct.unpack(">II", image.read_bytes()[16:24])
        assert width > 0 and height > 0
        report["screenshots"][name] = dict(width=width, height=height, sha256=digest(image))
        shutil.copyfile(image, proof / name)
    (proof/"report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(proof / "report.json")
