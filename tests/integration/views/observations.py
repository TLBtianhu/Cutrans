"""Under dev_task.py run, exercise concurrent named views and per-image editor targets.

Use --release with a signed build or --host --desktop --runtime --services --sdk.
The test compiles one C plugin from a copy of the public SDK in a disposable user profile.
"""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time


NAME = "共享视图实测"
PLUGIN = "test.handles"
EDITOR = PLUGIN + "/main"
READ_ONLY = PLUGIN + "/inspect"
NONE = dict(encoding="none")

PAIR = r"""
#include "Workspace.h"
CTV ct_service(CT *c, CTV input) {
    CTV row = ct_ui(c, "row");
    for (int i = 0; i < 2; ++i) {
        CTV v = ct_add(c, row, ct_ui(c, "surface"));
        ct_ui_text(c, v, "key", i ? "wide" : "tall");
        ct_ui_text(c, v, "observer", "pair");
        ct_ui_text(c, v, "viewId", "together");
        ct_ui_text(c, v, "editor", "test.handles/main");
        ct_ui_number(c, v, "aspect", i ? 2.0 : 0.5);
    }
    CTV result = ct_root(c, row, "pair");
    c->put(c, result, "chrome", c->boolean(c, 0));
    return result;
}
"""


def wait_for(check, timeout=8):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        result = check()
        if result:
            return result
        time.sleep(.01)
    raise TimeoutError(check)


def center(r):
    g, = r["targets"]
    assert (g["key"], g["action"], g["unit"]) == ("/meters/@east/position", "drag", "%")
    return dict(x=g["x"] + g["w"] / 2, y=g["y"] + g["h"] / 2)


def check_coincident(client, space, image):
    """Check paged candidates on the probe's 320×120 drawing from another connection."""
    grip = image["targets"][0]
    rows = [grip, dict(grip, action="focus")]
    rows.extend(dict(grip, key=f"/meters/@row-{i}/position") for i in range(66))
    assert image["targetCount"] == 68 and image["nextTargetOffset"] == 64
    assert image["targets"] == rows[:64]
    # [100,140) × [45,75) is the full handle. Touching its edge is not an intersection.
    for x, y, w, h, count in ((80, 45, 20, 30, 0), (140, 45, 1, 1, 0), (105, 75, 10, 1, 0),
                              (100, 44, 20, 1, 0), (99, 44, 2, 2, 68), (139, 74, 2, 2, 68)):
        reply = client.call("frame.get", space=space, frame=image["frame"], targetQuery=dict(limit=0),
                            delivery=dict(NONE, crop=dict(x=x, y=y, width=w, height=h)))
        assert reply["targetCount"] == count and not reply["targets"] and "nextTargetOffset" not in reply
        client.call("frame.release", space=space, frame=reply["frame"])
    part = client.call("frame.get", space=space, frame=image["frame"],
                       delivery=dict(NONE, crop=dict(x=95, y=40, width=60, height=40), maxWidth=30),
                       targetQuery=dict(key=grip["key"]))
    assert part["targets"] == rows[:2] and part["targetCount"] == 2
    scope = dict(space=space, frame=part["frame"])
    frames = client.call("frame.list", space=space)
    for x, y in ((1, 2), (2, 1), (2, 2), (21, 17), (22, 17), (21, 18)):
        p = client.call("frame.point", **scope, x=x, y=y)
        assert (p["x"], p["y"]) == (96 + x * 2, 41 + y * 2)
        expected = rows if 100 <= p["x"] < 140 and 45 <= p["y"] < 75 else []
        assert p["targetCount"] == len(expected) and p["targets"] == expected[:64]
        if not expected:
            assert "nextTargetOffset" not in p
            continue
        page = client.call("frame.point", **scope, x=x, y=y, targetQuery=dict(offset=p["nextTargetOffset"]))
        assert p["targets"] + page["targets"] == rows
        assert page["targetCount"] == len(rows) and "nextTargetOffset" not in page
        tail = client.call("frame.point", **scope, x=x, y=y,
                           targetQuery=dict(cursor=p["nextTargetCursor"], count=False, fields=["key"]))
        assert tail["targets"] == [dict(key=r["key"]) for r in rows[64:]]
        assert "targetCount" not in tail and "nextTargetCursor" not in tail
    for op, args in (("frame.targets", {}), ("frame.point", dict(x=2, y=2))):
        page = client.call(op, **scope, **args, targetQuery=dict(action="drag", offset=1, limit=3))
        assert page["targetCount"] == 67 and page["nextTargetOffset"] == 4
        assert page["targets"] == rows[2:5]
        cursor = page["nextTargetCursor"]
        page = client.call(op, **scope, **args, targetQuery=dict(action="focus", key=grip["key"]))
        assert page["targetCount"] == 1 and page["targets"] == [rows[1]]
        page = client.call(op, **scope, **args, targetQuery=dict(action="drag", cursor=cursor, limit=4))
        assert page["targetCount"] == 67 and page["nextTargetOffset"] == 8
        assert page["targets"] == rows[5:9]
        # Filtering this delivery must not have changed the stored drawing.
        page = client.call(op, **scope, **args, targetQuery=dict(limit=256))
        assert page["targets"] == rows and "nextTargetOffset" not in page
    assert frames == client.call("frame.list", space=space)
    client.call("frame.release", **scope)
    return dict(coincident=len(rows), firstPage=64, cropChecks=6, pointChecks=6)


def run(paths, work, proof):
    sdk = shutil.copytree(paths.sdk, work / "SDK", ignore=shutil.ignore_patterns("__pycache__"))
    sys.path.insert(0, str(sdk))
    from client import Client, ToolError, install_services

    home = work / "profile"
    env = dict(os.environ, HOME=str(work), TMPDIR=str(work)+"/", CFFIXED_USER_HOME=str(work),
               CUTRANS_HOME=str(home), CT_VIEW_RENDEZVOUS=str(work), CUTRANS_PROVIDERS="{}")
    if paths.runtime:
        env["CUTRANS_RUNTIME"] = str(paths.runtime)

    def connect(mode="attach"):
        c = Client(paths.host, home=home, mode=mode)
        c.env.update(env)
        return c

    install_services(paths.host, home, paths.services, services=["mcp", "gui"], env=env)
    folder = work / PLUGIN
    folder.mkdir()
    schema = dict(type="object", fields={})
    editor = dict(title="滑杆", target=PLUGIN, schema=schema, **{"as": "image"})
    fmt = "test.meter"
    params = dict(type="object", fields=dict(probe=dict(type="integer", default=0)))
    manifest = dict(name=PLUGIN, abi=49, title="滑杆", projection=fmt, formats={fmt: dict(present="value", request=params)},
                    schema=dict(type="object", fields=dict(position=dict(type="number", default=.25, min=0, max=1))),
                    editors=dict(main=dict(editor, primary=True, pointer=True), inspect=editor))
    (folder / "plugin.json").write_text(json.dumps(manifest, ensure_ascii=False))
    shutil.copyfile(Path(__file__).with_name("view_probe.c"), folder / "plugin.c")
    package = work / "probe.cti"
    cmd = [sys.executable, "-B"]
    subprocess.run(cmd + [sdk / "pack.py", folder, package], check=True, env=env, cwd=work, timeout=120)
    pair = work / "test.handles.pair"
    pair.mkdir()
    (pair / "plugin.json").write_text(json.dumps(dict(name=pair.name, title="双画布", abi=49,
                                                       services=["gui"], uses=["canvas"])))
    (pair / "plugin.c").write_text(PAIR)
    pair_package = work / "pair.cti"
    subprocess.run(cmd + [sdk / "pack.py", pair, pair_package], check=True, env=env, cwd=work, timeout=120)
    request = dict(width=320, height=120)
    mock = json.loads(subprocess.check_output(cmd + [sdk / "mock.py", folder, "--draw", "--editor", EDITOR,
                                                      "--request", json.dumps(request)], cwd=work, env=env, timeout=120))
    assert center(mock) == dict(x=120, y=60)
    report = dict(mock=mock["targets"], host=sha256(paths.host.read_bytes()).hexdigest(),
                  desktop=sha256(paths.desktop.read_bytes()).hexdigest(), rejected=[], overlap={})
    with connect("isolated") as owner:
        owner.call("install", path=str(package))
        owner.call("install", path=str(pair_package))
        owner.call("env.create", environment=NAME)
        s = owner.call("open", environment=NAME)["space"]
        i, other = [owner.call("create", space=s, plugin=PLUGIN)["id"] for _ in range(2)]
        owner.call("env.flush", space=s)
        revision = owner.call("state", space=s)["revision"]

    def rejected(code, call, *args, **kwargs):
        try:
            call(*args, **kwargs)
        except ToolError as exc:
            assert exc.payload["err"] == code, exc
            report["rejected"].append(code)
            return exc.payload
        raise AssertionError("expected " + code)

    with subprocess.Popen([paths.host, "serve"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          cwd=work, env=env) as proc:
        proc.stdin.write(b'{"op":"service.list","args":{}}\n')
        proc.stdin.flush()
        assert "services" in json.loads(proc.stdout.readline())
        with connect() as a, connect() as b, ThreadPoolExecutor(2) as pool:
            s = a.call("open", environment=NAME)["space"]
            scope = dict(space=s, observer="team", viewId="shared")
            assert a.call("view.create", **scope, id=i)["ready"]
            assert b.call("view.attach", **scope)["connections"] == 2
            a.call("view", **scope, id=i, editor=EDITOR)

            def draw(c, probe=0, width=320, editor=EDITOR):
                return c.call("observe", **scope, id=i, editor=editor,
                              request=dict(request, width=width, probe=probe), delivery=NONE)

            def status(busy):
                v, = b.call("view.list", **scope)["views"]
                assert v["busy"] == busy and v["ready"] == (busy == ""), v
                return v

            @contextmanager
            def held(number, operation, *args, **kwargs):
                job = pool.submit(operation, *args, **kwargs)
                try:
                    wait_for(lambda: job.done() or (work / f"{number}.entered").exists())
                    assert not job.done(), job.result()
                    yield job
                    assert not job.done(), job.result()
                    report["overlap"][number] = True
                finally:
                    (work / f"{number}.release").touch()

            first = draw(a)
            assert "t" not in first["request"] and first["request"]["probe"] == 0
            assert first["targets"] == report["mock"]
            plain = b.call("observe", **scope, id=i)
            assert not {"targets", "targetCount", "nextTargetOffset"}.intersection(plain)
            part = b.call("frame.get", space=s, frame=first["frame"],
                          delivery=dict(encoding="none", crop=dict(x=295, y=0, width=24, height=32), maxWidth=12))
            point = b.call("frame.point", space=s, frame=part["frame"], x=1, y=1)
            assert part["targets"] == point["targets"] == []
            assert part["targetCount"] == point["targetCount"] == 0
            assert (point["x"], point["y"]) == (298, 3), point
            original = b.call("frame.targets", space=s, frame=first["frame"])
            assert original["targets"] == first["targets"] and original["targetCount"] == 1
            assert not b.call("frame.targets", space=s, frame=part["frame"])["targets"]
            report["targetPaging"] = check_coincident(b, s, draw(a, probe=203))
            assert not draw(b, editor=READ_ONLY)["pointer"]
            report["diagnostics"] = []
            for code, sample, row in (("DuplicateDrawTarget", 201, 1), ("InvalidDrawTarget", 202, 0)):
                detail = rejected(code, draw, a, sample)["message"]
                assert EDITOR in detail and f"targets/{row}" in detail, detail
                report["diagnostics"].append(detail)

            # The slow observer finishes last. Its hit must not displace B's metrics.
            with held(101, draw, a, 101, 200) as slow:
                status("")
                sibling = draw(b, width=480)
                assert center(sibling) == dict(x=180, y=60)
            narrow = slow.result(timeout=5)
            assert center(narrow) == dict(x=75, y=60)
            assert narrow["observation"] != sibling["observation"]
            hit = dict(scope, observation=sibling["observation"])
            rejected("InvalidObservation", a.call, "pointer", **hit, phase="down", **center(sibling))
            b.call("pointer", **hit, phase="down", **center(sibling))
            b.call("pointer", **hit, phase="cancel")

            # Even the first paint of a read-only editor does not lock a target change.
            with held(102, draw, a, 102, 200, READ_ONLY) as stale:
                status("")
                assert b.call("view.update", **scope, id=other)["id"] == other
            rejected("StaleInput", stale.result, timeout=5)
            b.call("view.update", **scope, id=i)
            a.call("view", **scope, id=i, editor=EDITOR)
            r = draw(b)
            hit = dict(scope, observation=r["observation"])
            with held(104, draw, a, 104) as stale:
                b.call("pointer", **hit, phase="down", **center(r))
                status("gesture")
                b.call("pointer", **hit, phase="cancel")
            rejected("StaleInput", stale.result, timeout=5)
            status("")

            # The uncompleted press holds a write ticket. Readers can still inspect it.
            r = draw(a, 103)
            hit = dict(scope, observation=r["observation"])
            with held(103, a.call, "pointer", **hit, phase="down", **center(r)) as down:
                status("writing")
                rejected("ViewBusy", b.call, "view.update", **scope, id=other)
                seen = draw(b)
                assert not seen["pointer"] and not seen["preview"] and not seen["observation"]
                assert b.call("state", **scope)["view"]["editor"] == EDITOR
                try:
                    b.wait_view_ready(**scope, timeout=0)
                    raise AssertionError("expected a busy view")
                except TimeoutError:
                    pass
            assert down.result(timeout=5)["preview"]
            a.call("pointer", **hit, phase="drag", x=200, y=60)
            status("gesture")
            draft = draw(b)
            assert draft["preview"] and not draft["pointer"] and draft["targets"][0]["value"] == 75
            rejected("GestureInProgress", b.call, "view.update", **scope, id=other)
            assert b.call("observe", **scope, id=i)["value"]["reading"] == .25
            assert b.call("observe", **scope, id=i, preview=True)["value"]["reading"] == .75
            waiting = pool.submit(b.wait_view_ready, **scope, timeout=2)
            assert a.call("view.detach", **scope)["ready"]
            assert waiting.result(timeout=3)["ready"]
            assert status("")["connections"] == 1
            assert b.call("read", space=s, id=i)["revision"] == revision
            b.call("view.close", **scope)
            try:
                b.wait_view_ready(**scope, timeout=0)
                raise AssertionError("closed view should be absent")
            except LookupError:
                pass
        proc.stdin.close()
        assert proc.wait(timeout=10) == 0

    def launch(script, picture, dark=False, gui="ct.gui"):
        args = [paths.desktop, "--studio", "--silent", "--environment", NAME, "--id", str(i),
                "--nanoui-script=" + ";".join(script), "--nanoui-snapshot=" + str(picture)]
        if dark:
            args.append("--nanoui-dark")
        options = dict(env, CUTRANS_PROVIDERS=json.dumps({"gui": gui}))
        return subprocess.Popen(args, env=options, cwd=work, stdout=subprocess.PIPE)

    def stage(path):
        return next(row for row in json.loads(path.read_text()) if row["id"] == "image/stage")

    events = ["resize:787x589", "live:0.35"]
    marker = work / "stage.json"
    with launch(events + [f"targets:{marker}", "live:3"], proof / "observations-light.png") as gui:
        wait_for(lambda: marker.exists() and marker.stat().st_size)
        surface = stage(marker)
        with connect() as c:
            s = c.call("open", environment=NAME)["space"]
            c.call("frame.watch", space=s, enabled=True)

            def registered():
                frames = c.call("frame.list", space=s)["frames"]
                return next((f for f in frames if f["desktop"] and f.get("editor") == EDITOR and
                             f["id"] == i and f["revision"] == revision and f["viewId"] == "stage"), None)

            frame = wait_for(registered, 2)
            desktop = c.call("frame.get", space=s, frame=frame["frame"], delivery=NONE)
            assert frame["surface"] == desktop["surface"] == "image/stage"
            assert "observation" not in desktop and desktop["targets"][0]["value"] == 25
            pos = center(desktop)
            listed = c.call("frame.targets", space=s, frame=frame["frame"],
                            targetQuery=dict(key="/meters/@east/position", action="drag"))
            assert "observation" not in listed and listed["targets"] == desktop["targets"]
            candidate = c.call("frame.point", space=s, frame=desktop["frame"], **pos)
            assert "observation" not in candidate and candidate["targets"] == listed["targets"]
            w, h = desktop["sourceWidth"], desktop["sourceHeight"]
            assert (pos["x"], pos["y"]) == (.375 * w, .5 * h)
            pixel = c.call("frame.get", space=s, frame=frame["frame"],
                           delivery=dict(encoding="rgba", crop=dict(x=int(pos["x"]), y=int(pos["y"]),
                                                                    width=1, height=1)))
            assert base64.b64decode(pixel["rgba"]) == bytes((251, 151, 51, 255))
            report["desktopTarget"] = dict(targets=desktop["targets"], width=w, height=h, pixels=surface["pixels"])
            c.call("frame.watch", space=s, enabled=False)
        assert gui.wait(timeout=12) == 0

    def screen(phase, x):
        p, scale = surface["pixels"], surface["deviceScale"]
        px, py = p["x"] + p["w"] * x / w, p["y"] + p["h"] * pos["y"] / h
        def inside(rect):
            return rect["x"] <= px < rect["x"] + rect["w"] and rect["y"] <= py < rect["y"] + rect["h"]
        assert inside(surface["visiblePixels"]) and not any(map(inside, surface["occludedPixels"]))
        return f"{phase}:{px/scale},{py/scale}"

    again = work / "again.json"
    action = [f"targets:{again}", screen("down", pos["x"]), screen("move", .625*w), "up", "live:0.4"]
    with launch(events + action, proof / "observations-dark.png", dark=True) as gui:
        out, _ = gui.communicate(timeout=15)
        assert gui.returncode == 0 and json.loads(out)["revision"] == revision + 1, out
    assert stage(again)["pixels"] == surface["pixels"]

    with connect("isolated") as c:
        s = c.call("open", environment=NAME)["space"]
        item = dict(space=s, id=i)
        value = c.call("observe", **item)["value"]["reading"]
        assert abs(value - .75) < .005, value
        image = c.call("observe", **item, editor=EDITOR, request=request, delivery=NONE)
        assert abs(image["targets"][0]["value"] - 100 * value) < .001
        hit = dict(space=s, observation=image["observation"])
        c.call("pointer", **hit, phase="down", **center(image))
        c.call("pointer", **hit, phase="up", x=160, y=60)
        assert c.call("observe", **item)["value"]["reading"] == .5
        c.call("undo", space=s)
        after = c.call("read", **item)
        assert after["value"]["position"] == value and after["revision"] == revision + 3
        c.call("env.flush", space=s)
        report["commits"] = dict(before=.25, gui=value, mcp=.5, undo=value, revision=after["revision"])
    with connect("isolated") as c:
        s = c.call("open", environment=NAME)["space"]
        assert c.call("observe", space=s, id=i)["value"]["reading"] == value

    # Two differently shaped controls mounted on a single named view.
    paired = work / "pair.json"
    with launch(events + [f"targets:{paired}", "live:3"], proof / "observations-pair.png", gui=pair.name) as gui:
        wait_for(lambda: paired.exists() and paired.stat().st_size)
        surfaces = {r["id"]: r["pixels"] for r in json.loads(paired.read_text()) if r["id"].startswith("image/")}
        assert set(surfaces) == {"image/tall", "image/wide"}
        with connect() as c:
            s = c.call("open", environment=NAME)["space"]
            c.call("frame.watch", space=s, enabled=True)

            def both():
                visible = [f for f in c.call("frame.list", space=s)["frames"] if f["desktop"] and
                           f["observer"] == "pair" and f["viewId"] == "together" and f["id"] == i]
                return visible if len(visible) == 2 else None

            displayed = {}
            for frame in wait_for(both, 2):
                picture = c.call("frame.get", space=s, frame=frame["frame"], delivery=NONE)
                name = picture["surface"]
                assert name == frame["surface"]
                w, h = picture["sourceWidth"], picture["sourceHeight"]
                assert (w, h) == (surfaces[name]["w"], surfaces[name]["h"])
                pos = center(picture)
                assert abs(pos["x"] / w - (.25 + .5*value)) < 1e-6 and pos["y"] == .5*h
                displayed[name] = dict(frame=frame["frame"], width=w, height=h, center=pos)
            assert displayed["image/wide"]["width"] > displayed["image/tall"]["width"]
            report["sharedView"] = displayed
        assert gui.wait(timeout=12) == 0
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for name in ("release", "desktop", "host", "sdk", "services", "runtime"):
        parser.add_argument("--" + name, type=lambda p: Path(p).resolve())
    paths = parser.parse_args()
    if paths.release:
        binaries = paths.release / "Cutrans 0.49.app/Contents/MacOS"
        paths.host = binaries / "cutrans-headless"
        paths.desktop = binaries / "cutrans"
        paths.sdk = paths.release / "SDK"
        paths.services = paths.services or paths.release / "Plugins"
    if not all((paths.host, paths.desktop, paths.sdk, paths.services)):
        parser.error("provide --release or --host --desktop --sdk --services")
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as folder:
        result = run(paths, Path(folder), proof)
    (proof / "observations.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print("共享视图、并发读写和图内命中通过", proof / "observations.json")
