"""A view and a live gesture must keep the identity of the entire catalog route."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from views.view_files import Check, LENS, MAIN, SIDE, extent, replace, settings, stamp, view, write_text


MEMBER = dict(collection="stops", key="east")
POSITION = dict(station="private")


class Forwarded(Check):
    def __init__(self, host, sdk, runtime, mcp, work):
        super().__init__(host, sdk, runtime, mcp, work)
        src = work / "probe.forward"
        src.mkdir()
        ref = dict(type="ref", format="probe.map", locate="identity", required=True)
        spec = dict(name=src.name, title="Forward", abi=49, requires=["probe.board"],
                    projection="probe.map", publish=dict(stops=dict(source="/input")),
                    schema=dict(type="object", fields=dict(input=ref, other=ref)))
        write_text(src / "plugin.json", spec)
        (src / "plugin.zig").write_text("""
const ct = @import("cutrans");
export fn ct_render(raw: *ct.CT, _: ct.Value) ct.Value {
    return (ct.Call{ .raw = raw }).fail("unexpected rendering during navigation");
}
""")
        out = work / "probe.forward.cti"
        subprocess.run([sys.executable, "-B", sdk / "pack.py", src, out, "--lib", work / "probe.board"],
                       cwd=work, env=self.env, check=True, timeout=120)
        self.archives.append(out)

    def make(self, c, space):
        def create(name, **values):
            return c.call("create", space=space, plugin="probe." + name, title="Same", values=values)["id"]

        def forward(target):
            return create("forward", input=target, other=target)

        rows = [{"$id": key, "name": "Same"} for key in ("east", "west")]
        self.leaf = create("board", rows=rows)
        self.new_leaf = create("board", rows=rows)
        self.inner = forward(self.leaf)
        self.parallel = forward(self.leaf)
        self.middle = forward(self.inner)
        self.outer = forward(self.middle)
        self.reader = create("board", source=self.outer, rows=rows)
        self.chain = [self.outer, self.middle, self.inner, self.leaf]
        self.report["chain"] = self.chain
        self.rev = c.call("env.flush", space=space)["savedRevision"]

    def walk(self, a, key):
        a.call("view.create", **key, id=self.outer, position=POSITION)
        # Both refs point to the very same composition. Only /input is the
        # catalog source. A plain identity ref maps the position alone.
        for reverse in (False, True):
            for path in ("/other", "/input"):
                hits = a.call("locate", space=key["space"], id=self.outer, path=path,
                              request=dict(position=POSITION, member=MEMBER, reverse=reverse))["positions"]
                assert hits == [dict(position=POSITION, **({"member": MEMBER} if path == "/input" else {}))], hits
        self.reject("missingKey", a, "locate", "MissingLocationMember", space=key["space"], id=self.outer,
                    path="/input", request=dict(member=dict(MEMBER, key="gone")))
        for i, target in enumerate(self.chain[:-1]):
            hit = a.call("nav.enter", **key, id=target, path="/input", request=dict(member=MEMBER) if not i else {})
            assert hit["id"] == self.chain[i + 1] and hit["member"] == MEMBER and hit["position"] == POSITION
            mounted = a.call("view.attach", **key)
            if hit["id"] == self.leaf:
                assert hit["selectionPath"] == "/rows/@east" and settings(a, key)["row"] == "east"
                assert mounted["focus"] == dict(path="/rows", keys=["east"])
            else:
                assert "selectionPath" not in hit and not mounted["focus"]["keys"], (hit, mounted)
            if i == 0:
                a.call("view.save", **key, name="partial", autosave=False)
        doc = view(a, key)
        for i, step in enumerate(doc["trail"]):
            assert step["requestSources"] == self.chain[i:] and step["hitSources"] == self.chain[i + 1:], step
        self.report["selectionPath"] = hit["selectionPath"]
        a.call("view.save", **key, name="route", autosave=False)
        return doc

    def unwind(self, a, key, linked):
        points = []
        for i in reversed(range(3)):
            if not linked:
                self.reject("staleSync" + str(i), a, "nav.back", "StaleReference", **key, request=dict(sync=True))
            hit = a.call("nav.back", **key, request=dict(sync=linked))
            mounted = a.call("view.attach", **key)
            state = a.call("nav.state", **key)
            assert hit["id"] == mounted["id"] == self.chain[i], (hit, mounted)
            assert hit["depth"] == state["depth"] == i and hit["linked"] == linked, (hit, state)
            assert all(step["linked"] == linked for step in state["history"]), state
            assert not linked or hit["member"] == MEMBER
            points.append(hit["id"])
        self.report["sync" if linked else "ordinary"] = points

    def run(self):
        with self.runtime(install=self.archives) as (a, b):
            a.call("env.create", environment="map")
            space = a.call("open", environment="map")["space"]
            self.make(a, space)
            route = dict(MAIN, space=space)
            lens = dict(SIDE, space=space)
            original = self.walk(a, route)
            self.unwind(a, route, True)
            a.call("view.create", **lens, id=self.reader, states=dict(main=extent(8)))
            a.call("view", **lens, id=self.reader, editor=LENS,
                   settings=dict(row="west", pin="east", remote="east", guides=True))
            assert view(a, lens)["sources"][LENS] == {"/source#stops": self.chain}
            a.call("view.save", **lens, name="lens", autosave=False)
            assert b.call("env.flush", space=space)["savedRevision"] == self.rev

        files = stamp(self.files)
        with self.runtime() as (a, b):
            space = a.call("open", environment="map")["space"]
            route = dict(MAIN, space=space)
            lens = dict(SIDE, space=space)
            partial = dict(route, viewId="half")
            for key, name in ((route, "route"), (partial, "partial"), (lens, "lens")):
                assert not a.call("view.open", **key, name=name)["warnings"]
                b.call("view.attach", **key)
            assert view(b, route) == original and settings(b, lens)["remote"] == "east"

            def replace_input(owner, target):
                self.rev = b.call("patch", space=space, id=owner, revision=self.rev,
                                  patches=[replace("/input", target)])["revision"]

            # Both replacements leave the public descriptors unchanged.
            # The first changes only an intermediate ID, the second the leaf.
            for i, (owner, target) in enumerate(((self.middle, self.parallel), (self.inner, self.new_leaf))):
                seen = a.call("observe", **lens, id=self.reader, editor=LENS, request=dict(width=80, height=32),
                              delivery=dict(encoding="none"))
                stroke = dict(lens, observation=seen["observation"], x=53, y=5)
                if i:
                    a.call("pointer", **stroke, phase="down")
                replace_input(owner, target)
                # No state, view or repaint may be required before view.read.
                cleared = view(b, lens)
                assert cleared["editors"][LENS]["remote"] == "" and cleared["focus"]["keys"] == ["west"], cleared
                self.reject("pressed" if i else "idle", a, "pointer", "InvalidObservation", **stroke,
                            phase="up" if i else "down")
                assert settings(b, lens)["window"]["start"] == 8
                self.reject("continue" + str(i), b, "nav.enter", "StaleReference", **partial,
                            id=self.middle, path="/input")
                if not i:
                    self.rev = b.call("undo", space=space, revision=self.rev)["revision"]
                    assert not settings(a, lens)["remote"]
                    a.call("view", **lens, id=self.reader, editor=LENS, settings=dict(settings(a, lens), remote="east"))
            self.unwind(a, route, False)
            assert b.call("env.flush", space=space)["savedRevision"] == self.rev
        with self.runtime() as (a, _):
            space = a.call("open", environment="map")["space"]
            for key, name, warning in ((MAIN, "route", "StaleReference"), (SIDE, "lens", "StaleSelection")):
                slot = dict(key, space=space)
                result = a.call("view.open", **slot, name=name, autosave=True)
                assert any(w["code"] == warning for w in result["warnings"]), result
                if name == "route":
                    assert result["id"] == self.outer and a.call("nav.state", **slot)["depth"] == 0
                else:
                    assert not settings(a, slot)["remote"] and settings(a, slot)["row"] == "west"
                self.report[name] = result["warnings"]
                a.call("view.update", **slot, position={"station": "unbound"})
            a.call("view.flush")
        assert stamp(self.files) == files
        return dict(self.report, protectedFiles=True, finalRevision=self.rev)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--release", type=Path, default=Path("."))
    for option in ("host", "sdk", "runtime", "mcp"):
        parser.add_argument("--" + option, type=Path)
    options = parser.parse_args()
    base = options.release
    host = (options.host or next(base.glob("Cutrans *.app/Contents/MacOS/cutrans-headless"))).resolve()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as scratch:
        work = Path(scratch)
        sdk = shutil.copytree(options.sdk or base / "SDK", work / "SDK")
        sys.path.insert(0, str(sdk))
        report = Forwarded(host, sdk, (options.runtime or base / "Runtime/libcutrans-llvm.dylib").resolve(),
                           (options.mcp or base / "Plugins/ct.mcp.cti").resolve(), work).run()
    proof = Path(os.environ["CUTRANS_PROOF_DIR"]) / "forwarded.json"
    write_text(proof, report)
    print("PASS", proof)


if __name__ == "__main__":
    main()
