"""Build against the frozen SDK and exercise a fresh user, never a developer installation."""
import base64
import cmath
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

source = Path(__file__).resolve().parent
release = Path(sys.argv[1]).resolve()
sdk = release / "SDK"
desktop = release / "Cutrans 0.46.app/Contents/MacOS/cutrans"
host = desktop.with_name("cutrans-headless")
proof = Path(os.environ["CUTRANS_PROOF_DIR"])
sys.path.insert(0, str(sdk))
from client import Client, install_services

editor = "lab.spectrum/logHz"
environment = "Lab"
view = dict(observer="analyst", viewId="sweep")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build(tmp):
    os.environ.update(TMPDIR=str(tmp), ZIG_LOCAL_CACHE_DIR=str(tmp / "cache"),
                      ZIG_GLOBAL_CACHE_DIR=str(tmp / "zig"))
    archives = []
    for name in ("lab.impulse", "lab.spectrum"):
        archive = tmp / (name + ".cti")
        command = [sys.executable, "-B", sdk / "pack.py", source / name, archive]
        if archives:
            command.extend(["--lib", source / "lab.impulse"])
        subprocess.run(command, check=True, cwd=tmp)
        archives.append(archive)
    return archives


def install(tmp):
    archives = build(tmp)
    home = tmp / "home"
    install_services(host, home, release / "Plugins", services=["mcp", "gui"])
    with Client(host, mode="isolated", home=home) as c:
        for archive in archives:
            c.call("install", path=str(archive))
        c.call("env.create", environment=environment)
        s = c.call("open", environment=environment)["space"]
        i = c.call("create", space=s, plugin="lab.impulse")["id"]
        k = dict(space=s, **view)
        c.call("view.create", **k, id=i)
        c.call("view", **k, id=i, editor=editor)
        c.call("view.save", **k, name="probe")
        c.call("view.remember", space=s, items=[view])
        c.call("view.flush")
        c.call("env.flush", space=s)
    return home, i


def desktop_cmd(home, screenshot, script, dark=False):
    return subprocess.Popen([desktop, "--studio", "--environment", environment, "--silent",
                             *(["--nanoui-dark"] if dark else []),
                             f"--nanoui-snapshot={screenshot}", f"--nanoui-script={script}"],
                            text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            env=dict(os.environ, CUTRANS_HOME=str(home)))


def finish(app):
    out, err = app.communicate(timeout=30)
    assert app.returncode == 0, (out, err)
    return json.loads(out)


def await_target(app, path):
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if path.is_file():
            try:
                return json.loads(path.read_bytes())
            except json.JSONDecodeError:
                pass
        assert app.poll() is None, app.communicate()
        time.sleep(0.02)
    raise TimeoutError(path)


def frequency(plot, x):
    u = (x - plot["x"]) / plot["w"]
    return plot["a"] * (plot["b"] / plot["a"]) ** u


def coordinate(plot, hz):
    return plot["x"] + plot["w"] * math.log(hz / plot["a"]) / math.log(plot["b"] / plot["a"])


def match(a, b, tol=1e-8):
    assert abs(a - b) < tol, (a, b)


def shot(c, k, i, request, **kwargs):
    r = c.call("observe", **k, id=i, editor=editor, request=request, delivery={"encoding": "none"}, **kwargs)
    assert r["plot"]["mapping"] == "log"
    return r


def pick(c, k, r, x, y, cancel=False):
    key = dict(**k, observation=r["observation"])
    assert r["pointer"] and not r["preview"] and r["observation"]
    c.call("pointer", **key, phase="down", x=x, y=y)
    if cancel:
        c.call("pointer", **key, phase="cancel")
    else:
        c.call("pointer", **key, phase="up", x=x, y=y)
    return settings(c, k)["probe"]


def bin_check(spec):
    # A direct DFT at selected bins is independent of the plugin's FFT algorithm.
    probe = []
    seed = 42
    for j in range(2048):
        seed = (1664525 * seed + 1013904223) % 2**32
        t = j / 48000
        signal = 0.024 * ((seed >> 8) / 8388608 - 1)
        for amp, decay, hz in [(10**(-12/20), 100, 984.375), (.15, 130, 211), (.12, 270, 4820)]:
            signal += amp * math.exp(-decay*t) * math.sin(math.tau * hz * t)
        probe.append(signal)
    assert spec["stepHz"] == 23.4375 and len(spec["db"]) == 1025
    errors = []
    for bin_id in [0, 9, 42, 206, 345, 1024]:
        z = sum(v * cmath.exp(-1j * math.tau * bin_id * j / 2048) for j, v in enumerate(probe))
        norm = 2048 if bin_id in (0, 1024) else 1024
        errors.append(abs(spec["db"][bin_id] - 20 * math.log10(abs(z) / norm)))
    assert max(errors) < 1e-8
    peak = max(range(1025), key=spec["db"].__getitem__)
    assert peak == 42
    return dict(peakHz=peak * spec["stepHz"], peakDb=spec["db"][peak],
                n=2048, sampleRate=48000, maxDFTErrorDb=max(errors))


def settings(c, k):
    return c.call("view.read", **k)["document"]["editors"][editor]


def resumed(c, s):
    resumed = c.call("view.resume", space=s)
    assert not resumed["warnings"] and len(resumed["views"]) == 1, resumed
    assert resumed["views"][0]["name"] == "probe"
    return dict(space=s, **view)


def stage(controls):
    t = next(t for t in controls if t["id"] == "image/stage")
    assert t["label"] == editor and t["plot"]["mapping"] == "log", t
    return t


def inside(r, x, y):
    return r["x"] <= x < r["x"] + r["w"] and r["y"] <= y < r["y"] + r["h"]


def measure(tmp, home, size, dark, mount):
    before, after = tmp / "ready.json", tmp / "shown.json"
    before.unlink(missing_ok=True)
    script = f"resize:{size};live:0.20;targets:{before};live:1.25;id:studio/views;"
    if mount:
        script += f"id:{mount};live:0.25;"
    app = desktop_cmd(home, tmp / "measure.png", script + f"targets:{after}", dark)
    await_target(app, before)
    with Client(host, home=home, mode="attach") as c:
        s = c.call("env.list")["spaces"][0]["space"]
        resumed(c, s)
    answer = finish(app)
    controls = json.loads(after.read_bytes())
    if not mount:
        return next(t["id"] for t in controls if t["label"] == "analyst · sweep")
    assert answer["observer"] == view["observer"] and answer["viewId"] == view["viewId"], answer
    return stage(controls)


def desktop_check(tmp, home, size, dark, mount, i, expected, revision):
    measured = measure(tmp, home, size, dark, mount)
    p = measured["plot"]
    x = round(p["x"] + .62 * p["w"])
    y = round(p["y"] + .40 * p["h"])
    scale = measured["deviceScale"]
    assert inside(measured["visiblePixels"], x*scale, y*scale)
    assert not any(inside(r, x*scale, y*scale) for r in measured["occludedPixels"])
    assert (p["a"], p["b"]) == ((expected["high"], expected["low"]) if expected["reverse"]
                                 else (expected["low"], expected["high"]))
    before, ready, clicked = [tmp / (size + f".{q}.json") for q in ("before", "ready", "clicked")]
    screenshot = proof / ("narrow.png" if dark else "wide.png")
    script = (f"resize:{size};live:0.2;targets:{before};live:1.25;id:studio/views;id:{mount};"
              f"live:0.25;targets:{ready};at:{x},{y};live:0.25;targets:{clicked};live:1.6")
    app = desktop_cmd(home, screenshot, script, dark)
    await_target(app, before)
    with Client(host, home=home, mode="attach") as c:
        s = c.call("env.list")["spaces"][0]["space"]
        k = resumed(c, s)
        assert settings(c, k) == expected, (settings(c, k), expected)
        c.call("frame.watch", space=s, enabled=True)
        after = stage(await_target(app, clicked))
        assert after["plot"] == p == stage(json.loads(ready.read_bytes()))["plot"]
        c.wait_view_ready(**k)
        gui = settings(c, k)["probe"]
        wanted = frequency(p, x)
        match(gui, wanted)
        assert gui != expected["probe"]
        desk = next(f for f in c.call("frame.list", space=s)["frames"]
                    if f["desktop"] and f["surface"] == "image/stage" and f["observer"] == k["observer"])
        watch = c.call("frame.targets", space=s, frame=desk["frame"])
        assert watch["plot"]["mapping"] == "log"
        pix = measured["pixels"]
        req = dict(width=desk["sourceWidth"], height=desk["sourceHeight"],
                   scale=desk["request"].get("scale", scale))
        # Restore the previous cursor before MCP clicks. A no-op cannot pass this comparison.
        c.call("view", **k, id=i, editor=editor, settings=expected)
        r = shot(c, k, i, req)
        assert r["plot"] == watch["plot"]
        u = (x*scale - pix["x"]) * req["width"] / pix["w"]
        v = (y*scale - pix["y"]) * req["height"] / pix["h"]
        mcp = pick(c, k, r, u, v)
        match(mcp, wanted)
        match(coordinate(r["plot"], mcp), u)
        c.call("frame.watch", space=s, enabled=False)
        c.call("view.flush")
        assert c.call("env.status", space=s)["revision"] == revision
    answer = finish(app)
    assert answer["revision"] == revision and answer["observer"] == k["observer"]
    assert not answer["layoutIssue"] and not answer["message"], answer
    return dict(window=size, deviceScale=scale, plot=p, originalPlot=r["plot"], inset=expected["inset"],
                guiPoint=[x, y], mcpPoint=[u, v], guiHz=gui, mcpHz=mcp, expectedHz=wanted,
                differenceHz=abs(gui-mcp), screenshot=screenshot.name)


def sample(c, k, i, request):
    r = shot(c, k, i, request)
    plot = r["plot"]
    assert r["targets"][0]["key"] == "/probe"
    assert all(r["targets"][0][key] == plot[key] for key in "xywh")
    ref = dict(space=k["space"], frame=r["frame"])
    recheck = c.call("frame.get", **ref, delivery=dict(encoding="none", maxWidth=81,
                     crop=dict(x=11, y=12, width=request["width"]-22, height=request["height"]-24)))
    assert recheck["plot"] == c.call("frame.targets", **ref)["plot"] == plot
    center = c.call("frame.point", **ref, x=int(plot["x"]+plot["w"]/2), y=int(plot["y"]+plot["h"]/2))
    assert center["plot"] == plot and center["targets"][0]["action"] == "inspect"
    y = plot["y"] + plot["h"] * .6
    prev = r["view"]["probe"]
    match(pick(c, k, r, plot["x"]-1, y), prev)
    r = shot(c, k, i, request)
    match(pick(c, k, r, plot["x"]+plot["w"]*.37, y, cancel=True), prev)
    rows = []
    for u in (0, .5, .9999, .3125):
        r = shot(c, k, i, request)
        x = plot["x"] + plot["w"] * u
        expected = frequency(plot, x)
        got = pick(c, k, r, x, y)
        match(got, expected)
        match(coordinate(plot, got), x)
        rows.append(dict(x=x, expected=expected, actual=got, errorPx=abs(coordinate(plot, got)-x)))
    # Check the drawn cursor at an interior sample, independently of the coordinate metadata.
    r = shot(c, k, i, request, appearance="light")
    pixels = base64.b64decode(c.call("frame.get", space=k["space"], frame=r["frame"],
                                     delivery=dict(encoding="rgba"))["rgba"])
    w = request["width"]
    stripe = []
    for row in range(math.ceil(plot["y"]), int(plot["y"]+plot["h"])):
        for col in range(int(x)-12, int(x)+13):
            off = (row*w + col)*4
            if pixels[off:off+3] == bytes.fromhex("8e4200"):
                stripe.append(col + .5)
    assert stripe
    drawn_x = sum(stripe)/len(stripe)
    match(drawn_x, x, 0.85)
    return dict(request=request, plot=plot, picks=rows, markerX=drawn_x,
                markerErrorPx=abs(drawn_x-x), cancelled=True, marginIgnored=True)


def tune(c, k, i, baseline):
    s = k["space"]
    c.call("view", **k, id=i, editor=editor, settings=dict(mode="tune", inset=18))
    request = dict(width=850, height=400, scale=1.25)
    r = shot(c, k, i, request)
    p = r["plot"]
    assert r["targets"][0]["action"] == "tune"
    key = dict(**k, observation=r["observation"])
    rev = c.call("env.status", space=s)["revision"]
    x, y = p["x"] + .7*p["w"], p["y"]+.125*p["h"]
    c.call("pointer", **key, phase="down", x=p["x"]+1, y=y)
    c.call("pointer", **key, phase="drag", x=x, y=y)
    preview = shot(c, k, i, dict(width=620, height=350, scale=1))
    assert preview["preview"]
    assert c.call("observe", space=s, id=i)["value"] == baseline
    c.call("pointer", **key, phase="up", x=x, y=y)
    changed = c.call("read", space=s, id=i)
    assert changed["revision"] == rev + 1
    match(changed["value"]["frequency"], frequency(p, x))
    match(changed["value"]["level"], -10.5)
    assert c.call("observe", space=s, id=i)["value"] != baseline
    c.call("undo", space=s, revision=rev+1)
    assert c.call("observe", space=s, id=i)["value"] == baseline
    return dict(pressed=p, preview=preview["plot"], released=changed["value"],
                oneRevision=changed["revision"]-rev, undoRestored=True)


def run(tmp, home, i):
    report = dict(host=digest(host), desktop=digest(desktop), client=digest(sdk / "client.py"),
                  release=release.name, packages={p.stem: digest(p) for p in tmp.glob("*.cti")})
    with Client(host, home=home, mode="isolated") as c:
        s = c.call("open", environment=environment)["space"]
        k = resumed(c, s)
        original = c.call("view.entries", **k)["active"]
        values = settings(c, k)
        baseline = c.call("observe", space=s, id=i)["value"]
        report["signal"] = bin_check(baseline)
        c.call("view.store", **k, entry="detail")
        report["edit"] = tune(c, k, i, baseline)
        revision = c.call("env.flush", space=s)["revision"]
        report["mcp"] = []
        sizes = [(405, 242, 1, 0, False), (963, 482, 1.5, 26.5, True), (1536, 768, 2, 60, False)]
        for w, h, scale, pad, reverse in sizes:
            c.call("view", **k, id=i, editor=editor, settings=dict(reverse=reverse, inset=pad))
            row = sample(c, k, i, dict(width=w, height=h, scale=scale))
            report["mcp"].append(dict(row, inset=pad))
        assert c.call("env.status", space=s)["revision"] == revision
        assert c.call("observe", space=s, id=i)["value"] == baseline
        c.call("view.recall", **k, entry=original)
        assert settings(c, k) == values
        c.call("view.flush")
    cut, = (home / "Environments").rglob("*.cut")
    cut_hash = digest(cut)
    mount = measure(tmp, home, "1220x740", False, None)
    wide = desktop_check(tmp, home, "1220x740", False, mount, i, values, revision)

    # No process owns the view now. Edit just one of two entries in the actual JSON file.
    file = home / "Views/probe.view"
    doc = json.loads(file.read_bytes())
    old = doc["entries"][original]["editors"][editor]
    assert old["probe"] == wide["guiHz"]
    replacement = dict(old, low=37.5, high=11520, inset=43.25, reverse=True, probe=488.75)
    doc["entries"][original]["editors"][editor] = replacement
    file.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    with Client(host, home=home, mode="isolated") as c:
        s = c.call("open", environment=environment)["space"]
        k = resumed(c, s)
        assert settings(c, k) == replacement
        assert c.call("view.read", **k, entry="detail")["document"]["editors"][editor] == (
            doc["entries"]["detail"]["editors"][editor])
        assert c.call("observe", space=s, id=i)["value"] == baseline
        assert c.call("env.status", space=s)["revision"] == revision
    report["offline"] = dict(entry=original, before=old, restored=replacement, otherPreserved=True)
    narrow = desktop_check(tmp, home, "840x600", True, mount, i, replacement, revision)
    report["gui"] = [wide, narrow]
    assert digest(cut) == cut_hash
    with Client(host, home=home, mode="isolated") as c:
        c.call("uninstall", plugin="lab.spectrum")
        s = c.call("open", environment=environment)["space"]
        assert not c.call("editors", space=s, id=i)["editors"]
        assert c.call("observe", space=s, id=i)["value"] == baseline
        assert c.call("env.status", space=s)["revision"] == revision
    assert digest(cut) == cut_hash
    report.update(revision=revision, cut=cut_hash, projectionUnchangedAfterRemoval=True)
    (proof / "spectrum.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    print(json.dumps(report["gui"], indent=2))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as td:
        tmp = Path(td)
        home, i = install(tmp)
        run(tmp, home, i)
