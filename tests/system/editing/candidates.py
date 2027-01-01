"""Exercise the public candidates tool on the isolated headless host."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services
from editing.local import SDK, Client, ToolError, fixtures, obj, rows, track, choice
import disk


def bus_package(tmp):
    path = tmp / "test.bus"
    path.mkdir()
    ref = dict(type="ref", format="test.signal")
    slot = dict(type="member", source="input", collection="slots")
    absolute = dict(slot, source="/input")
    # A local choice in a defaulted action subform resolves from the
    # current composition, while the sibling selector belongs to that form.
    tap = dict(type="local", target="/taps")
    channel = dict(type="local", target="/taps/{tap}/channels")
    fields = obj(input=ref, slot=slot, sample=dict(type="asset"), slots=rows(),
                 library=dict(type="resource", format="test.signal"),
                 taps=rows(input=ref, relative=slot, absolute=absolute, channels=rows()),
                 mode=dict(type="string", enum=["mix", "solo"], default="mix"),
                 translated=dict(type="string", enum=["left", "right", "top"], default="left",
                                 labels=dict(left="声部", right="声部", top="声部 · @left")),
                 tap=tap)
    args = obj(input=dict(ref, required=True), relative=slot, absolute=absolute,
               sample=dict(type="asset", required=True),
               library=dict(type="resource", format="test.signal", required=True),
               pick=dict(obj(tap=tap, channel=channel), default=dict(tap="foo")))
    manifest = dict(abi=49, name=path.name, title="Bus", projection="test.signal",
                    formats={"test.signal": dict(present="value", collections={"slots": dict(title="Slots")})},
                    publish=dict(slots=dict(path="/slots")), schema=fields,
                    actions={"mix": dict(title="Mix", args=args)})
    (path / "plugin.json").write_text(json.dumps(manifest))
    (path / "plugin.c").write_text(
        '#include "Cutrans.h"\n'
        'CTV ct_render(CT *c, CTV values) {return values;}\n'
        'CTV ct_action(CT *c, const char *name, CTV values, CTV args) {return values;}\n')
    archive = tmp / "bus.cti"
    subprocess.run([sys.executable, "-B", SDK / "pack.py", path, archive],
                   cwd=tmp, check=True, stdout=subprocess.DEVNULL)
    return archive


def check(exe, runtime, tmp):
    home = tmp / "profile"
    saved = home / "Environments/query"
    prepare_services(exe, home, runtime=runtime)
    client = Client(exe, home=home, mode="isolated")
    client.env.update(CUTRANS_RUNTIME=str(runtime), HOME=str(tmp), TMPDIR=str(tmp) + "/")
    report = dict(calls=0, rejected=[], examples={})

    def stamp():
        return disk.stamp(saved)

    def query(target, path, kind, expected, scope=None, **kw):
        result = c.call("candidates", space=space, id=target, path=path, **kw)
        items = [dict(value=k, label=v) for k, v in expected]
        envelope = dict(revision=revision, kind=kind, items=items)
        if scope is not None:
            envelope["scope"] = scope
        assert result == envelope, (path, kw, result)
        report["calls"] += 1
        report["examples"].setdefault(kind, result)

    def reject(reason, path, target=None, **kw):
        try:
            c.call("candidates", space=space, id=target or scene, path=path, **kw)
        except ToolError as exc:
            assert reason in exc.payload["message"], (reason, exc.payload)
            report["rejected"].append(reason)
        else:
            raise AssertionError((reason, kw))

    def create(plugin, **values):
        return c.call("create", space=space, plugin=plugin, values=values)["id"]

    with client as c:
        tool = next(t for t in c.tools() if t["name"] == "candidates")["inputSchema"]
        assert set(tool["required"]) == {"space", "id", "path"}
        assert set(tool["properties"]) == set(tool["required"]) | {
            "revision", "observer", "viewId", "editor", "action", "args"}
        for archive in [*fixtures(tmp), bus_package(tmp)]:
            c.call("install", path=str(archive))
        c.call("env.create", environment="query")
        space = c.call("open", environment="query")["space"]
        scene = create("test.timeline", tracks=[track("a"), track("b")], pick=choice("a"), track="b")
        other = create("test.timeline", tracks=[track("b")])
        first = create("test.bus", slots=[{"$id": "x", "name": "Chorus"}])
        second = create("test.bus", slots=[{"$id": k, "name": "Verse"} for k in ("x", "y")])
        receiver = create("test.bus", input=first, slot="x",
                          taps=[{"$id": "foo", "input": second, "channels": [{"$id": "l", "name": "Left"}]},
                                {"$id": "bar", "input": first, "channels": [{"$id": "r", "name": "Right"}]}])
        consumer = create("test.bus", input=receiver)
        create("test.bus", input=consumer)
        raw = tmp / "phrase.raw"
        raw.write_bytes(b"phrase")
        sound = c.call("asset.import", space=space, path=str(raw))["id"]
        revision = c.call("state", space=space)["revision"]
        c.call("env.flush", space=space)
        before = stamp()
        clear = [("", "无")]
        refs = [(n, f"#{n} · Bus") for n in (first, second)]
        samples = [(sound, f"#{sound} · phrase.raw")]
        first_scope, second_scope = f"#{first}/slots", f"#{second}/slots"
        chorus = clear + [("x", "Chorus")]
        verse = clear + [(key, f"Verse · @{key}") for key in ("x", "y")]
        query(receiver, "/input", "ref", [(0, "无")] + refs, revision=revision)
        query(receiver, "/sample", "asset", [(0, "无")] + samples)
        query(receiver, "/library", "resource", clear)
        query(receiver, "/library", "resource", [], action="mix")
        query(receiver, "/slot", "member", chorus, first_scope)
        query(first, "/slot", "member", clear)
        query(receiver, "/taps/@foo/relative", "member", verse, second_scope)
        query(receiver, "/taps/0/relative", "member", verse, second_scope)
        query(receiver, "/taps/@foo/absolute", "member", chorus, first_scope)
        query(receiver, "/taps/@bar/relative", "member", chorus, first_scope)
        query(receiver, "/tap", "local", clear + [("foo", "taps 1"), ("bar", "taps 2")], "/taps")
        query(receiver, "/mode", "enum", [("mix", "mix"), ("solo", "solo")])
        query(receiver, "/translated", "enum",
              [("left", "声部 · @left"), ("right", "声部 · @right"), ("top", "声部 · @left · @top")])
        query(receiver, "/input", "ref", refs, action="mix")
        query(receiver, "/sample", "asset", samples, action="mix")
        query(receiver, "/relative", "member", clear, action="mix")
        query(receiver, "/pick/channel", "local", clear + [("l", "Left")], "/taps/@foo/channels", action="mix")
        query(receiver, "/pick/channel", "local", clear + [("r", "Right")], "/taps/@bar/channels", action="mix",
              args=dict(pick=dict(tap="bar")))
        query(receiver, "/relative", "member", verse, second_scope, action="mix", args=dict(input=second))
        query(receiver, "/absolute", "member", chorus, first_scope, action="mix", args=dict(input=second))

        tracks = [(key, f"Track · @{key}") for key in ("a", "b")]
        a_notes, b_notes = "/tracks/@a/clips/@same/notes", "/tracks/@b/clips/@same/notes"
        notes = {k: [("n", k + ".n"), ("other", k + ".other")] for k in ("a", "b")}
        query(scene, "/pick/track", "local", clear + tracks, "/tracks")
        query(scene, "/pick/note", "local", clear + notes["a"], a_notes)
        query(scene, "/pick/track", "local", tracks, "/tracks", action="inspect")
        query(scene, "/pick/clip", "local", [], action="inspect")
        query(scene, "/pick/note", "local", notes["b"], b_notes, action="inspect",
              args=dict(track="a", pick=dict(track="b", clip="same")))
        query(scene, "/pick/note", "local", [], action="inspect",
              args=dict(pick=dict(track="gone", clip="same")))

        alice = dict(observer="alice", viewId="one", editor="test.inset/canvas")
        bob = dict(alice, observer="bob")
        for ctx, key in ((alice, "a"), (bob, "b")):
            c.call("view", space=space, id=scene, **ctx, settings=dict(pick=choice(key)))
        query(scene, "/pick/note", "local", clear + notes["a"], a_notes, **alice)
        query(scene, "/pick/note", "local", clear + notes["b"], b_notes, **bob)
        query(scene, "/pick/note", "local", clear, **dict(alice, viewId="two"))
        frame = c.call("observe", space=space, id=scene, **alice, request=dict(width=32, height=16))
        gesture = dict(alice, space=space, id=scene, observation=frame["observation"], x=15, y=4)
        c.call("pointer", **gesture, phase="down")
        query(other, "/pick/note", "local", clear, **alice)
        query(scene, "/pick/note", "local", clear + notes["a"], a_notes, **alice)
        assert c.call("pointer", **gesture, phase="cancel")["cancelled"]
        view = c.call("state", space=space, observer="alice", viewId="one")["view"]
        assert view["id"] == scene and view["settings"]["pick"] == choice("a")
        reject("StaleRevision", "/pick/track", revision=revision - 1)
        reject("NotAChoice", "/track")
        reject("UnknownAction", "/pick/track", action="unknown")
        reject("AmbiguousForm", "/pick/track", action="inspect", **alice)
        reject("UnexpectedActionArgs", "/pick/track", args={})
        reject("InvalidPointer", "pick/track")
        reject("InvalidReferenceId", "/relative", receiver, action="mix", args=dict(input=-1))
        reject("InvalidValue", "/pick/clip", action="inspect", args=dict(pick=dict(track=None)))
        reject("InvalidRowKey", "/pick/clip", action="inspect", args=dict(pick=dict(track="a/b")))
        reject("PathNotFound", "/tracks/@gone/clips")
        reject("InvalidRowKey", "/tracks/@/clips")
        assert c.call("state", space=space)["revision"] == revision
        c.call("env.flush", space=space)
        assert stamp() == before
        report["unchangedRevision"] = revision
        report["unchangedFile"] = True

        # A retained selection must follow the stable parent, even on reorder.
        for change, expected in [
            (dict(op="replace", path="/tracks", value=[track("b"), track("a")]), clear + notes["b"]),
            (dict(op="remove", path="/tracks/@b"), clear),
        ]:
            c.call("patch", space=space, id=scene, patches=[change])
            revision += 1
            query(scene, "/pick/note", "local", expected, b_notes if expected != clear else None, **bob)
            query(scene, "/pick/note", "local", clear + notes["a"], a_notes, **alice)

        # One literal name is the optional menu's empty label, another is
        # identical to a would-be generated label. Keep both addressable.
        slots = [{"$id": key, "name": title} for key, title in (
            ("x", "无"), ("y", "无 · @x"), ("a", "重复"), ("b", "重复"))]
        slots += [{"$id": f"pad{i}", "name": str(i)} for i in range(16)]
        padding = [(r["$id"], r["name"]) for r in slots[4:]]
        for rows, tail in ((slots, [("a", "重复 · @a"), ("b", "重复 · @b")]),
                           (slots[:2] + [{**slots[3], "name": "新名"}, slots[2]] + slots[4:],
                            [("b", "新名"), ("a", "重复")])):
            c.call("patch", space=space, id=first, patches=[dict(op="replace", path="/slots", value=rows)])
            revision += 1
            expected = clear + [("x", "无 · @x"), ("y", "无 · @x · @y")] + tail + padding
            query(receiver, "/slot", "member", expected, first_scope)
            query(receiver, "/taps/@bar/relative", "member", expected, first_scope)
    return report


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as scratch:
        result = check(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), Path(scratch))
        report = json.dumps(result, ensure_ascii=False, indent=2)
        (Path(os.environ["CUTRANS_PROOF_DIR"]) / "candidates32.json").write_text(report + "\n")
        print(f"candidates passed {result['calls']} queries and {len(result['rejected'])} negative checks")
