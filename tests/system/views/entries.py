"""Two entrances to the same reach, in one view. Run under dev_task.py run."""
import argparse
from base64 import b64decode
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from threading import Barrier

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import disk
from frontends.runtime import Peer


AUTHOR = Path(__file__).resolve().parents[2] / "authors/view_entries"
MAIN = dict(observer="survey", viewId="desk")
MAP = "probe.reach.editor/map"
SHIFT = {"west": 2.25, "east": 17.75}
INNER = 1.25


def path(arm):
    return f"/arms/@{arm}/source"


def arm(key, start, source):
    return {"$id": key, "name": "支流", "source": source, "start": start}


def position(metres):
    return dict(metres=metres)


def extent(start):
    return dict(type="probe.reach.editor/range", value=dict(start=start, length=20.5))


def replace(where, value):
    return dict(op="replace", path=where, value=value)


def write_text(file, document):
    file.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def reject(c, reason, op, **args):
    from client import ToolError
    try:
        c.call(op, **args)
    except ToolError as exc:
        assert exc.payload["err"] == reason, (op, reason, exc.payload)
        return exc.payload["err"]
    raise AssertionError(("accepted", op, args))


def current(c, key):
    return c.call("view.entries", **key)["active"]


def capture(c, key):
    index = c.call("view.entries", **key)
    documents = {}
    targets = {}
    for row in index["entries"]:
        name = row["entry"]
        assert name not in documents
        entry = c.call("view.read", **key, entry=name)
        assert entry["document"]["target"] == row["target"], row
        targets[name] = row["target"]
        documents[name] = dict(document=entry["document"], token=entry["token"])
    assert c.call("view.read", **key)["document"] == documents[index["active"]]["document"]
    return dict(active=index["active"], targets=targets, bindings=index["bindings"]), documents


def configure(c, key, start, mark, lines):
    view = c.call("view.update", **key, states=dict(detail=extent(start), overview=extent(-10)))
    c.call("view", **key, id=view["id"], editor=MAP, settings=dict(mark=mark, lines=lines))


def check(c, key, target, metres, start, mark, lines):
    v = c.call("view.attach", **key)
    assert v["id"] == target and v["position"] == position(metres), v
    assert v["focus"] == dict(path="/marks", keys=[mark]), v
    assert v["states"] == dict(detail=extent(start), overview=extent(-10)), v
    expected = dict(mark=mark, lines=lines, extent=extent(start)["value"])
    actual = c.call("state", **key)["view"]
    assert actual == dict(id=target, editor=MAP, settings=expected), (actual, expected)


class Survey:
    def __init__(self, host, sdk, runtime, mcp, work):
        self.home = work / "home"
        self.files = self.home / "Views"
        self.folder = self.home / "Environments" / "survey"
        env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/",
                   CUTRANS_RUNTIME=str(runtime), CUTRANS_HOME=str(self.home))
        env.pop("CUTRANS_PROVIDERS", None)
        self.launch = dict(exe=host, settings=dict(cwd=work, env=env))
        self.archives = [mcp]
        for package in ("probe.reach", "probe.reach.editor"):
            source = shutil.copytree(AUTHOR / package, work / package)
            archive = work / (package + ".cti")
            libs = ["--lib", work / "probe.reach"] if package.endswith(".editor") else []
            subprocess.run([sys.executable, "-B", sdk / "pack.py", source, archive, *libs],
                           cwd=work, env=env, check=True, timeout=120)
            self.archives.append(archive)
        self.report = dict(host=sha256(host.read_bytes()).hexdigest(), owners=[], returns=[])

    @contextmanager
    def runtime(self, *, initial=False):
        from client import Client
        mcp = Client(self.launch["exe"], mode="attach")
        mcp.env = self.launch["settings"]["env"]
        with Peer(self.launch, "serve") as owner:
            self.report["owners"].append(owner.p.pid)
            if initial:
                for archive in self.archives:
                    owner.call("install", path=str(archive))
                owner.call("env.create", environment="survey")
            else:
                owner.call("blank")
            self.space = owner.call("open", environment="survey")["space"]
            self.key = dict(MAIN, space=self.space)
            with Peer(self.launch, "run", "--attach") as command, mcp:
                assert not command.call("view.list", space=self.space)["views"]
                yield command, mcp

    def create(self, a, b):
        def reach(code, arms):
            marks = [{"$id": k, "name": "站"} for k in ("red", "blue")]
            return a.call("create", space=self.space, plugin="probe.reach", title="同名",
                          values=dict(arms=arms, code=code, marks=marks))["id"]

        self.leaf = reach("end", [])
        self.middle = reach("middle", [arm("main", INNER, self.leaf)])
        self.other = reach("middle", [arm("main", INNER, self.leaf)])
        self.rows = [arm(k, shift, self.middle) for k, shift in SHIFT.items()]
        self.root = reach("root", self.rows)
        self.rev = a.call("env.flush", space=self.space)["savedRevision"]
        self.original = disk.stamp(self.folder)
        k = self.key
        a.call("view.create", **k, id=self.root, position=position(1.5))
        assert b.call("view.attach", **k)["connections"] == 2
        configure(b, k, 1, "blue", True)
        self.origin = current(a, k)
        for target, start in ((self.middle, 2), (self.leaf, 3)):
            fresh = b.call("view.update", **k, id=target)
            assert fresh["position"] == {} and not fresh["states"] and not fresh["focus"]["keys"], fresh
            a.call("view.update", **k, position=position(start + .5))
            configure(a, k, start, "red", False)
        self.default = current(a, k)
        base = b.call("view.read", **k)["document"]
        for name, start, mark, lines in (("bank", 10, "blue", False), ("ridge", 20, "red", True)):
            a.call("view.recall", **k, entry=self.default)
            a.call("view.store", **k, entry=name)
            assert current(b, k) == name and b.call("view.read", **k)["document"] == base
            configure(b, k, start, mark, lines)
            a.call("view.update", **k, position=position(start + .5))
        before = capture(a, k)
        for op, name, why in (("store", "ridge", "EntryExists"), ("forget", "ridge", "ActiveEntry"),
                              ("bind", self.origin, "ViewTargetMismatch"), ("recall", "missing", "MissingEntry")):
            reject(b, why, "view." + op, **k, entry=name)
            assert capture(a, k) == before
        token = before[1][self.origin]["token"]
        reject(b, "ViewTargetMismatch", "view.patch", **k, entry=self.origin,
               token=token, patches=[replace("/target", self.leaf)])
        assert capture(a, k) == before

        def direct(name, start, mark, lines):
            b.call("view.update", **k, id=self.root)
            check(a, k, self.root, 1.5, 1, "blue", True)
            a.call("view.update", **k, id=self.leaf)
            assert current(b, k) == name and not b.call("nav.state", **k)["history"]
            check(b, k, self.leaf, start + .5, start, mark, lines)

        direct(self.default, 3, "red", False)
        a.call("view.bind", **k, entry="ridge")
        direct("ridge", 20, "red", True)
        b.call("view.bind", **k, entry="ridge", unbind=True)
        direct(self.default, 3, "red", False)
        b.call("view.store", **k, entry="spare")
        b.call("view.bind", **k, entry="spare")
        b.call("view.recall", **k, entry=self.default)
        a.call("view.forget", **k, entry="spare")
        index, entries = capture(b, k)
        assert not index["bindings"] and "spare" not in entries
        assert len(entries) == 5 and len({e["document"]["target"] for e in entries.values()}) == 3
        self.report.update(targets=3, entries=len(entries), first=self.default)
        a.call("view.bind", **k, entry=self.default)
        b.call("view.update", **k, id=self.root)

    def enter(self, a, b, route, point, name, start, *, middle=None):
        # The two paths share both the penultimate object and the final edge.
        # The original entrance cannot be recovered from those alone.
        k = self.key
        parent = middle or self.middle
        where = point + SHIFT[route] + INNER
        a.call("view.update", **k, position=position(where))
        outer_entry = current(b, k)
        hit = b.call("nav.enter", **k, id=self.root, path=path(route))
        assert hit["id"] == parent and hit["position"] == position(point + INNER)
        if parent == self.middle:
            check(a, k, parent, point + INNER, 2, "red", False)
        middle_entry = current(b, k)
        hit = a.call("nav.enter", **k, id=parent, path=path("main"))
        assert hit["id"] == self.leaf and hit["position"] == position(point) and hit["depth"] == 2, hit
        assert current(b, k) == name, (route, name, b.call("view.entries", **k))
        check(b, k, self.leaf, point, start, "blue" if name == "bank" else "red", name == "ridge")
        trail = b.call("view.read", **k)["document"]["trail"]
        assert [(e["target"], e["path"], e["source"]) for e in trail] == [
            (self.root, path(route), parent), (parent, path("main"), self.leaf)], trail
        assert [e["returnEntry"] for e in trail] == [outer_entry, middle_entry], trail
        assert trail[0]["position"] == position(where)

    def back(self, a, b, route, old, new, *, sync=False, restored=False):
        k = self.key
        if not restored:
            b.call("view.update", **k, position=position(new))
        assert a.call("nav.state", **k)["position"] == position(new)
        reverse = (new if sync else old) + INNER
        for c, depth in ((a, 1), (b, 0)):
            hit = c.call("nav.back", **k, request=dict(sync=sync))
            assert hit["depth"] == depth and hit["linked"], hit
            if depth:
                check(b, k, self.middle, reverse, 2, "red", False)
            else:
                check(a, k, self.root, reverse + SHIFT[route], 1, "blue", True)
        self.report["returns"].append(dict(route=route, sync=sync, old=old, new=new,
                                           root=hit["position"]["metres"]))

    def edit_parked_parent(self, a, b, mode):
        # A different editor explicitly changed the parent while we were in
        # the child. Going back must keep both the departure and the new edit.
        sync = mode == "sync"
        k = dict(self.key, viewId=mode)
        a.call("view.create", **k, id=self.root, position=position(-1))
        b.call("view.attach", **k)
        default = current(b, k)
        unchanged = b.call("view.read", **k)
        a.call("view.store", **k, entry="alternate")
        configure(a, k, 51, "red", False)
        a.call("view.update", **k, position=position(51))
        a.call("nav.enter", **k, id=self.root, path=path("west"))
        parent = b.call("view.read", **k, entry="alternate")
        if mode == "reuse":
            # Reuse the name in the child. The unchanged default in the
            # parent is no more entitled to inherit the snapshot than this is.
            b.call("view.forget", **k, entry="alternate")
            b.call("view.store", **k, entry="alternate")
            configure(b, k, -12, "blue", True)
        else:
            patches = [replace("/position", position(90)), replace("/states/detail/value/start", 98)]
            if mode == "private":
                patches = [replace("/editors/probe.reach.editor~1map/lines", True)]
            b.call("view.patch", **k, entry="alternate", token=parent["token"], patches=patches)
        a.call("view.update", **k, position=position(-8.25))
        edited = b.call("view.read", **k, entry="alternate")
        result = a.call("nav.back", **k, request=dict(sync=sync))
        expected = -6 if sync else 51
        assert result["linked"] and result["position"] == position(expected), result
        check(b, k, self.root, expected, 51, "red", False)
        returned = current(b, k)
        assert returned not in (default, "alternate"), (returned, result)
        assert b.call("view.read", **k, entry="alternate") == edited
        assert b.call("view.read", **k, entry=default) == unchanged
        b.call("view.recall", **k, entry="alternate")
        if mode == "reuse":
            check(a, k, self.middle, -8.25, -12, "blue", True)
        elif mode == "private":
            check(a, k, self.root, 51, 51, "red", True)
        else:
            check(a, k, self.root, 90, 98, "red", False)
        a.call("view.detach", **k)
        b.call("view.close", **k)
        preserved = edited["document"]
        self.report.setdefault("parkedParent", {})[mode] = dict(
            entry=returned, returned=expected, preservedTarget=preserved["target"],
            metres=preserved["position"]["metres"], start=preserved["states"]["detail"]["value"]["start"],
            lines=preserved["editors"][MAP]["lines"])

    def branches(self, a, b):
        k = self.key
        initial = a.call("view.entries", **k)["entries"]
        for route in SHIFT:
            self.enter(a, b, route, 39, self.default, 3)
            a.call("view.bind", **k, entry="bank", via=True)
            self.back(a, b, route, 39, 0)
        self.enter(b, a, "west", 40, "bank", 10)
        b.call("view.update", **k, states=dict(detail=extent(30)))
        self.back(a, b, "west", 40, 9.25, sync=True)
        self.enter(a, b, "east", 40, "bank", 30)
        b.call("view.bind", **k, entry="bank", via=True, unbind=True)
        self.back(a, b, "east", 40, -7.75)
        self.enter(a, b, "east", 39, self.default, 3)
        b.call("view.bind", **k, entry="ridge", via=True)
        self.back(a, b, "east", 39, 0)
        self.enter(a, b, "east", 39, "ridge", 20)
        self.back(a, b, "east", 39, 9.25, sync=True)
        self.enter(a, b, "west", 39, "bank", 30)
        before = capture(a, k)
        for route in SHIFT:
            metres = 39 + SHIFT[route] + INNER
            hit = a.call("locate", space=self.space, id=self.root, path=path(route),
                         request=dict(position=position(metres)))
            assert hit["positions"] == [dict(position=position(39 + INNER))]
            sample = b.call("observe", **k, id=self.root, request=dict(arm=route, metres=metres))
            assert sample["value"] == dict(code="end", metres=39), sample
        image = a.call("observe", **k, id=self.leaf, editor=MAP, request=dict(width=82, height=5),
                       delivery=dict(encoding="none"))
        assert image["view"] == dict(mark="blue", lines=False, extent=extent(30)["value"])
        assert capture(b, k) == before
        self.report["projection"] = sample["value"]
        self.back(a, b, "west", 39, 12.75)
        a.call("view.recall", **k, entry="ridge")
        assert b.call("nav.state", **k)["depth"] == 2
        check(b, k, self.leaf, 9.25, 20, "red", True)
        # Revisit the previous frame over the other connection. Here 82 px
        # cover 20.5 m, so the 39 m mark in the west view starts at x=36.
        frame = b.call("frame.get", space=self.space, frame=image["frame"], delivery=dict(encoding="rgba"))
        pixels = b64decode(frame["rgba"])
        water = bytes((31, 74, 90, 255))
        mark = bytes((255, 112, 21, 255))
        assert pixels == (water * 36 + mark + water * 45) * 5
        self.report["westFrame"] = sha256(pixels).hexdigest()
        assert current(b, k) == "ridge"
        check(a, k, self.leaf, 9.25, 20, "red", True)
        b.call("view.update", **k, id=self.root)
        b.call("view.update", **k, id=self.leaf)
        assert current(a, k) == self.default and a.call("nav.state", **k)["depth"] == 0
        a.call("view.recall", **k, entry=self.origin)
        assert b.call("view.entries", **k)["entries"] == initial
        assert a.call("state", space=self.space)["revision"] == self.rev and disk.stamp(self.folder) == self.original

    def transactions(self, a, b):
        k = self.key
        b.call("view.save", **k, name="river")
        b.call("view.remember", space=self.space, items=[MAIN])
        bank = a.call("view.read", **k, entry="bank")
        ridge = b.call("view.read", **k, entry="ridge", path="/position")
        assert bank["document"]["position"] == position(12.75) and ridge["value"] == position(9.25)
        # Both clients have already read the old version. Neither write may
        # advance the token of the other entry, even if scheduled serially.
        barrier = Barrier(2)

        def write(c, op, **args):
            barrier.wait(timeout=10)
            c.call(op, **k, **args)

        with ThreadPoolExecutor(2) as pool:
            first = pool.submit(write, a, "view.write", entry="bank", token=bank["token"],
                                document=dict(bank["document"], position=position(-1.5)))
            second = pool.submit(write, b, "view.patch", entry="ridge", token=ridge["token"],
                                 patches=[replace("/position/metres", 4.5)])
            first.result()
            second.result()
        index, entries = before = capture(a, k)
        assert index["active"] == self.origin
        names = ("bank", "ridge")
        assert [entries[n]["document"]["position"] for n in names] == [position(-1.5), position(4.5)]
        self.report["parallel"] = {n: entries[n]["document"]["position"] for n in names}
        valid = [dict(MAIN, entry=n, token=entries[n]["token"], patches=[replace("/position", position(x))])
                 for n, x in zip(names, (16.5, 18.75))]
        stale = dict(valid[1], token=ridge["token"])
        bad = dict(valid[1], patches=[replace("/states/detail/value/length", 0)])
        active = dict(MAIN, token=entries[self.origin]["token"], patches=[replace("/position", {})])
        a.call("view.flush")
        files = disk.stamp(self.files)
        self.report["batchRejected"] = []
        for changes, reason in (([valid[0], stale], "StaleView"), ([valid[0], bad], "BelowMinimum"),
                                ([valid[0], valid[0]], "DuplicateView"),
                                ([active, dict(active, entry=self.origin)], "DuplicateView")):
            error = reject(b, reason, "view.batch", space=self.space, changes=changes)
            self.report["batchRejected"].append(error)
            a.call("view.flush")
            assert capture(a, k) == before and disk.stamp(self.files) == files
        b.call("view.batch", space=self.space, changes=valid, preview=True)
        b.call("view.flush")
        assert capture(a, k) == before and disk.stamp(self.files) == files
        a.call("view.batch", space=self.space, changes=valid)
        after, committed = capture(b, k)
        assert after == index and committed[self.origin] == entries[self.origin]
        for name, x in zip(names, (16.5, 18.75)):
            assert committed[name]["document"] == dict(entries[name]["document"], position=position(x))
        b.call("view.save", **k, name="west", autosave=False, entries=["bank"])
        a.call("view.flush")
        full, part = [a.call("view.saved", name=name)["document"] for name in ("river", "west")]
        assert full["uid"] != part["uid"] and full["active"] == self.origin and part["active"] == "bank"
        assert disk.view_entry(full) == committed[self.origin]["document"]
        assert disk.view_entry(part) == committed["bank"]["document"]
        assert set(full["entries"]) == set(entries) and set(part["entries"]) == {"bank"}
        for name, doc in full["entries"].items():
            assert dict(doc, environment=full["environment"]) == committed[name]["document"]
        assert len(full["bindings"]) == 3
        assert dict(target=self.leaf, entry=self.default) in full["bindings"]
        for route, name in zip(("west", "east"), names):
            edge = dict(target=self.leaf, entry=name, via=[
                dict(target=self.root, path=path(route), source=self.middle),
                dict(target=self.middle, path=path("main"), source=self.leaf)])
            assert edge in full["bindings"], full["bindings"]
            if route == "west":
                assert part["bindings"] == [edge]
        self.report.update(exported=list(part["entries"]), bindings=full["bindings"])
        assert b.call("env.flush", space=self.space)["savedRevision"] == self.rev
        assert disk.stamp(self.folder) == self.original
        return full, part

    def edit(self, c, patch):
        self.rev = c.call("patch", space=self.space, revision=self.rev, id=self.root,
                          patches=[patch])["revision"]
        assert c.call("env.flush", space=self.space)["savedRevision"] == self.rev

    def transfer(self, a, b):
        # Occupy every old number with a same-titled object in the recipient.
        a.call("env.create", environment="copy")
        space = a.call("open", environment="copy")["space"]
        for _ in range(self.root):
            a.call("create", space=space, plugin="probe.reach", title="同名", values=dict(code="decoy"))
        copy = a.call("env.copy", space=space, roots=[self.root], **{"from": self.space})
        mapping = copy["map"]
        root, middle, leaf = (mapping[str(i)] for i in (self.root, self.middle, self.leaf))
        assert min(root, middle, leaf) > self.root
        key = dict(MAIN, space=space)
        reject(b, "MissingMapping", "view.open", **key, name="west", mapping={str(self.leaf): leaf})
        assert not a.call("view.list", **key)["views"]
        assert not b.call("view.open", **key, name="west", mapping=mapping)["warnings"]
        check(a, key, leaf, 16.5, 30, "blue", False)
        assert b.call("view.entries", **key)["bindings"] == [dict(target=leaf, entry="bank", via=[
            dict(target=root, path=path("west"), source=middle),
            dict(target=middle, path=path("main"), source=leaf)])]
        assert b.call("nav.back", **key, request=dict(sync=True))["id"] == middle
        assert a.call("nav.back", **key, request=dict(sync=True))["id"] == root
        check(b, key, root, 16.5 + INNER + SHIFT["west"], 1, "blue", True)
        assert a.call("env.flush", space=space)["savedRevision"] == copy["revision"]
        self.report["transferred"] = mapping

    def resume(self, a, b, full, part):
        k = self.key
        result = b.call("view.resume", space=self.space)
        assert not result["warnings"] and len(result["views"]) == 1, result
        assert a.call("view.attach", **k)["connections"] == 2
        index, entries = capture(a, k)
        assert index["active"] == "ridge" and set(entries) == set(full["entries"])
        for name, doc in full["entries"].items():
            assert entries[name]["document"] == dict(doc, environment=full["environment"]), name
        check(b, k, self.leaf, 23.125, 20, "red", True)
        self.report["offline"] = dict(active=index["active"], position=entries["ridge"]["document"]["position"])
        self.back(a, b, "east", 39, 23.125, sync=True, restored=True)
        a.call("view.recall", **k, entry="bank")
        check(a, k, self.leaf, 16.5, 31.25, "blue", False)
        self.back(b, a, "west", 39, 16.5, restored=True)
        # A subset contains its own full trail, even when parent entries
        # were omitted. It can be handed to a second view independently.
        side = dict(k, viewId="extract")
        before = capture(a, k)
        assert not a.call("view.open", **side, name="west")["warnings"]
        assert a.call("view.read", **side)["document"] == disk.view_entry(part)
        check(a, side, self.leaf, 16.5, 30, "blue", False)
        for target in (self.middle, self.root):
            assert a.call("nav.back", **side)["id"] == target
        check(a, side, self.root, 39 + SHIFT["west"] + INNER, 1, "blue", True)
        assert capture(b, k) == before
        a.call("view.close", **side)
        assert b.call("env.flush", space=self.space)["savedRevision"] == self.rev
        assert disk.stamp(self.folder) == self.original

    def reorder_and_retarget(self, a, b):
        k = self.key
        self.edit(b, replace("/arms", self.rows[::-1]))
        for route, name, value in (("east", "ridge", 20), ("west", "bank", 31.25)):
            self.enter(a, b, route, 7.75, name, value)
            self.back(a, b, route, 7.75, 2.125, sync=True)
        self.enter(a, b, "west", 4.25, "bank", 31.25)
        a.call("view.save", **k, name="before", autosave=False)
        b.call("view.flush")
        snapshot = disk.stamp(self.files)["before.view"]
        assert a.call("nav.back", **k)["id"] == self.middle
        bank = b.call("view.read", **k, entry="bank")
        # The replacement uses the same title, path, member names and leaf.
        # Only the intervening composition number differs.
        self.edit(a, replace(path("west"), self.other))
        nav = b.call("nav.state", **k)
        assert nav["depth"] == 1 and not nav["history"][0]["linked"], nav
        invalid = b.call("view.read", **k, entry="bank")
        assert invalid["document"] == bank["document"] and invalid["token"] == bank["token"]
        assert any(w["entry"] == "bank" and w["code"] == "StaleReference" and w["path"] == "/trail/0/path"
                   for w in invalid["warnings"]), invalid
        assert not b.call("view.read", **k, entry="ridge")["warnings"]
        reject(b, "StaleReference", "view.patch", **k, entry="bank", token=invalid["token"],
               patches=[replace("/position", position(100))])
        assert a.call("view.read", **k, entry="bank") == invalid
        reject(b, "StaleReference", "nav.back", **k, request=dict(sync=True))
        assert a.call("nav.state", **k) == nav
        hit = a.call("nav.back", **k)
        assert not hit["linked"] and hit["id"] == self.root
        check(b, k, self.root, 4.25 + SHIFT["west"] + INNER, 1, "blue", True)
        self.enter(a, b, "west", 3, self.default, 3, middle=self.other)
        assert b.call("nav.back", **k)["id"] == self.other
        assert b.call("nav.back", **k)["id"] == self.root
        self.enter(b, a, "east", 3, "ridge", 20)
        self.back(a, b, "east", 3, 5.75, sync=True)
        broken = dict(k, viewId="broken")
        result = b.call("view.open", **broken, name="before", autosave=True)
        assert any(w["code"] == "StaleReference" and w["preserved"] is False and w["entry"] == "bank"
                   and w["path"] == "/trail/0/path" and path("west") in w["subject"]
                   for w in result["warnings"]), result
        assert a.call("view.attach", **broken)["id"] == self.root
        assert not b.call("view.read", **broken).get("name")
        assert b.call("nav.state", **broken)["depth"] == 0
        b.call("view.update", **broken, position=position(-88))
        b.call("view.flush")
        assert disk.stamp(self.files)["before.view"] == snapshot
        self.report["retargeted"] = dict(old=self.middle, new=self.other, default=self.default,
                                         originalPreserved=True, inactive=invalid["warnings"],
                                         warnings=result["warnings"])
        self.rev = a.call("undo", space=self.space, revision=self.rev)["revision"]
        self.enter(a, b, "west", -2, "bank", 31.25)
        self.back(b, a, "west", -2, 6.75, sync=True)
        self.rev = b.call("undo", space=self.space, revision=self.rev)["revision"]
        assert a.call("env.flush", space=self.space)["savedRevision"] == self.rev
        assert disk.read(self.folder)["comps"][str(self.root)]["values"]["arms"] == self.rows
        self.report["finalRevision"] = self.rev

    def run(self):
        with self.runtime(initial=True) as (a, b):
            self.create(a, b)
            self.branches(a, b)
            full, part = self.transactions(a, b)
            for mode in ("back", "sync", "private", "reuse"):
                self.edit_parked_parent(a, b, mode)
        file = self.files / "river.view"
        assert json.loads(file.read_bytes()) == full
        assert json.loads((self.files / "west.view").read_bytes()) == part
        self.report["viewOnlyRevision"] = self.rev
        full["active"] = "ridge"
        full["entries"]["ridge"]["position"] = position(23.125)
        full["entries"]["bank"]["states"]["detail"] = extent(31.25)
        write_text(file, full)
        with self.runtime() as (a, b):
            self.resume(a, b, full, part)
            self.transfer(a, b)
            self.reorder_and_retarget(a, b)
        assert len(set(self.report["owners"])) == 2
        assert json.loads((self.files / "west.view").read_bytes()) == part
        return self.report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--release", type=Path, default=Path("."))
    for option in ("host", "sdk", "runtime", "mcp"):
        parser.add_argument("--" + option, type=Path)
    args = parser.parse_args()
    host = (args.host or next(args.release.glob("Cutrans *.app/Contents/MacOS/cutrans-headless"))).resolve()
    runtime = (args.runtime or args.release / "Runtime/libcutrans-llvm.dylib").resolve()
    mcp = (args.mcp or args.release / "Plugins/ct.mcp.cti").resolve()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as scratch:
        work = Path(scratch)
        sdk = shutil.copytree(args.sdk or args.release / "SDK", work / "SDK")
        sys.path.insert(0, str(sdk))
        original = Path.cwd()
        try:
            os.chdir(work)  # The SDK's attached MCP process inherits this directory.
            report = Survey(host, sdk, runtime, mcp, work).run()
        finally:
            os.chdir(original)
    proof = Path(os.environ["CUTRANS_PROOF_DIR"]) / "entries42.json"
    write_text(proof, report)
    print("PASS", proof)


if __name__ == "__main__":
    main()
