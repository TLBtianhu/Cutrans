"""Exercise two replaceable Zig editors using only a release, in a managed task."""

from hashlib import sha256
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
RELEASE = Path(sys.argv[1]).resolve()
SDK = RELEASE / "SDK"
BIN = RELEASE / "Cutrans 0.49.app/Contents/MacOS"
HOST, DESKTOP = BIN / "cutrans-headless", BIN / "cutrans"
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"])
sys.path.insert(0, str(SDK))
from client import Client, install_services

BRIDGE, RANGE = "twin.bridge", "twin.range"
A, B = "twin.section/rise", "twin.plan/span"
PACKAGES = (BRIDGE, RANGE, A.split("/")[0], B.split("/")[0])
NAME, VIEW = "拱桥试绘", "bridge"
OWNER = dict(observer="builder", viewId="plans")


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def compile_packages(tmp):
    built = {}
    for pkg in PACKAGES:
        destination = tmp / (pkg + ".cti")
        command = [sys.executable, "-B", SDK / "pack.py", ROOT / pkg, destination]
        if pkg not in (BRIDGE, RANGE):
            command.extend(["--lib", ROOT / BRIDGE, "--lib", ROOT / RANGE])
        subprocess.run(command, cwd=tmp, check=True)
        built[pkg] = destination
    return built


def section(ceiling, guides):
    return dict(ceiling=ceiling, guides=guides)


def plan(guides, pan):
    return dict(guides=guides, pan=pan)


def extent(first, width=40):
    return dict(first=first, width=width)


def shared(window):
    return {"bridge": {"type": "twin.range/extent", "value": window}}


def display(editor):
    return {"desktop": {"type": "ct.gui/desk", "value": {"source": editor, "aspect": 0}}}


def verify_value(c, s, i, span, rise):
    result = c.call("observe", space=s, id=i, stats=True)
    expected = dict(span=span, rise=rise, area=span * rise * 2 / 3, slopeAtStart=4 * rise / span)
    assert result["format"] == "twin.profile"
    output = result["value"]
    assert output.keys() == expected.keys()
    for key, value in expected.items():
        assert math.isclose(output[key], value, abs_tol=1e-8), (result, expected)
    return {"value": output, "revision": result["revision"]}


def resume(c, i, missing=None):
    space = c.call("open", environment=NAME)["space"]
    key = dict(space=space, **OWNER)
    report = c.call("view.resume", space=space)
    page, = report["views"]
    assert page["name"] == VIEW and page["id"] == i
    assert all(page[k] == value for k, value in key.items())
    expected = [ed for ed in (A, B) if ed != missing]
    assert c.call("editors", space=space, id=i)["editors"] == expected
    warnings = report["warnings"]
    if missing:
        assert warnings and all(w["subject"] == missing and w["code"] == "MissingPackage"
                                and w["preserved"] for w in warnings), warnings
    else:
        assert not warnings, warnings
    return key, warnings


def draw(c, key, i, editor, private, window, scale=1):
    shot = c.call("observe", **key, id=i, editor=editor,
                  request=dict(width=960, height=512, scale=scale),
                  delivery={"encoding": "none"})
    binding = "distance" if editor == A else "extent"
    assert shot["view"] == {**private, binding: window}, shot["view"]
    assert shot["pointer"] and not shot["preview"]
    check_axis(shot["plot"], window)
    return shot


def check_axis(plot, window):
    assert plot["mapping"] == "linear" and plot["a"] == window["first"], plot
    assert plot["b"] == window["first"] + window["width"], plot


def stroke(c, key, shot, start, end, *, cancel=False):
    p = shot["plot"]
    handle = dict(**key, observation=shot["observation"])
    for phase, (x, y) in (("down", start), ("drag", end), ("up", end)):
        if phase == "up" and cancel:
            assert c.call("pointer", **handle, phase="cancel")["cancelled"]
            return
        response = c.call("pointer", **handle, phase=phase,
                          x=p["x"] + x * p["w"], y=p["y"] + y * p["h"])
        if phase != "up":
            assert response["preview"]


def desktop(tmp, label, editor, window, *, steps="", dark=False, narrow=False):
    query = tmp / f"{label}.json"
    png = tmp / f"{label}.png"
    size = "840x600" if narrow else "1240x740"
    script = f"resize:{size};id:resume/{NAME};live:0.2;{steps}live:0.15;targets:{query}"
    proc = subprocess.run(
        [DESKTOP, "--studio", "--silent", *(["--nanoui-dark"] if dark else []),
         f"--nanoui-snapshot={png}", f"--nanoui-script={script}"],
        text=True, capture_output=True, timeout=45)
    assert proc.returncode == 0, (proc.stderr[-2000:], proc.stdout[-1200:])
    status = json.loads(proc.stdout)
    assert all(status[k] == value for k, value in OWNER.items()), status
    assert status["zone"] == "space" and not status["layoutIssue"], status
    controls = {target["id"]: target for target in json.loads(query.read_bytes())}
    stage = controls["image/stage"]
    assert stage["available"] and stage["label"] == editor, stage
    check_axis(stage["plot"], window)
    info = {k: status[k] for k in ("id", "revision", "observer", "viewId", "view", "message")}
    info.update(plot=stage["plot"], label=stage["label"], size=size, dark=dark)
    info["fields"] = {t: row["value"] for t, row in controls.items() if t.startswith("view/field/")}
    print(label, info)
    return info, stage, png


def gui_point(stage, u, v):
    p = stage["plot"]
    x, y = round(p["x"] + u * p["w"]), round(p["y"] + v * p["h"])
    scale = stage["deviceScale"]

    def inside(rect):
        return (rect["x"] <= x * scale < rect["x"] + rect["w"] and
                rect["y"] <= y * scale < rect["y"] + rect["h"])

    assert inside(stage["visiblePixels"]) and not any(inside(r) for r in stage["occludedPixels"])
    return x, y


def run(tmp):
    home = tmp / "profile"
    os.environ.update(CUTRANS_HOME=str(home), TMPDIR=str(tmp), CUTRANS_SCRATCH_DIR=str(tmp))
    os.chdir(tmp)
    packages = compile_packages(tmp)
    services = install_services(HOST, home, RELEASE / "Plugins", services=["mcp", "gui"])
    proof = dict(host=digest(HOST), desktop=digest(DESKTOP), client=digest(SDK / "client.py"),
                 release=RELEASE.name, services=services,
                 packages={k: digest(v) for k, v in packages.items()})
    screenshots = {}
    path = home / "Views" / (VIEW + ".view")
    environment = home / "Environments" / NAME
    manifest = environment / "environment.json"

    def session():
        return Client(HOST, home=home, mode="isolated")

    def saved():
        doc = json.loads(path.read_bytes())
        assert doc["uid"] == uid and doc["active"] == main
        assert doc["entries"]["overview"] == overview
        return doc["entries"][main]

    def show(label, editor, window, **opts):
        result, stage, image = desktop(tmp, label, editor, window, **opts)
        assert result["id"] == i
        proof[label] = result
        screenshots[label] = image
        return stage

    # Set the same typed range through two different binding names.
    start, shifted = extent(-3), extent(-8)
    initial_a, initial_b = section(16, True), plan(True, True)
    with session() as c:
        for pkg, archive in packages.items():
            receipt = c.call("install", path=str(archive))
            assert receipt["name"] == pkg
        c.call("env.create", environment=NAME)
        s = c.call("open", environment=NAME)["space"]
        i = c.call("create", space=s, plugin=BRIDGE)["id"]
        cut = environment / "Compositions" / f"{i}.cut"
        proof["initial"] = verify_value(c, s, i, 24, 6)
        k = dict(space=s, **OWNER)
        c.call("view.create", **k, id=i, states=display(A))
        main = c.call("view.entries", **k)["active"]
        c.call("view", **k, id=i, editor=A, settings=dict(**initial_a, distance=start))
        c.call("view", **k, id=i, editor=B, settings=initial_b)
        # A second stored entry makes it possible to catch a rewrite of inactive private data.
        c.call("view.store", **k, entry="overview")
        c.call("view", **k, id=i, editor=A, settings=dict(**section(21, False), distance=extent(-16, 64)))
        c.call("view.recall", **k, entry=main)
        shot = draw(c, k, i, B, initial_b, start, scale=2)
        stroke(c, k, shot, (.5, .5), (.625, .5))
        draw(c, k, i, A, initial_a, shifted)
        draw(c, k, i, B, initial_b, shifted)
        proof["sharedPan"] = {"initial": start, "shifted": shifted}
        c.call("view", **k, id=i, editor=A)
        stroke(c, k, draw(c, k, i, A, initial_a, shifted), (.5, .2), (.5, .5), cancel=True)
        assert verify_value(c, s, i, 24, 6) == proof["initial"]
        stroke(c, k, draw(c, k, i, A, initial_a, shifted), (.5, .2), (.5, .5))
        proof["riseEdited"] = verify_value(c, s, i, 24, 8)
        assert proof["riseEdited"]["revision"] == proof["initial"]["revision"] + 1
        c.call("undo", space=s)
        proof["undo"] = verify_value(c, s, i, 24, 6)
        uid = c.call("view.save", **k, name=VIEW)["uid"]
        c.call("view.remember", space=s, items=[OWNER])
        c.call("view.flush")
        status = c.call("env.flush", space=s)
        assert not status["error"] and not status["pending"]
    overview = json.loads(path.read_bytes())["entries"]["overview"]
    assert overview["editors"][A] == section(21, False)
    baseline = digest(cut), digest(manifest)
    show("section", A, shifted, steps="id:view/field/guides;")
    changed_a = section(16, False)
    assert saved()["editors"] == {A: changed_a, B: initial_b}, saved()
    with session() as c:
        k, _ = resume(c, i)
        draw(c, k, i, A, changed_a, shifted)
        draw(c, k, i, B, initial_b, shifted)
        assert verify_value(c, k["space"], i, 24, 6) == proof["undo"]

    # Remove just the active section editor, edit the remaining view and reopen it.
    remaining, edited_b = extent(-5.5), plan(True, False)
    with session() as c:
        c.call("uninstall", plugin="twin.section")
        k, warnings = resume(c, i, A)
        s = k["space"]
        proof["missing"] = warnings
        assert c.call("view.read", **k)["name"] == VIEW
        assert verify_value(c, s, i, 24, 6) == proof["undo"]
        c.call("view", **k, id=i, editor=B, settings=edited_b)
        c.call("view.update", **k, states={**shared(remaining), **display(B)})
        draw(c, k, i, B, edited_b, remaining)
        c.call("view.flush")
    assert saved()["editors"] == {A: changed_a, B: edited_b}, saved()
    assert saved()["states"]["bridge"]["value"] == remaining
    proof["savedWhileMissing"] = saved()["editors"]
    assert baseline == (digest(cut), digest(manifest))
    proof["viewOnly"] = dict(cut=baseline[0], environment=baseline[1])
    stage = show("plan", B, remaining, dark=True)
    x, y = gui_point(stage, .65, .5)
    p = stage["plot"]
    span = p["a"] + (p["b"] - p["a"]) * (x - p["x"]) / p["w"]
    edited = show("span", B, remaining, dark=True, steps=f"at:{x},{y};")
    assert stage["plot"] == edited["plot"]
    assert "MissingPackage" in proof["span"]["message"] and A in proof["span"]["message"]
    proof["span"]["click"] = [x, y]
    assert saved()["editors"] == {A: changed_a, B: edited_b}
    with session() as c:
        k, _ = resume(c, i, A)
        proof["guiEdited"] = verify_value(c, k["space"], i, span, 6)
        assert proof["guiEdited"]["revision"] == proof["undo"]["revision"] + 1
        assert proof["span"]["revision"] == proof["guiEdited"]["revision"]
        c.call("env.flush", space=k["space"])
    updated = digest(cut), digest(manifest)
    assert baseline[0] != updated[0]
    assert list(json.loads(manifest.read_bytes())["plugins"]) == [BRIDGE]
    proof["dependencies"] = [BRIDGE]
    with session() as c:
        c.call("install", path=str(packages["twin.section"]))
        k, _ = resume(c, i)
        draw(c, k, i, A, changed_a, remaining)
        draw(c, k, i, B, edited_b, remaining)
        assert verify_value(c, k["space"], i, span, 6) == proof["guiEdited"]
    show("restored", A, remaining, steps="id:stage/previous;")
    assert not proof["restored"]["message"]
    assert proof["restored"]["fields"]["view/field/ceiling"] == "16.00 m"

    # No process owns this file. Edit one entry only, then open it with both clients.
    content = json.loads(path.read_bytes())
    page = content["entries"][main]
    final_window = extent(-7.125, 34.5)
    page["states"].update(shared(final_window))
    page["editors"] = {A: section(20, True), B: plan(False, True)}
    page["position"] = {"station": "west"}
    path.write_text(json.dumps(content, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    show("offline", A, final_window, narrow=True)
    assert proof["offline"]["fields"]["view/field/ceiling"] == "20.00 m"
    with session() as c:
        k, _ = resume(c, i)
        doc = c.call("view.read", **k)["document"]
        assert doc["position"] == page["position"]
        assert doc["editors"] == page["editors"]
        for ed in (A, B):
            draw(c, k, i, ed, page["editors"][ed], final_window)
        proof["afterText"] = dict(states=doc["states"], editors=doc["editors"],
                                  position=doc["position"], active=main)
        proof["final"] = verify_value(c, k["space"], i, span, 6)
        assert proof["final"] == proof["guiEdited"]
    assert saved()["editors"] == page["editors"]
    # Reverse the removal order. Finally remove both editors and the shared type.
    with session() as c:
        c.call("uninstall", plugin="twin.plan")
        k, proof["withoutPlan"] = resume(c, i, B)
        draw(c, k, i, A, page["editors"][A], final_window)
        assert verify_value(c, k["space"], i, span, 6) == proof["final"]
    with session() as c:
        c.call("uninstall", plugin="twin.section")
        c.call("uninstall", plugin=RANGE)
        s = c.call("open", environment=NAME)["space"]
        assert c.call("editors", space=s, id=i)["editors"] == []
        proof["calculationOnly"] = verify_value(c, s, i, span, 6)
        assert proof["calculationOnly"] == proof["final"]
    assert saved()["editors"] == page["editors"]
    assert updated == (digest(cut), digest(manifest))
    proof["unchangedAfterRecovery"] = dict(cut=updated[0], environment=updated[1])
    proof["inactiveEntryPreserved"] = True
    for name in ("section", "span", "offline"):
        image = screenshots[name]
        proof[name]["screenshot"] = image.name
        proof[name]["sha256"] = digest(image)
        (PROOF / image.name).write_bytes(image.read_bytes())
    (PROOF / "twin.json").write_text(json.dumps(proof, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("twin OK", proof["final"])


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as work:
        run(Path(work))
