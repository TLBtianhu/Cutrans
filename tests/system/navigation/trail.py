"""Reopen saved paths in new runtimes. Run inside dev_task.py run."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import disk
from frontends.runtime import Peer


NAME = "probe.gates"
EDITOR = NAME + "/map"
DEPTH = 15
FORK = 7
SHIFTS = {"left": 2, "right": 7}

# Two paths have the same source and identical entry points. Both branches
# and both reverse candidates have the same label. Only the path, member,
# selected branch and original anchor can disambiguate the visit.
SOURCE = r"""
const ct = @import("cutrans");
const V = ct.Value;
export fn ct_render(raw: *ct.CT, _: V) V {
    return (ct.Call{ .raw = raw }).fail("navigation requested a projection");
}
export fn ct_draw(raw: *ct.CT, _: V, _: V) V {
    return (ct.Call{ .raw = raw }).fail("navigation requested an editor frame");
}
export fn ct_locate(raw: *ct.CT, values: V) V {
    const c = ct.Call{ .raw = raw };
    const q = c.request();
    var path = raw.text.?(c.get(q, "path"));
    const gate = c.pathRow(values, &path, "gates") orelse return c.fail("no gate");
    if (c.matches(gate, "$id", "closed")) return c.fail("openOnly called locator");
    const shift = c.number(gate, "shift");
    const back = c.number(q, "reverse") != 0;
    const member = c.text(c.locationKey(q, "marks")) orelse return c.fail("missing member");
    if (back) {
        if (!ct.equal(member, "east") or !c.matches(q, "branch", "far")) return c.fail("lost branch or member");
        if (c.number(c.get(q, "anchor"), "x") != 23 + shift) return c.fail("lost anchor");
    } else if (!ct.equal(member, "west")) return c.fail("wrong member");
    const x = c.number(c.get(q, "position"), "x");
    const hits = c.array() orelse return null;
    for (0..2) |i| {
        const index: f64 = @floatFromInt(i);
        const p = c.object() orelse return null;
        if (!c.putNumber(p, "x", if (back) x + shift + 10 + index else x - shift - 10 * index)) return null;
        const hit = c.locationHit(p) orelse return null;
        if (!c.putText(hit, "label", "Same") or !c.putText(hit, "branch", if (back or i == 1) "far" else "near")) return null;
        c.put(hit, "member", c.locationMember("marks", c.str(if (back) "west" else "east")));
        c.append(hits, hit);
    }
    return hits;
}
"""


def package(work, sdk):
    def fields(**items):
        return dict(type="object", fields=items)

    def rows(**items):
        return dict(type="array", identity=True, items=fields(name=dict(type="string"), **items))

    ref = dict(type="ref", format=NAME)
    schema = fields(next=dict(ref, locate="identity"), marks=rows(),
                    gates=rows(source=dict(ref, locate="custom"), shift=dict(type="number")))
    view = fields(zoom=dict(type="number"), mark=dict(type="local", target="/marks"))
    editor = {"title": "Map", "target": NAME, "as": "image", "schema": view, "focus": "mark"}
    spec = dict(name=NAME, title=NAME, abi=49, projection=NAME, schema=schema, editors=dict(map=editor),
                formats={NAME: dict(present="value", collections=dict(marks=dict(title="Marks")))},
                publish=dict(marks=dict(path="/marks")), viewTypes=dict(range=fields(start=dict(type="number"))))
    src = work / NAME
    src.mkdir()
    (src / "plugin.json").write_text(json.dumps(spec))
    (src / "plugin.zig").write_text(SOURCE)
    archive = work / (NAME + ".cti")
    subprocess.run([sys.executable, "-B", sdk / "pack.py", src, archive], cwd=work, check=True)
    return archive


def scope(space, name):
    return dict(space=space, observer="author", viewId=name)


def gates(source):
    return [{"$id": k, "name": "Same", "source": source, "shift": shift}
            for k, shift in dict(SHIFTS, closed=0).items()]


def build_chain(c, space):
    chain = []
    for i in reversed(range(DEPTH + 1)):
        marks = [{"$id": k, "name": "Same"} for k in ("west", "east")]
        values = dict(marks=marks)
        if i == FORK:
            values["gates"] = gates(chain[0])
        elif chain:
            values["next"] = chain[0]
        chain.insert(0, c.call("create", space=space, plugin=NAME, title="Same", values=values)["id"])
    return chain


def scene(route, i):
    x = i + SHIFTS[route] * 100 + .125
    return dict(position=dict(x=x), focus=dict(path="/marks", keys=["west"]),
                states=dict(detail=dict(type=NAME + "/range", value=dict(start=x + .25))))


def check_layer(c, key, route, i, target, position=None):
    record = c.call("view.attach", **key)
    expected = scene(route, i)
    if position is not None:
        expected["position"] = position
    assert record["id"] == target and all(record[k] == v for k, v in expected.items()), record
    editor = c.call("state", **key)["view"]
    assert editor == dict(id=target, editor=EDITOR, settings=dict(mark="west", zoom=i + .75)), editor
    return record["position"]["x"]


def walk(a, b, key, route, chain):
    a.call("view.create", **key, id=chain[0])
    b.call("view.attach", **key)
    for i, target in enumerate(chain):
        a.call("view.update", **key, **scene(route, i))
        b.call("view", **key, id=target, editor=EDITOR, settings=dict(mark="west", zoom=i + .75))
        if i == DEPTH:
            break
        if i == FORK:
            path = f"/gates/@{route}/source"
            q = dict(position=dict(x=23 + SHIFTS[route]), member=dict(collection="marks", key="west"))
            parked = a.call("view.read", **key)
            choices = b.call("nav.enter", **key, id=target, path=path, request=q)
            assert choices["ambiguous"] and [p["branch"] for p in choices["positions"]] == ["near", "far"]
            assert a.call("view.read", **key) == parked, choices
            hit = a.call("nav.enter", **key, id=target, path=path, request=dict(q, choice=1),
                         revision=choices["revision"])
            assert hit["position"] == {"x": 13} and hit["selectionPath"] == "/marks/@east", hit
        else:
            hit = b.call("nav.enter", **key, id=target, path="/next")
        assert hit["id"] == chain[i + 1] and hit["depth"] == i + 1
    current = b.call("view.read", **key)
    doc = current["document"]
    catalog = a.call("view.entries", **key)
    entries = {item["entry"]: item["target"] for item in catalog["entries"]}
    assert catalog["active"] == current["entry"] and entries[current["entry"]] == chain[-1]
    assert doc["target"] == chain[-1] and len(doc["trail"]) == DEPTH
    for i, layer in enumerate(doc["trail"]):
        assert layer["target"] == chain[i] and layer["source"] == chain[i + 1]
        assert entries[layer["returnEntry"]] == layer["target"], layer
        assert all(layer[k] == v for k, v in scene(route, i).items()), layer
        assert layer["editors"][EDITOR] == {"zoom": i + .75}, layer
        assert set(layer) <= {"target", "position", "focus", "states", "editor", "editors", "sources",
                              "path", "source", "request", "mapped", "hit", "returnEntry",
                              "requestSources", "hitSources"}, layer
        if i == FORK:
            assert layer["requestSources"] == [chain[i]] and layer["hitSources"] == [chain[i + 1]]
    a.call("view.save", **key, name=route)
    return doc


def unwind(c, key, route, chain, sync):
    check_layer(c, key, route, DEPTH, chain[-1])
    values = []
    point = dict(x=77.25)
    if sync:
        c.call("view.update", **key, position=point)
    for i in reversed(range(DEPTH)):
        if i == FORK and sync:
            parked = c.call("view.read", **key)
        result = c.call("nav.back", **key, request=dict(sync=sync))
        if i == FORK and sync:
            assert result["ambiguous"] and result["depth"] == i + 1, result
            assert [p["label"] for p in result["positions"]] == ["Same", "Same"]
            assert c.call("nav.state", **key)["depth"] == i + 1
            assert c.call("view.read", **key) == parked, result
            result = c.call("nav.back", **key, request=dict(sync=True, choice=1), revision=result["revision"])
            point = dict(x=point["x"] + SHIFTS[route] + 11)
        assert result["id"] == chain[i] and result["depth"] == i and result["linked"]
        values.append(check_layer(c, key, route, i, chain[i], point if sync else None))
    return values


def remap(c, error_type, original, doc):
    # Preserve every occurrence while shifting all composition IDs. In the
    # receiving environment the old numbers also exist, with identical titles.
    c.call("env.create", environment="copy")
    s = c.call("open", environment="copy")["space"]
    c.call("create", space=s, plugin=NAME, title="Same", values={})
    chain = build_chain(c, s)
    mapping = {str(old): new for old, new in zip(original, chain)}
    assert all(a != b for a, b in zip(original, chain))
    key = scope(s, "mapped")
    for params, reason in [({}, "WrongEnvironment"),
                           (dict(mapping={k: v for k, v in mapping.items() if v != chain[FORK]}), "MissingMapping")]:
        try:
            c.call("view.open", **key, name="right", **params)
        except error_type as err:
            assert err.payload["err"] == reason, err
        else:
            raise AssertionError(reason)
        assert c.call("view.list", space=s)["views"] == []
    result = c.call("view.open", **key, name="right", mapping=mapping)
    assert not result["warnings"], result
    changed = c.call("view.read", **key)["document"]
    assert changed["environment"] != doc["environment"] and changed["target"] == chain[-1]
    expected = [dict(layer, target=chain[i], source=chain[i + 1]) for i, layer in enumerate(doc["trail"])]
    expected[FORK].update(requestSources=[chain[FORK]], hitSources=[chain[FORK + 1]])
    assert changed["trail"] == expected
    revision = c.call("state", space=s)["revision"]
    last = unwind(c, key, "right", chain, True)[-1]
    assert c.call("state", space=s)["revision"] == revision
    # Deleting an entry member invalidates only this occurrence, even if the
    # user's current focus on its source has already moved to a different row.
    c.call("patch", space=s, id=chain[FORK + 1], revision=revision,
           patches=[dict(op="remove", path="/marks/@east")])
    missing = scope(s, "missing")
    stopped = c.call("view.open", **missing, name="right", mapping=mapping)
    assert any(w["code"] == "MissingLocationMember" and not w["preserved"] for w in stopped["warnings"]), stopped
    check_layer(c, missing, "right", FORK, chain[FORK])
    assert c.call("nav.state", **missing)["depth"] == FORK
    return dict(oldRoot=original[0], newRoot=chain[0], sync=last, viewOnlyRevision=revision,
                missingMember=stopped["warnings"])


def exercise(host, sdk, runtime, mcp, work):
    sys.path.insert(0, str(sdk))
    from client import Client, ToolError
    home = work / "home"
    env = dict(os.environ, CUTRANS_HOME=str(home), CUTRANS_RUNTIME=str(runtime),
               HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/")
    launch = dict(exe=host, settings=dict(env=env, cwd=work))

    def attach():
        client = Client(host, mode="attach")
        client.env = env
        return client

    report = dict(host=sha256(host.read_bytes()).hexdigest(), pids=[], returned={}, rejected=[])
    package_path = package(work, sdk)
    saved = {}
    with Peer(launch, "serve") as owner:
        report["pids"].append(owner.p.pid)
        for archive in (mcp, package_path):
            owner.call("install", path=str(archive))
        owner.call("env.create", environment="trail")
        s = owner.call("open", environment="trail")["space"]
        chain = build_chain(owner, s)
        revision = owner.call("env.flush", space=s)["revision"]
        folder = home / "Environments" / "trail"
        before = disk.stamp(folder)
        with attach() as a, attach() as b:
            for route in SHIFTS:
                saved[route] = walk(a, b, scope(s, route), route, chain)
            a.call("view.remember", space=s, items=[dict(observer="author", viewId=k) for k in SHIFTS])
            key = scope(s, "closed")
            a.call("view.create", **key, id=chain[FORK], position=dict(x=-2))
            hit = a.call("nav.enter", **key, id=chain[FORK], path="/gates/@closed/source", request=dict(openOnly=True))
            assert not hit["mapped"]
            a.call("view.save", **key, name="closed", autosave=False)
            # Replace an existing stack and change a parked point. This must
            # not change the locator's anchor, the active layer or the source view.
            a.call("view.update", **key, id=chain[-1])
            token = a.call("view.read", **key)["token"]
            a.call("view.write", **key, token=token, document=saved["left"])
            clone = a.call("view.read", **key)
            assert clone["document"] == saved["left"]
            patch = dict(op="replace", path=f"/trail/{FORK}/position/x", value=-45.5)
            a.call("view.patch", **key, token=clone["token"], patches=[patch])
            parent = a.call("view.read", **key)["document"]["trail"][FORK]
            assert parent["position"] == {"x": -45.5} and parent["request"]["position"] == {"x": 25}
            assert a.call("view.read", **scope(s, "left"))["document"] == saved["left"]
            check_layer(a, key, "left", DEPTH, chain[-1])
            a.call("view.save", **key, name="cleared")
            assert a.call("nav.clear", **key)["depth"] == 0
            a.call("view.flush")
            assert disk.view_entry(a.call("view.saved", name="cleared")["document"])["trail"] == []
            assert a.call("state", space=s)["revision"] == revision
    assert before == disk.stamp(folder)
    original = disk.stamp(home / "Views")
    for route, doc in saved.items():
        assert disk.view_entry(json.loads((home / "Views" / (route + ".view")).read_bytes())) == doc

    with Peer(launch, "serve") as owner:
        report["pids"].append(owner.p.pid)
        s = owner.call("open", environment="trail")["space"]
        with attach() as c:
            assert c.call("view.list", space=s)["views"] == []
            resumed = c.call("view.resume", space=s)
            assert not resumed["warnings"], resumed
            report["resumed"] = [r["viewId"] for r in resumed["views"]]
            assert report["resumed"] == list(SHIFTS)
            for route, doc in saved.items():
                key = scope(s, route)
                assert c.call("view.read", **key)["document"] == doc
                assert c.call("nav.state", **key)["depth"] == DEPTH
                c.call("view.close", **key)
            for route, doc in saved.items():
                for sync in (False, True):
                    name = route + ("-sync" if sync else "-back")
                    key = scope(s, name)
                    c.call("view.open", **key, name=route)
                    assert c.call("view.read", **key)["document"] == doc
                    report["returned"][name] = unwind(c, key, route, chain, sync)
            key = scope(s, "closed")
            c.call("view.open", **key, name="closed")
            try:
                c.call("nav.back", **key, request=dict(sync=True))
            except ToolError as err:
                assert err.payload["err"] == "NoLocation", err
            else:
                raise AssertionError("openOnly gained a mapping")
            assert c.call("nav.back", **key)["position"] == dict(x=-2)
            c.call("view.update", **key, id=chain[-1])
            baseline = c.call("view.read", **key)
            for changes, reason in [
                (dict(path="/gates/0/source"), "UnstablePath"),
                (dict(source=chain[-1]), "NavigationMismatch"),
                (dict(hit=dict(position={}, member=dict(collection="marks", key="missing"))), "MissingLocationMember"),
                (dict(request=dict(position={}, branch="near")), "InvalidLocationBranch"),
                (dict(hit=dict(position={}, frame=4)), "InvalidLocationResult"),
            ]:
                doc = json.loads(json.dumps(saved["left"]))
                doc["trail"][FORK].update(changes)
                try:
                    c.call("view.write", **key, document=doc, token=baseline["token"])
                except ToolError as err:
                    assert err.payload["err"] == reason, err
                    report["rejected"].append(reason)
                else:
                    raise AssertionError(changes)
                assert c.call("view.read", **key) == baseline and c.call("nav.state", **key)["depth"] == 0
            assert c.call("state", space=s)["revision"] == revision and before == disk.stamp(folder)
            report["viewOnlyRevision"] = revision
            report["mapped"] = remap(c, ToolError, chain, saved["right"])

            def replace(rows, rev):
                result = c.call("patch", space=s, id=chain[FORK], revision=rev,
                                patches=[dict(op="replace", path="/gates", value=rows)])
                return result["revision"]

            rows = list(reversed(gates(chain[FORK + 1])))
            revision = replace(rows, revision)
            for route, doc in saved.items():
                key = scope(s, route + "-reordered")
                c.call("view.open", **key, name=route)
                assert c.call("view.read", **key)["document"] == doc
            # Keep a third same-named gate pointing to the old destination.
            # One saved path is gone. The other now leads somewhere else.
            rows[1]["source"] = chain[-1]
            revision = replace(rows[:2], revision)
            assert c.call("env.flush", space=s)["revision"] == revision

    with Peer(launch, "serve") as owner:
        report["pids"].append(owner.p.pid)
        s = owner.call("open", environment="trail")["space"]
        with attach() as c:
            restored = c.call("view.resume", space=s)
            assert len(restored["views"]) == 2 and len(restored["warnings"]) >= 2, restored
            report["warnings"] = restored["warnings"]
            for route, reason in (("left", "PathNotFound"), ("right", "StaleReference")):
                key = scope(s, route)
                assert any(w["code"] == reason and f"/gates/@{route}/source" in w["subject"]
                           and not w["preserved"] for w in restored["warnings"]), restored
                check_layer(c, key, route, FORK, chain[FORK])
                assert c.call("view.read", **key)["document"]["trail"] == saved[route]["trail"][:FORK]
                for i in reversed(range(FORK)):
                    assert c.call("nav.back", **key)["id"] == chain[i]
                    check_layer(c, key, route, i, chain[i])
            c.call("view.flush")
            assert c.call("state", space=s)["revision"] == revision
    assert len(set(report["pids"])) == 3 and disk.stamp(home / "Views") == original
    report.update(stoppedAtDepth=FORK, reordered=True, originalFilesIntact=True, finalRevision=revision)
    return report


def main():
    parser = argparse.ArgumentParser()
    for option in ("release", "host", "sdk", "runtime", "mcp"):
        parser.add_argument("--" + option, type=Path)
    args = parser.parse_args()
    base = args.release or Path(".")
    host = (args.host or next(base.glob("Cutrans *.app/Contents/MacOS/cutrans-headless"))).resolve()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as scratch:
        work = Path(scratch)
        sdk = shutil.copytree(args.sdk or base / "SDK", work / "SDK")
        report = exercise(host, sdk, (args.runtime or base / "Runtime/libcutrans-llvm.dylib").resolve(),
                          (args.mcp or base / "Plugins/ct.mcp.cti").resolve(), work)
    path = Path(os.environ["CUTRANS_PROOF_DIR"]) / "trail41.json"
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    print("PASS", path)


if __name__ == "__main__":
    main()
