"""Black-box replay. Give the path to a released SDK, never a host source tree."""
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
SDK = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(SDK))
from client import Client, install_services

BIN = SDK.parent / "Cutrans 0.49.app/Contents/MacOS"
GUI, HOST = BIN / "cutrans", BIN / "cutrans-headless"
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"])
PANEL, SCENE = "harbor.panel", "harbor.lights"
CITY = "夜港"
SPEC = json.loads((HERE / SCENE / "plugin.json").read_text())
INPUT = dict(plugin=SCENE, ui=None, actions=None, editors=SPEC["editors"], schema=SPEC["schema"])
REPORT = {}


def tool(command, *args):
    run = subprocess.run([sys.executable, "-B", SDK / command, *args], text=True,
                         capture_output=True, timeout=120)
    if run.returncode:
        raise RuntimeError((run.stdout + run.stderr)[-1800:])
    return run.stdout


def offline(tmp):
    for name in (PANEL, SCENE):
        tool("pack.py", HERE / name, tmp / (name + ".cti"))
    raw = tool("mock.py", HERE / PANEL, "--service", "schema", "--input", json.dumps(INPUT))
    good = json.loads(raw)["result"]["layout"]
    print("offline", good, flush=True)
    assert good["children"][0] == {"kind": "canvas", "editor": SCENE + "/roof", "height": 152}
    assert good["children"][1] == {"kind": "list", "path": "/blocks"}
    assert [part["path"] for part in good["children"][2:]] == [
        "/blocks/@/floors", "/blocks/@/lit", "/blocks/@/name"]
    REPORT["layout"] = good
    stroke = [dict(phase="down", x=50, y=65), dict(phase="drag", x=50, y=57)]
    for final, expected in ((dict(phase="cancel"), 9), (dict(phase="up", x=50, y=57), 12)):
        result = json.loads(tool("mock.py", HERE / SCENE, "--request", '{"width":300,"height":100}',
                                 "--interact", json.dumps(stroke + [final])))["result"]
        assert result["values"]["blocks"][0]["floors"] == expected
    REPORT["offlineRoof"] = {"cancel": 9, "commit": 12}
    # The bad provider is only built in scratch. Its only error is a fractional canvas height.
    bad = tmp / "harbor.fractional"
    bad.mkdir()
    manifest = json.loads((HERE / PANEL / "plugin.json").read_text())
    manifest["name"] = bad.name
    (bad / "plugin.json").write_text(json.dumps(manifest))
    code = (HERE / PANEL / "plugin.c").read_text()
    assert code.count("c->num(c, height)") == 1
    (bad / "plugin.c").write_text(code.replace("c->num(c, height)", "c->num(c, height + 0.5)"))
    tool("pack.py", bad, tmp / (bad.name + ".cti"))


def image_hash(c, item):
    encoded = c.call("observe", **item, request=dict(width=320, height=180))["image"]
    return hashlib.sha256(base64.b64decode(encoded)).hexdigest()


def prepare(tmp, home):
    REPORT["installed"] = install_services(HOST, home, SDK.parent / "Plugins",
                                            services=["gui", "mcp", "encode.png"])
    with Client(HOST, home=home, mode="isolated") as c:
        for name in (SCENE, PANEL, "harbor.fractional"):
            c.call("install", path=str(tmp / (name + ".cti")))
        c.call("env.create", environment=CITY)
        space = c.call("open", environment=CITY)["space"]
        number = c.call("create", space=space, plugin=SCENE)["id"]
        item = dict(space=space, id=number)
        for provider in (PANEL, "harbor.fractional"):
            reply = c.call("service.call", service="schema", name=provider, input=INPUT)
            height = reply["value"]["layout"]["children"][0]["height"]
            assert height == (152 if provider == PANEL else 152.5)
        sample = json.loads(json.dumps(INPUT))
        sample["schema"]["fields"]["blocks"]["items"]["fields"]["shine"] = {"type": "number"}
        extra = c.call("service.call", service="schema", name=PANEL, input=sample)["value"]["layout"]
        assert extra["children"][0]["height"] == 172
        assert extra["children"][-1] == dict(kind="field", path="/blocks/@/shine", control="number")
        sample["ui"] = dict(kind="list", path="/blocks")
        assert c.call("service.call", service="schema", name=PANEL, input=sample)["value"]["layout"] == sample["ui"]
        sample["ui"] = None
        sample["editors"] = None
        no_canvas = c.call("service.call", service="schema", name=PANEL, input=sample)["value"]["layout"]
        assert no_canvas["children"][0]["kind"] == "list"
        REPORT["initial"] = c.call("read", **item)
        REPORT["beforePNG"] = image_hash(c, item)
        saved = c.call("env.flush", space=space)
        assert saved["savedRevision"] == saved["revision"]
        print("initial", REPORT["initial"], flush=True)
        return number


def desktop(home, provider, destination, script, dark=False):
    command = [GUI, "--studio", "--silent", "--environment", CITY,
               "--nanoui-snapshot=" + str(destination), "--nanoui-script=" + ";".join(script)]
    if dark:
        command.append("--nanoui-dark")
    env = dict(os.environ, CUTRANS_HOME=str(home), CUTRANS_PROVIDERS=json.dumps({"schema":provider}))
    return subprocess.Popen(command, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)


def finish(p, success=True):
    try:
        result, err = p.communicate(timeout=35)
    except subprocess.TimeoutExpired:
        p.kill()
        p.communicate()
        raise
    print("desktop", p.returncode, err[-600:], flush=True)
    if success and p.returncode:
        raise RuntimeError(err[-1200:])
    return result, err


def wait_file(p, path):
    deadline = time.monotonic() + 20
    while p.poll() is None and time.monotonic() < deadline:
        if path.exists():
            try:
                json.loads(path.read_text())
                return
            except json.JSONDecodeError:
                pass
        time.sleep(.02)
    raise RuntimeError("Missing milestone " + path.name)


def controls(dst):
    return {t["id"]: t for t in json.loads(dst.read_text())}


def open_panel(number, size="1000x680"):
    return [f"resize:{size}", f"id:composition/{number}", "id:tab/inspector", "live:0.45"]


def capture(tmp, home, number, provider, name, dark=False, size="1000x680"):
    dst = tmp / (name + ".json")
    script = open_panel(number, size)
    if provider == "ct.ui.schema":
        script += ["id:row/blocks/@pier"]
    p = desktop(home, provider, PROOF / (name + ".png"), script + [f"targets:{dst}"], dark=dark)
    result, _ = finish(p)
    reply = json.loads(result)
    targets = controls(dst)
    REPORT[name] = {
        "revision": reply["revision"], "message": reply["message"],
        "layoutIssue": reply["layoutIssue"],
        "ids": [i for i in targets if i.startswith(("field/", "surface/", "row/"))],
    }
    if provider == "harbor.fractional":
        for clue in (provider, "harbor.lights", "InvalidCanvasHeight", "ui.children[0].height"):
            assert clue in reply["layoutIssue"], reply["layoutIssue"]
    else:
        assert not reply["layoutIssue"], reply["layoutIssue"]
    return targets


def wait_targets(p, path):
    wait_file(p, path)
    return controls(path)


def read_together(a, b, target, tag):
    first, second = [c.call("read", **target) for c in (a, b)]
    assert first == second, (first, second)
    REPORT[tag] = first
    print(tag, first, flush=True)
    return first


def gui_edit(tmp, home, number, box):
    first, both, held, edited, drag, roof = [tmp / (f + ".json") for f in
                                          ["first", "both", "held", "edited", "drag", "roof"]]
    floors = "field/blocks/@bay/floors,/blocks/@pier/floors"
    light = "field/blocks/@bay/lit,/blocks/@pier/lit"
    surface = f"surface/{number}/{number}/{SCENE}/roof/root.0"
    area = box[surface]["rect"]
    slider = box["field/blocks/@pier/lit"]["rect"]
    x = round(slider["x"] + .4 * slider["w"])
    y = round(slider["y"] + .5 * slider["h"])
    # Moving the first row to the end puts the clock tower at the left.
    center = round(area["x"] + area["w"] / 6)
    top = round(area["y"] + area["h"] * (.89 - .8 * 23 / 30))
    shift = round(area["h"] * .8 * 3 / 30)
    script = open_panel(number) + [
        f"targets:{first}", "live:1.6", f"targets:{both}", f"snap:{PROOF / 'multi.png'}",
        f"id:{floors}", "type:18", f"targets:{held}", "live:1", "key:enter",
        "live:0.25", f"targets:{edited}", f"snap:{PROOF / 'edited.png'}", "live:0.9",
        f"down:{x},{y}", f"move:{x + 25},{y}", f"move:{x + 50},{y}", "up",
        "live:0.35", f"targets:{drag}", "live:0.9",
        f"down:{center},{top}", f"move:{center},{top - shift}", "up", "live:0.3",
        f"targets:{roof}", "live:1.5",
    ]
    p = desktop(home, PANEL, PROOF / "finished.png", script)
    try:
        assert wait_targets(p, first)[surface]["rect"] == area
        with Client(HOST, home=home, mode="attach") as a, Client(HOST, home=home, mode="attach") as b:
            space = a.call("open", environment=CITY)["space"]
            assert b.call("open", environment=CITY)["space"] == space
            target = dict(space=space, id=number)
            views = a.call("view.list", space=space)["views"]
            assert len(views) == 1 and views[0]["id"] == number
            key = {k: views[0][k] for k in ["space", "observer", "viewId"]}
            start = a.call("view.attach", **key)
            shared = b.call("view.attach", **key)
            assert start["connections"] == 2 and shared["connections"] == 3
            REPORT["shared"] = shared
            current = a.call("view.update", **key, generation=start["generation"],
                             focus=dict(path="/blocks", keys=["pier", "bay"]))
            assert b.call("view.attach", **key)["focus"] == current["focus"]
            independent = dict(space=space, observer="peer", viewId="qa")
            b.call("view.create", **independent, id=number, focus=dict(path="/blocks", keys=["north"]))
            assert b.call("view.attach", **independent)["focus"] == dict(path="/blocks", keys=["north"])
            assert image_hash(b, target) == REPORT["beforePNG"]
            assert a.call("read", **target) == REPORT["initial"]
            multi = wait_targets(p, both)
            assert [k for k, v in multi.items() if k.startswith("row/") and v["selected"]] == [
                "row/blocks/@pier", "row/blocks/@bay"]
            assert multi[light]["rect"] == slider and multi[floors]["available"]
            REPORT["multi"] = [multi[floors], multi[light]]
            wait_file(p, held)
            # Move the selected first row to the end, displacing the unselected row.
            # A positional edit would now change the clock tower.
            original = b.call("read", **target)
            assert original == REPORT["initial"]
            rows = original["value"]["blocks"]
            values = dict(blocks=rows[1:] + rows[:1])
            b.call("write", **target, revision=original["revision"], values=values)
            after_reorder = read_together(a, b, target, "afterReorder")
            assert after_reorder["value"] == values
            entry = wait_targets(p, edited)
            typed = read_together(a, b, target, "afterTyping")
            assert typed["revision"] == after_reorder["revision"] + 1
            assert [r["floors"] for r in typed["value"]["blocks"]] == [23, 18, 18]
            assert [r["$id"] for r in typed["value"]["blocks"]] == ["north", "bay", "pier"]
            assert entry[light]["rect"] == slider and entry[surface]["rect"] == area
            wait_file(p, drag)
            dragged = read_together(a, b, target, "afterSlider")
            assert dragged["revision"] == typed["revision"] + 1
            assert [r["lit"] for r in dragged["value"]["blocks"]] == [80, 65, 35]
            wait_file(p, roof)
            lifted = read_together(a, b, target, "afterRoof")
            assert lifted["revision"] == dragged["revision"] + 1
            assert [r["floors"] for r in lifted["value"]["blocks"]] == [26, 18, 18]
            assert b.call("view.attach", **independent)["focus"] == dict(path="/blocks", keys=["north"])
            b.call("undo", space=space)
            assert a.call("read", **target)["value"] == dragged["value"]
            a.call("redo", space=space)
            assert b.call("read", **target)["value"] == lifted["value"]
            REPORT["afterPNG"] = image_hash(b, target)
            assert REPORT["afterPNG"] != REPORT["beforePNG"]
            REPORT["persisted"] = b.call("read", **target)
            saved = a.call("env.flush", space=space)
            assert saved["savedRevision"] == saved["revision"] == REPORT["persisted"]["revision"]
            assert p.poll() is None
    finally:
        finish(p)


def run(tmp):
    os.environ["TMPDIR"] = str(tmp)
    home = tmp / "home"
    offline(tmp)
    number = prepare(tmp, home)
    print(PROOF, flush=True)
    official = capture(tmp, home, number, "ct.ui.schema", "official")
    assert "field/blocks/@pier/floors" in official
    bad = capture(tmp, home, number, "harbor.fractional", "negative")
    print("negative", REPORT["negative"], flush=True)
    assert REPORT["negative"]["revision"] == REPORT["initial"]["revision"]
    assert not any(i.startswith("surface/") for i in bad)
    custom = capture(tmp, home, number, PANEL, "custom")
    assert REPORT["official"]["revision"] == REPORT["custom"]["revision"] == REPORT["initial"]["revision"]
    gui_edit(tmp, home, number, custom)
    narrow = capture(tmp, home, number, PANEL, "narrow", dark=True, size="840x600")
    assert narrow["field/blocks/@north/lit"]["available"]
    with Client(HOST, home=home, mode="isolated") as c:
        space = c.call("open", environment=CITY)["space"]
        target = dict(space=space, id=number)
        REPORT["reopened"] = c.call("read", **target)
        assert REPORT["reopened"] == REPORT["persisted"]
        assert image_hash(c, target) == REPORT["afterPNG"]
        receipt = c.call("env.export", space=space, path=str(tmp / "export"), includePackages=True)
        REPORT["packages"] = receipt["packages"]
        print("packages", receipt["packages"], flush=True)
        assert set(p.name for p in (tmp / "export" / "Packages").iterdir()) == {SCENE}
        for provider in (PANEL, "harbor.fractional"):
            c.call("uninstall", plugin=provider)
    restored = capture(tmp, home, number, "ct.ui.schema", "restored")
    assert "field/blocks/@pier/floors" in restored
    assert not any(i.startswith("surface/") for i in restored)
    with Client(HOST, home=home, mode="isolated") as c:
        space = c.call("open", environment=CITY)["space"]
        item = dict(space=space, id=number)
        assert c.call("read", **item) == REPORT["persisted"]
        REPORT["restoredPNG"] = image_hash(c, item)
        assert REPORT["restoredPNG"] == REPORT["afterPNG"]
    assert REPORT["restored"]["revision"] == REPORT["persisted"]["revision"]
    (PROOF / "report.json").write_text(json.dumps(REPORT, indent=2, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as scratch:
        run(Path(scratch))
