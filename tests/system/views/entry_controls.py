"""Exercise the 0.49 personal entry controls on real offscreen NanoUI windows."""
import argparse
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from desktop import handover
import disk
from views.home import PANEL, RESUME, ROOT, app, binary, driver, headless, save

ENTRIES = [*PANEL, "id:viewFiles/entries"]


def store(name):
    return [*ENTRIES, "id:viewFiles/entry", "type:" + name, "id:viewFiles/store"]


def seek(seconds):
    return ["id:transport/seek", f"type:{seconds}", "key:enter"]


def prepare(sdk, connect, work, env):
    (first, second), _ = handover.prepare(sdk, connect, work, env)
    # Both entrances point to the same intermediate composition. They have
    # the same final edge, source, position and title. Only the full route differs.
    gate = work / "demo.visit"
    gate.mkdir()
    ref = dict(type="ref", format="demo.level", locate="identity")
    spec = dict(abi=49, name=gate.name, title="入口", requires=["demo.dial"], projection="demo.level",
                schema=dict(type="object", fields=dict(left=ref, right=ref)))
    save(gate / "plugin.json", spec)
    (gate / "plugin.zig").write_text("""
const ct = @import("cutrans");
export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    return c.read(@intFromFloat(c.number(values, "left")), c.request());
}
""")
    archive = work / (gate.name + ".cti")
    subprocess.run([sys.executable, "-B", sdk / "pack.py", gate, archive,
                    "--lib", work / "demo.dial", "--lib", sdk / "example/demo.scale"],
                   cwd=work, env=env, check=True, stdout=subprocess.DEVNULL)
    with connect("isolated") as c:
        c.call("install", path=str(archive))
        space = c.call("open", environment=handover.NAME)["space"]

        def visit(source):
            return c.call("create", space=space, plugin=gate.name, title="入口",
                          values=dict(left=source, right=source))["id"]

        middle = visit(first)
        outer = visit(middle)
        revision = c.call("env.flush", space=space)["savedRevision"]
        return ((first, second), (middle, outer)), revision


def exercise(paths, work, proof):
    gui = driver(paths, work, proof, prepare=prepare)
    first, second = gui.first
    middle, outer = gui.second
    report, marker, run = gui.report, gui.marker, gui.run
    views = gui.home / "Views"
    original = views / "angles.view"
    renamed = views / "renamed.view"

    def attach(c):
        key = gui.stage(c)
        assert c.call("view.attach", **key)["connections"] == 2
        return key

    def setup(wait):
        wait("front")
        with gui.connect("attach") as c:
            key = attach(c)
            assert c.call("view.entries", **key)["active"] == "Front"
            c.call("view.update", **key, focus=dict(path="/rows", keys=["first"]),
                   states=handover.desk_states(2, 1.125, 8, 4))
            wait("side")
            assert c.call("view.entries", **key)["active"] == "Side"
            c.call("view.update", **key, focus=dict(path="/rows", keys=["second"]),
                   states=handover.desk_states(1, 3.125, 12, 8))
            removed = wait("removed")
            assert not removed["viewFiles/default/Front"]["selected"]
            assert not c.call("view.entries", **key)["bindings"]
            controls = wait("defaults")
            assert not controls["viewFiles/forgetEntry/Side"]["enabled"]
            assert controls["viewFiles/default/Front"]["selected"]
            assert "viewFiles/via/Side" not in controls and "viewFiles/recall/Spare" not in controls
            index = c.call("view.entries", **key)
            assert index["bindings"] == [dict(target=first, entry="Front")], index
            assert "Spare" not in [row["entry"] for row in index["entries"]]

    initial = run("direct", [
        "id:environment/" + handover.NAME, "live:0.5", *seek(3.125), *store("Front"), *marker("front"),
        *store("Spare"), *store("Side"), *seek(6.75), *marker("side"),
        *ENTRIES, "id:viewFiles/default/Spare", "id:viewFiles/forgetEntry/Spare",
        "id:viewFiles/confirmForget/Spare", "id:viewFiles/default/Front",
        "id:viewFiles/default/Front", *marker("removed"), "id:viewFiles/default/Front",
        *marker("defaults"), "id:viewFiles/close",
        f"id:composition/{second}", *seek(9.5), f"id:composition/{first}", "live:0.25", *PANEL,
        "id:viewFiles/name", "type:angles", "id:viewFiles/save",
        "id:viewFiles/session", "id:viewFiles/remember", "id:viewFiles/close",
    ], setup)
    assert (initial["id"], initial["time"], initial["selection"], initial["rulerFirst"],
            initial["rulerSpan"], initial["framing"]) == (first, 3.125, ["first"], 1.125, 8, 2), initial
    doc = json.loads(original.read_bytes())
    assert doc["kind"] == "view" and doc["active"] == "Front" and len(doc["entries"]) == 4, doc
    assert sorted(e["position"]["t"] for e in doc["entries"].values() if e["target"] == second) == [9.5]
    assert doc["entries"]["Side"]["position"] == {"t": 6.75}
    # Close the entire runtime before changing files. Resume resolves uid
    # despite the name change. Edit a parked entry without switching to it.
    original.rename(renamed)
    edit = dict(deepcopy(doc["entries"]["Side"]), environment=doc["environment"])
    edit["position"]["t"] = 7.875
    source = json.dumps(edit, ensure_ascii=False, separators=(",", ":")).replace(";", r"\u003b")

    def review(wait):
        controls = wait("draft")
        assert json.loads(controls["viewFiles/text"]["value"]) == edit
        with gui.connect("attach") as c:
            key = attach(c)
            assert c.call("view.read", **key)["name"] == "renamed"
            c.call("view.update", **key, position={"t": 3.5})
            wait("submitted")
            front = c.call("view.read", **key)
            assert front["entry"] == "Front" and front["document"]["position"] == {"t": 3.5}, front
            assert c.call("view.read", **key, entry="Side")["document"] == edit
            report["text"] = dict(active="Front", current=3.5, edited="Side", parked=7.875)

    side = run("recalled", [
        *RESUME, *ENTRIES, "id:viewFiles/editEntry/Side", "id:viewFiles/text", "chord:cmd+a",
        "type:" + source, *marker("draft"), "id:viewFiles/commit", *marker("submitted"),
        *ENTRIES, "id:viewFiles/recall/Side",
    ], review, theme="light", size="840x600")
    assert (side["time"], side["selection"], side["rulerFirst"], side["rulerSpan"],
            side["framing"]) == (7.875, ["second"], 3.125, 12, 1), side

    def routes(wait):
        wait("start")
        with gui.connect("attach") as c:
            key = attach(c)

            def enter(path, expected):
                c.call("view.update", **key, id=outer, position={"t": 5.25})
                c.call("nav.enter", **key, id=outer, path=path)
                c.call("nav.enter", **key, id=middle, path="/left")
                read = c.call("view.read", **key)
                assert read["entry"] == expected and read["document"]["position"] == {"t": 5.25}, read
                assert [s["path"] for s in read["document"]["trail"]] == [path, "/left"]

            enter("/left", "Front")
            removed = wait("unlinked")
            assert not removed["viewFiles/via/Side"]["selected"]
            assert c.call("view.entries", **key)["bindings"] == [dict(target=first, entry="Front")]
            bound = wait("bound")
            assert bound["viewFiles/via/Side"]["selected"] and bound["viewFiles/default/Front"]["selected"]
            assert bound["viewFiles/via/Side"]["available"], bound["viewFiles/via/Side"]
            assert bound["viewFiles/route"]["label"] == f"#{outer} /left → #{middle} /left → #{first}"
            for row in c.call("view.entries", **key)["entries"]:
                if row["target"] != first:
                    assert f"viewFiles/via/{row['entry']}" not in bound
            # Move under the open chooser to the same leaf via another route.
            # A click on the previous "unbind" button must not act on this one.
            enter("/right", "Front")
            stale = wait("changed")
            msg = stale["viewFiles/status"]["label"]
            assert "刷新" in msg, msg
            fresh = wait("fresh")
            assert not fresh["viewFiles/via/Side"]["selected"]
            assert "/right" in fresh["viewFiles/route"]["label"]
            expected = [dict(target=first, entry="Front"),
                        dict(target=first, entry="Side", via=[dict(target=outer, path="/left", source=middle),
                                                              dict(target=middle, path="/left", source=first)])]
            index = c.call("view.entries", **key)
            assert index["bindings"] == expected, index
            enter("/left", "Side")
            report.update(bindings=expected, stale=msg, uid=doc["uid"])

    routed = run("routed", [
        *RESUME, *marker("start"), *ENTRIES,
        "id:viewFiles/via/Side", "id:viewFiles/via/Side", *marker("unlinked"), "id:viewFiles/via/Side",
        f"snap:{proof}/entries.png", *marker("bound"), "id:viewFiles/via/Side", *marker("changed"),
        "id:viewFiles/refresh", *marker("fresh"), "id:viewFiles/close",
    ], routes, size="840x600")
    assert (routed["depth"], routed["id"], routed["time"], routed["selection"],
            routed["rulerFirst"]) == (2, first, 5.25, ["second"], 3.125), routed
    updated = json.loads(renamed.read_bytes())
    assert updated["uid"] == doc["uid"] and updated["bindings"] == report["bindings"]
    assert updated["active"] == "Side" and len(updated["entries"]["Side"]["trail"]) == 2
    opened = run("restored", [*RESUME, *ENTRIES], theme="light", size="840x600")
    for key in ("depth", "id", "time", "selection", "rulerFirst", "rulerSpan", "framing"):
        assert opened[key] == routed[key], (key, opened, routed)
    # A missing type belongs to this entry. A similarly named state in
    # another entry must not be substituted or erased during recovery.
    absent = dict(type="demo.absent/range", value=dict(zoom=17))
    updated["entries"]["Side"]["states"]["custom"] = absent
    save(renamed, updated)
    missing = run("missing", [*RESUME, *PANEL, "id:viewFiles/edit"],
                  message="现场 Side · /states/custom", size="840x600")
    assert "demo.absent/range" in missing["message"] and "已保留原文" in missing["message"], missing
    retained = json.loads(renamed.read_bytes())["entries"]
    assert retained["Side"]["states"]["custom"] == absent
    assert retained["Front"]["states"]["custom"] == handover.detail(4)
    # A raw copy is not a new identity. Do not silently pick a candidate.
    original.write_bytes(renamed.read_bytes())
    before = disk.stamp(views)
    bad = run("duplicate", RESUME, message="同一标识", size="840x600")
    assert bad["time"] == 0 and bad["depth"] == 0 and disk.stamp(views) == before
    report["unchangedFiles"] = list(gui.before)
    report["windows"] = {name: {field: row[field] for field in
        ("viewId", "id", "time", "selection", "depth", "rulerFirst", "rulerSpan", "framing", "message")}
        for name, row in report["windows"].items()}
    save(proof / "home42.json", report)
    print("通过桌面多现场复制、切换、默认与路径绑定、跨连接文本修改、改名恢复和冲突保护", proof)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("release", "desktop", "host", "sdk", "services", "runtime"):
        parser.add_argument("--" + field, type=lambda p: Path(p).resolve())
    args = parser.parse_args()
    if args.release:
        args.desktop = args.release / app / binary
        args.host = args.release / app / headless
        args.services = args.release / "Plugins"
        args.sdk = args.release / "SDK"
    args.sdk = args.sdk or ROOT / "sdk"
    if not all((args.desktop, args.host, args.services)):
        parser.error("provide --release or --desktop, --host and --services")
    proof = Path(os.environ["CUTRANS_PROOF_DIR"]) / ("home42" if args.release else "development")
    proof.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as scratch:
        exercise(args, Path(scratch), proof)
