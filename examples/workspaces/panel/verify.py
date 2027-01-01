"""Exercise the independent GUI, Schema and Canvas with the signed app and public SDK."""

import base64
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

HERE = Path(__file__).resolve().parent
RELEASE = Path(sys.argv[1] if len(sys.argv) > 1 else "out/releases/Cutrans 0.49 · 构建 116").resolve()
SDK = RELEASE / "SDK"
BIN = RELEASE / "Cutrans 0.49.app/Contents/MacOS"
DESKTOP, HOST = BIN / "cutrans", BIN / "cutrans-headless"
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"])
sys.path.insert(0, str(SDK))
from client import Client, install_services

FACTORY = {"gui": "ct.gui", "schema": "ct.ui.schema", "canvas": "ct.ui.canvas"}
REED = {"schema": "reed.fields", "canvas": "reed.frame", "gui": "reed.desk"}
ENV = "溪岸"
FIELDS = {"width": 256, "height": 64}
PERCENT = {"unit": "percent"}


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def build(work):
    result = {}
    for name in ("demo.scale", "demo.dial", *REED.values()):
        source = (SDK / "example" if name.startswith("demo.") else HERE) / name
        output = work / (name + ".cti")
        args = [sys.executable, "-B", SDK / "pack.py", source, output]
        if name == "demo.dial":
            args.extend(["--lib", SDK / "example/demo.scale"])
        subprocess.run(args, cwd=work, check=True)
        result[name] = digest(output)
    return result


def require_names(c, names):
    rows = c.call("service.list")["providers"]
    selected = {r["service"]: r["name"] for r in rows if r["selected"]}
    assert all(selected.get(k) == v for k, v in names.items()), rows
    return selected


def saved(c, s):
    c.call("env.flush", space=s)
    state = c.call("env.status", space=s)
    assert not state["pending"] and not state["error"], state
    assert state["savedRevision"] == state["revision"], state
    return state["revision"]


def audit(c, s, i, work, label):
    target = dict(space=s, id=i)
    result = c.call("observe", **target, request=PERCENT)["value"]
    frame = c.call("observe", **target, player="demo.dial", request=FIELDS)["image"]
    revision = saved(c, s)
    folder = work / label
    c.call("env.export", space=s, path=str(folder), includePackages=True)
    assert {p.name for p in (folder / "Packages").iterdir()} == {"demo.scale", "demo.dial"}
    folder = folder / "Environments" / ENV
    index = json.loads((folder / "environment.json").read_bytes())
    assert set(index["plugins"]) == {"demo.scale", "demo.dial"}, index
    return dict(revision=revision, projection=result,
                png=sha256(base64.b64decode(frame)).hexdigest(),
                plugins=index["plugins"], environment=digest(folder / "environment.json"),
                cut=digest(folder / "Compositions" / f"{i}.cut"))


def replace(work, home, report):
    installed = install_services(HOST, home, RELEASE / "Plugins", services=["gui", "mcp", "encode.png"])
    assert set(FACTORY.values()) <= set(installed)
    with Client(HOST, mode="isolated", home=home) as c:
        report["beforeProviders"] = require_names(c, FACTORY)
        for name in ("demo.scale", "demo.dial"):
            c.call("install", path=str(work / (name + ".cti")))
        c.call("env.create", environment=ENV)
        s = c.call("open", environment=ENV)["space"]
        i = c.call("create", space=s, plugin="demo.dial", title="水位")["id"]
        report["before"] = audit(c, s, i, work, "before")
        for name in REED.values():
            c.call("install", path=str(work / (name + ".cti")))
        for name in FACTORY.values():
            c.call("uninstall", plugin=name)
        report["afterProviders"] = require_names(c, REED)
        report["framing"] = c.call("service.call", service="canvas",
                                   input=dict(width=800, height=400, aspect=2))["value"]
        assert report["framing"] == dict(x=50, y=25, width=700, height=350)
        remaining = [r["name"] for r in c.call("library")["packages"]]
        assert not set(remaining).intersection(FACTORY.values()), remaining
        report["remaining"] = sorted(remaining)
        report["after"] = audit(c, s, i, work, "after")
        assert report["before"] == report["after"], report
    return i


def launch(work, i, label, report, actions="", narrow=False, attach=None):
    targets = work / (label + ".json")
    screenshot = work / (label + ".png")
    size = "790x740" if narrow else "1140x720"
    steps = [f"resize:{size}", "id:reed/index", f"id:composition/{i}", "id:reed/desk", "live:0.3"]
    if actions:
        steps += [actions, "live:0.25"]
    steps.append(f"targets:{targets}")
    if attach:
        steps.append("live:3")
    args = [DESKTOP, "--studio", "--environment", ENV, "--silent",
            f"--nanoui-snapshot={screenshot}", "--nanoui-script=" + ";".join(steps)]
    if narrow:
        args.append("--nanoui-dark")
    with subprocess.Popen(args, cwd=work, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as p:
        try:
            if attach:
                deadline = time.monotonic() + 30
                while not targets.exists() and p.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.03)
                if targets.exists():
                    attach()
            output, _ = p.communicate(timeout=40)
        finally:
            if p.poll() is None:
                p.kill()
                p.wait()
    print(label, output[-1800:], flush=True)
    assert p.returncode == 0, output
    status = json.loads(output.splitlines()[-1])
    assert not status.get("layoutIssue") and status["id"] == i, status
    rows = {x["id"]: x for x in json.loads(targets.read_bytes())}
    print([(k, x["rect"]) for k, x in rows.items() if k.startswith(("field/", "image/", "bounds/", "action/", "reed/"))])
    assert {"reed/desk", "reed/cut", "reed/index", "action/set", "field/amount", "image/stage"} <= rows.keys(), rows.keys()
    assert status["route"] == "desk", status
    assert all(status["services"][key]["calls"] > 0 for key in REED), status
    report.setdefault("gui", {})[label] = dict(
        route=status["route"], revision=status["revision"], layoutIssue=status["layoutIssue"],
        calls={k: v["calls"] for k, v in status["services"].items()},
        controls={k: rows[k]["rect"] for k in ("reed/desk", "field/amount", "action/set")})
    return status["revision"], rows


def point(row, fraction):
    scale, p = row["deviceScale"], row["pixels"]
    x = round((p["x"] + fraction * p["w"]) / scale)
    y = round((p["y"] + 0.5 * p["h"]) / scale)
    def hit(rect):
        return (rect["x"] <= x * scale < rect["x"] + rect["w"]
                and rect["y"] <= y * scale < rect["y"] + rect["h"])
    assert hit(row["visiblePixels"]) and not any(map(hit, row["occludedPixels"])), row
    return f"{x},{y}"


def geometry(rows):
    outer, image = [rows[k]["pixels"] for k in ("bounds/image/stage", "image/stage")]
    fill = max(image[d] / outer[d] for d in ("w", "h"))
    assert abs(fill - 0.875) < 0.01, (outer, image)
    for axis, size in (("x", "w"), ("y", "h")):
        assert abs(2 * (image[axis] - outer[axis]) + image[size] - outer[size]) <= 3
    return dict(bounds=outer, image=image, fill=fill)


def check(work):
    home = work / "home"
    os.environ.update(CUTRANS_HOME=str(home), CUTRANS_PROVIDERS="{}", TMPDIR=str(work),
                      ZIG_LOCAL_CACHE_DIR=str(work / "local"), ZIG_GLOBAL_CACHE_DIR=str(work / "global"))
    os.environ.pop("CUTRANS_RUNTIME", None)
    report = dict(desktop=digest(DESKTOP), host=digest(HOST), sdk=digest(RELEASE / "Cutrans-SDK-0.49.zip"),
                  scenarios=[4], packs=build(work))
    i = replace(work, home, report)
    r0 = report["before"]["revision"]
    r1, rows = launch(work, i, "field", report, "id:action/set;id:reed/undo;id:reed/redo")
    assert r1 == r0 + 3, (r0, r1)
    report["wide"] = geometry(rows)
    with Client(HOST, mode="isolated", home=home) as c:
        s = c.call("open", environment=ENV)["space"]
        reading = c.call("read", space=s, id=i, path="/amount")
        assert reading["value"] == 0.5 and reading["revision"] == r1, reading
        report["action"] = reading

    def live_check():
        with Client(HOST, home=home, mode="attach") as c:
            require_names(c, REED)
            s, = [v["space"] for v in c.call("env.list")["spaces"] if v["environment"] == ENV]
            target = dict(space=s, id=i)
            field = c.call("read", **target, path="/amount")
            assert abs(field["value"] - 0.75) < 0.01 and field["revision"] == r1 + 1, field
            report["drag"] = field
            c.call("patch", **target, revision=field["revision"],
                   patches=[dict(op="replace", path=field["stablePath"], value=0.625)])
            report["patch"] = c.call("observe", **target, request=PERCENT)["value"]
            assert report["patch"]["reading"] == 62.5, report
            report["saved"] = saved(c, s)

    stage = rows["image/stage"]
    current = work / "pre-drag.json"
    drag = f"targets:{current};down:{point(stage, 0.5)};move:{point(stage, 0.75)};up"
    r2, rows = launch(work, i, "wide", report, drag, attach=live_check)
    assert r2 == r1 + 2 == report["saved"]
    mounted = {x["id"]: x for x in json.loads(current.read_bytes())}
    assert geometry(mounted) == report["wide"]
    for value in (0.5, 0.75):
        assert point(mounted["image/stage"], value) == point(stage, value)
    r3, rows = launch(work, i, "narrow", report, "id:reed/cut;id:reed/desk", narrow=True)
    assert r3 == r2
    report["narrow"] = geometry(rows)
    with Client(HOST, mode="isolated", home=home) as c:
        s = c.call("open", environment=ENV)["space"]
        report["reopened"] = audit(c, s, i, work, "reopened")
        assert report["reopened"]["projection"] == report["patch"]
        assert report["reopened"]["revision"] == r2
        assert report["reopened"]["png"] != report["before"]["png"]
    for name in ("wide.png", "narrow.png"):
        (PROOF / name).write_bytes((work / name).read_bytes())
    report["ok"] = True
    (PROOF / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    with TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as folder:
        check(Path(folder))
