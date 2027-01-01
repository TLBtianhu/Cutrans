"""Cross-check native and plugin plot coordinates using actual GUI and MCP events."""
import argparse
import base64
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from desktop.geometry import checked_point
from disk import stamp
from sdk_fixture import copy_sdk

AUTHOR = Path(__file__).resolve().parents[2] / "authors/plot_geometry/demo.geometry"
LABEL = "坐标复核"
EDITOR = "demo.geometry/axis"
IMAGE, RULER = "image/stage", "transport/ruler"


def read_targets(path):
    return {entry["id"]: entry for entry in json.loads(path.read_bytes())}


def wait(proc, until, timeout=8):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        result = until()
        if result:
            return result
        assert proc.poll() is None, proc.returncode
        time.sleep(.015)
    raise TimeoutError(until)


def position(p, fraction):
    if fraction == 0:
        return p["a"]
    if fraction == 1:
        return p["b"]
    if p["mapping"] == "linear":
        return p["a"] + fraction * (p["b"] - p["a"])
    assert p["mapping"] == "log"
    return p["a"] * (p["b"] / p["a"]) ** fraction


def point(control, fraction):
    p, scale = control["plot"], control["deviceScale"]
    x, y = p["x"] + p["w"] * fraction, p["y"] + p["h"] / 2
    assert control["available"]
    return "at:" + checked_point(control, x*scale, y*scale)


def stroke(c, key, shot, u, cancel=False):
    plot = shot["plot"]
    assert shot["pointer"] and not shot["preview"] and shot["observation"] > 0
    event = dict(key, observation=shot["observation"], x=plot["x"] + plot["w"] * u, y=plot["y"] + plot["h"] / 2)
    c.call("pointer", **event, phase="down")
    if cancel:
        c.call("pointer", **event, phase="drag")
        c.call("pointer", **key, observation=shot["observation"], phase="cancel")
    else:
        c.call("pointer", **event, phase="up")


def verify_plot(c, key, ident, mode, interval):
    """One source plot survives crops, point queries and later observations."""
    start, span = interval["value"]["first"], interval["value"]["span"]
    c.call("view.update", **key, states=dict(timeline=interval), position=dict(t=start+span*.375, spare="kept"))
    c.call("view", **key, id=ident, editor=EDITOR, settings=dict(mode=mode))

    def draw(width, height, scale):
        return c.call("observe", **key, id=ident, editor=EDITOR, request=dict(
            width=width, height=height, t=start+span*.375, scale=scale), delivery=dict(encoding="none"))

    shot = draw(1680, 800, 2)
    scope = dict(space=key["space"], frame=shot["frame"])
    plot = shot["plot"]
    assert plot["mapping"] == mode, plot
    assert (plot["x"], plot["y"], plot["w"], plot["h"]) == (210.5, 100, 1364.5, 600), plot
    # Query just outside the plotting area. The geometry belongs to the full frame.
    crop = c.call("frame.get", **scope, delivery=dict(
        crop=dict(x=0, y=0, width=50, height=50), maxWidth=20, encoding="none"))
    assert crop["plot"] == plot
    assert c.call("frame.point", space=key["space"], frame=crop["frame"], x=2, y=2)["plot"] == plot
    same = c.call("frame.targets", **scope, targetQuery=dict(limit=0))
    assert same["plot"] == plot
    assert "plot" not in c.call("observe", space=key["space"], id=ident, request=dict(t=2))
    pos = c.call("view.attach", **key)["position"]
    stroke(c, key, shot, .5, cancel=True)
    assert c.call("view.attach", **key)["position"] == pos
    if mode == "pick":
        assert set(plot) == {"x", "y", "w", "h", "mapping"}
        hit = c.call("frame.point", **scope, x=800, y=400)
        assert [item["key"] for item in hit["targets"]] == ["front"]
        assert c.call("frame.point", **scope, x=12, y=18)["targetCount"] == 0
        stroke(c, key, draw(960, 540, 1.5), .5)
        assert c.call("view.attach", **key)["position"] == dict(pos, picked="front")
    else:
        # Plot-only results do not require a placeholder target list.
        assert "targets" not in shot
        for u in (0, .125, .5, .75, 1):
            stroke(c, key, draw(960, 540, 1.5), u)
            actual = c.call("view.attach", **key)["position"]
            expected = position(plot, u)
            assert actual["spare"] == "kept" and math.isclose(actual["t"], expected, rel_tol=1e-13, abs_tol=1e-11), (u, actual)
            if u in (0, 1):
                assert actual["t"] == expected, (u, actual)
    assert c.call("frame.targets", **scope)["plot"] == plot
    return plot


def displayed(c, key, proc, controls, moment):
    """Compare a real scanline with the cursor in the native ruler's coordinates."""
    space = key["space"]
    frame = wait(proc, lambda: next((f for f in c.call("frame.list", space=space)["frames"]
                 if f["desktop"] and f["surface"] == IMAGE and f["editor"] == EDITOR
                 and f["observer"] == key["observer"] and f["request"]["t"] == moment), None))
    scope = dict(space=space, frame=frame["frame"])
    raw = c.call("frame.targets", **scope)["plot"]
    image = controls[IMAGE]
    area, scale = image["pixels"], image["deviceScale"]
    placed = dict(raw, x=(area["x"] + raw["x"]*area["w"]/frame["width"])/scale,
                  w=raw["w"]*area["w"]/frame["width"]/scale,
                  y=(area["y"] + raw["y"]*area["h"]/frame["height"])/scale,
                  h=raw["h"]*area["h"]/frame["height"]/scale)
    assert placed == image["plot"], (placed, image["plot"])
    ruler = controls[RULER]["plot"]
    for field in ("x", "w", "mapping", "a", "b"):
        assert placed[field] == ruler[field], (placed, ruler)
    row = dict(x=0, y=frame["height"]//2, width=frame["width"], height=1)
    taken = c.call("frame.get", **scope, delivery=dict(encoding="rgba", crop=row))
    assert taken["plot"] == raw
    pixels = base64.b64decode(taken["rgba"])
    columns = [i+.5 for i in range(frame["width"]) if pixels[4*i:4*i+4] == bytes.fromhex("f48a08ff")]
    a, b = ruler["a"], ruler["b"]
    u = ((moment-a)/(b-a) if ruler["mapping"] == "linear" else math.log(moment/a)/math.log(b/a))
    expected = (ruler["x"] + u * ruler["w"]) * scale - area["x"]
    assert columns and abs(sum(columns)/len(columns)-expected) <= 1, (columns, expected)
    return dict(source=raw, image=placed, ruler=ruler, expectedPixel=expected, actualPixel=sum(columns)/len(columns))


def compare_layouts(cmd, work, env, proof):
    """A ruler can precede a narrower monitor, or opt out of shared geometry."""
    steps = ["resize:840x600", "live:0.6", f"targets:{work}/before",
             "id:example.toggle", "live:0.35", f"targets:{work}/free",
             "id:example.toggle", "live:0.35", f"targets:{work}/after",
             "resize:1110x690", "live:0.4", f"targets:{work}/wider"]
    run = subprocess.run([*cmd, "--nanoui-light", "--nanoui-script=" + ";".join(steps),
                          f"--nanoui-snapshot={proof}/ruler-first.png"], cwd=work, check=True, timeout=20,
                         env=dict(env, CUTRANS_PROVIDERS='{"gui":"demo.ruler"}'), stdout=subprocess.PIPE)
    state = json.loads(run.stdout)
    assert not state["layoutIssue"] and not state["message"] and state["revision"] == 1, state
    result = {}
    for name in ("before", "free", "after", "wider"):
        items = read_targets(work / name)
        image = items[IMAGE]["plot"]
        ruler = items[RULER]["plot"]
        assert image["y"] > ruler["y"] and image["w"] < items[RULER]["rect"]["w"]
        assert (image["a"], image["b"]) == (ruler["a"], ruler["b"])
        shared = (image["x"], image["w"]) == (ruler["x"], ruler["w"])
        assert shared == (name != "free"), (name, image, ruler)
        result[name] = dict(ruler=ruler, image=image)
    assert result["before"] == result["after"] != result["wider"]
    return result


def run(base, work, proof):
    sdk = copy_sdk(base / "SDK", work / "SDK")
    sys.path.insert(0, str(sdk))
    from client import Client, install_services
    gui, = base.glob("Cutrans *.app/Contents/MacOS/cutrans")
    host = gui.with_name("cutrans-headless")
    home = work / "home"
    env = dict(os.environ, HOME=str(work), TMPDIR=str(work)+"/", CFFIXED_USER_HOME=str(work),
               CUTRANS_HOME=str(home), CUTRANS_PROVIDERS="{}")
    env.pop("CUTRANS_RUNTIME", None)
    install_services(host, home, base / "Plugins", services=["mcp", "gui"], env=env)
    package = work / "demo.geometry.cti"
    subprocess.run([sys.executable, "-B", sdk / "pack.py", AUTHOR, package, "--lib", sdk / "deps/ct.timeline"],
                   cwd=work, check=True, env=env)

    def client(mode):
        c = Client(host, home=home, mode=mode)
        c.env = env
        return c

    report = dict(gui=hashlib.sha256(gui.read_bytes()).hexdigest(),
                  host=hashlib.sha256(host.read_bytes()).hexdigest(),
                  plugin=hashlib.sha256(package.read_bytes()).hexdigest(), mcp={}, desktop=[])
    ranges = {m: dict(type="ct.timeline/range", value=dict(first=lo, span=span))
              for m, lo, span in (("linear", -.125, 9.125), ("log", 1, 255), ("pick", .014, 10))}
    with client("isolated") as c:
        c.call("install", path=str(package))
        c.call("env.create", environment=LABEL)
        s = c.call("open", environment=LABEL)["space"]
        ident = c.call("create", space=s, plugin=AUTHOR.name, values={})["id"]
        c.call("env.flush", space=s)
        original = stamp(home / "Environments" / LABEL)
        who = dict(space=s, observer="reader", viewId="desk")
        c.call("view.create", **who, id=ident)
        for mode, interval in ranges.items():
            report["mcp"][mode] = verify_plot(c, who, ident, mode, interval)
        assert c.call("read", space=s, id=ident)["revision"] == 1
        c.call("view.save", **who, name="measure")
        c.call("view.flush")

    # The file records the choice of tool and viewport. A new image at a
    # different scale must calculate and publish a new plot, never a saved one.
    path = home / "Views/measure.view"
    doc = json.loads(path.read_bytes())
    assert '"plot"' not in json.dumps(doc)
    entry = doc["entries"][doc["active"]]
    assert entry["editors"][EDITOR]["mode"] == "pick"
    entry["editors"][EDITOR]["mode"] = "log"
    entry["states"]["timeline"] = ranges["log"]
    entry["position"] = dict(t=16)
    path.write_text(json.dumps(doc))
    with client("isolated") as c:
        key = dict(space=c.call("open", environment=LABEL)["space"], observer="reader", viewId="restored")
        c.call("view.open", **key, name="measure")
        shot = c.call("observe", **key, id=ident, editor=EDITOR, request=dict(
            width=1600, height=720, t=16, scale=2), delivery=dict(encoding="none"))
        assert shot["plot"] == dict(x=200.5, y=90, w=1298.5, h=540, mapping="log", a=256, b=1), shot
        report["editedView"] = shot["plot"]

    cmd = [gui, "--studio", "--silent", "--environment", LABEL, "--id", str(ident)]
    for size, mode in (("840x600", "linear"), ("1280x740", "linear"), ("1280x740", "log")):
        name = size + "-" + mode
        tmp = work / name
        tmp.mkdir()
        screen = [f"resize:{size}", "live:0.45"]
        args = [*cmd, "--nanoui-light" if size.startswith("840") else "--nanoui-dark"]
        layout = tmp / "layout"
        subprocess.run([*args, "--nanoui-script=" + ";".join([*screen, f"targets:{layout}"]),
                        f"--nanoui-snapshot={tmp}/layout.png"], cwd=work, env=env, timeout=25,
                       stdout=subprocess.DEVNULL, check=True)
        measured = read_targets(layout)
        # Both axes use the same rectangle at either zoom. Obtain it from the UI itself.
        high_edge = 1 if mode == "linear" else 0
        clicks = [(IMAGE, .125), (RULER, .125), (IMAGE, .5), (RULER, .5),
                  (IMAGE, .75), (RULER, .75), (IMAGE, high_edge), (IMAGE, 1-high_edge),
                  (RULER, 1-high_edge), (RULER, high_edge)]
        script = [*screen, f"targets:{tmp}/ready", "live:2.5", f"targets:{tmp}/bound", "live:1.5"]
        for n, (label, u) in enumerate(clicks):
            script.extend([point(measured[label], u), "live:0.28", f"targets:{tmp}/at{n}", "live:0.25"])
            if n == 5:
                script.append(f"snap:{proof}/{name}.png")
        script.append("live:1.2")
        with subprocess.Popen([*args, "--nanoui-script=" + ";".join(script), f"--nanoui-snapshot={tmp}/final.png"],
                              cwd=work, env=env, stdout=subprocess.PIPE) as proc:
            try:
                wait(proc, (tmp/"ready").exists)
                with client("attach") as c:
                    space = c.call("open", environment=LABEL)["space"]
                    key = dict(space=space, observer="stage-1", viewId="stage")
                    c.call("view.attach", **key)
                    interval = ranges[mode]
                    moment = 4.4375 if mode == "linear" else 16
                    c.call("view.update", **key, states=dict(timeline=interval), position=dict(t=moment, spare="kept"))
                    c.call("view", **key, id=ident, editor=EDITOR, settings=dict(mode=mode))
                    c.call("frame.watch", space=space, enabled=True)
                    wait(proc, (tmp/"bound").exists)
                    controls = read_targets(tmp/"bound")
                    trial = displayed(c, key, proc, controls, moment)
                    trial.update(window=size, mode=mode, clicks=[])
                    assert controls[RULER]["plot"]["mapping"] == mode
                    for n, (label, u) in enumerate(clicks):
                        path = tmp / f"at{n}"
                        wait(proc, path.exists)
                        row = read_targets(path)[RULER]
                        actual = float(row["value"].split()[0])
                        view = c.call("view.attach", **key)
                        expected = position(trial["ruler"], u)
                        assert math.isclose(actual, expected, rel_tol=1e-13, abs_tol=1e-10), (label, u, actual, expected)
                        if u in (0, 1):
                            assert actual == expected, (n, label, u, actual, expected)
                        assert view["position"] == dict(t=actual, spare="kept"), (n, label, u, actual, view)
                        observed_range = view["states"]["timeline"]
                        if n != len(clicks)-1:
                            assert observed_range == interval, (n, observed_range)
                        trial["clicks"].append(dict(control=label, u=u, actual=actual, expected=expected))
                    editor_points = {v["u"]: v["actual"] for v in trial["clicks"] if v["control"] == IMAGE}
                    native_points = {v["u"]: v["actual"] for v in trial["clicks"] if v["control"] == RULER}
                    assert editor_points == native_points, (editor_points, native_points)
                    trial.update(after=observed_range)
                    c.call("frame.watch", space=space, enabled=False)
                output = json.loads(proc.communicate(timeout=10)[0])
                assert not proc.returncode and not output["message"] and not output["layoutIssue"], output
                assert output["time"] == actual and output["revision"] == 1
                assert output["rulerFirst"] == observed_range["value"]["first"]
                assert stamp(home / "Environments" / LABEL) == original
                report["desktop"].append(trial)
                print(name, trial)
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=10)
    desk = work / "demo.ruler.cti"
    subprocess.run([sys.executable, "-B", sdk / "pack.py", AUTHOR.parent / "demo.ruler", desk,
                    "--lib", sdk / "deps/ct.timeline"], check=True, cwd=work, env=env)
    with client("isolated") as c:
        c.call("install", path=str(desk))
    report["layout"] = compare_layouts(cmd, work, env, proof)
    assert stamp(home / "Environments" / LABEL) == original
    report["revision"] = 1
    (proof / "geometry42.json").write_text(json.dumps(report, ensure_ascii=False, indent=2)+"\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", required=True, type=Path)
    proof = Path(os.environ["CUTRANS_PROOF_DIR"]) / "geometry"
    proof.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as folder:
        run(parser.parse_args().release.resolve(), Path(folder), proof)
