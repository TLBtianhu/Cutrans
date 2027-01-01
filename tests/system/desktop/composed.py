"""Real, installed plugin controls mixed with a local and a third-party canvas."""
import json
import math
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import disk
from desktop.geometry import point, surface
from service_fixture import prepare_services
from sdk_fixture import editor_manifest


def check_composed(exe, host, sdk, root, env, proof, show=False, observers=False):
    def require(condition, detail):
        if not condition:
            raise AssertionError(detail)

    home = root / "layout-home"
    env = dict(env, CUTRANS_HOME=str(home))
    prepare_services(host, home, env=env, services="gui")
    command = [exe, "--environment", "局部画布"]
    create = []
    dial = root / "demo.dial"
    shutil.copytree(sdk / "example/demo.dial", dial)
    file = dial / "plugin.json"
    manifest = json.loads(file.read_bytes())
    # Expose the same operation as an explicit, staged background task.
    manifest["actions"]["queue"] = dict(manifest["actions"]["set"], title="后台移动", background=True)
    source = dial / "plugin.zig"
    condition = '!ct.equal(name, "set")'
    code = source.read_text()
    require(code.count(condition) == 1, "请核对公开刻度盘的动作入口")
    source.write_text(code.replace(condition, condition + ' and !ct.equal(name, "queue")'))
    manifest["ui"] = dict(kind="column", children=[
        dict(kind="canvas", editor="demo.dial/main", height=128),
        dict(kind="group", title="细调", children=[
            dict(kind="field", path="/amount", control="slider"),
            dict(kind="action", name="set", args=dict(value=.625)),
            dict(kind="action", name="queue", args=dict(value=.125)),
        ]),
    ])
    file.write_text(json.dumps(manifest, ensure_ascii=False))
    # Build the public third-party editor exactly as its author would.
    tool = root / "desk.dial"
    tool.mkdir()
    doc = (sdk / "docs/Editor.md").read_text()
    (tool / "plugin.json").write_text(editor_manifest(sdk, tool.name))
    body = re.search(r"```c\n(.*?)```", doc, re.S)
    (tool / "plugin.c").write_text(body[1])
    for folder in (sdk / "example/demo.scale", dial, tool):
        package = root / (folder.name + ".cti")
        subprocess.run([sys.executable, "-B", sdk / "pack.py", folder, package],
                       check=True, env=env, cwd=root, stdout=subprocess.DEVNULL)
        create += ["--install", package]
    if observers:
        return json.loads(subprocess.check_output([exe, *create[1::2]], cwd=root, env=env, timeout=45))
    create += ["--create", "demo.dial"]
    if show:
        subprocess.run(command + create, cwd=root, env=env, check=True)
        return

    path = home / "Environments/局部画布"
    report = {}

    def stamp():
        return disk.stamp(path)

    def step(label, revision, amount, script="", *, preview=None, selected=None,
             fresh=False, keep=False, unchanged=False, jobs=0):
        before = stamp() if unchanged else None
        png = (proof if keep else root) / (label + ".png")
        args = command + (create if fresh else ["--id", "1"])
        args += [f"--nanoui-snapshot={png}", "--nanoui-dark", "--nanoui-script=" + script]
        result = json.loads(subprocess.check_output(args, env=env, cwd=root, timeout=45))
        saved = disk.read(path)
        control = {row["label"]: row for row in result["controls"]}
        require(result["editor"] == selected, (label, result["editor"], list(control)))
        require(result["preview"] == (preview is not None), (label, result["preview"]))
        require(result["jobs"] == jobs, (label, result["jobs"]))
        require(saved["revision"] == result["revision"] == revision,
                (label, saved["revision"], revision, list(control)))
        require(saved["comps"]["1"]["values"] == {"amount": amount}, (label, saved["comps"]))
        require("desk.dial" not in saved["packages"], f"{label} 编辑器进入作品依赖")
        value = result["observation"]["value"]["reading"]
        require(math.isclose(value, amount), (label, value, amount))
        shown = result["display"].split()
        expected = preview if preview is not None else amount
        require(len(shown) >= 2 and math.isclose(float(shown[1]), expected), (label, shown, expected))
        if unchanged:
            require(before == stamp(), f"{label} 意外写盘")
        report[label] = dict(revision=revision, saved=value, shown=expected, editor=selected,
                             preview=preview is not None, verifiedNoWrite=unchanged, jobs=jobs)
        if "位置" in control:
            visible = float(control["位置"]["value"])
            require(math.isclose(visible, expected, abs_tol=.00501), (label, visible, expected))
            report[label]["field"] = visible
        if "显示中线" in control:
            report[label]["guides"] = control["显示中线"]["selected"]
        print(label, report[label], flush=True)
        return control

    # The embedded and standalone editors publish the same coordinate model.
    # Check the reported scale against the actual 456 x 512 point snapshot.
    def geometry(label, targets, identity):
        row = surface(targets, identity)
        width, height = struct.unpack(">II", (proof / (label + ".png")).read_bytes()[16:24])
        scale = row["deviceScale"]
        require((width, height) == (456 * scale, 512 * scale), (width, height, row))
        report[label]["surface"] = row
        print("Mapped surface", identity, row["pixels"], flush=True)
        return row

    layout_targets = root / "layout-targets.json"
    first = step("layout", 1, .25, f"targets:{layout_targets}", fresh=True, keep=True)
    local = "demo.dial/main"
    third = "desk.dial/strip"
    box = first[local]
    require(box["height"] == 128, box)
    require("移动刻度" in first and "位置" in first, list(first))
    bigger = step("resized", 1, .25, "resize:696x570", unchanged=True)[local]
    require(bigger["width"] > box["width"] and bigger["height"] == box["height"], bigger)
    mounted = {t["id"]: t for t in json.loads(layout_targets.read_bytes())}
    embedded = geometry("layout", mounted, f"surface/1/1/{local}/root.0")
    drag = f"down:{point(embedded, .5, .5)};move:{point(embedded, .75, .5)};"
    step("canvas-preview", 1, .25, drag, preview=.75, unchanged=True, keep=True)
    step("canvas-cancel", 1, .25, drag + "key:escape;up", unchanged=True)
    step("canvas-outside", 2, .75, drag + "move:-25,-25;up")
    step("layout-action", 3, .625, "click:移动刻度")
    step("layout-background", 3, .625, "click:后台移动", unchanged=True, jobs=1)
    folded = step("group", 3, .625, "click:细调", unchanged=True)
    require("移动刻度" not in folded and local in folded, list(folded))
    auto = "click:编辑器;click:通用检查器;"
    controls = step("automatic", 3, .625, auto, unchanged=True)
    require(local not in controls and "位置" in controls, list(controls))
    step("automatic-action", 4, .5, auto + "click:移动刻度;click:0.00;type:0.5;key:enter;click:执行")
    other = "click:编辑器;id:menu/inspectors/" + third + ";"
    target_file = root / "editor-targets.json"
    selected = step("third-party", 4, .5, other + f"targets:{target_file}", selected=third, unchanged=True, keep=True)
    external = selected[third]
    require(local not in selected and external["height"] > box["height"], external)
    settings = other + "click:视图参数;"
    guides = step("view", 4, .5, settings, selected=third, unchanged=True)["显示中线"]
    require(guides["selected"], "新窗口缺少默认中线")
    toggle = settings + f"at:{guides['x']},{guides['y']};"
    changed = step("view-settings", 4, .5, toggle, selected=third, unchanged=True, keep=True)
    require(not changed["显示中线"]["selected"], "视图参数未更新")
    reopened = step("view-reopen", 4, .5, settings, selected=third, unchanged=True)
    require(reopened["显示中线"]["selected"], "重开后视图参数意外保留")
    targets = {t["id"]: t for t in json.loads(target_file.read_bytes())}
    standalone = geometry("third-party", targets, f"surface/1/1/{third}/standalone")
    report["third-party"]["targetIds"] = list(targets)
    press = f"at:{point(standalone, .25, .5)};"
    step("third-party-action", 5, .25, other + press, selected=third)
    middle = f"at:{point(standalone, .5, .5)};"
    step("third-party-undo", 7, .25, other + middle + "chord:cmd+z", selected=third)
    step("layout-reopen", 7, .25, unchanged=True)
    return report
