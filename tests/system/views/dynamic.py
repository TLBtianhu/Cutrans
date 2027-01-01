"""Cross-check dynamic editor hints, retained plots and actual pointer dispatch."""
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
import disk
from sdk_fixture import copy_sdk
from desktop.geometry import surface, checked_point

ROOT = Path(__file__).resolve().parents[3]
LABEL = "绘图区与选择"
EDITOR = "ct.subtitle.editor/main"
DEMO = "trial.optics"
REQ = dict(width=320, height=160, scale=2)
NONE = dict(encoding="none")

# Orthographic camera looking along +z. The far sphere is deliberately
# published first. Its hit rectangle overlaps the near one at x = 0.
DRAW = r"""
const ct = @import("cutrans");
const Canvas = ct.Canvas;
const V = ct.Value;

export fn ct_render(raw: *ct.CT, _: V) V {
    return (ct.Call{ .raw = raw }).object();
}

const Sphere = struct { x: f64, z: f64, key: ct.String, rgb: [3]u8 };
const scene = [_]Sphere{
    .{ .x = -0.5, .z = 6, .key = "far", .rgb = .{ 48, 146, 248 } },
    .{ .x = 0.5, .z = 3, .key = "near", .rgb = .{ 255, 112, 54 } },
};

fn pick(r: Canvas.Rect, u: f64, v: f64) ?Sphere {
    const x = 4 * (u - r.x) / r.w - 2;
    const y = 2 * (v - r.y) / r.h - 1;
    var hit: ?Sphere = null;
    var closest: f64 = 10;
    for (scene) |sphere| {
        const dx = x - sphere.x;
        const d = 0.75 * 0.75 - dx * dx - y * y;
        if (d < 0) continue;
        const depth = @sqrt(d);
        const z = sphere.z - depth;
        if (z >= closest) continue;
        closest = z;
        const light = 0.18 + 0.82 * @max(0, (-0.36 * dx - 0.48 * y + 0.8 * depth) / 0.75);
        var lit = sphere;
        for (&lit.rgb) |*ch| ch.* = @intFromFloat(@round(@as(f64, @floatFromInt(ch.*)) * light));
        hit = lit;
    }
    return hit;
}

export fn ct_draw(raw: *ct.CT, _: V, view: V) V {
    const c = ct.Call{ .raw = raw };
    const b = Canvas.init(c) orelse return null;
    if (c.matches(view, "tool", "frequency")) {
        const region = Canvas.Plot{ .rect = .{ .x = 10, .w = b.w - 20, .h = b.h }, .mapping = .log, .a = 20000, .b = 20 };
        b.tickAt(region.rect, region.axis().?, 200, .x, true);
        const reply = c.object() orelse return null;
        c.put(reply, "output", b.image);
        c.put(reply, "plot", region.value(c) orelse return null);
        return reply;
    }
    const targets = b.targets(c) orelse return null;
    const k = @min(b.w / 4, b.h / 2);
    const r = Canvas.Rect{ .x = b.w / 2 - 2 * k, .y = b.h / 2 - k, .w = 4 * k, .h = 2 * k };
    for (scene) |s| {
        if (!targets.add(.{ .key = s.key, .action = "select",
            .rect = .{ .x = r.x + (s.x + 1.25) * k, .y = r.y + 0.25 * k, .w = 1.5 * k, .h = 1.5 * k } })) return null;
    }
    for (0..b.height) |y| for (0..b.width) |x| {
        const u = (@as(f64, @floatFromInt(x)) + 0.5) / b.k;
        const v = (@as(f64, @floatFromInt(y)) + 0.5) / b.k;
        const hit = pick(r, u, v) orelse continue;
        b.pixels[(y * b.width + x) * 4 ..][0..3].* = hit.rgb;
    };
    return targets.withPlot(.{ .rect = r, .mapping = .pick });
}

export fn ct_interact(raw: *ct.CT, _: V, view: V, event: V, gesture: V) V {
    const c = ct.Call{ .raw = raw };
    const out = c.object() orelse return null;
    const plot = Canvas.Plot.read(c, event) orelse return c.fail("missing plot");
    const p = Canvas.point(c, event);
    if (plot.axis()) |axis| {
        if (c.matches(event, "phase", "down")) {
            // Repaint the draft with a completely different plot. The up
            // event must still carry the original descending log axis.
            const next = c.clone(view) orelse return null;
            if (!c.putText(next, "tool", "object")) return null;
            c.put(out, "view", next);
        } else if (c.matches(event, "phase", "up")) {
            const position = c.object() orelse return null;
            if (!c.putNumber(position, "frequency", axis.unmap(p.x))) return null;
            c.put(out, "position", position);
        }
    } else if (c.matches(event, "phase", "down")) {
        const hit = pick(plot.rect, p.x, p.y) orelse return out;
        const choice = c.object() orelse return null;
        if (!c.putText(choice, "object", hit.key)) return null;
        c.put(out, "gesture", choice);
    } else if (c.matches(event, "phase", "up")) {
        c.put(out, "position", gesture);
    }
    return out;
}
"""


def build(sdk, work, env):
    folder = work / DEMO
    folder.mkdir()
    (folder / "plugin.zig").write_text(DRAW)
    def obj(**fields):
        return dict(type="object", fields=fields)
    tool = dict(type="string", enum=["frequency", "object"], default="frequency", title="模式",
                labels=dict(frequency="频率", object="物体"))
    rule = dict(field="tool", cases=dict(frequency="self", object="none"))
    editor = dict(target=DEMO, title="镜头", schema=obj(tool=tool, key=dict(type="number")),
                  presentation=dict(ruler=rule), pointer=True, tools=["tool"], **{"as": "image"})
    manifest = dict(abi=49, name=DEMO, title="镜头", projection="trial.depth",
                    formats={"trial.depth": dict(present="value", request=obj(t=dict(type="number")))},
                    editors=dict(main=editor), schema=obj())
    path = folder / "plugin.json"
    package = work / (DEMO + ".cti")

    def call(script, *args, reject=""):
        proc = subprocess.run([sys.executable, "-B", sdk / script, folder, *args],
                              env=env, cwd=work, text=True, capture_output=True)
        if reject:
            assert proc.returncode and reject in proc.stderr, (proc.stdout, proc.stderr)
        else:
            assert proc.returncode == 0, (proc.stdout, proc.stderr)
        return proc.stdout

    for field, cases, error in [
        ("typo", rule["cases"], "UnknownPresentationField"),
        ("key", rule["cases"], "InvalidPresentationField"),
        ("tool", {"frequency": "self"}, "InvalidPresentationCases"),
        ("tool", dict(rule["cases"], other="none"), "InvalidPresentationCases"),
    ]:
        editor["presentation"]["ruler"] = dict(field=field, cases=cases)
        path.write_text(json.dumps(manifest))
        call("pack.py", "--check", reject=error)
    editor["presentation"]["ruler"] = rule
    path.write_text(json.dumps(manifest))
    call("pack.py", package)
    args = ["--request", json.dumps(REQ)]
    mock = json.loads(call("mock.py", *args, "--draw"))
    events = json.dumps([dict(x=160, y=80, phase=phase) for phase in ("down", "up")])
    test = json.loads(call("mock.py", *args, "--interact", events, "--plot", json.dumps(mock["plot"])))
    assert math.isclose(test["result"]["position"]["frequency"], math.sqrt(400000))
    call("mock.py", *args, "--interact", events, "--plot", json.dumps(dict(mock["plot"], a=0)),
         reject="ct_draw/plot")
    return package, mock["plot"]


def inspect(c, space, target, expected):
    key = dict(space=space, observer="analyst", viewId="plot")
    c.call("view.create", **key, id=target)
    draw = dict(key, id=target, editor=DEMO + "/main", request=REQ)
    def sample():
        return c.call("observe", **draw, delivery=NONE)
    def send(r, phase, x, y=80):
        return c.call("pointer", **key, observation=r["observation"], phase=phase, x=x, y=y)
    start = c.call("view.attach", **key)
    first = sample()
    assert "targets" not in first and first["plot"] == expected
    assert expected == dict(mapping="log", a=20000, b=20, x=20, w=280, y=0, h=160)
    for commit in (False, True):
        r = sample()
        send(r, "down", 140)
        preview = sample()
        assert preview["preview"] and preview["plot"]["mapping"] == "pick"
        assert c.call("view.attach", **key)["position"] == start["position"]
        send(r, "drag", 150)
        send(r, "up" if commit else "cancel", 160)
        if not commit:
            assert c.call("view.attach", **key) == start
            assert sample()["plot"] == expected
    result = c.call("view.attach", **key)["position"]
    assert math.isclose(result["frequency"], math.sqrt(400000)), result
    previous = dict(space=space, frame=first["frame"])
    assert c.call("frame.targets", **previous)["plot"] == expected
    outside = c.call("frame.get", **previous, delivery=dict(NONE, crop=dict(x=0, y=0, width=10, height=10)))
    assert outside["plot"] == expected
    shot = c.call("observe", **draw, delivery=dict(encoding="rgba"), targetQuery=dict(limit=1))
    plot = dict(mapping="pick", x=0, y=0, w=320, h=160)
    assert shot["plot"] == plot and shot["targets"][0]["key"] == "far"
    ref = dict(space=space, frame=shot["frame"])
    page = c.call("frame.targets", **ref, targetQuery=dict(cursor=shot["nextTargetCursor"]))
    assert page["plot"] == plot and page["targets"][0]["key"] == "near"
    crop = dict(x=80, y=40, width=160, height=80)
    small = c.call("frame.get", **ref, delivery=dict(NONE, crop=crop, maxWidth=80))
    p = c.call("frame.point", space=space, frame=small["frame"], x=40, y=20)
    assert p["plot"] == small["plot"] == plot and (p["x"], p["y"]) == (161, 81)
    candidates = [t["key"] for t in p["targets"]]
    assert candidates == ["far", "near"]
    # Both points have exactly the same list of candidates. The second ray
    # passes through the corner of the near box, missing the near sphere.
    q = c.call("frame.point", space=space, frame=small["frame"], x=32, y=0)
    assert (q["x"], q["y"]) == (145, 41) and q["targets"] == p["targets"]
    hits = []
    for start, end, expected_hit in [(p, q, "near"), (q, p, "far")]:
        frame = sample()
        x, y = start["x"], start["y"]
        offset = 4 * (y * 320 + x)
        red, green, blue = base64.b64decode(shot["rgba"])[offset:offset + 3]
        assert (red > green > blue if expected_hit == "near" else blue > green > red)
        send(frame, "down", x, y)
        send(frame, "up", end["x"], end["y"])
        position = c.call("view.attach", **key)["position"]
        assert position == dict(object=expected_hit), position
        hits.append(dict(x=x, y=y, rgb=[red, green, blue], object=position["object"]))
    return dict(original=expected, midpoint=result, preview=plot, candidates=candidates, hit=hits)


def run(paths, work, proof):
    sdk = copy_sdk(paths.sdk, work / "SDK")
    sys.path.insert(0, str(sdk))
    from client import Client, install_services

    home = work / "profile"
    env = dict(os.environ, CUTRANS_HOME=str(home), HOME=str(work), CFFIXED_USER_HOME=str(work),
               CUTRANS_PROVIDERS="{}", TMPDIR=str(work) + "/")
    env.pop("CUTRANS_RUNTIME", None)
    if paths.runtime:
        env["CUTRANS_RUNTIME"] = str(paths.runtime)

    def connect(mode="attach"):
        client = Client(paths.host, home=home, mode=mode)
        client.env = env
        return client

    def sha(path):
        return hashlib.sha256(path.read_bytes()).hexdigest()

    package, expected = build(sdk, work, env)
    install_services(paths.host, home, paths.services, services=["mcp", "gui"], env=env)
    report = dict(host=sha(paths.host), desktop=sha(paths.desktop), fixture=sha(package),
                  editor=sha(paths.services / "ct.subtitle.editor.cti"), rulers={})
    with connect("isolated") as c:
        c.call("install", path=str(package))
        for name in ("ct.media", "ct.mlx", "ct.speech.asr", "ct.subtitle", "ct.subtitle.editor"):
            c.call("install", path=str(paths.services / (name + ".cti")))
        c.call("env.create", environment=LABEL)
        space = c.call("open", environment=LABEL)["space"]
        values = dict(cues=[dict(text="看清位置", start=0, end=5)])
        target = c.call("create", space=space, plugin="ct.subtitle", values=values)["id"]
        demo = c.call("create", space=space, plugin=DEMO, values={})["id"]
        revision = c.call("env.flush", space=space)["savedRevision"]
        before = disk.stamp(home / "Environments" / LABEL)
        report["mapping"] = inspect(c, space, demo, expected)
        report["revision"] = revision

    def controls_at(label, proc):
        marker = work / label
        end = time.monotonic() + 25
        while not marker.exists() or not marker.stat().st_size:
            assert proc.poll() is None and time.monotonic() < end, (label, proc.returncode)
            time.sleep(.015)
        return json.loads(marker.read_bytes())

    def rows(label, external, proc):
        controls = controls_at(label, proc)
        count = sum(v["id"] == "transport/ruler" for v in controls)
        assert count == int(external), (label, count)
        picture, = [v for v in controls if v["id"] == "image/stage"]
        assert picture["label"] == EDITOR and ("plot" in picture) != external, (label, picture)
        ruler = next(v for v in controls if v["id"] == "transport/ruler") if external else picture
        plot = ruler["plot"]
        if external:
            for field in ("x", "w"):
                assert abs(plot[field] - picture["rect"][field]) < .01
        report["rulers"][label] = dict(count=count, plot=plot)
        return picture

    def checkpoint(label):
        return ["move:-5,-5", "live:0.4", f"targets:{work}/{label}", "live:1.5"]

    def window(name, steps, callback, resume=False, ident=target, editor=EDITOR):
        cmd = [paths.desktop, "--studio", "--silent", "--nanoui-light" if resume else "--nanoui-dark",
               "--nanoui-script=" + ";".join(steps), f"--nanoui-snapshot={proof}/{name}.png"]
        if not resume:
            cmd.extend(["--environment", LABEL, "--id", str(ident)])
        with subprocess.Popen(cmd, cwd=work, env=env, stdout=subprocess.PIPE) as proc:
            try:
                callback(proc)
                result = json.loads(proc.communicate(timeout=30)[0])
                assert not proc.returncode and not result["layoutIssue"] and not result["message"], result
                # The default source can be implicit. Verify the full editor
                # identity on the image itself at every checkpoint.
                assert result["revision"] == revision and result["id"] == ident, result
                assert result["view"] in ("", editor), result
                assert result["viewId"] == "stage"
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=10)
        assert disk.stamp(home / "Environments" / LABEL) == before

    def attach(c, ident=target):
        current, = [s for s in c.call("env.list")["spaces"] if s["environment"] == LABEL]
        key = dict(space=current["space"], observer="stage-1", viewId="stage")
        assert c.call("view.attach", **key)["id"] == ident
        return key

    # Obtain each plot's actual placement before injecting any window points.
    locations = {}

    def stage(label, proc):
        controls = {row["id"]: row for row in controls_at(label, proc)}
        image = surface(controls, "image/stage")
        assert image["label"] == DEMO + "/main" and "transport/ruler" not in controls
        assert image["plot"]["mapping"] == label.split("-")[0], image
        return image

    def measure(proc):
        for kind in ("log", "pick"):
            locations[kind] = stage(kind, proc)

    size = "resize:1200x740"
    window("spheres", [size, "live:0.4", f"targets:{work}/log", "id:view/option/tool/object",
                       "live:0.45", f"targets:{work}/pick", "move:-5,-5", "live:0.2"],
           measure, ident=demo, editor=DEMO + "/main")
    def sample_at(kind, x, y):
        image = locations[kind]
        plot, scale = image["plot"], image["deviceScale"]
        return checked_point(image, (plot["x"] + x * plot["w"]) * scale, (plot["y"] + y * plot["h"]) * scale)

    projection = locations["pick"]["plot"]
    assert projection["w"] == 2 * projection["h"]
    assert projection["y"] > locations["pick"]["rect"]["y"]
    report["camera"] = projection
    centre = sample_at("log", .5, .5)
    near = sample_at("pick", .5, .5)
    far = sample_at("pick", .45, .25)

    def picked(proc):
        assert stage("log-before", proc)["plot"] == locations["log"]["plot"]
        with connect() as c:
            key = attach(c, demo)
            for label, hit in (("pick-after", None), ("pick-near", "near"), ("pick-far", "far")):
                assert stage(label, proc)["plot"] == locations["pick"]["plot"]
                position = c.call("view.attach", **key)["position"]
                if hit:
                    assert position["object"] == hit, position
                else:
                    assert math.isclose(position["frequency"], report["mapping"]["midpoint"]["frequency"])
                report.setdefault("guiPick", []).append(position)

    window("picked", [size, "live:0.5", f"targets:{work}/log-before", f"at:{centre}",
                      *checkpoint("pick-after"), f"down:{near}", f"move:{far}", "up",
                      *checkpoint("pick-near"), f"at:{far}", *checkpoint("pick-far")],
           picked, ident=demo, editor=DEMO + "/main")

    def verify(frame, window):
        plot = frame["plot"]
        assert plot["mapping"] == "linear"
        for field in ("x", "y", "w", "h"):
            offset = window["pixels"][field] if field in ("x", "y") else 0
            assert abs((offset + plot[field]) / window["deviceScale"] - window["plot"][field]) < .01
        assert [plot[k] for k in ("a", "b")] == [window["plot"][k] for k in ("a", "b")]
        return plot

    def aligned(c, key, window):
        space = key["space"]
        end = time.monotonic() + 2
        while time.monotonic() < end:
            for frame in c.call("frame.list", space=space)["frames"]:
                if (frame["desktop"] and frame.get("surface") == "image/stage"
                        and frame.get("editor") == EDITOR and frame["observer"] == key["observer"]
                        and frame["viewId"] == key["viewId"] and frame["height"] == window["pixels"]["h"]):
                    hit = c.call("frame.targets", space=space, frame=frame["frame"])
                    if "plot" in hit and hit["plot"]["a"] == window["plot"]["a"]:
                        verify(hit, window)
                        return hit
            time.sleep(.015)
        raise AssertionError("no matching retained desktop frame")

    def initial(proc):
        window = rows("initial", False, proc)
        with connect() as c, connect() as peer:
            key = attach(c)
            s = key["space"]
            c.call("frame.watch", space=s, enabled=True)
            observed = aligned(c, key, window)
            keep = c.call("frame.get", space=s, frame=observed["frame"], delivery=NONE)
            report["original"] = keep["plot"]
            second = dict(key, observer="other")
            peer.call("view.create", **second, id=target)
            peer.call("view", **second, id=target, editor=EDITOR, settings=dict(timeline=True))
            original = c.call("view.entries", **key)["active"]
            rows("clicked", True, proc)
            c.call("view.store", **key, entry="detail")
            doc = c.call("view.read", **key)
            assert not doc["document"]["editors"][EDITOR]["timeline"]
            change = dict(op="replace", path="/editors/ct.subtitle.editor~1main/timeline", value=True)
            c.call("view.patch", **key, token=doc["token"], patches=[change])
            extent = dict(type="ct.timeline/range", value=dict(first=-.125, span=9.125))
            c.call("view.update", **key, states=dict(timeline=extent), position={"t": 3})
            local = rows("patched", False, proc)
            assert (local["plot"]["a"], local["plot"]["b"]) == (-.125, 9)
            same = aligned(c, key, local)
            req = dict(width=same["request"]["width"], height=same["request"]["height"],
                       scale=same["request"]["scale"], t=3)
            peer.call("view.attach", **key)
            redraw = peer.call("observe", **key, id=target, editor=EDITOR, appearance="dark", request=req, delivery=NONE)
            assert verify(redraw, local) == same["plot"] and redraw["targets"] == same["targets"]
            plot = redraw["plot"]
            for phase in ("down", "up"):
                peer.call("pointer", **key, observation=redraw["observation"], phase=phase,
                          x=plot["x"] + plot["w"] * .75, y=plot["y"] + plot["h"] * .25)
            assert math.isclose(c.call("view.attach", **key)["position"]["t"], 6.71875)
            report["time"] = 6.71875
            c.call("view.recall", **key, entry=original)
            rows("recalled", True, proc)
            assert peer.call("view.read", **second)["document"]["editors"][EDITOR]["timeline"]
            assert c.call("frame.targets", space=s, frame=keep["frame"])["plot"] == keep["plot"]
            c.call("frame.watch", space=s, enabled=False)
            c.call("view.save", **key, name="captions")
            c.call("view.remember", space=s, items=[dict(observer=key["observer"], viewId=key["viewId"])])
            c.call("view.flush")
            report["active"] = original

    steps = ["resize:1520x820", f"id:canvas/{EDITOR}", *checkpoint("initial"),
             "id:view/field/timeline", *checkpoint("clicked"), *checkpoint("patched"),
             *checkpoint("recalled")]
    window("external", steps, initial)
    file = home / "Views/captions.view"
    saved = json.loads(file.read_bytes())
    assert saved["active"] == report["active"]
    detail = saved["entries"]["detail"]
    assert detail["editors"][EDITOR]["timeline"] and math.isclose(detail["position"]["t"], 6.71875)
    assert not saved["entries"][saved["active"]]["editors"][EDITOR]["timeline"]
    # Explicit disk edit after the entire owner exited.
    saved["active"] = "detail"
    detail["states"]["timeline"]["value"] = dict(first=1.125, span=8)
    file.write_text(json.dumps(saved, ensure_ascii=False, indent=2))

    def reopened(proc):
        window = rows("reopened", False, proc)
        assert (window["plot"]["a"], window["plot"]["b"]) == (1.125, 9.125)
        with connect() as c:
            key = attach(c)
            doc = c.call("view.read", **key)
            assert doc["entry"] == "detail" and doc["document"]["editors"][EDITOR]["timeline"]
            report["reopened"] = doc["document"]["states"]["timeline"]["value"]
            assert c.call("view.attach", **key)["position"]["t"] == 6.71875
            c.call("view.recall", **key, entry=report["active"])
            rows("narrow", True, proc)
            c.call("view.recall", **key, entry="detail")

    window("restored", ["resize:800x630", "id:resume/" + LABEL, *checkpoint("reopened"),
                        *checkpoint("narrow"), "live:0.4"], reopened, True)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("release", "desktop", "host", "sdk", "services", "runtime"):
        parser.add_argument("--" + field, type=lambda p: Path(p).resolve())
    args = parser.parse_args()
    if args.release:
        args.desktop, = args.release.glob("Cutrans *.app/Contents/MacOS/cutrans")
        args.host = args.desktop.with_name("cutrans-headless")
        args.services = args.release / "Plugins"
        args.sdk = args.release / "SDK"
    if not (args.desktop and args.host and args.services):
        parser.error("provide --release or --desktop, --host and --services")
    args.sdk = args.sdk or ROOT / "sdk"
    proof = Path(os.environ["CUTRANS_PROOF_DIR"]) / "dynamic42"
    proof.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as scratch:
        result = run(args, Path(scratch), proof)
    (proof / "dynamic42.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(result)
