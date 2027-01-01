"""Reject ambiguous NanoUI targets and select exact objects without guessing geometry."""
import argparse
import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services
from sdk_fixture import timed_dial
from desktop.geometry import plot_point, surface

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools"))
from freeze import app, binary, compiler, headless, kit, release, save, sha, verify
import disk


def check(work, proof, desktop, host, runtime, sdk):
    sys.path.insert(0, str(sdk))
    from client import Client

    home = work / "profile"
    env = dict(os.environ, HOME=str(work), TMPDIR=str(work) + "/", CFFIXED_USER_HOME=str(work),
               CUTRANS_HOME=str(home), CUTRANS_RUNTIME=str(runtime))
    label = "刻度盘"
    environment = "语义定位"
    snapshot = home / "Environments" / environment
    report = dict(desktop=sha(desktop), host=sha(host), selections={}, rejected={})

    prepare_services(host, home, env=env)
    def connection():
        c = Client(host, home=home, mode="isolated")
        c.env.update(env)
        return c

    # Package the public examples in isolation, deliberately sharing a
    # translated title across two different plugins and their instances.
    with connection() as c:
        for name in ("demo.scale", "demo.dial"):
            folder = timed_dial(sdk, work) if name == "demo.dial" else shutil.copytree(sdk / "example" / name, work / name)
            manifest = folder / "plugin.json"
            doc = json.loads(manifest.read_bytes())
            doc["title"] = label
            save(manifest, doc)
            path = work / (name + ".cti")
            dependencies = ["--lib", work / "demo.scale"] if name == "demo.dial" else []
            subprocess.run([sys.executable, "-B", sdk / "pack.py", folder, path, *dependencies],
                           check=True, cwd=work, env=env, stdout=subprocess.DEVNULL)
            c.call("install", path=str(path))
        c.call("env.create", environment=environment)

    def stamp():
        return disk.stamp(snapshot)

    def stage(name, script, *, failure=None, edit=False, keep=False):
        before = stamp()
        target_file = work / (name + ".json")
        image = (proof if keep else work) / (name + ".png")
        command = [desktop, "--studio", "--silent", "--environment", environment,
                   "--nanoui-dark", f"--nanoui-snapshot={image}",
                   f"--nanoui-script={script};targets:{target_file}"]
        p = subprocess.run(command, cwd=work, env=env, capture_output=True, text=True, timeout=60)
        if not edit:
            assert before == stamp(), name
        if failure:
            assert p.returncode and failure in p.stderr, (name, p.stdout, p.stderr)
            assert not target_file.exists(), f"{name} failure did not stop subsequent steps"
            report["rejected"][name] = failure
            return p.stderr
        assert p.returncode == 0, (name, p.stdout, p.stderr)
        state = json.loads(p.stdout)
        assert not state["message"] and state["zone"] == "space", state
        entries = json.loads(target_file.read_bytes())
        rows = {row["id"]: row for row in entries}
        assert len(rows) == len(entries), entries
        report["selections"][name] = dict(id=state["id"], revision=state["revision"],
                                          selected=[key for key, row in rows.items() if row["selected"]])
        return state, rows

    # A library has no composition to create, so the chooser never offers it.
    state, items = stage("chooser", "id:composition/new")
    assert "plugin/demo.scale" not in items, items
    row = items["plugin/demo.dial"]
    assert (row["scope"], row["role"], row["action"]) == ("create", "button", "createComposition"), row
    assert row["available"] and row["hint"] and row["label"] == label and row["value"] == "demo.dial", row
    for i in (1, 2):
        state, items = stage(f"new-{i}", "id:composition/new;id:plugin/demo.dial", edit=True)
        assert state["id"] == state["revision"] == i, state
        assert items[f"composition/{i}"]["selected"]
    candidates = stage("same-title", f"click:{label};id:composition/new", failure="AmbiguousTarget")
    for key in ("composition/1", "composition/2"):
        assert "id:" + key in candidates, candidates
    stage("bad-id", "id:composition/20", failure="TargetNotFound")
    state, items = stage("both", "id:composition/1;resize:1140x742;id:composition/2",
                         keep=True)
    assert state["id"] == state["revision"] == 2
    for key, scope, role, action in (
        ("composition/2", "sidebar", "row", "openComposition"),
        ("composition/new", "sidebar", "button", "openCreate"),
    ):
        row = items[key]
        assert (row["scope"], row["role"], row["action"]) == (scope, role, action), row
        assert row["available"] and row["enabled"] and row["rect"]["w"] > 0
        if action != "openCreate":
            assert row["selected"] and row["hint"] and row["label"] == label, row
    assert not items["composition/1"]["selected"]
    report["visible"] = list(items.values())
    # The ruler shares the monitor column at both widths. Only transport
    # moves under the property pane. Exercise the actual ruler after reflow.
    report["reflow"] = {}
    narrow = "id:composition/2;id:transport/seek;type:2.75;key:enter;resize:787x589"
    for case, script in (("narrow", narrow), ("wide", narrow + ";resize:1140x742")):
        state, targets = stage(case, script, keep=case == "narrow")
        assert (state["id"], state["revision"], state["time"]) == (2, 2, 2.75), state
        assert float(targets["transport/ruler"]["value"].split()[0]) == state["time"]
        monitor = surface(targets, "image/stage")["rect"]
        keys = ("transport/ruler", "transport/play", "transport/seek", "field/amount")
        assert all(targets[k]["available"] and targets[k]["enabled"] for k in keys)
        ruler, play, seek, amount = (targets[k]["rect"] for k in keys)
        assert monitor["y"] + monitor["h"] <= ruler["y"] and ruler["y"] + ruler["h"] <= play["y"]
        axis = targets["transport/ruler"]["plot"]
        assert axis["mapping"] == "linear" and (axis["a"], axis["b"]) == (0, 10), axis
        for dim in ("x", "w"):
            assert axis[dim] == ruler[dim] == monitor[dim], (axis, ruler, monitor)
        assert axis["x"] + axis["w"] <= amount["x"], (axis, amount)
        click = plot_point(targets["transport/ruler"], 0.75)
        after, rows = stage(case + "-pick", script + ";at:" + click)
        assert (after["time"], after["id"], after["revision"]) == (7.5, 2, 2), after
        assert rows["transport/ruler"]["plot"] == axis, rows["transport/ruler"]
        assert (seek["x"] > amount["x"]) == (case == "narrow"), targets["transport/seek"]
        remove = targets["composition/delete"]
        assert remove["available"] and remove["enabled"], remove
        assert remove["pixels"] == remove["visiblePixels"] and not remove["occludedPixels"], remove
        report["reflow"][case] = dict(t=state["time"], monitor=monitor, ruler=ruler, seek=seek, amount=amount,
                                      plot=axis, clicked=after["time"],
                                      deletePixels=remove["pixels"], deleteVisiblePixels=remove["visiblePixels"])
    with connection() as c:
        space = c.call("open", environment=environment)["space"]
        c.call("rename", space=space, id=2, title="改名以后", revision=2)
    state, items = stage("renamed", "id:composition/1;id:composition/2")
    assert state["id"] == 2 and state["revision"] == 3 and items["composition/2"]["label"] == "改名以后"
    state, items = stage("unique", "click:改名以后")
    assert state["id"] == 2 and items["composition/2"]["selected"]
    search = "click:查找合成;type:改名"
    stage("filtered", search + ";id:composition/1", failure="TargetNotFound")
    state, items = stage("remaining", search + ";id:composition/2")
    assert state["id"] == 2 and "composition/1" not in items and state["revision"] == 3
    print("PASS stable targets, duplicate titles, resize, rename, filtering and no writes on selection")
    verify_fields(work, sdk, env, connection, stage, environment)
    save(proof / "identity.json", report)


def verify_fields(work, sdk, env, connection, stage, environment):
    # This third-party example deliberately reuses both labels and row keys
    # at different levels in two separate branches of the same composition.
    folder = shutil.copytree(ROOT / "examples/compositions/beam", work / "gallery.beam")
    package = work / "gallery.cti"
    subprocess.run([sys.executable, "-B", sdk / "pack.py", folder, package],
                   check=True, cwd=work, env=env, stdout=subprocess.DEVNULL)
    with connection() as c:
        c.call("install", path=str(package))

    def read():
        with connection() as c:
            space = c.call("open", environment=environment)["space"]
            return c.call("read", space=space, id=3, path="")["value"]

    state, rows = stage("gallery", "id:composition/new;id:plugin/gallery.beam;id:tab/stage", edit=True)
    assert state["id"] == 3 and state["revision"] == 4
    # The same desktop must drop the time controls for a static value format.
    assert not {"transport/seek", "transport/play", "transport/ruler"}.intersection(rows), rows
    original = read()
    lamps = "/zones/@north/stands/@front/lamps"
    level = lamps + "/@fill/level"
    open_gallery = "resize:1280x800;id:composition/3"
    select = open_gallery + ";id:row/zones/@north;id:row/zones/@north/stands/@front;id:row" + lamps + "/@fill"
    state, items = stage("nested", select, keep=True)
    assert state["revision"] == 4
    paths = ["/zones", "/zones/@north/stands", lamps]
    for path in paths:
        for action in ("up", "down", "add", "remove"):
            row = items["list/" + action + path]
            assert row["action"] == action and row["scope"] == "inspector"
            assert row["rect"]["w"] == row["rect"]["h"] == 26, row
    assert items["list/remove" + lamps]["available"]
    assert items["row" + lamps + "/@fill"]["selected"]
    assert items["field" + level]["value"] == "46 %"
    for label, keys in (("上移", ["list/up" + path for path in paths]),
                        ("撤销", ["studio/undo", "inspector/undo"]),
                        ("重做", ["studio/redo", "inspector/redo"])):
        candidates = stage("duplicate-" + label, select + ";click:" + label, failure="AmbiguousTarget")
        for key in keys:
            assert "id:" + key + " " in candidates, candidates
    stage("other-branch", select + ";id:row/zones/@south;id:field" + level, failure="TargetNotFound")
    stage("wrong-source", open_gallery + ";id:field/cue/stand;id:option/cue/stand:/zones/@south/stands/front",
          failure="TargetNotFound")
    assert read() == original

    state, items = stage("move-and-edit", select + ";id:list/up" + lamps + ";id:inspector/undo;id:inspector/redo"
                         + ";resize:1280x920;id:field" + level + ";type:73;key:enter", edit=True)
    assert state["revision"] == 8 and items["field" + level]["value"] == "73 %"
    expected = copy.deepcopy(original)
    north = expected["zones"][0]["stands"][0]["lamps"]
    north.reverse()
    assert north[0]["$id"] == "fill"
    north[0]["level"] = 73
    assert read() == expected

    state, _ = stage("change-source", open_gallery + ";id:field/cue/zone;id:option/cue/zone/south"
                     + ";id:field/cue/stand;id:option/cue/stand:/zones/@south/stands/front"
                     + ";id:field/cue/lamp;id:option/cue/lamp:/zones/@south/stands/@front/lamps/fill", edit=True)
    assert state["revision"] == 11
    expected["cue"] = dict(zone="south", stand="front", lamp="fill")
    assert read() == expected
    state, _ = stage("narrow-remove", select + ";id:list/remove" + lamps, edit=True)
    assert state["revision"] == 12
    north.pop(0)
    assert read() == expected
    print("PASS three nested toolbars at 1280x800, keyed reorder, undo/redo, typed edit, scoped menus and removal")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--desktop", type=Path, default=release / app / binary)
    p.add_argument("--host", type=Path)
    p.add_argument("--runtime", type=Path, default=release / "Runtime" / compiler)
    args = p.parse_args()
    desktop = args.desktop.resolve()
    host = (args.host or desktop.with_name(headless.name)).resolve()
    runtime = args.runtime.resolve()
    frozen = any(f.is_relative_to(release) for f in (desktop, host, runtime))
    if frozen:
        verify()
    proof = Path(os.environ["CUTRANS_PROOF_DIR"]) / "identity"
    proof.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as temp:
        work = Path(temp)
        sdk = shutil.copytree(release / "SDK" if frozen else kit, work / "sdk")
        check(work, proof, desktop, host, runtime, sdk)
    if frozen:
        verify()


if __name__ == "__main__":
    main()
