"""Typed view state on two real MCP connections. Run under dev_task.py run."""
import argparse
from concurrent.futures import ThreadPoolExecutor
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
from frontends.runtime import Peer

EDITOR = r"""
const ct = @import("cutrans");
const V = ct.Value;
export fn ct_draw(raw: *ct.CT, _: V, view: V) V {
    const c = ct.Call{ .raw = raw };
    const w: usize = @intFromFloat(c.number(c.request(), "width"));
    const h: usize = @intFromFloat(c.number(c.request(), "height"));
    const out = c.buffer(w*h*4) orelse return null;
    @memset(out.bytes, @as(u8, @intFromFloat(c.number(c.get(view, "FIELD"), "start"))));
    return out.value;
}
export fn ct_interact(raw: *ct.CT, _: V, view: V, event: V, _: V) V {
    const c = ct.Call{ .raw = raw };
    const reply = c.object() orelse return null;
    const next = c.clone(view) orelse return null;
    const state = c.clone(c.get(view, "FIELD")) orelse return null;
    const pos = c.object() orelse return null;
    if (!c.putNumber(state, "start", c.number(event,"x"))) return null;
    if (!c.putNumber(pos, "station", c.number(event,"y"))) return null;
    c.put(next,"FIELD",state);
    c.put(reply,"view",next);
    c.put(reply,"position",pos);
    return reply;
}
"""


def build(sdk, work):
    def make(name, manifest, source="", libs=()):
        folder = work / name
        folder.mkdir()
        (folder / "plugin.json").write_text(json.dumps(dict(manifest, abi=49, name=name, title=name)))
        if source:
            (folder / "plugin.zig").write_text(source)
        output = work / (name + ".cti")
        subprocess.run([sys.executable, "-B", sdk / "pack.py", folder, output,
                        *(arg for lib in libs for arg in ("--lib", work / lib))], cwd=work, check=True)
        return output

    schema = dict(type="object", fields=dict(row=dict(type="local", target="/rows")))
    ranges = dict(type="object", fields=dict(start=dict(type="number", min=0, max=255),
                                             span=dict(type="number", min=0.01, default=10)))
    yield make("probe.axes", dict(viewTypes=dict(range=ranges, other=ranges)))
    rows = dict(type="array", identity=True, items=dict(type="object", fields=dict(name=dict(type="string"))))
    ref = dict(type="ref", format="probe.value", locate="identity")
    board = dict(formats={"probe.value": dict(present="value")}, projection="probe.value",
                 schema=dict(type="object", fields=dict(rows=rows, source=ref)))
    yield make("probe.board", board, """
const ct = @import("cutrans");
export fn ct_render(_: *ct.CT, values: ct.Value) ct.Value { return values; }
""")
    for pkg, field in (("probe.a", "window"), ("probe.b", "extent")):
        deps = ["probe.board", "probe.axes"]
        editors = {key: {"target": "probe.board", "title": key, "as": "image", "schema": schema, "focus": "row",
                         "pointer": True, "bindings": {field: dict(type="probe.axes/range", instance=key)}}
                   for key in ("main", "overview")}
        yield make(pkg, dict(requires=deps, editors=editors), EDITOR.replace("FIELD", field), deps)


def exercise(host, sdk, runtime, mcp, work):
    sys.path.insert(0, str(sdk))
    from client import Client, ToolError
    env = dict(os.environ, CUTRANS_HOME=str(work / "home"), CUTRANS_RUNTIME=str(runtime),
               HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/")
    archives = [mcp, *build(sdk, work)]
    launch = dict(exe=host, settings=dict(env=env, cwd=work))

    def attached():
        c = Client(host, mode="attach")
        c.env = env
        return c

    def instance(start):
        return dict(type="probe.axes/range", value=dict(start=start, span=12.75))

    with Peer(launch, "serve") as owner:
        for path in archives:
            owner.call("install", path=str(path))
        space = owner.call("blank")["space"]
        values = {"rows": [{"$id": "north", "name": "A"}]}
        def board(source):
            return owner.call("create", space=space, plugin="probe.board", values={**values, "source": source})["id"]
        leaf = board(0)
        other = board(leaf)
        item = board(other)
        # A second path with repeated, identical binding names. Track the
        # reference occurrence rather than treating an editor as its owner.
        chain = [leaf, other, item]
        for _ in range(13):
            chain.append(board(chain[-1]))
        original = owner.call("state", space=space)
        key = dict(space=space, observer="designer", viewId="map")
        alt = dict(key, viewId="other")
        failures = []
        with attached() as a, attached() as b:
            def read():
                return a.call("view.attach", **key)

            def reject(c, op, reason, **args):
                try:
                    c.call(op, **args)
                except ToolError as err:
                    assert err.payload["err"] == reason, err.payload
                    failures.append(reason)
                else:
                    raise AssertionError((op, args))

            def observe(c, editor):
                return c.call("observe", **key, id=item, editor=editor, request={"width": 64, "height": 32},
                              delivery={"encoding": "rgba"})

            def expose(c, editor, **args):
                return c.call("view", **key, id=item, editor=editor, **args)["settings"]

            left, right = "probe.a/main", "probe.b/main"
            initial = a.call("view.create", **key, id=item, states=dict(main=instance(3), overview=instance(22)))
            assert initial["position"] == {} and initial["focus"] == dict(path="", keys=[])
            assert b.call("view.attach", **key)["connections"] == 2
            assert expose(a, left)["window"]["start"] == 3
            assert expose(b, right, settings=dict(extent=instance(11)["value"]))["extent"]["start"] == 11
            assert expose(a, left)["window"]["start"] == 11
            assert expose(a, "probe.a/overview")["window"]["start"] == 22
            b.call("view.update", **key, focus=dict(path="/rows", keys=["north"]))
            assert a.call("state", **key)["view"]["settings"]["row"] == "north"
            b.call("view.update", **key, focus=dict(path="", keys=[]))
            assert a.call("state", **key)["view"]["settings"]["row"] == ""
            default = a.call("view.create", **alt, id=item)
            assert a.call("view", **alt, id=item, editor=right)["settings"]["extent"] == dict(start=0, span=10)
            baseline = read()
            for reason, patch in [
                ("StaleView", dict(generation=initial["generation"], position={})),
                ("ViewTypeMismatch", dict(states=dict(main=instance(2), overview=dict(instance(3), type="probe.axes/other")))),
                ("UnknownViewType", dict(states=dict(bad=dict(type="probe.axes/missing", value={})))),
                ("BelowMinimum", dict(states=dict(main=instance(-1)), position={"station": "X"})),
                ("UnknownField", dict(t=1)),
                ("DuplicateKey", dict(focus=dict(path="/items", keys=["a", "a"]))),
            ]:
                reject(b, "view.update", reason, **key, **patch)
                assert read() == baseline

            first = observe(a, left)
            assert "t" not in first["request"] and first["view"]["window"]["start"] == 11
            token = first["observation"]
            b.call("view.update", **key, states=dict(overview=instance(31)))
            a.call("pointer", **key, phase="down", x=12, y=4, observation=token)
            assert read()["states"]["main"] == instance(11)
            a.call("pointer", **key, phase="up", x=18, y=6, observation=token)
            updated = read()
            assert updated["position"] == {"station": 6} and updated["states"] == dict(main=instance(18), overview=instance(31)), updated
            assert expose(b, right)["extent"]["start"] == 18
            assert first["rgba"] != observe(b, right)["rgba"]
            held = observe(a, left)["observation"]
            a.call("pointer", **key, phase="down", x=2, y=2, observation=held)
            b.call("view.update", **key, states=dict(main=instance(20)))
            reject(a, "pointer", "InvalidObservation", **key, phase="up", x=5, y=5, observation=held)
            assert read()["states"]["main"] == instance(20)

            gate = Barrier(2)
            version = read()["generation"]
            def compete(c, n):
                gate.wait(timeout=5)
                try:
                    c.call("view.update", **key, generation=version,
                           position=dict(station=n), states=dict(main=instance(n)))
                    return n
                except ToolError as e:
                    assert e.payload["err"] == "StaleView", e
                    return None

            with ThreadPoolExecutor(max_workers=2) as pool:
                outcomes = list(pool.map(compete, (a, b), (4, 8)))
            assert outcomes.count(None) == 1, outcomes
            winner = next(n for n in outcomes if n)
            v = read()
            assert v["position"]["station"] == v["states"]["main"]["value"]["start"] == winner
            assert read()["states"]["overview"] == instance(31)
            assert a.call("view.attach", **alt) == default

            # Each occurrence owns its own instances. Crossing two levels,
            # back restores the parked values and only sync maps position.
            for client, src, dest, n in [(a, item, other, 47), (b, other, leaf, 66)]:
                entered = client.call("nav.enter", **key, id=src, path="/source")
                assert entered["id"] == dest and read()["states"] == {}
                client.call("view.update", **key, states=dict(main=instance(n)), position={"station": n})
            assert a.call("nav.state", **key)["depth"] == 2
            synced = a.call("nav.back", **key, request={"sync": True})
            assert synced["position"] == {"station": 66} and read()["states"] == dict(main=instance(47))
            original_position = b.call("nav.back", **key)
            assert original_position["position"] == v["position"] and read()["states"] == v["states"]
            assert expose(b, right)["extent"]["start"] == winner
            deep = dict(key, viewId="trail")
            a.call("view.create", **deep, id=chain[-1], position={"station": "alpha"})
            b.call("view.attach", **deep)
            for n, source in enumerate(reversed(chain[1:]), 1):
                a.call("view.update", **deep, states=dict(main=instance(n)))
                entry = b.call("nav.enter", **deep, id=source, path="/source")
                assert entry["depth"] == n and entry["position"] == {"station": "alpha"}
                assert a.call("view.attach", **deep)["states"] == {}
            b.call("view.update", **deep, position={"station": "beta"})
            recovered = []
            for n in range(len(chain) - 1, 0, -1):
                back = a.call("nav.back", **deep, request={"sync": True})
                parent = b.call("view.attach", **deep)
                assert back["depth"] == n - 1 and parent["position"] == {"station": "beta"}
                assert parent["states"] == dict(main=instance(n))
                recovered.append(parent["states"]["main"]["value"]["start"])
            assert read()["states"] == v["states"] and read()["position"] == v["position"]
            b.call("view.detach", **deep)
            a.call("view.close", **deep)
            reject(a, "view.close", "ViewInUse", **key)
            a.call("view.detach", **key)
            b.call("view.detach", **key)
        with attached() as c:
            restored = c.call("view.attach", **key)
            assert restored["states"] == v["states"] and restored["position"] == v["position"]
            middle = c.call("view.update", **key, id=other)
            assert middle["states"] == dict(main=instance(47)) and middle["position"] == synced["position"], middle
            assert c.call("nav.state", **key)["depth"] == 0
            back = c.call("view.update", **key, id=item)
            assert back["states"] == v["states"] and back["position"] == v["position"], back
            c.call("view.close", **key)
            assert c.call("view.list", **key)["views"] == []
            assert c.call("state", space=space)["revision"] == original["revision"]
        return dict(host=sha256(host.read_bytes()).hexdigest(), restored=restored, rejected=failures,
                    concurrentWinner=winner, revision=original["revision"], returnedLevels=recovered,
                    fromLeaf=synced, fromMiddle=original_position)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--release", type=Path)
    for arg in ("sdk", "host", "runtime", "mcp"):
        parser.add_argument("--" + arg, type=Path)
    opts = parser.parse_args()
    base = opts.release or Path(".")
    host = (opts.host or next(base.glob("Cutrans *.app/Contents/MacOS/cutrans-headless"))).resolve()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as scratch:
        work = Path(scratch)
        sdk = work / "SDK"
        shutil.copytree(opts.sdk or base / "SDK", sdk)
        report = exercise(host, sdk, (opts.runtime or base / "Runtime/libcutrans-llvm.dylib").resolve(),
                          (opts.mcp or base / "Plugins/ct.mcp.cti").resolve(), work)
    out = Path(os.environ["CUTRANS_PROOF_DIR"]) / "states40.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print("PASS", out)


if __name__ == "__main__":
    main()
