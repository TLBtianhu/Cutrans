"""Exercise the released SDK and signed desktop in a disposable user profile."""
import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
DIST = Path(os.environ.get("ISLET_DIST", "out/releases/Cutrans 0.49 · 构建 116")).resolve()
SDK = DIST / "SDK"
BIN = DIST / "Cutrans 0.49.app/Contents/MacOS"
DESKTOP = BIN / "cutrans"
HOST = BIN / "cutrans-headless"
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"]).resolve()
ENV = "潮汐群岛"
PAGES = dict(port="群岛/泊位", measure="群岛/测绘", pair="潮汐@双时刻", log="手记.cut",
             cargo="船舱+交接", helm="绕礁/操舵", screen="远眺#放映")
COMPARE = "绕礁/操舵+校对"
sys.path.insert(0, str(SDK))
from client import Client, install_services


def digest(file):
    return hashlib.sha256(file.read_bytes()).hexdigest()


def picture(c, space, target, **opts):
    result = c.call("observe", space=space, id=target, request=dict(width=320, height=200, t=2),
                    delivery=dict(encoding="rgba"), **opts)
    pixels = base64.b64decode(result["rgba"])
    assert len(pixels) == 320 * 200 * 4
    return hashlib.sha256(pixels).hexdigest()


def read(c, space, target):
    r = c.call("read", space=space, id=target)
    return dict(revision=r["revision"], values=r["value"], rgba=picture(c, space, target))


def observe_editor(c, space, target, baseline):
    views = [dict(observer=user, viewId="map") for user in ("pilot", "inspector")]
    editor = "islet.chart/rudder"
    for view, guides in zip(views, (True, False)):
        c.call("view", space=space, id=target, **view, editor=editor, settings=dict(guides=guides))
    guides, hidden = [picture(c, space, target, editor=editor, **view) for view in views]
    assert guides != hidden and baseline["rgba"] not in (guides, hidden)
    rendering = c.call("observe", space=space, id=target, **views[0], editor=editor,
                       request=dict(width=320, height=200, t=2), delivery=dict(encoding="none"))
    stroke = dict(space=space, **views[0], observation=rendering["observation"])
    c.call("pointer", **stroke, phase="down", x=112, y=30)
    c.call("pointer", **stroke, phase="drag", x=224, y=150)
    draft = picture(c, space, target, **views[0], preview=True)
    assert draft != baseline["rgba"] == picture(c, space, target, **views[1], preview=True)
    assert c.call("pointer", **stroke, phase="cancel")["cancelled"]
    assert read(c, space, target) == baseline
    return dict(guides=guides, hidden=hidden, draft=draft, cancelledRevision=baseline["revision"])


def prepare(tmp, home, report):
    packages = []
    for stem in ("chart", "desk"):
        cti = tmp / f"islet.{stem}.cti"
        deps = ["--lib", HERE / "chart"] if stem == "desk" else []
        subprocess.run([sys.executable, "-B", SDK / "pack.py", HERE / stem, cti, *deps],
                       cwd=tmp, check=True, timeout=300)
        packages.append(cti)
    report["packages"] = {p.name: digest(p) for p in packages}
    report["services"] = install_services(HOST, home, DIST / "Plugins", services=["mcp", "schema", "canvas"])
    with Client(HOST, home=home, mode="isolated") as c:
        for p in packages:
            assert c.call("install", path=str(p))["name"] == p.stem
        c.call("env.create", environment=ENV)
        s = c.call("open", environment=ENV)["space"]
        i = c.call("create", space=s, plugin="islet.chart", title="西港至东岛")["id"]
        report["other"] = c.call("create", space=s, plugin="islet.chart", title="北线",
                                  values=dict(east=.83, south=.82))["id"]
        before = read(c, s, i)
        assert c.call("env.flush", space=s)["savedRevision"] == before["revision"]
        report["before"] = before
        report["observations"] = observe_editor(c, s, i, before)
        for route in PAGES.values():
            inp = dict(width=1200, height=720, id=i, route=route, event="", dark=False)
            out = c.call("service.call", name="islet.desk", service="gui", input=inp)["value"]
            assert out["route"] == route
        assert [p["name"] for p in c.call("service.list", service="gui")["services"]] == ["islet.desk"]
    return i


def desk(tmp, name, steps, *, dark=False, attach=None):
    png = tmp / f"{name}.png"
    program = [DESKTOP, "--studio", "--silent", "--environment", ENV, f"--nanoui-snapshot={png}",
               "--nanoui-script=" + ";".join(steps)]
    if dark:
        program.append("--nanoui-dark")
    failure = None
    with subprocess.Popen(program, cwd=tmp, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          encoding="utf-8") as proc:
        try:
            if attach:
                attach(proc)
        except Exception as error:
            failure = error
        try:
            stdout, stderr = proc.communicate(timeout=60)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            raise
    if proc.returncode or failure:
        print(stdout[-3000:], stderr[-3000:], flush=True)
        if failure:
            raise failure
        raise RuntimeError(f"desktop exited with {proc.returncode}")
    final = json.loads(stdout.splitlines()[-1])
    print(name, {k: final.get(k) for k in ("id", "route", "revision", "layoutIssue")}, flush=True)
    assert not final.get("layoutIssue"), final
    return final


def targets(file):
    obj = json.loads(file.read_text())
    rows = obj["targets"] if isinstance(obj, dict) else obj
    return {r["id"]: r for r in rows}


def snap(tmp, name):
    return [f"targets:{tmp}/{name}.json", f"snap:{tmp}/{name}.png"]


def visit(tmp, i, report):
    steps = ["resize:1220x780", f"id:composition/{i}"]
    for key in PAGES:
        steps.extend([f"id:islet/{key}", "live:0.22", *snap(tmp, key)])
    steps += ["id:islet/return", "id:islet/toggle", "live:0.28", *snap(tmp, "wide"),
              "resize:680x820", "live:0.32", *snap(tmp, "narrow")]
    result = desk(tmp, "tour", steps)
    assert result["route"] == COMPARE and result["revision"] == report["before"]["revision"], result
    rows = []
    for key, path in PAGES.items():
        buttons = targets(tmp / f"{key}.json")
        active = buttons[f"islet/{key}"]
        assert active["selected"] and active["available"], active
        assert all(buttons[f"islet/{k}"]["available"] for k in PAGES)
        rows.append(dict(route=path, key=active["id"], label=active["label"]))
    report["pages"] = rows
    report["event"] = dict(name="翻转校对", route=result["route"], revision=result["revision"])
    geometry = {}
    for mode in ("wide", "narrow"):
        controls = targets(tmp / f"{mode}.json")
        left, right = [controls["image/" + key] for key in ("rudder", "clean")]
        a, b = left["pixels"], right["pixels"]
        assert a["w"] > 0 and b["h"] > 0
        if mode == "wide":
            assert a["x"] + a["w"] <= b["x"]
        else:
            assert a["y"] + a["h"] <= b["y"]
        geometry[mode] = dict(edit=a, proof=b, deviceScale=left["deviceScale"])
    report["geometry"] = geometry
    return targets(tmp / "narrow.json")["image/rudder"]


def point(control, x, y):
    rect, scale = control["pixels"], control["deviceScale"]
    px, py = rect["x"] + x * rect["w"], rect["y"] + y * rect["h"]

    def contains(area):
        return area["x"] <= px < area["x"] + area["w"] and area["y"] <= py < area["y"] + area["h"]

    assert contains(control["visiblePixels"]) and not any(map(contains, control["occludedPixels"]))
    return f"{px / scale:.3f},{py / scale:.3f}"


def exercise(tmp, home, i, control, report):
    before = report["before"]
    a, b = point(control, .38, .15), point(control, .69, .77)
    steps = ["resize:680x820", f"id:composition/{i}", "id:islet/helm", "id:islet/toggle",
             "live:0.42", f"targets:{tmp}/ready.json", f"down:{a}", f"move:{b}", "key:escape",
             "live:0.22", f"targets:{tmp}/cancelled.json", "live:3",
             f"down:{a}", f"move:{b}", "up", "live:0.30", *snap(tmp, "edited"),
             "live:1", "id:islet/undo", "live:0.30", *snap(tmp, "undone"), "live:1",
             "id:islet/redo", "live:0.30", *snap(tmp, "redone"), "live:1",
             "id:islet/screen", "id:islet/return", "live:0.3"]

    def check(proc):
        def wait(name):
            deadline = time.monotonic() + 25
            while not (tmp / f"{name}.json").exists():
                if proc.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError("未收到桌面标记 " + name)
                time.sleep(.015)
        wait("cancelled")
        assert targets(tmp / "ready.json")["image/rudder"]["pixels"] == control["pixels"]
        with Client(HOST, home=home, mode="attach") as c:
            s, = [row["space"] for row in c.call("env.list")["spaces"] if row["environment"] == ENV]
            registered = c.call("view.list", space=s, observer="islet")["views"]
            assert {f"rudder-{i}", f"clean-{i}"} <= {v["viewId"] for v in registered if v["id"] == i}
            report["attached"] = [dict(viewId=r["viewId"], id=r["id"], t=r["position"]["t"]) for r in registered]
            for phase in ("cancelled", "edited", "undone", "redone"):
                wait(phase)
                report[phase] = read(c, s, i)
                print(phase, report[phase], flush=True)
            report["saved"] = c.call("env.flush", space=s)["savedRevision"]

    result = desk(tmp, "returned", steps, dark=True, attach=check)
    assert result["route"] == PAGES["helm"], result
    report["return"] = result["route"]
    assert report["cancelled"] == before
    assert report["saved"] == result["revision"] == before["revision"] + 3
    edited, undone, redone = (report[k] for k in ("edited", "undone", "redone"))
    for delta, phase in enumerate((edited, undone, redone), 1):
        assert phase["revision"] == before["revision"] + delta
    assert abs(edited["values"]["east"]-.69) < .01 and abs(edited["values"]["south"]-.77) < .01
    assert edited["rgba"] != before["rgba"]
    for key in ("values", "rgba"):
        assert undone[key] == before[key]
        assert redone[key] == edited[key]


def reopen(tmp, home, i, report):
    with Client(HOST, home=home, mode="isolated") as c:
        s = c.call("open", environment=ENV)["space"]
        assert read(c, s, i) == report["redone"]
        assert read(c, s, report["other"])["values"]["east"] == .83
        c.call("env.export", space=s, path=str(tmp / "export"))
        manifest = json.loads((tmp / "export/environment.json").read_text())
        report["exportedPlugins"] = list(manifest["plugins"])
        assert report["exportedPlugins"] == ["islet.chart"]
    result = desk(tmp, "reopened", ["resize:1220x780", f"id:composition/{i}", "id:islet/helm",
                                     "id:islet/toggle", "live:0.5"])
    assert result["route"] == COMPARE and result["revision"] == report["saved"]
    report["reopen"] = dict(revision=result["revision"], route=result["route"])


def verify(tmp):
    home = tmp / "user"
    os.environ.update(CUTRANS_HOME=str(home), CUTRANS_PROVIDERS='{"gui":"islet.desk"}',
                      CUTRANS_SCRATCH_DIR=str(tmp), TMPDIR=str(tmp),
                      ZIG_GLOBAL_CACHE_DIR=str(tmp / "zig-global"), ZIG_LOCAL_CACHE_DIR=str(tmp / "zig-local"))
    report = dict(desktop=digest(DESKTOP), host=digest(HOST),
                  sdk=digest(DIST / "Cutrans-SDK-0.49.zip"), scenarios=[2])
    i = prepare(tmp, home, report)
    control = visit(tmp, i, report)
    exercise(tmp, home, i, control, report)
    reopen(tmp, home, i, report)
    report["screenshots"] = {}
    for name in [*PAGES, "wide", "narrow", "edited", "undone", "redone", "returned", "reopened"]:
        source = tmp / f"{name}.png"
        assert source.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
        report["screenshots"][source.name] = digest(source)
        source.replace(PROOF / source.name)
    report["ok"] = True
    (PROOF / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print("PASS", PROOF, flush=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as work:
        verify(Path(work).resolve())
