"""Black-box VIEW files, shared MCP edits and restart. Run under dev_task.py run."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
from threading import Barrier

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from disk import view_entry
from frontends.runtime import Peer


MAIN = dict(observer="author", viewId="desk")
SIDE = dict(observer="reviewer", viewId="desk")
LENS = "probe.lens/main"
DRAG_EDITOR = r"""
const ct = @import("cutrans");
const V = ct.Value;
export fn ct_draw(raw: *ct.CT, _: V, view: V) V {
    const c = ct.Call{ .raw = raw };
    const q = c.request();
    const out = c.buffer(@intFromFloat(c.number(q, "width") * c.number(q, "height") * 4)) orelse return null;
    @memset(out.bytes, @intFromFloat(c.number(c.get(view, "window"), "start")));
    return out.value;
}
export fn ct_interact(raw: *ct.CT, values: V, view: V, event: V, _: V) V {
    const c = ct.Call{ .raw = raw };
    const out = c.object() orelse return null;
    const next = c.clone(view) orelse return null;
    const range = c.clone(c.get(view, "window")) orelse return null;
    c.put(range, "start", c.get(event, "x"));
    c.put(next, "window", range);
    c.put(out, "view", next);
    const pos = c.object() orelse return null;
    c.put(pos, "station", c.get(event, "y"));
    c.put(out, "position", pos);
    // Bottom half edits the actual work as well as the viewport.
    if (c.number(event, "y") >= 16) {
        const draft = c.clone(values) orelse return null;
        c.put(draft, "marker", c.get(event, "x"));
        c.put(out, "values", draft);
    }
    return out;
}
"""


def build(sdk, work, env):
    """An editor with a shared range, primary selection and three private fields."""
    def package(name, code="", **spec):
        folder = work / name
        folder.mkdir()
        manifest = dict(abi=49, name=name, title=name, **spec)
        (folder / "plugin.json").write_text(json.dumps(manifest))
        if code:
            (folder / "plugin.zig").write_text(code)
        output = work / (name + ".cti")
        libs = [arg for lib in spec.get("requires", []) for arg in ("--lib", work / lib)]
        subprocess.run([sys.executable, "-B", sdk / "pack.py", folder, output, *libs],
                       cwd=work, env=env, check=True, timeout=120)
        return output

    def schema(**fields):
        return dict(type="object", fields=fields)

    ranges = schema(start=dict(type="number", min=0, max=255),
                    span=dict(type="number", min=0.01, default=10))
    yield package("probe.axes", viewTypes=dict(range=ranges))
    rows = dict(type="array", label="name", identity=True, items=schema(name=dict(type="string")))
    ref = dict(type="ref", format="probe.map", locate="identity")
    fmt = dict(present="value", collections=dict(stops=dict(title="Stops")))
    yield package("probe.board", """
const ct = @import("cutrans");
export fn ct_render(_: *ct.CT, values: ct.Value) ct.Value { return values; }
""", formats={"probe.map": fmt}, projection="probe.map", publish=dict(stops=dict(path="/rows")),
                  schema=schema(rows=rows, source=ref, marker=dict(type="number", default=0)))
    local = dict(type="local", target="/rows")
    member = dict(type="member", source="/source", collection="stops")
    editor = {"target": "probe.board", "title": "Map", "as": "image", "pointer": True,
              "focus": "row", "schema": schema(row=local, pin=local, remote=member, guides=dict(type="boolean")),
              "bindings": {"window": dict(type="probe.axes/range", instance="main")}}
    yield package("probe.lens", DRAG_EDITOR,
                  requires=["probe.board", "probe.axes"], editors=dict(main=editor))


def extent(start):
    return dict(type="probe.axes/range", value=dict(start=start, span=12.75))


def view(c, key):
    return c.call("view.read", **key)["document"]


def settings(c, key):
    return c.call("state", **key)["view"]["settings"]


def replace(path, value):
    return dict(op="replace", path=path, value=value)


def stamp(folder):
    return {str(f.relative_to(folder)): (f.stat().st_mtime_ns, sha256(f.read_bytes()).hexdigest())
            for f in sorted(folder.rglob("*")) if f.is_file()}


def write_text(path, doc):
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


class Check:
    def __init__(self, host, sdk, runtime, mcp, work):
        self.work = work
        self.home = work / "home"
        self.files = self.home / "Views"
        self.env = dict(os.environ, CUTRANS_HOME=str(self.home), CUTRANS_RUNTIME=str(runtime),
                        HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/")
        self.env.pop("CUTRANS_PROVIDERS", None)
        self.launch = dict(exe=host, settings=dict(env=self.env, cwd=work))
        axes, board, lens = build(sdk, work, self.env)
        self.archives = [mcp, axes, board, lens]
        self.view_plugins = [axes, lens]
        self.report = dict(host=sha256(host.read_bytes()).hexdigest(), owners=[], rejected={})

    @contextmanager
    def runtime(self, *, install=(), remove=(), crash=False):
        from client import Client
        with ExitStack() as stack:
            owner = Peer(self.launch, "serve")
            # Peer checks for a normal EOF exit. The deliberate SIGKILL case
            # owns this Popen directly, including closing both of its pipes.
            stack.enter_context(owner.p if crash else owner)
            owner.call("service.list")
            self.report["owners"].append(owner.p.pid)
            for name in remove:
                owner.call("uninstall", plugin=name)
            for path in install:
                owner.call("install", path=str(path))

            def connect():
                c = Client(self.launch["exe"], mode="attach")
                c.env = self.env
                return stack.enter_context(c)

            yield connect(), connect()
            if crash:
                # Never discover or signal processes by name or by a PID from disk.
                assert owner.p.poll() is None
                print("Stopping the test owner. Both attached clients should report DesktopDisconnected.", flush=True)
                owner.p.kill()
                assert owner.p.wait(timeout=10) == -signal.SIGKILL
                self.report["killedOwner"] = owner.p.pid

    def reject(self, label, c, op, reason, **args):
        from client import ToolError
        try:
            c.call(op, **args)
        except ToolError as exc:
            error = exc.payload["err"]
            assert error == reason, (label, exc.payload)
            self.report["rejected"][label] = error
            return
        raise AssertionError((label, "unexpected success", op, args))

    def disk(self, name):
        return self.files / (name + ".view")

    def saved_file(self, c, name):
        doc = c.call("view.saved", name=name)["document"]
        assert doc == json.loads(self.disk(name).read_bytes())
        return doc

    def saved(self, c, name):
        return view_entry(self.saved_file(c, name))

    def transactions(self, a, b, main, side):
        from client import ToolError
        s = main["space"]
        first = a.call("view.read", **main)
        assert first["entry"] == a.call("view.entries", **main)["active"]
        doc = first["document"]
        assert doc["environment"] == self.identity and doc["target"] == self.parent, doc
        assert doc["focus"] == dict(path="/rows", keys=["north"]) and doc["editor"] == LENS
        assert doc["editors"][LENS] == dict(pin="west", remote="east", guides=True), doc
        assert doc["sources"][LENS]["/source#stops"] == [self.child] and doc["states"] == dict(main=extent(7)), doc
        assert set(doc) <= {"environment", "target", "position", "focus", "editor", "editors",
                            "sources", "states", "trail"}, doc
        change = dict(main, token=first["token"], document=dict(doc, position={"station": "北站"}))
        self.reject("transientField", b, "view.write", "UnknownField", **main,
                    token=first["token"], document=dict(doc, gesture={"x": 1}), preview=True)
        double = dict(doc["editors"][LENS], window=extent(8)["value"])
        self.reject("privateBinding", b, "view.write", "UnknownField", **main,
                    token=first["token"], document=dict(doc, editors={LENS: double}))
        a.call("view.write", **change, preview=True)
        assert b.call("view.read", **main) == first
        b.call("view.flush")
        assert self.saved(b, "primary") == doc
        a.call("view.write", **change)
        assert view(b, main) == change["document"]
        self.reject("staleWrite", b, "view.write", "StaleView", **change)

        # The token from a partial read includes even unrelated private fields.
        local = b.call("view.read", **main, path="/position")
        assert "document" not in local and local["value"] == {"station": "北站"}
        current = settings(a, main)
        a.call("view", **main, id=self.parent, editor=LENS, settings=dict(current, guides=False))
        assert not settings(b, main)["guides"]
        self.reject("privateConflict", b, "view.patch", "StaleView", **main, token=local["token"],
                    patches=[replace("/position/station", "lost")])
        baseline = a.call("view.read", **main)
        edit = dict(main, token=baseline["token"], patches=[
            replace("/editors/probe.lens~1main/guides", True),
            replace("/states/main/value/start", 12.5),
            dict(op="add", path="/position/point", value=[1, 2]),
            dict(op="remove", path="/position/point/0")])
        b.call("view.patch", **edit, preview=True)
        assert a.call("view.read", **main) == baseline
        b.call("view.patch", **edit)
        assert a.call("view.read", **main, path="/position/point")["value"] == [2]
        assert settings(a, main) == dict(current, window=extent(12.5)["value"])
        self.reject("stalePatch", a, "view.patch", "StaleView", **edit)

        def pair():
            return [a.call("view.read", **key) for key in (main, side)]

        def batch(before, tag):
            return [dict(key, token=v["token"], patches=[replace("/position", {"station": tag + str(i)})])
                    for i, (v, key) in enumerate(zip(before, (MAIN, SIDE)))]

        outdated = b.call("view.read", **side)["token"]
        a.call("view.update", **side, position={"station": "changed"})
        before = pair()
        valid = batch(before, "verified")
        a.call("view.flush")
        untouched = stamp(self.files)
        bad = [*valid[1]["patches"], replace("/states/main/value/span", 0)]
        self.reject("invalidPatch", b, "view.patch", "BelowMinimum", **side, token=before[1]["token"], patches=bad)
        self.reject("previewDuplicate", a, "view.batch", "DuplicateView", space=s,
                    changes=[valid[0], valid[0]], preview=True)
        for label, second, error in (
            ("duplicate", valid[0], "DuplicateView"),
            ("badRange", dict(valid[1], patches=bad), "BelowMinimum"),
            ("staleSecond", dict(valid[1], token=outdated), "StaleView"),
        ):
            self.reject(label, b, "view.batch", error, space=s, changes=[valid[0], second])
            assert pair() == before
            b.call("view.flush")
            assert stamp(self.files) == untouched
        a.call("view.batch", space=s, changes=valid, preview=True)
        b.call("view.flush")
        assert pair() == before and stamp(self.files) == untouched
        b.call("view.batch", space=s, changes=valid)
        ready = pair()
        for i, result in enumerate(ready):
            assert result["document"]["position"] == {"station": "verified" + str(i)}
            assert result["token"] != before[i]["token"]

        gate = Barrier(2)

        def race(client, tag):
            gate.wait(timeout=5)
            try:
                client.call("view.batch", space=s, changes=batch(ready, tag))
                return tag
            except ToolError as exc:
                assert exc.payload["err"] == "StaleView", exc.payload
                return None

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(race, (a, b), ("left", "right")))
        assert results.count(None) == 1, results
        winner = next(x for x in results if x)
        self.report["batchWinner"] = winner
        a.call("view.flush")
        for i, (name, result) in enumerate(zip(("primary", "secondary"), pair())):
            assert result["document"]["position"] == {"station": winner + str(i)}
            assert result["document"] == self.saved(b, name)

    def begin_drag(self, a, b, main, *, paint=False):
        before = view(b, main)
        frame = a.call("observe", **main, id=before["target"], editor=LENS,
                       request=dict(width=80, height=32), delivery=dict(encoding="none"))
        assert frame["pointer"] and not frame["preview"]
        stroke = dict(main, observation=frame["observation"])
        for phase, x in (("down", 47), ("drag", 59)):
            assert a.call("pointer", **stroke, phase=phase, x=x, y=21 if paint else 5)["preview"]
        assert b.call("view.attach", **main)["busy"] == "gesture"
        active = b.call("view.read", **main)
        assert active["document"] == before
        if not paint:
            side = dict(SIDE, space=main["space"])
            snapshot = b.call("view.read", **side)
            self.reject("busyWrite", b, "view.write", "GestureInProgress", **main,
                        token=active["token"], document=dict(before, position={"station": "lost"}))
            self.reject("busyBatch", b, "view.batch", "GestureInProgress", space=main["space"],
                        changes=[dict(key, token=v["token"], patches=[replace("/position", {})])
                                 for key, v in ((SIDE, snapshot), (MAIN, active))])
            assert b.call("view.read", **side) == snapshot
        draft = b.call("observe", **main, id=before["target"], editor=LENS,
                       request=dict(width=80, height=32), delivery=dict(encoding="none"))
        assert draft["preview"] and draft["view"]["window"]["start"] == 59
        if paint:
            preview = a.call("observe", **main, id=before["target"], preview=True)["value"]
            ordinary = b.call("observe", **main, id=before["target"])["value"]
            assert preview["marker"] == 59 and ordinary["marker"] == 0
            assert a.call("env.flush", space=main["space"])["savedRevision"] == self.revision
            self.report["pendingStroke"] = dict(draft=preview["marker"], committed=ordinary["marker"])
        b.call("view.flush")
        assert self.saved(b, "primary") == before
        return stroke

    def foreign(self, c, s, main):
        c.call("env.create", environment="foreign")
        other = c.call("open", environment="foreign")["space"]
        # Deliberately populate the old numbers with identical-looking objects.
        for _ in range(3):
            c.call("create", space=other, plugin="probe.board", title="同名", values=self.board)
        copied = c.call("env.copy", space=other, roots=[self.parent], **{"from": s})
        mapping = copied["map"]
        target = mapping[str(self.child)]
        assert target != self.child
        assert not c.call("view.resume", space=other)["views"]
        wrong = dict(main, space=other)
        self.reject("differentEnvironment", c, "view.open", "WrongEnvironment", **wrong, name="primary")
        self.reject("missingMapping", c, "view.open", "MissingMapping", **wrong,
                    name="primary", mapping={str(self.child): target})
        assert not c.call("view.list", **wrong)["views"]
        c.call("view.open", **wrong, name="primary", mapping=mapping)
        doc = view(c, wrong)
        status = c.call("env.status", space=other)
        assert doc["target"] == target and doc["environment"] == status["id"] != self.identity
        assert doc["trail"][0]["target"] == mapping[str(self.parent)]
        assert doc["trail"][0]["source"] == target
        assert doc["sources"][LENS]["/source#stops"] == [mapping[str(self.leaf)]]
        assert settings(c, wrong) == settings(c, main)
        assert c.call("nav.back", **wrong)["id"] == mapping[str(self.parent)]
        assert settings(c, wrong)["remote"] == "east"

        file = self.saved_file(c, "template")
        assert set(file) == {"kind", "uid", "settings"} and file["kind"] == "template" and file["uid"]
        template = file["settings"]
        assert not any(template.get(k) for k in ("environment", "target", "position", "trail", "sources"))
        assert not template.get("focus", {}).get("keys")
        assert not any(template["editors"][LENS].get(k) for k in ("row", "pin", "remote"))
        key = dict(wrong, viewId="fromTemplate")
        c.call("view.open", **key, name="template", id=target)
        assert view(c, key)["target"] == target and not view(c, key)["position"]
        assert settings(c, key) == dict(guides=True, row="", pin="", remote="", window=extent(19)["value"])
        c.call("view.update", **key, position={"station": "private"})
        c.call("view.flush")
        assert self.saved_file(c, "template") == file
        assert c.call("env.status", space=other)["revision"] == copied["revision"]
        self.report["mapping"] = mapping

    def create(self, a, b):
        import protocol
        actual = {tool["name"]: tool["inputSchema"] for tool in a.tools()}
        for tool in protocol.tools():
            if tool["name"].startswith("view."):
                assert actual[tool["name"]] == tool["inputSchema"], tool["name"]
        a.call("env.create", environment="map")
        s = a.call("open", environment="map")["space"]
        self.board = dict(rows=[{"$id": k, "name": "站"} for k in ("north", "east", "west")], source=0)

        def board(source):
            return a.call("create", space=s, plugin="probe.board", title="同名",
                          values=dict(self.board, source=source))["id"]

        self.leaf = board(0)
        self.child = board(self.leaf)
        self.parent = board(self.child)
        status = a.call("env.flush", space=s)
        self.identity, self.revision = status["id"], status["savedRevision"]
        self.report["initialRevision"] = self.revision
        self.expected = a.call("observe", space=s, id=self.parent)["value"]
        contents = self.home / "Environments" / "map"
        self.original = stamp(contents)
        assert "environment.json" in self.original and "next" in self.original
        main, side = dict(MAIN, space=s), dict(SIDE, space=s)
        tools = dict(row="north", guides=True, pin="west", remote="east")
        for key, start, name in ((main, 7, "primary"), (side, 33, "secondary")):
            a.call("view.create", **key, id=self.parent, position={"station": "A"}, states=dict(main=extent(start)))
            a.call("view", **key, id=self.parent, editor=LENS, settings=tools)
            assert b.call("view.attach", **key)["connections"] == 2
            a.call("view.save", **key, name=name)
        a.call("view.flush")
        self.transactions(a, b, main, side)

        old = view(a, main)
        stroke = self.begin_drag(a, b, main)
        a.call("pointer", **stroke, phase="cancel")
        assert view(b, main) == old
        stroke = self.begin_drag(a, b, main)
        a.call("pointer", **stroke, phase="up", x=22, y=6)
        parent = view(b, main)
        assert parent["states"]["main"] == extent(22) and parent["position"] == {"station": 6}
        a.call("view.flush")
        assert self.saved(a, "primary") == parent
        b.call("nav.enter", **main, id=self.parent, path="/source")
        a.call("view.update", **main, states=dict(main=extent(19)), position={"station": "B"})
        b.call("view", **main, id=self.child, editor=LENS, settings=tools)
        a.call("view.save", **main, name="template", template=True)
        b.call("view.save", **side, name="frozen", autosave=False)
        b.call("view.flush")
        assert set(a.call("view.saved")["names"]) == {"primary", "secondary", "template", "frozen"}
        assert len({self.saved_file(a, name)["uid"] for name in ("primary", "secondary", "template", "frozen")}) == 4
        assert self.saved(a, "primary") == view(b, main)

        # Opening the file and attaching to its live instance have different effects.
        copy = dict(main, viewId="copy")
        self.reject("twoWriters", a, "view.open", "ViewFileInUse", **copy, name="primary", autosave=True)
        a.call("view.open", **copy, name="primary")
        unchanged = view(b, main)
        assert view(a, copy) == unchanged
        a.call("view.update", **copy, position={"station": "copy"})
        self.reject("ownedFile", a, "view.save", "ViewFileInUse", **copy, name="primary", replace=True)
        self.reject("existingFile", a, "view.save", "ViewFileExists", **copy, name="frozen")
        a.call("view.flush")
        assert view(b, main) == self.saved(b, "primary") == unchanged
        assert self.saved(a, "frozen") == view(a, side)
        a.call("view.save", **copy, name="frozen", replace=True, autosave=False)
        a.call("view.flush")
        assert self.saved(a, "frozen") == view(a, copy)
        writable = dict(copy, viewId="writable")
        a.call("view.open", **writable, name="frozen", autosave=True)
        a.call("view.update", **writable, position={"station": "autosaved"})
        b.call("view.flush")
        assert self.saved(b, "frozen") == view(a, writable) != view(a, copy)
        a.call("view.close", **writable)

        a.call("view.remember", space=s, items=[MAIN, SIDE])
        a.call("view.remember", space=s, profile="review", items=[SIDE])
        a.call("view.remember", space=s, profile="reverse", items=[SIDE, MAIN])
        a.call("view.remember", space=s, profile="cleared", items=[MAIN])
        a.call("view.remember", space=s, profile="cleared", items=[])
        self.reject("unbound", a, "view.remember", "UnboundView", space=s, items=[SIDE, dict(MAIN, viewId="copy")])
        a.call("view.flush")
        record = self.home / "Settings" / "resume.json"
        remembered = record.read_bytes()
        assert self.identity in json.dumps(json.loads(remembered))
        self.foreign(b, s, main)
        b.call("view.attach", **copy)
        b.call("observe", **copy, id=self.child, editor=LENS,
               request=dict(width=48, height=16), delivery=dict(encoding="none"))
        b.call("view.detach", **copy)
        b.call("view.flush")
        assert record.read_bytes() == remembered
        export = self.work / "delivery"
        a.call("env.export", space=s, path=str(export), includePackages=True)
        assert {p.name for p in (export / "Packages").iterdir()} == {"probe.board"}
        assert not list(export.rglob("*.view")) and not list(export.rglob("resume.json"))
        assert stamp(contents) == self.original
        assert a.call("env.status", space=s)["revision"] == self.revision
        assert a.call("observe", space=s, id=self.parent)["value"] == self.expected
        # No final flush. Successful EOF must drain the last committed version.
        for i in range(25):
            b.call("view.update", **main, position={"station": i})
        self.normal = view(a, main)
        self.manual = view(b, side)

    def reopen(self, c):
        c.call("blank")  # Force a different space number from the initial process.
        s = c.call("open", environment="map")["space"]
        assert not c.call("view.list", space=s)["views"]
        assert c.call("env.status", space=s)["savedRevision"] == self.revision
        assert c.call("observe", space=s, id=self.parent)["value"] == self.expected
        return s, dict(MAIN, space=s), dict(SIDE, space=s)

    @staticmethod
    def resume(c, s, expected, **args):
        result = c.call("view.resume", space=s, **args)
        assert [dict(observer=v["observer"], viewId=v["viewId"]) for v in result["views"]] == expected, result
        return result["warnings"]

    def manual_restart(self, a, b):
        s, main, side = self.reopen(a)
        assert not self.resume(a, s, [], profile="cleared")
        assert not self.resume(a, s, [], profile="unknown")
        assert not self.resume(a, s, [SIDE], profile="review")
        assert view(a, side) == self.manual
        assert not settings(a, side)["guides"]
        key = dict(side, viewId="manual-copy")
        b.call("view.open", **key, name="secondary")
        assert view(b, key) == self.manual
        b.call("view.close", **key)

        a.call("view.create", **main, id=self.leaf, position={"station": "already here"})
        existing = view(a, main)
        self.resume(b, s, [MAIN, SIDE], profile="local")
        self.resume(b, s, [SIDE, MAIN], profile="reverse")
        self.resume(b, s, [MAIN, SIDE])
        assert view(b, main) == existing and b.call("view.attach", **main)["connections"] == 2
        assert self.saved(b, "primary") == self.normal
        a.call("view.detach", **main)
        b.call("view.close", **main)
        assert not self.resume(a, s, [MAIN, SIDE])
        assert view(a, main) == self.normal
        assert b.call("view.attach", **main)["connections"] == 2
        assert b.call("nav.back", **main)["id"] == self.parent
        assert settings(a, main)["window"] == extent(22)["value"]
        assert settings(a, main)["remote"] == "east"
        b.call("view.update", **main, position={"station": "before crash"})
        b.call("view.flush")
        self.durable = self.saved(b, "primary")
        assert self.durable == view(a, main)
        self.report["normalExit"] = dict(last=self.normal["position"], manual=self.manual["position"],
                                          active=existing["position"], profiles=["local", "review", "reverse", "cleared"])
        self.interrupted = self.begin_drag(a, b, main, paint=True)["observation"]

    def recover(self, a, b):
        s, main, side = self.reopen(a)
        assert not self.resume(b, s, [MAIN, SIDE])
        assert view(b, main) == self.durable and view(b, side) == self.manual
        assert a.call("view.attach", **main)["ready"]
        assert settings(a, main)["window"] == extent(22)["value"]
        self.reject("oldStroke", a, "pointer", "InvalidObservation", **main,
                    phase="up", observation=self.interrupted, x=72, y=6)
        assert view(b, main) == self.durable
        self.report["afterKill"] = dict(position=self.durable["position"], range=settings(a, main)["window"],
                                        marker=a.call("observe", **main, id=self.parent)["value"]["marker"])
        assert stamp(self.home / "Environments" / "map") == self.original

        b.call("view.save", **main, name="rows", autosave=False)
        b.call("view.flush")
        key = dict(main, viewId="check")
        b.call("view.open", **key, name="rows")
        # A valid previous single selection survives deletion of the other
        # row. It must not become the new selection when the group expires.
        b.call("view.update", **key, focus=dict(path="/rows", keys=["east"]))
        multiple = dict(path="/rows", keys=["east", "north"])
        b.call("view.update", **key, focus=multiple)
        b.call("view.save", **key, name="multiple", autosave=False)
        token = b.call("view.read", **key)["token"]
        b.call("view.patch", **key, token=token, patches=[replace("/focus/keys", ["west"])])
        assert settings(b, key)["row"] == "west"
        b.call("view.close", **key)
        a.call("view.detach", **main)
        b.call("view.close", **main)
        b.call("view.close", **side)
        b.call("view.flush")
        files = stamp(self.files)
        rev = self.revision

        def edit(patch):
            nonlocal rev
            rev = a.call("patch", space=s, id=self.parent, patches=[patch], revision=rev)["revision"]

        edit(replace("/rows", list(reversed(self.board["rows"]))))
        b.call("view.open", **key, name="rows")
        assert settings(b, key)["row"] == "north"
        b.call("view.close", **key)
        b.call("view.open", **key, name="multiple")
        assert view(b, key)["focus"] == multiple
        b.call("view.close", **key)
        edit(dict(op="remove", path="/rows/@north"))
        missing = {}
        for name in ("rows", "multiple"):
            gone = b.call("view.open", **key, name=name, autosave=True)
            assert not view(b, key)["focus"]["keys"] and not settings(b, key)["row"], gone
            assert settings(b, key)["pin"] == "west" and settings(b, key)["remote"] == "east"
            b.call("view.update", **key, position={"station": "missing row"})
            b.call("view.flush")
            assert stamp(self.files) == files and gone["warnings"]
            missing[name] = gone["warnings"]
            b.call("view.close", **key)
        rev = a.call("undo", space=s, revision=rev)["revision"]

        # The new source publishes the very same member key. Retargeting
        # cannot silently move the old member selection to the new object.
        edit(replace("/source", self.leaf))
        changed = b.call("view.open", **key, name="rows", autosave=True)
        assert settings(b, key)["remote"] == "" and settings(b, key)["row"] == "north", changed
        b.call("view.update", **key, position={"station": "new source"})
        b.call("view.flush")
        assert stamp(self.files) == files
        b.call("view.close", **key)
        for _ in range(2):
            rev = a.call("undo", space=s, revision=rev)["revision"]
        assert a.call("env.flush", space=s)["savedRevision"] == rev
        assert a.call("observe", space=s, id=self.parent)["value"] == self.expected
        self.revision = rev
        assert changed["warnings"]
        self.report.update(finalRevision=rev, deletedRow=missing, changedSource=changed["warnings"])

        # A missing provider hides its fields from the live editor. Changing
        # the position still saves, retaining the original editor settings.
        a.call("view.open", **main, name="primary", autosave=True)
        b.call("view.attach", **main)
        assert settings(b, main)["remote"] == "east"
        before = self.saved_file(a, "primary")
        a.call("uninstall", plugin="probe.lens")
        assert b.call("editors", space=s, id=self.parent)["editors"] == []
        assert b.call("view.read", **main)["name"] == "primary"
        assert view(b, main) == self.durable
        assert b.call("view.attach", **main)["states"] == self.durable["states"]
        a.call("view.flush")
        assert self.saved_file(b, "primary") == before
        position = {"station": "after uninstall"}
        b.call("view.update", **main, position=position)
        a.call("view.flush")
        before["entries"][before["active"]]["position"] = position
        assert self.saved_file(b, "primary") == before
        self.durable = dict(self.durable, position=position)
        assert view(b, main) == self.durable
        change = stamp(self.files)
        assert {k for k in files if files[k] != change[k]} == {"primary.view"}
        assert a.call("observe", space=s, id=self.parent)["value"] == self.expected
        self.report["liveRemoval"] = dict(bound=True, preservedSettings=True, position=position)
        return change

    def stripped(self, a):
        s, main, side = self.reopen(a)
        assert a.call("editors", space=s, id=self.parent)["editors"] == []
        saved = stamp(self.files)
        warnings = self.resume(a, s, [MAIN, SIDE])
        for name in (LENS, "probe.axes/range"):
            assert any(w["subject"] == name and w["code"] == "MissingPackage" and w["preserved"]
                       and w["path"] for w in warnings), warnings
        for key, name, expected in ((main, "primary", self.durable), (side, "secondary", self.manual)):
            read = a.call("view.read", **key)
            assert read["name"] == name and read["document"] == expected, read
            assert a.call("view.attach", **key)["states"] == {}
        a.call("view.flush")
        assert stamp(self.files) == saved and a.call("env.status", space=s)["revision"] == self.revision
        self.report["missingPackages"] = warnings

    def external(self, a, b):
        s, main, _ = self.reopen(a)
        warnings = self.resume(a, s, [MAIN])
        assert warnings and self.disk("secondary").read_bytes() == b'{"target":'
        assert view(a, main) == self.durable
        self.report["malformed"] = warnings
        b.call("view.attach", **main)
        a.call("view.flush")
        # Simulate a second text editor replacing the file after our last flush.
        path = self.disk("primary")
        outside = json.loads(path.read_bytes())
        outside["entries"][outside["active"]]["position"] = {"station": "external"}
        write_text(path, outside)
        edit = path.read_bytes()
        a.call("view.update", **main, position={"station": "in memory"})
        self.reject("externalConflict", b, "view.flush", "ViewFileChanged")
        assert path.read_bytes() == edit
        local = view(b, main)
        assert local["position"] == {"station": "in memory"}
        # A conflict in one space cannot block another space from saving its
        # own resume record and closing. Use the very same observer and viewId.
        other = a.call("open", environment="foreign")["space"]
        key = dict(MAIN, space=other)
        target = self.report["mapping"][str(self.parent)]
        a.call("view.create", **key, id=target)
        a.call("view.save", **key, name="independent")
        a.call("view.update", **key, position={"station": "independent"})
        a.call("view.remember", space=other, items=[MAIN])
        a.call("close", space=other)
        opened = b.call("open", environment="foreign")["space"]
        assert not self.resume(b, opened, [MAIN])
        restored = view(b, dict(key, space=opened))
        assert restored["target"] == target and restored["position"] == {"station": "independent"}
        assert self.saved(b, "independent") == restored
        self.report["independentSpace"] = restored["position"]
        self.reject("conflictStillPending", a, "view.flush", "ViewFileChanged")
        b.call("view.save", **main, name="recovered")
        a.call("view.flush")
        assert path.read_bytes() == edit and self.saved(a, "recovered") == local
        assert a.call("env.status", space=s)["revision"] == self.revision
        # Recording the foreign environment must not forget this one.
        a.call("close", space=s)
        reopened = b.call("open", environment="map")["space"]
        warnings = self.resume(b, reopened, [], profile="review")
        assert any("secondary" in w["subject"] for w in warnings), warnings
        return edit

    def run(self):
        with self.runtime(install=self.archives) as (a, b):
            self.create(a, b)
        assert view_entry(json.loads(self.disk("primary").read_bytes())) == self.normal
        secondary = json.loads(self.disk("secondary").read_bytes())
        assert view_entry(secondary) == self.manual
        active = secondary["entries"][secondary["active"]]
        active["position"] = {"station": "手动编辑"}
        active["editors"][LENS]["guides"] = False
        write_text(self.disk("secondary"), secondary)
        self.manual = view_entry(secondary)
        with self.runtime(crash=True) as (a, b):
            self.manual_restart(a, b)
        assert view_entry(json.loads(self.disk("primary").read_bytes())) == self.durable
        with self.runtime() as (a, b):
            protected = self.recover(a, b)
        assert stamp(self.files) == protected
        with self.runtime(remove=["probe.axes"]) as (a, _):
            self.stripped(a)
        assert stamp(self.files) == protected
        self.disk("secondary").write_bytes(b'{"target":')
        with self.runtime(install=self.view_plugins) as (a, b):
            external = self.external(a, b)
        assert self.disk("primary").read_bytes() == external
        assert self.disk("secondary").read_bytes() == b'{"target":'
        assert len(set(self.report["owners"])) == 5
        return self.report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--release", type=Path, default=Path("."))
    for arg in ("sdk", "host", "runtime", "mcp"):
        parser.add_argument("--" + arg, type=Path)
    opts = parser.parse_args()
    host = (opts.host or next(opts.release.glob("Cutrans *.app/Contents/MacOS/cutrans-headless"))).resolve()
    runtime = (opts.runtime or opts.release / "Runtime/libcutrans-llvm.dylib").resolve()
    mcp = (opts.mcp or opts.release / "Plugins/ct.mcp.cti").resolve()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        work = Path(tmp)
        sdk = work / "SDK"
        shutil.copytree(opts.sdk or opts.release / "SDK", sdk)
        sys.path.insert(0, str(sdk))
        report = Check(host, sdk, runtime, mcp, work).run()
    proof = Path(os.environ["CUTRANS_PROOF_DIR"]) / "viewfiles41.json"
    write_text(proof, report)
    print("PASS", proof)


if __name__ == "__main__":
    main()
