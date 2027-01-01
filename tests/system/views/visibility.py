"""Check view-local visibility, picking and published pixels on the signed desktop and MCP."""
import argparse
import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "tests/system"), str(ROOT / "tools")]
import disk
from desktop.geometry import point, surface
from freeze import app, binary, digest, release, save, sha
from frontends.runtime import Peer
from service_fixture import install_packages


ENV = "观察者的画板"
W, H = 192, 108
SIZE = dict(width=W, height=H)
CENTER = dict(x=W / 2, y=H / 2)
COLORS = dict(back="#E34625", front="#2458DC")
PIN_X = dict(back=.37, front=.58)
# Keep the figures the same, but use distinct identities for source layers,
# puppet pins and rig parts. Both rows of each collection have the same title.
SETTINGS = dict(canvas=dict(paper=False, tool="select"), space={},
                puppet=dict(mesh=False, handles=False, paper=False, rigTool="bind"),
                rig=dict(paper=False, bones=False, trial=False))
PLAYERS = dict(canvas="ct.canvas", puppet="ct.puppet", rig="ct.canvas")


def layers():
    return [{"$id": key, "name": "同名", "strokes": [
        dict(color=color, size=size, points=[dict(x=.5, y=.5)])]}
        for (key, color), size in zip(COLORS.items(), (1.05, .64))]


def fixture(c, space):
    def make(plugin, **values):
        return c.call("create", space=space, plugin=plugin, values=values)["id"]

    canvas = make("ct.canvas", layers=layers())
    meshes = [{"$id": key, "name": "同名", "shape": "box", "color": color,
               "sx": size, "sy": size, "sz": .5, "z": z}
              for (key, color), size, z in zip(COLORS.items(), (4, 2), (-1, 1))]
    scene = make("ct.space", meshes=meshes, camera=dict(yaw=0, pitch=0), sky="transparent",
                 light=dict(ambient=1, intensity=0))
    puppet = make("ct.puppet", source=canvas, pins=[
        {"$id": "pin-" + key, "layer": key, "x": x, "y": .5}
        for key, x in PIN_X.items()])
    rig = make("ct.rig", source=canvas, parts=[
        {"$id": "part-" + key, "layer": key, "name": "同名", "px": x}
        for key, x in zip(COLORS, (.35, .65))])
    return dict(canvas=(canvas, make("ct.canvas.image", source=canvas)),
                space=(scene, make("ct.picture", source=scene)),
                puppet=(puppet, make("ct.puppet.video", source=puppet)),
                rig=(rig, make("ct.canvas.image", source=rig)))


def pixels(shot):
    raw = base64.b64decode(shot["rgba"], validate=True)
    assert len(raw) == 4 * W * H
    return raw


def color(raw, key, alpha=255):
    p = 4 * ((H // 2) * W + W // 2)
    assert raw[p:p + 4] == bytes.fromhex(COLORS[key][1:]) + bytes([alpha]), (key, raw[p:p + 4].hex())


def outputs(c, space, name, ids, work):
    """Force fresh evaluations through the player, the consumer and a separate raw file."""
    target, downstream = ids
    direct = dict(space=space, id=target, request=SIZE, stats=True)
    if name in PLAYERS:
        direct.update(player=PLAYERS[name])
    original = pixels(c.call("observe", **direct, delivery=dict(encoding="rgba")))
    request = dict(SIZE, signal="image") if name == "space" else SIZE
    result = c.call("observe", space=space, id=downstream, request=request, stats=True,
                    delivery=dict(encoding="rgba"))
    assert any(s["id"] == target and s["depth"] > 0 for s in result["stats"]["samples"]), name
    assert pixels(result) == original, name
    path = work / f"{name}.rgba"
    reply = c.call("observe", **direct, delivery=dict(encoding="file", path=str(path)))
    assert reply["bytes"] == len(original) and path.read_bytes() == original, name
    path.unlink()
    return original


class View:
    def __init__(self, c, space, name, target, observer):
        self.c, self.name = c, name
        self.key = dict(space=space, observer=observer, viewId=name)
        self.args = dict(self.key, id=target, editor=f"ct.{name}.editor/main")
        c.call("view.create", **self.key, id=target)

    def set(self, **changes):
        settings = dict(SETTINGS[self.name], **changes)
        result = self.c.call("view", **self.args, settings=settings)["settings"]
        assert all(result[k] == v for k, v in settings.items()), (self.name, settings, result)

    def shot(self):
        return self.c.call("observe", **self.args, request=SIZE, delivery=dict(encoding="rgba"))

    def pick(self, field, expected):
        """Inspect the actual down event. Binding a pin creates a draft that we cancel."""
        shot = self.shot()
        restore = self.name == "puppet" and not shot["view"]["handles"]
        if restore:
            # The plain comparison excludes handles. Editing requires visible handles.
            self.set(**dict(shot["view"], handles=True))
            shot = self.shot()
        assert shot["pointer"] and not shot["preview"] and shot["observation"] > 0
        stroke = dict(self.key, observation=shot["observation"])
        draft = self.c.call("pointer", **stroke, phase="down", **CENTER, includeValues=self.name == "puppet")
        if field == "layer" and self.name == "puppet":
            assert len(draft["values"]["pins"]) == 3
            value = draft["values"]["pins"][-1]["layer"]
        elif field == "pin":
            value, = [p["$id"] for p in draft["values"]["pins"] if p["keys"]]
        else:
            preview = self.shot()
            assert preview["preview"]
            value = preview["view"][field]
        assert self.c.call("pointer", **stroke, phase="cancel")["cancelled"]
        if restore:
            self.set(**dict(shot["view"], handles=False))
        assert value == expected, (self.name, field, expected, value)
        return value

    def blocked(self, **changes):
        from client import ToolError

        self.set(**changes)
        stroke = dict(self.key, observation=self.shot()["observation"])
        try:
            self.c.call("pointer", **stroke, phase="down", **CENTER)
        except ToolError as error:
            assert error.payload["err"] == "PluginFailed" and "隐藏" in str(error), error
            return
        self.c.call("pointer", **stroke, phase="cancel")
        raise AssertionError((self.name, "隐藏对象仍能编辑", changes))


def member(name, key):
    return "part-" + key if name == "rig" else key


def check_views(owner, a, b, space, name, ids, work):
    first = View(a, space, name, ids[0], "甲")
    second = View(b, space, name, ids[0], "乙")
    front, back = member(name, "front"), member(name, "back")
    field = dict(canvas="layer", space="selected", rig="part", puppet="layer")[name]
    reference = outputs(owner, space, name, ids, work)
    color(reference, "front")
    for view in (first, second):
        view.set()
        assert pixels(view.shot()) == reference, name
    first.set(hidden=front)
    behind = pixels(first.shot())
    color(behind, "back")
    assert pixels(second.shot()) == reference
    hits = dict(hiddenFront=first.pick(field, back), unfilteredPeer=second.pick(field, front))
    assert outputs(owner, space, name, ids, work) == reference
    first.set(solo=back)
    assert pixels(first.shot()) == behind
    hits["soloBack"] = first.pick(field, back)
    second.set(solo=front)
    isolated = pixels(second.shot())
    color(isolated, "front")
    assert isolated != reference and pixels(first.shot()) == behind
    assert outputs(owner, space, name, ids, work) == reference
    first.set(hidden=back, solo=back)
    assert not any(pixels(first.shot())[3::4]), name
    details = {}
    if name == "canvas":
        first.set(hidden=front, tool="pick")
        details["pickedColor"] = first.pick("color", COLORS["back"])
        for tool in ("paint", "erase", "fill"):
            first.blocked(hidden=front, layer=front, tool=tool)
    if name == "rig":
        first.blocked(hidden=front, tool="joint", part=front)
    if name == "puppet":
        first.blocked(hidden=front, layer=front, handles=True)
        first.blocked(hidden=front, rigTool="pose", pin="pin-front", handles=True)
        first.set(rigTool="pose", handles=True)
        first.pick("pin", "pin-front")
        handles = pixels(first.shot())
        for setting in (dict(hiddenPin="pin-front"), dict(soloPin="pin-back")):
            first.set(rigTool="pose", handles=True, **setting)
            first.pick("pin", "pin-back")
            shown = pixels(first.shot())
            assert shown != handles and shown != reference
            first.set(rigTool="pose", **setting)
            assert pixels(first.shot()) == reference
        # Pressing an unselected visible handle without moving must only select it.
        first.set(hidden=front, rigTool="pose", handles=True, pin="")
        shot = first.shot()
        assert shot["view"]["pin"] == ""
        stroke = dict(first.key, observation=shot["observation"], x=W * PIN_X["back"], y=H / 2)
        a.call("pointer", **stroke, phase="down")
        result = a.call("pointer", **stroke, phase="up")
        assert result["revision"] == shot["revision"]
        assert first.shot()["view"]["pin"] == "pin-back"
        assert a.call("view.attach", **first.key)["focus"] == dict(path="/pins", keys=["pin-back"])
        details["clickedPin"] = dict(key="pin-back", revision=result["revision"])
    a.call("view.close", **first.key)
    assert pixels(second.shot()) == isolated
    hits["afterPeerClosed"] = second.pick(field, front)
    b.call("view.close", **second.key)
    return dict(target=ids[0], consumer=ids[1], full=digest(reference), hiddenFront=digest(behind),
                soloFront=digest(isolated), picked=hits, **details)


def work_edits(c, work):
    """Use a separate space for actual writes, including removal and undo."""
    space = c.call("blank")["space"]
    ids = fixture(c, space)
    canvas, rig = ids["canvas"][0], ids["rig"][0]

    def write(target, path, value):
        rev = c.call("state", space=space)["revision"]
        result = c.call("patch", space=space, id=target, revision=rev,
                        patches=[dict(op="replace", path=path, value=value)])
        assert result["revision"] == rev + 1

    # Explicit artwork edits must propagate to downstream consumers and files.
    write(canvas, "/layers/@front/visible", False)
    for kind in ("canvas", "puppet"):
        color(outputs(c, space, kind, ids[kind], work), "back")
    c.call("undo", space=space)
    write(rig, "/parts/@part-front/hidden", True)
    color(outputs(c, space, "rig", ids["rig"], work), "back")
    color(outputs(c, space, "canvas", ids["canvas"], work), "front")
    c.call("undo", space=space)

    # Moving back to the press point commits that last position, not the
    # intermediate drag draft. A click without any drag was checked above.
    puppet_id = ids["puppet"][0]
    pose = View(c, space, "puppet", puppet_id, "动画")
    pose.set(hidden="front", rigTool="pose", handles=True)
    original = c.call("read", space=space, id=puppet_id)["value"]
    shot = pose.shot()
    gesture = dict(pose.key, observation=shot["observation"], y=H / 2)
    x = W * PIN_X["back"]
    c.call("pointer", **gesture, phase="down", x=x)
    draft = c.call("pointer", **gesture, phase="drag", x=W * .51, includeValues=True)
    assert abs(draft["values"]["pins"][0]["keys"][0]["x"] - .51) < 1e-9
    up = c.call("pointer", **gesture, phase="up", x=x)
    assert up["revision"] == shot["revision"] + 1
    back, front = c.call("read", space=space, id=puppet_id)["value"]["pins"]
    final, = back["keys"]
    assert abs(final["x"] - PIN_X["back"]) < 1e-9 and final["y"] == .5 and final["t"] == 0
    assert front == original["pins"][1]
    c.call("undo", space=space)
    assert c.call("read", space=space, id=puppet_id)["value"] == original

    # Clipping still consumes the hidden layer's alpha without showing its colour.
    rows = layers()
    rows[0]["opacity"], rows[1]["clip"] = .5, True
    board = c.call("create", space=space, plugin="ct.canvas", values=dict(layers=rows))["id"]
    view = View(c, space, "canvas", board, "甲")
    view.set(hidden="back")
    color(pixels(view.shot()), "front", alpha=128)
    view.pick("layer", "front")
    view.set(solo="front")
    color(pixels(view.shot()), "front", alpha=128)

    # Keep keys while moving rows, omit the key for the same-named replacement.
    rows = c.call("read", space=space, id=board)["value"]["layers"]
    rows[0].update(opacity=1)
    rows[1].update(clip=False)
    rows.reverse()
    write(board, "/layers", rows)
    color(pixels(view.shot()), "front")
    view.pick("layer", "front")
    view.set(hidden="back", solo="front")
    rows[0] = dict(name="同名", strokes=layers()[1]["strokes"])
    write(board, "/layers", rows)
    shot = view.shot()
    assert shot["view"]["hidden"] == "back" and shot["view"]["solo"] == ""
    c.call("undo", space=space)
    assert view.shot()["view"]["solo"] == ""
    # A different source can reuse the very same published layer keys. Use a
    # puppet without bound pins so the work has no member references to rebind.
    empty = c.call("create", space=space, plugin="ct.puppet", values=dict(source=canvas))["id"]
    puppet = View(c, space, "puppet", empty, "甲")
    puppet.set(hidden="back", solo="front")
    write(empty, "/source", board)
    switched = puppet.shot()["view"]
    assert switched["hidden"] == switched["solo"] == ""
    return dict(dragX=[PIN_X["back"], .51, final["x"]], visibleAfterReorder="front",
                clearedAfterDelete=shot["view"]["solo"],
                afterSourceChange=[switched["hidden"], switched["solo"]])


def controls(targets):
    return {row["id"]: row for row in json.loads(targets.read_bytes())}


def stage(targets):
    return surface(controls(targets), "image/stage")


def screen_color(path, targets, expected, minimum=24 * 24 // 2):
    # Work in device pixels, using the current visible surface. Mesh lines can
    # cover individual pixels, so check a central 24×24 patch.
    p = stage(targets)["pixels"]
    x, y = p["x"] + p["w"] // 2, p["y"] + p["h"] // 2
    raw = subprocess.check_output(["ffmpeg", "-nostdin", "-v", "error", "-i", path, "-vf",
                                   f"crop=24:24:{x-12}:{y-12}", "-frames:v", "1", "-f", "rawvideo",
                                   "-pix_fmt", "rgba", "pipe:1"], timeout=15)
    rgb = bytes.fromhex(expected[1:] + "ff")
    count = sum(raw[i:i+4] == rgb for i in range(0, len(raw), 4))
    assert count > minimum, (path, x, y, expected, count)
    return dict(center=[x, y], color=expected, pixels=count)


def desktop(gui, env, connect, name, ids, work, proof, revision):
    target = ids[name][0]
    front, back = member(name, "front"), member(name, "back")
    suffix = f":#{ids['canvas'][0]}/layers" if name == "puppet" else ""
    before, after = work / f"{name}-before.json", work / f"{name}-after.json"
    ready, measure = work / f"{name}-ready.json", work / f"{name}-measure.json"
    picked_front, menu = work / f"{name}-picked.json", work / f"{name}-menu.json"
    full, hidden = work / f"{name}-before.png", proof / f"{name}-hidden.png"
    steps = ["resize:1740x840", "live:0.45"]
    if name == "space":
        steps += ["id:canvas/ct.space.editor/main", "live:0.35"]
    if name == "canvas":
        steps += ["id:view/option/tool/select"]
    if name == "puppet":
        steps += ["id:view/option/rigTool/bind"]
    cmd = [gui, "--studio", "--silent", "--environment", ENV, "--id", str(target),
           f"--nanoui-snapshot={work}/last.png"]
    probe = [*steps, f"targets:{measure}"]
    subprocess.run([*cmd, "--nanoui-script=" + ";".join(probe)], env=env, cwd=work, timeout=40,
                   check=True, stdout=subprocess.PIPE)
    hit = point(stage(measure), .5, .5)
    steps += [f"targets:{before}", f"snap:{full}"]
    if name != "puppet":
        # The inspector initially selects the first row (back). Start on the
        # front row so a missed click after hiding it cannot pass this test.
        steps += ["at:" + hit, "live:0.25", f"targets:{picked_front}"]
    steps += ["id:view/field/hidden", f"targets:{menu}",
              f"id:view/option/hidden{suffix}/{front}", "live:0.4", f"targets:{after}", f"snap:{hidden}",
              "id:view/field/solo", f"id:view/option/solo{suffix}/{back}", "live:0.3"]
    if name == "puppet":
        # A draft pin is visible only if bound to the visible layer. Cancel it.
        draft = proof / "puppet-draft.png"
        steps += ["down:" + hit, "live:0.35", f"snap:{draft}", "key:escape", "up"]
    else:
        steps += ["at:" + hit]
    steps += ["live:0.25", f"targets:{ready}", "live:1.5"]
    proc = subprocess.Popen([*cmd, "--nanoui-script=" + ";".join(steps)], env=env, cwd=work, stdout=subprocess.PIPE)
    try:
        deadline = time.monotonic() + 40
        while not ready.exists():
            assert time.monotonic() < deadline and proc.poll() is None, (name, proc.returncode)
            time.sleep(.02)
        with connect() as c:
            space = c.call("open", environment=ENV)["space"]
            window, = c.call("view.list", space=space)["views"]
            key = dict(space=space, observer=window["observer"], viewId=window["viewId"])
            c.call("view.attach", **key)
            state = c.call("state", **key)["view"]
            assert state["editor"] == f"ct.{name}.editor/main", state
            settings = state["settings"]
            assert (settings["hidden"], settings["solo"]) == (front, back), state
            if name != "puppet":
                field = dict(canvas="layer", rig="part", space="selected")[name]
                assert settings[field] == back, state
            other = View(c, space, name, target, "复核")
            other.set()
            color(pixels(other.shot()), "front")
            assert c.call("state", **key)["view"] == state
            assert c.call("state", space=space)["revision"] == revision
        stdout, _ = proc.communicate(timeout=12)
        assert proc.returncode == 0
        final = json.loads(stdout)
        assert not final["message"] and final["revision"] == revision, final
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=10)
    assert all(point(stage(p), .5, .5) == hit for p in (before, after, ready)), name
    choices = controls(menu)
    labels = [choices[f"view/option/hidden{suffix}/{key}"]["label"] for key in (front, back)]
    assert labels[0] != labels[1], (name, labels)
    if name == "space":
        assert controls(picked_front)["view/field/selected"]["value"] == labels[0]
    elif name != "puppet":
        collection = "layers" if name == "canvas" else "parts"
        assert controls(picked_front)[f"row/{collection}/@{front}"]["selected"]
        assert controls(ready)[f"row/{collection}/@{back}"]["selected"]
    picked = screen_color(draft, after, "#FFC537", 20) if name == "puppet" else settings[field]
    return dict(before=screen_color(full, before, COLORS["front"]), hidden=screen_color(hidden, after, COLORS["back"]),
                labels=labels, observed=[settings["hidden"], settings["solo"]], picked=picked)


def exercise(base, plugins, work, proof):
    sys.path.insert(0, str(base / "SDK"))
    from client import Client, install_services

    gui = base / app / binary
    host = gui.with_name("cutrans-headless")
    seal = json.loads((base / "frozen.json").read_bytes())
    assert sha(gui) == seal["binary"] and sha(host) == seal["headless"]
    assert sha(base / "SDK/client.py") == seal["sdk"]["client.py"]
    home = work / "home"
    env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/",
               CUTRANS_HOME=str(home))
    env.pop("CUTRANS_RUNTIME", None)
    launch = dict(exe=host, settings=dict(env=env, cwd=work))
    services = install_services(host, home, plugins, env=env, services=["gui", "mcp"])

    def connect():
        c = Client(host, home=home, mode="attach")
        c.env = env
        return c

    folder = home / "Environments" / ENV
    with Peer(launch, "serve") as owner:
        packages = install_packages(owner, plugins, *(f"ct.{n}.editor" for n in SETTINGS),
                                    "ct.canvas.image", "ct.puppet.video", "ct.picture")
        owner.call("env.create", environment=ENV)
        space = owner.call("open", environment=ENV)["space"]
        ids = fixture(owner, space)
        owner.call("env.flush", space=space)
        stamp, revision = disk.stamp(folder), owner.call("state", space=space)["revision"]
        assert stamp
        with connect() as a, connect() as b:
            views = {name: check_views(owner, a, b, space, name, pair, work) for name, pair in ids.items()}
            controls = work_edits(a, work)
        assert owner.call("state", space=space)["revision"] == revision
    windows = {name: desktop(gui, env, connect, name, ids, work, proof, revision) for name in ids}
    with Peer(launch, "run", "--isolated") as fresh:
        space = fresh.call("open", environment=ENV)["space"]
        for name, pair in ids.items():
            assert digest(outputs(fresh, space, name, pair, work)) == views[name]["full"]
    assert disk.stamp(folder) == stamp
    return dict(version=seal["version"], desktop=seal["binary"], headless=seal["headless"],
                revision=revision, files=len(stamp), sample=SIZE,
                packages={n: sha(plugins / (n + ".cti")) for n in sorted(packages.union(services))},
                views=views, controls=controls, windows=windows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, default=release)
    parser.add_argument("--plugins", type=Path)
    args = parser.parse_args()
    base = args.release.resolve()
    proof = Path(os.environ["CUTRANS_PROOF_DIR"]) / "visibility"
    proof.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        report = exercise(base, (args.plugins or base / "Plugins").resolve(), Path(tmp), proof)
    save(proof / "visibility.json", report)
    print("PASS 画布、三维和两种木偶的本视图隐藏、独显与拾取，作品和引用输出未改变", proof)
