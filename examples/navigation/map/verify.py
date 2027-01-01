"""Build and operate two Zig packages using only the supplied Cutrans SDK and app."""
from pathlib import Path
import argparse
import colorsys
import json
import math
import os
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
MIX, GRID, OVER = "pigment.atlas/mix", "pigment.tiles/swatches", "pigment.atlas/overview"
ENV = "釉色"
SIZE = "resize:1000x660"
NO_PIXELS = {"encoding": "none"}


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("release", type=Path)
    parser.add_argument("--plugins", type=Path, help="Local catalogue of service CTIs")
    return parser.parse_args()


def prepare(sdk, cli, plugins, scratch, report):
    from client import Client, install_services
    home = scratch / "home"
    os.environ["CUTRANS_HOME"] = str(home)
    names = ["pigment.atlas", "pigment.tiles"]
    for name in names:
        args = ["--lib", "pigment.atlas"] if name == names[1] else []
        then = time.perf_counter()
        subprocess.run([sys.executable, "-B", sdk / "pack.py", name,
                        scratch / (name + ".cti"), *args], check=True, cwd=HERE)
        report["packSeconds"][name] = round(time.perf_counter() - then, 3)
    report["services"] = install_services(cli, home, plugins, services=["gui", "mcp"])
    with Client(cli, mode="isolated") as c:
        for name in names:
            assert c.call("install", path=str(scratch / (name + ".cti")))["name"] == name
        c.call("env.create", environment=ENV)
        s = c.call("open", environment=ENV)["space"]
        first = c.call("create", space=s, plugin=names[0])
        i = first["id"]
        assert set(c.call("editors", space=s, id=i)["editors"]) == {MIX, GRID, OVER}
        sample = c.call("observe", space=s, id=i)
        assert "t" not in sample["request"] and sample["value"]["base"] == "#1FA39A"
        report["projectionRequest"] = sample["request"]
        status = c.call("env.flush", space=s)
        assert status["savedRevision"] == status["revision"] == first["revision"]
        report["created"] = {"palette": sample["value"], "revision": first["revision"]}
    return i


def studio(gui, snap, steps, dark=False):
    return [gui, "--studio", "--silent", "--environment", ENV,
            *(["--nanoui-dark"] if dark else []),
            f"--nanoui-snapshot={snap}", "--nanoui-script=" + ";".join(steps)]


def command_line_step(gui, snap, steps, dark=False):
    p = subprocess.run(studio(gui, snap, steps, dark), capture_output=True, text=True, timeout=40)
    if p.returncode:
        raise RuntimeError(f"{p.stdout[-1000:]} {p.stderr[-1000:]}")
    return json.loads(p.stdout)


def stage(path):
    controls = json.loads(path.read_text())
    assert not any(t["id"] in ("transport/ruler", "transport/seek") for t in controls)
    return next(t for t in controls if t["id"] == "image/stage" and t["action"] == "editSurface")


def point(frame, action, x=0.5, y=0.5):
    t = next(t for t in frame["targets"] if t["action"] == action)
    return {"x": t["x"] + t["w"] * x, "y": t["y"] + t["h"] * y}


def pixel_to_window(geometry, frame, pixel):
    p, scale = geometry["pixels"], geometry["deviceScale"]
    x = p["x"] + p["w"] * pixel["x"] / frame["sourceWidth"]
    y = p["y"] + p["h"] * pixel["y"] / frame["sourceHeight"]

    def inside(r):
        return r["x"] <= x < r["x"] + r["w"] and r["y"] <= y < r["y"] + r["h"]

    assert inside(geometry["visiblePixels"]) and not any(map(inside, geometry["occludedPixels"]))
    return f"{x / scale:.4f},{y / scale:.4f}"


def preview(c, scope, i, editor, width=700, height=400, scale=1, **extra):
    f = c.call("observe", **scope, id=i, editor=editor,
               request=dict(width=width, height=height, scale=scale), delivery=NO_PIXELS, **extra)
    assert "t" not in f["request"] and f["pointer"] and f["observation"] > 0 and not f["preview"]
    return f


def targets(f):
    return {t["action"]: t.get("value") for t in f["targets"]}


def project(c, scope, i, **extra):
    r = c.call("observe", **scope, id=i, **extra)
    assert "t" not in r["request"]
    return {"palette": r["value"], "revision": r["revision"]}


def settings(c, scope, i, editor):
    return c.call("view", **scope, id=i, editor=editor)["settings"]


def save(c, s, expected):
    status = c.call("env.flush", space=s)
    assert status["revision"] == status["savedRevision"] == expected
    assert not status["pending"] and not status["error"]


def run_stroke(c, scope, frame, action, x=0.5, y=0.5, cancel=False):
    args = dict(scope, observation=frame["observation"])
    p = point(frame, action, x, y)
    down = c.call("pointer", **args, phase="down", **p)
    assert down["preview"] and "values" not in down
    if cancel:
        c.call("pointer", **args, phase="drag", **point(frame, action, 0.1, 0.8))
        assert c.call("pointer", **args, phase="cancel")["cancelled"]
    else:
        c.call("pointer", **args, phase="up", **p)


def check_palette(values, palette):
    h, l = values["hue"], values["light"]

    def color(degrees, light):
        rgb = colorsys.hls_to_rgb((degrees / 360) % 1, light, 0.68)
        return "#" + "".join(f"{math.floor(v * 255 + 0.5):02X}" for v in rgb)
    assert palette == {"paper": color(h, 0.88 + 0.1 * l), "base": color(h, l),
                       "accent": color(h + 180, 0.55), "shadow": color(h, 0.4 * l)}


def desktop(c, scope, i, editor, revision):
    s = scope["space"]
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        for row in c.call("frame.list", space=s)["frames"]:
            if row["desktop"] and row["surface"] == "image/stage" and row["id"] == i and \
               row["observer"] == scope["observer"] and row["viewId"] == scope["viewId"] and \
               row["revision"] == revision and row["editor"] == editor:
                assert "t" not in row["request"]
                return c.call("frame.get", space=s, frame=row["frame"], delivery=NO_PIXELS)
        time.sleep(0.03)
    raise AssertionError(("desktop did not update", editor, revision,
                          c.call("frame.list", space=s)["frames"][-2:]))


def attach(c, i):
    s = next(r["space"] for r in c.call("env.list")["spaces"] if r["environment"] == ENV)
    v = next(v for v in c.call("view.list", space=s)["views"] if v["id"] == i)
    scope = dict(space=s, observer=v["observer"], viewId=v["viewId"])
    v = c.call("view.attach", **scope)
    assert v["connections"] >= 2 and v["position"] == {}, v
    c.call("frame.watch", space=s, enabled=True)
    return scope


def update(c, scope, **changes):
    generation = c.call("view.attach", **scope)["generation"]
    return c.call("view.update", **scope, generation=generation, states=changes)


def exchange(c, i, report):
    scope = attach(c, i)
    s = scope["space"]
    start = project(c, scope, i)
    report["gui"] = start
    assert start["revision"] == report["created"]["revision"] + 1
    assert start["palette"] != report["created"]["palette"]
    check_palette(c.call("read", space=s, id=i)["value"], start["palette"])
    v = c.call("view.attach", **scope)
    arc = v["states"]["detail"]["value"]
    assert arc["span"] == 180
    report["guiArc"] = arc
    assert settings(c, scope, i, GRID)["sector"] == arc
    assert settings(c, scope, i, OVER)["arc"] == {"middle": 180, "span": 360}
    other = dict(space=s, observer="assistant", viewId=scope["viewId"])
    c.call("view.create", **other, id=i)
    assert settings(c, other, i, GRID)["sector"]["span"] == 360
    # Deliberately use two instances of exactly the same type.
    run_stroke(c, scope, preview(c, scope, i, OVER), "drag", x=0.25)
    assert settings(c, scope, i, OVER)["arc"] == {"middle": 90, "span": 360}
    assert settings(c, scope, i, MIX)["arc"] == arc
    run_stroke(c, scope, preview(c, scope, i, GRID), "in", cancel=True)
    assert settings(c, scope, i, MIX)["arc"] == arc
    run_stroke(c, scope, preview(c, scope, i, GRID), "in")
    new = settings(c, scope, i, MIX)["arc"]
    assert new == dict(arc, span=90)
    assert settings(c, scope, i, OVER)["arc"] == {"middle": 90, "span": 360}
    report["mcpArc"] = new
    report["independentArc"] = settings(c, scope, i, OVER)["arc"]
    report["otherObserverArc"] = settings(c, other, i, GRID)["sector"]
    run_stroke(c, scope, preview(c, scope, i, MIX), "pick", cancel=True)
    assert project(c, scope, i) == start
    report["afterNavigationAndCancel"] = start["revision"]
    run_stroke(c, scope, preview(c, scope, i, GRID), "pick", x=0.70, y=0.53)
    edited = project(c, scope, i)
    report["mcp"] = edited
    assert edited["revision"] == start["revision"] + 1 and edited["palette"] != start["palette"]
    assert project(c, other, i) == edited
    assert settings(c, other, i, GRID)["sector"]["span"] == 360
    values = c.call("read", space=s, id=i)["value"]
    assert math.isclose(values["hue"], (new["middle"] + 18.75) % 360)
    assert math.isclose(values["light"], 5 / 12)
    check_palette(values, edited["palette"])
    report["mcpValues"] = values
    save(c, s, edited["revision"])
    # Show the independently packaged editor in the actual attached window.
    desk = c.call("view.attach", **scope)["states"].get(
        "desktop", {"type": "ct.gui/desk", "value": {"aspect": -1}})
    desk["value"]["source"] = GRID
    update(c, scope, desktop=desk)
    rendered = desktop(c, scope, i, GRID, edited["revision"])
    report["gridOnDesktop"] = targets(rendered)
    assert targets(rendered)["in"] == 90 and targets(rendered)["pick"] == edited["palette"]["base"]
    return scope


def wait_targets(path, proc):
    deadline = time.monotonic() + 15
    while not path.exists() or not path.stat().st_size:
        if proc.poll() is not None or time.monotonic() > deadline:
            raise TimeoutError(path)
        time.sleep(0.02)


def concurrent_check(cli, scope, i, report):
    """Another connection pans across red between observation and pointer down."""
    from client import Client, ToolError
    with Client(cli, mode="attach") as a, Client(cli, mode="attach") as b:
        first = a.call("view.create", **scope, id=i)
        assert first["position"] == {}
        b.call("view.attach", **scope)
        stale = preview(a, scope, i, MIX)
        crop = {"middle": 351.25, "span": 47.5}
        update(b, scope, detail={"type": "pigment.atlas/arc", "value": crop})
        try:
            a.call("pointer", **scope, observation=stale["observation"], phase="down",
                   **point(stale, "pick"))
        except ToolError as e:
            assert e.payload["err"] == "InvalidObservation", e.payload
            report["staleError"] = e.payload["err"]
        else:
            raise AssertionError("Accepted pointer from old viewport")
        assert settings(a, scope, i, MIX)["arc"] == crop
        assert settings(b, scope, i, GRID)["sector"] == crop
        run_stroke(a, scope, preview(a, scope, i, MIX), "pick", cancel=True)
        assert project(b, scope, i) == report["mcpRedo"]
        report["concurrentArc"] = crop
        b.call("view.detach", **scope)
        a.call("view.close", **scope)


def joint(gui, cli, i, scratch, proof, report):
    from client import Client
    controls = scratch / "geometry.json"
    opening = [SIZE, f"id:composition/{i}", "live:0.35"]
    command_line_step(gui, proof / "start.png", [*opening, f"targets:{controls}"])
    info = stage(controls)
    with Client(cli, mode="isolated") as c:
        s = c.call("open", environment=ENV)["space"]
        f = preview(c, {"space": s}, i, MIX, info["pixels"]["w"], info["pixels"]["h"],
                    scale=info["deviceScale"])
    report["deviceScale"] = info["deviceScale"]
    zoom = pixel_to_window(info, f, point(f, "in"))
    begin = pixel_to_window(info, f, point(f, "pick", 0.2, 0.4))
    end = pixel_to_window(info, f, point(f, "pick", 0.75, 0.65))
    ready = scratch / "ready.json"
    undone = scratch / "undone.json"
    steps = [*opening, f"at:{zoom}", "live:0.25", f"down:{begin}", f"move:{end}", "up",
             "live:0.25", f"snap:{proof / 'gui-pick.png'}", f"targets:{ready}",
             "live:4", f"snap:{proof / 'mcp-pick.png'}", "id:studio/undo", "live:0.25",
             f"targets:{undone}", "live:2.5"]
    with subprocess.Popen(studio(gui, proof / "redo.png", steps, True),
                          text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        try:
            wait_targets(ready, proc)
            assert stage(ready)["pixels"] == info["pixels"]
            with Client(cli, mode="attach") as c:
                begin_exchange = time.perf_counter()
                scope = exchange(c, i, report)
                report["attachToGridMs"] = round((time.perf_counter() - begin_exchange) * 1000, 1)
                wait_targets(undone, proc)
                s = scope["space"]
                undo = project(c, scope, i)
                assert undo["palette"] == report["gui"]["palette"]
                assert undo["revision"] == report["mcp"]["revision"] + 1
                report["guiUndo"] = undo
                c.call("redo", space=s)
                final = project(c, scope, i)
                assert final["revision"] == undo["revision"] + 1
                assert final["palette"] == report["mcp"]["palette"]
                assert c.call("view.attach", **scope)["position"] == {}
                save(c, s, final["revision"])
                report["mcpRedo"] = final
                assert targets(desktop(c, scope, i, GRID, final["revision"]))["pick"] == final["palette"]["base"]
                c.call("frame.watch", space=s, enabled=False)
                concurrent_check(cli, dict(space=s, observer="reader", viewId="proof"), i, report)
        finally:
            stdout, stderr = proc.communicate(timeout=30)
            if proc.returncode:
                print(stdout[-1000:], stderr[-1000:], file=sys.stderr)
    assert proc.returncode == 0


def reopen(gui, cli, i, scratch, proof, report):
    from client import Client
    expected = report["mcpRedo"]
    with Client(cli, mode="isolated") as c:
        s = c.call("open", environment=ENV)["space"]
        assert project(c, dict(space=s), i) == expected
        export = scratch / "export"
        c.call("env.export", space=s, path=str(export))
        cut = json.loads((export / "Compositions" / f"{i}.cut").read_text())
        env = json.loads((export / "environment.json").read_text())
        assert set(env["plugins"]) == {"pigment.atlas"}
        assert cut["values"] == report["mcpValues"] and set(cut["values"]) == {"hue", "light"}
        report["cut"] = cut
        c.call("uninstall", plugin="pigment.tiles")
    with Client(cli, mode="isolated") as c:
        s = c.call("open", environment=ENV)["space"]
        assert project(c, dict(space=s), i) == expected
        assert set(c.call("editors", space=s, id=i)["editors"]) == {MIX, OVER}
        scope = dict(space=s, observer="assistant", viewId="stage")
        c.call("view.create", **scope, id=i)
        assert settings(c, scope, i, MIX)["arc"] == {"middle": 180, "span": 360}
        save(c, s, expected["revision"])
    controls = scratch / "narrow.json"
    result = command_line_step(gui, proof / "reopen.png", [
        "resize:740x530", f"id:composition/{i}", "live:0.4", f"targets:{controls}"])
    assert result["id"] == i and result["revision"] == expected["revision"]
    report["reopen"] = {"revision": result["revision"], "stagePixels": stage(controls)["pixels"]}


def main():
    if not __debug__:
        raise RuntimeError("Run without -O so that verification is enabled")
    args = arguments()
    release = args.release.resolve()
    sdk = release / "SDK"
    sys.path.insert(0, str(sdk))
    binaries = release / "Cutrans 0.46.app" / "Contents" / "MacOS"
    cli, gui = binaries / "cutrans-headless", binaries / "cutrans"
    services = args.plugins or release / "Plugins"
    proof = Path(os.environ["CUTRANS_PROOF_DIR"]).resolve()
    report = {"release": release.name, "packSeconds": {}}
    clock = time.perf_counter()
    os.environ["TMPDIR"] = os.environ["CUTRANS_SCRATCH_DIR"]
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as temp:
        scratch = Path(temp)
        i = prepare(sdk, cli, services, scratch, report)
        joint(gui, cli, i, scratch, proof, report)
        reopen(gui, cli, i, scratch, proof, report)
    report["totalSecondsIncludingGuiWaits"] = round(time.perf_counter() - clock, 3)
    (proof / "map.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(report)


if __name__ == "__main__":
    main()
