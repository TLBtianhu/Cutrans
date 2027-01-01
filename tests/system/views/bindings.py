"""Verify public view bindings across two packages, real MCP and pointer drafts."""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


COMPOSITION = r'''
const ct = @import("cutrans");
export fn ct_render(raw:*ct.CT, values:ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    if (c.get(c.request(), "position") != null) return c.fail("position escaped into computation");
    return values;
}
'''

EDITOR = r'''
const ct = @import("cutrans");
export fn ct_draw(raw:*ct.CT, _:ct.Value, view:ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const q = c.request();
    if (c.get(q, "position") == null or c.get(view, "ALIAS") == null) return c.fail("missing binding");
    _ = c.preview() orelse return null;
    const buf = c.buffer(@intFromFloat(4 * c.number(q,"width") * c.number(q,"height"))) orelse return null;
    @memset(buf.bytes, @intFromFloat(c.number(c.get(view, "ALIAS"),"origin")));
    return buf.value;
}
export fn ct_interact(raw:*ct.CT, _:ct.Value, view:ct.Value, event:ct.Value, _:ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    if (c.get(event,"t") != null) return c.fail("static image got implicit time");
    const out = c.object() orelse return null;
    const edit = c.clone(view) orelse return null;
    const range = c.clone(c.get(view, "ALIAS")) orelse return null;
    c.put(range, "origin", c.get(event, "x"));
    c.put(edit, "ALIAS", range);
    c.put(out, "view", edit);
    if (c.matches(event, "phase", "up") and c.number(event,"x") != 14) {
        const position = c.clone(c.get(c.request(),"position")) orelse return null;
        c.put(position, "offset", c.get(event, "x"));
        c.put(out, "position", position);
    }
    return out;
}
'''


def build(sdk, work, env):
    def package(name, source, **options):
        folder = work / name
        folder.mkdir()
        spec = dict(abi=49, name=name, title=name, **options)
        (folder / "plugin.json").write_text(json.dumps(spec))
        if source:
            (folder / "plugin.zig").write_text(source)
        binary = work / (name + ".cti")
        args = [sys.executable, "-B", sdk / "pack.py", folder, binary]
        for dep in options.get("requires", []):
            args.extend(["--lib", work / dep])
        subprocess.run(args, env=env, check=True, cwd=work, stdout=subprocess.DEVNULL)
        return binary

    yield package("map.axes", None, viewTypes=dict(range=dict(type="object", fields={
        "origin": dict(type="number", default=1, min=0, max=99)})))
    yield package("map.model", COMPOSITION, formats={"map.station": dict(present="value")},
                  projection="map.station", schema=dict(type="object", fields={}))
    for name, alias in [("map.legend", "window"), ("map.plot", "extent")]:
        entry = dict(target="map.model", title=name, pointer=True, **{"as":"image"},
                     schema=dict(type="object", fields=dict(guides=dict(type="boolean"))),
                     bindings={alias:dict(type="map.axes/range", instance="main")})
        yield package(name, EDITOR.replace("ALIAS", alias), requires=["map.axes", "map.model"],
                      editors=dict(main=entry))


def exercise(paths, work, attached):
    sys.path.insert(0, str(paths.sdk))
    from client import Client, ToolError
    home = work / "profile"
    env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/",
               CUTRANS_HOME=str(home), CUTRANS_RUNTIME=str(paths.runtime))
    commands = [dict(op="install", args=dict(path=str(path)))
                for path in [paths.mcp, *build(paths.sdk, work, env)]]
    result = subprocess.run([paths.host, "run", "--isolated"], env=env, cwd=work,
                            text=True, capture_output=True,
                            input="".join(json.dumps(cmd) + "\n" for cmd in commands))
    assert result.returncode == 0, result.stderr
    installed = [json.loads(line) for line in result.stdout.splitlines()]
    assert len(installed) == len(commands) and all("name" in x for x in installed), installed
    with ExitStack() as stack:
        if attached:
            from frontends.runtime import Peer
            server = stack.enter_context(Peer(dict(exe=paths.host, settings=dict(cwd=work, env=env)), "serve"))
            server.call("service.list")
        def connect():
            client = Client(paths.host, home=home, mode="attach" if attached else "isolated")
            client.env.update(env)
            return stack.enter_context(client)
        c = connect()
        peer = connect() if attached else c
        s = c.call("blank")["space"]
        i = c.call("create", space=s, plugin="map.model")["id"]
        scope = dict(space=s, observer="me", viewId="map")
        mounted = dict(scope, id=i)
        first = dict(mounted, editor="map.legend/main")
        second = dict(mounted, editor="map.plot/main")
        c.call("view.create", **mounted, position={"station":"A"})
        peer.call("view.attach", **scope)
        revision = c.call("state", **scope)["revision"]
        def sample(target):
            return c.call("observe", **target, request=dict(width=160, height=20),
                          delivery={"encoding":"none"})
        def press(target, x):
            seen = sample(target)
            pointer = dict(scope, observation=seen["observation"], y=10)
            c.call("pointer", **pointer, phase="down", x=x)
            return pointer
        def read():
            return c.call("view.attach", **scope)
        def origin(n):
            return {"type":"map.axes/range", "value":{"origin":n}}
        assert c.call("view", **first)["settings"]["window"] == {"origin":1}
        pending = press(first, 20)
        assert not read()["states"]
        c.call("pointer", **pending, phase="cancel")
        assert not read()["states"]
        pending = press(first, 20)
        peer.call("view.update", **scope, states={"overview":origin(8)}, position={"station":"B"})
        try:
            c.call("pointer", **pending, phase="up", x=27)
        except ToolError as e:
            assert e.payload["err"] == "StaleView", e
        else:
            raise AssertionError("an outdated hit overwrote the new position")
        unchanged = read()
        assert unchanged["position"] == {"station":"B"} and unchanged["states"] == {"overview":origin(8)}
        assert unchanged["ready"]
        pending = press(first, 20)
        peer.call("view.update", **scope, position={"station":"C"})
        c.call("pointer", **pending, phase="up", x=14)
        assert read()["states"]["main"] == origin(14)
        assert read()["position"] == {"station":"C"}
        pending = press(first, 20)
        peer.call("view.update", **scope, position={"station":"C", "offset":27})
        c.call("pointer", **pending, phase="up", x=27)
        saved = read()
        assert saved["position"] == {"station":"C", "offset":27}, saved
        assert saved["states"] == {"main":origin(27), "overview":origin(8)}, saved
        assert sample(second)["view"]["extent"] == {"origin":27}
        peer.call("view", **second, settings={"extent":{"origin":53}})
        assert sample(first)["view"]["window"] == {"origin":53}
        c.call("view", **first, settings={"guides":True})
        assert read()["states"]["main"] == origin(53)
        pending = press(second, 42)
        peer.call("view.update", **scope, states={"main":origin(67)})
        try:
            c.call("pointer", **pending, phase="up", x=50)
        except ToolError as e:
            assert e.payload["err"] in ("InvalidObservation", "StaleInput"), e
        else:
            raise AssertionError("stale gesture overwrote a peer's view")
        before = read()
        assert before["states"]["main"] == origin(67)
        pending = press(first, 30)
        try:
            c.call("pointer", **pending, phase="up", x=127)
        except ToolError as e:
            rejected = e.payload["err"]
        else:
            raise AssertionError("invalid range reached shared state")
        assert before == read()
        assert c.call("state", **scope)["revision"] == revision
        standalone = dict(space=s, id=i, editor=first["editor"])
        assert sample(standalone)["view"]["window"] == {"origin":1}
        c.call("view", **standalone, settings={"window":{"origin":6}})
        assert sample(standalone)["view"]["window"] == {"origin":6}
        assert read()["states"]["main"] == origin(67)
        return dict(revision=revision, stalePosition=unchanged, initial=saved, final=before, invalid=rejected)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for key in ("host", "runtime", "sdk", "mcp"):
        parser.add_argument("--" + key, type=lambda p: Path(p).resolve(), required=True)
    config = parser.parse_args()
    report = {}
    for attached in (False, True):
        with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
            report["twoClients" if attached else "isolated"] = exercise(config, Path(tmp), attached)
    proof = Path(os.environ["CUTRANS_PROOF_DIR"]) / "bindings.json"
    proof.write_text(json.dumps(report, indent=2) + "\n")
    print("Bindings, view position and pointer state passed", proof)
