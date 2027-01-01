"""Build the two author packages and verify with the matching signed desktop."""
import base64
from contextlib import contextmanager
from hashlib import sha256
import json
from math import isclose
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
SDK = Path(sys.argv[1]).resolve()
HOST = SDK.parent / "Cutrans 0.46.app/Contents/MacOS/cutrans"
sys.path.insert(0, str(SDK))
from client import Client, install_services
from geometry import pixels, stage_bounds, marker_matches, embedded_bounds
from isolated import independent, marker, check_move, model_position, replay

EDITOR = "ink.route/course"
POLICY = "ink.margin"
ENV = "海图"
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"]) / SDK.parent.name
PROOF.mkdir(exist_ok=True)


def install(tmp):
    os.environ.update(CUTRANS_HOME=str(tmp / "home"), CUTRANS_PROVIDERS="{}", TMPDIR=str(tmp))
    for package in (POLICY, "ink.route"):
        subprocess.run([sys.executable, "-B", SDK / "pack.py", HERE / package,
                        tmp / (package + ".cti")], check=True, cwd=tmp, timeout=180)
    install_services(HOST, tmp / "home", SDK.parent / "Plugins",
                     services=["gui", "mcp", "encode.png"])
    os.environ["CUTRANS_PROVIDERS"] = json.dumps({"canvas": POLICY})
    with Client(HOST, mode="isolated") as c:
        for package in (POLICY, "ink.route"):
            c.call("install", path=str(tmp / (package + ".cti")))
        policy = []
        for w, h, a in [(1024, 480, 16/9), (350, 600, 9/16), (416, 416, 1), (90, 51, 4/3)]:
            data = dict(width=w, height=h, aspect=a)
            rect = c.call("service.call", service="canvas", input=data)["value"]
            width = min(w * .76, h * .80 * a)
            for k, v in dict(x=.95*w-width, y=.08*h, width=width, height=width/a).items():
                assert isclose(rect[k], v), (k, rect, v)
            policy.append(dict(container=data, rect=rect))
        c.call("env.create", environment=ENV)
        s = c.call("open", environment=ENV)["space"]
        i = c.call("create", space=s, plugin="ink.route")["id"]
        flush(c, s)
        return i, policy


def flush(c, s):
    saved = c.call("env.flush", space=s)
    assert saved["revision"] == saved["savedRevision"] and not saved["pending"] and not saved["error"]
    return saved["revision"]


@contextmanager
def studio(tmp, size, script, dark=False):
    cmd = [HOST, "--studio", "--silent", "--environment", ENV,
           f"--nanoui-snapshot={tmp / 'final.png'}",
           f"--nanoui-script=resize:{size};" + ";".join(script)]
    if dark:
        cmd.append("--nanoui-dark")
    with subprocess.Popen(cmd, cwd=tmp, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True) as p:
        try:
            yield p
            output, errors = p.communicate(timeout=20)
            assert p.returncode == 0, (output, errors)
            result = json.loads(output)
            assert not result["message"], result
        finally:
            if p.poll() is None:
                p.kill()
                p.communicate()


def ready(proc, file):
    until = time.monotonic() + 15
    while time.monotonic() < until:
        if proc.poll() is not None:
            raise AssertionError(proc.communicate())
        if file.exists() and file.stat().st_size:
            return json.loads(file.read_text())
        time.sleep(.015)
    raise TimeoutError(file)


def mounted_targets(tmp, size, base, dark):
    file = tmp / "geometry.json"
    with studio(tmp, size, base + [f"targets:{file}"], dark):
        pass
    rows = pixels(tmp / "final.png")
    k = len(rows[0]) / 4 / int(size.split("x")[0])
    return json.loads(file.read_text()), rows, k


def reported(targets, name):
    """A surface reports the container and actual image separately."""
    def one(identifier):
        matches = [t for t in targets if t["id"] == identifier]
        assert len(matches) == 1, (identifier, [t["id"] for t in targets])
        return matches[0]


    image, outer = one(name), one("bounds/" + name)
    assert not outer["available"], outer
    assert image["role"] == "image", image
    parent, content = outer["rect"], image["rect"]
    for axis, extent in [("x", "w"), ("y", "h")]:
        assert content[extent] > 0 and content[axis] >= parent[axis]
        assert content[axis]+content[extent] <= parent[axis]+parent[extent]+1e-5
    return parent, content


def pixel_rect(rect, k):
    return dict(x=rect["x"]*k, y=rect["y"]*k, width=rect["w"]*k, height=rect["h"]*k)


def same_rect(a, b):
    return all(abs(a[key]-b[key]) <= 1 for key in ("x", "y", "width", "height"))


def checked_pointer(outer, image, shown, predicted, k, x, y):
    announced = pixel_rect(image, k)
    assert same_rect(announced, shown), (outer, announced, shown)
    assert same_rect(announced, predicted), (outer, announced, predicted)
    # Use the published control for the actual up gesture. No screenshot offsets.
    return [round(image["x"]+x/k), round(image["y"]+y/k)]


def stage_frame(c, key, i, request, dark):
    s = key["space"]
    c.call("frame.watch", space=s, enabled=True)
    try:
        frames = []
        for _ in range(40):
            frames = [f for f in c.call("frame.list", space=s)["frames"] if f["desktop"] and
                      f["observer"] == key["observer"] and f["editor"] == EDITOR]
            if frames:
                break
            time.sleep(.015)
        assert frames
        source = frames[-1]
        desk = c.call("frame.get", space=s, frame=source["frame"], delivery={"encoding": "rgba"})
        assert abs(desk["sourceWidth"] - request["width"]) <= 1
        assert abs(desk["sourceHeight"] - request["height"]) <= 1
        request = dict(request, width=desk["sourceWidth"], height=desk["sourceHeight"])
        refreshed = c.call("observe", **key, id=i, editor=EDITOR, request=request,
                           appearance="dark" if dark else "light", delivery={"encoding": "rgba"})
        digests = [sha256(base64.b64decode(f["rgba"])).hexdigest() for f in (desk, refreshed)]
        assert digests[0] == digests[1]
        return dict(request=request, desktop=digests[0], mcp=digests[1])
    finally:
        c.call("frame.watch", space=s, enabled=False)


def drag_script(point, dx, dy):
    x, y = point
    return [f"down:{x},{y}", f"move:{x+dx},{y+dy}"]


def stage(tmp, i, size, dark, detail):
    stem = "stage-" + size
    base = [f"id:composition/{i}", "live:0.12"]
    if detail:
        base += ["id:view/field/detail", "live:0.12"]
    targets, rows, k = mounted_targets(tmp, size, base, dark)
    outer, image = reported(targets, "image/stage")
    container, shown = stage_bounds(rows)
    assert same_rect(pixel_rect(outer, k), container), (outer, container)
    w, h = container["width"]/k, container["height"]/k
    req = dict(width=shown["width"], height=shown["height"], scale=k)
    args = dict(width=w, height=h, aspect=w/h)
    with Client(HOST, mode="isolated") as c:
        s = c.call("open", environment=ENV)["space"]
        baseline = c.call("observe", space=s, id=i)["value"]
        rev = flush(c, s)
        expected = c.call("service.call", service="canvas", input=args)["value"]
    predicted = dict(width=expected["width"]*k, height=expected["height"]*k,
                     x=container["x"] + k*expected["x"], y=container["y"] + k*expected["y"])
    print("rects", size, k, container, shown, predicted)
    x, y = model_position(marker(baseline, "buoy"), req, detail)
    def window(rect):
        return [round((rect["x"]+x)/k), round((rect["y"]+y)/k)]
    displayed, specified = window(shown), window(predicted)
    commit = checked_pointer(outer, image, shown, predicted, k, x, y)
    center = (shown["x"]+x, shown["y"]+y)
    assert marker_matches(rows, center, dark)
    print("displayed & policy points", displayed, specified)
    dx, dy = 15, 9
    middle = tmp / "after-escape.json"
    end = tmp / "after-up.json"
    for file in (middle, end):
        file.unlink(missing_ok=True)
    script = base + [f"snap:{PROOF / (stem+'-before.png')}"]
    for name, point in [("policy", specified), ("shown", displayed)]:
        script += drag_script(point, dx, dy)
        script += ["live:0.08", f"snap:{tmp / (name+'.png')}", "key:escape", "up", "live:0.08"]
    script += [f"targets:{middle}", "live:0.75"]
    script += drag_script(commit, dx, dy)
    script += ["up", "live:0.15", f"targets:{end}", "live:1.6"]
    with studio(tmp, size, script, dark) as proc:
        ready(proc, middle)
        with Client(HOST, mode="attach") as c:
            s = c.call("env.list")["spaces"][0]["space"]
            entry = next(v for v in c.call("view.list", space=s)["views"] if v["id"] == i)
            key = dict(space=s, observer=entry["observer"], viewId=entry["viewId"])
            c.call("view.attach", **key)
            initial_state = c.call("state", **key)["view"]
            assert initial_state["settings"] == dict(mark="", detail=detail)
            assert initial_state["editor"] == EDITOR
            assert rev == flush(c,s) and baseline == c.call("observe", space=s, id=i)["value"]
            ready(proc, end)
            state = c.call("state", **key)["view"]
            route = c.call("observe", space=s, id=i)["value"]
            record = c.call("view.attach", **key)
            assert state["settings"] == dict(mark="buoy", detail=detail)
            assert state["editor"] == EDITOR
            assert entry["states"] == record["states"]
            assert flush(c, s) == rev+1
            check_move(baseline, route, "buoy", (k*dx, k*dy), req, detail, tol=.25)
            digest = stage_frame(c, key, i, req, dark)
    hit = {}
    moved_center = (center[0]+k*dx, center[1]+k*dy)
    for name in ("policy", "shown"):
        png = tmp / (name + ".png")
        hit[name] = marker_matches(pixels(png), moved_center, dark, selected=True)
        (PROOF / (stem+"-"+name+".png")).write_bytes(png.read_bytes())
    assert hit["policy"], hit
    assert marker_matches(pixels(tmp / "final.png"), moved_center, dark, selected=True)
    (PROOF / (stem+"-after.png")).write_bytes((tmp / "final.png").read_bytes())
    with Client(HOST, mode="isolated") as c:
        s = c.call("open", environment=ENV)["space"]
        assert c.call("observe", space=s, id=i)["value"] == route
        c.call("view", space=s, id=i, editor=EDITOR)
        assert c.call("state", space=s)["view"]["settings"] == dict(mark="", detail=False)
        control = replay(c, EDITOR, baseline, route, "buoy", digest["request"], detail, dx, dy)
    return dict(size=size, scale=k, mcpReplay=control, request=req, container=container, shown=shown, expected=predicted,
                containerPoints=outer, imagePoints=image, commitPoint=commit,
                displayedPoint=displayed, policyPoint=specified, hit=hit, rgba=digest,
                sameRect=same_rect(predicted, shown),
                deltaPoints=[dx, dy], before=marker(baseline, "buoy"), after=marker(route, "buoy"),
                states=record["states"], selectionInForm=record["focus"],
                settingsAfterCancel=initial_state["settings"], settingsAfterUp=state["settings"],
                revisions=[rev, rev+1], reopened=True)


def local(tmp, i, size, dark):
    base = [f"id:composition/{i}", "id:tab/inspector", "live:0.15"]
    targets, rows, k = mounted_targets(tmp, size, base, dark)
    name = f"surface/{i}/{i}/{EDITOR}/root.0"
    rect, image = reported(targets, name)
    assert any(t["id"] == name and t["available"] for t in targets)
    print("local target", rect)
    shown = embedded_bounds(rows, rect, k, dark)
    req = dict(width=shown["width"], height=shown["height"], scale=k)
    args = dict(width=rect["w"], height=rect["h"], aspect=rect["w"]/rect["h"])
    with Client(HOST, mode="isolated") as c:
        s = c.call("open", environment=ENV)["space"]
        baseline = c.call("observe", space=s, id=i)["value"]
        rev = flush(c, s)
        expected = c.call("service.call", service="canvas", input=args)["value"]
    predicted = dict(width=expected["width"]*k, height=expected["height"]*k,
                     x=(rect["x"] + expected["x"])*k, y=(rect["y"] + expected["y"])*k)
    print("embedded", shown, predicted)
    x, y = model_position(marker(baseline, "cape"), req)
    center = (shown["x"]+x, shown["y"]+y)
    assert marker_matches(rows, center, dark)
    displayed = [round(q/k) for q in center]
    pt = [round((predicted["x"]+x)/k), round((predicted["y"]+y)/k)]
    commit = checked_pointer(rect, image, shown, predicted, k, x, y)
    print("local picks", displayed, pt, commit)
    dx, dy = -12, 9
    target_file = tmp / "cancelled-local.json"
    target_file.unlink(missing_ok=True)
    script = base + drag_script(displayed, dx, dy)
    script += ["live:0.10", f"snap:{tmp/'local-shown.png'}", "key:escape", "up", "live:0.10"]
    script += drag_script(pt, dx, dy)
    script += ["live:0.10", f"snap:{tmp/'local-drag.png'}", "key:escape", "up", "live:0.10",
               f"snap:{tmp/'local-cancel.png'}", f"targets:{target_file}", "live:0.75"]
    script += drag_script(commit, dx, dy)
    script += ["up", "live:0.15"]
    with studio(tmp, size, script, dark) as proc:
        ready(proc, target_file)
        with Client(HOST, mode="attach") as c:
            s = c.call("env.list")["spaces"][0]["space"]
            assert flush(c, s) == rev and c.call("observe", space=s, id=i)["value"] == baseline
    end = tmp / "final.png"
    (PROOF / ("embedded-" + size + ".png")).write_bytes(end.read_bytes())
    with Client(HOST, mode="isolated") as c:
        s = c.call("open", environment=ENV)["space"]
        route = c.call("observe", space=s, id=i)["value"]
        print("cape", marker(route, "cape"))
        check_move(baseline, route, "cape", (k*dx, k*dy), req, tol=.25)
        assert flush(c, s) == rev + 1
        control = replay(c, EDITOR, baseline, route, "cape", req, False, dx, dy)
    moved_center = (center[0] + k*dx, center[1] + k*dy)
    assert marker_matches(pixels(tmp / "local-drag.png"), moved_center, dark, selected=True)
    assert marker_matches(pixels(tmp / "local-cancel.png"), center, dark, selected=False)
    assert marker_matches(pixels(end), moved_center, dark, selected=True)
    hits = dict(shown=marker_matches(pixels(tmp / "local-shown.png"), moved_center, dark, selected=True),
                policy=True)
    return dict(size=size, mcpReplay=control, id=name, rectPoints=rect, request=req, displayedPoint=displayed,
                imagePoints=image, commitPoint=commit, policyPoint=pt, deltaPoints=[dx, dy], shown=shown, expected=predicted, hit=hits,
                sameRect=same_rect(predicted, shown),
                before=marker(baseline, "cape"), after=marker(route, "cape"),
                revisions=[rev, rev+1], reopened=True)


def default_control(tmp, i):
    # Keep the same package, user and window. Change only the provider.
    size = "1080x730"
    base = [f"id:composition/{i}", "id:tab/inspector", "live:0.15"]
    os.environ["CUTRANS_PROVIDERS"] = json.dumps({"canvas":"ct.ui.canvas"})
    try:
        targets, rows, k = mounted_targets(tmp, size, base, False)
        rect, image = reported(targets, f"surface/{i}/{i}/{EDITOR}/root.0")
        shown = embedded_bounds(rows, rect, k, False)
        assert same_rect(pixel_rect(image, k), shown), (image, shown)
        req = dict(width=shown["width"], height=shown["height"], scale=k)
        with Client(HOST, mode="isolated") as c:
            s = c.call("open", environment=ENV)["space"]
            route = c.call("observe", space=s, id=i)["value"]
            rev = flush(c, s)
            args = dict(width=rect["w"], height=rect["h"], aspect=rect["w"]/rect["h"])
            expected = c.call("service.call", service="canvas", input=args)["value"]
        x, y = model_position(marker(route, "pier"), req)
        center = (shown["x"]+x, shown["y"]+y)
        assert marker_matches(rows, center, False)
        pt = [round(q/k) for q in center]
        drag = tmp / "default.png"
        script = base + drag_script(pt, 12, -9)
        script += ["live:0.1", f"snap:{drag}", "key:escape", "up", "live:0.1"]
        with studio(tmp, size, script):
            pass
        moved = (center[0] + 12*k, center[1] - 9*k)
        assert marker_matches(pixels(drag), moved, False, selected=True)
        assert marker_matches(pixels(tmp / "final.png"), center, False)
        with Client(HOST, mode="isolated") as c:
            s = c.call("open", environment=ENV)["space"]
            assert flush(c, s) == rev and c.call("observe", space=s, id=i)["value"] == route
        return dict(provider="ct.ui.canvas", rectPoints=rect, imagePoints=image, size=size, request=req,
                    shown=shown, policyPoints=expected, displayedPoint=pt, hit=True)
    finally:
        os.environ["CUTRANS_PROVIDERS"] = json.dumps({"canvas": POLICY})


def main():
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as td:
        tmp = Path(td).resolve()
        print("proof", PROOF)
        i, policy = install(tmp)
        with Client(HOST, mode="isolated") as c:
            s = c.call("open", environment=ENV)["space"]
            report = dict(build=SDK.parent.name,
                          expectation="aligned",
                          services=policy, mcp=independent(c, s, i, EDITOR))
            flush(c, s)
        report["stages"] = [stage(tmp, i, "1080x730", False, False),
                            stage(tmp, i, "796x650", True, True)]
        report["embedded"] = [local(tmp, i, "1080x730", False), local(tmp, i, "796x650", True)]
        report["default"] = default_control(tmp, i)
        report["aligned"] = all(stage_result["sameRect"] and stage_result["hit"]["shown"]
                                for stage_result in report["stages"] + report["embedded"])
        with Client(HOST, mode="isolated") as c:
            s = c.call("open", environment=ENV)["space"]
            export = c.call("env.export", path=str(tmp / "export"), space=s, includePackages=True)
            assert set(export["packages"]) == {"ink.route"}
            report["packages"] = export["packages"]
        (PROOF / "verify.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
        print("all displayed marks hit", report["aligned"])
        assert report["aligned"], "Displayed stage and picked rectangle differ. See verify.json."


if __name__ == "__main__":
    main()
