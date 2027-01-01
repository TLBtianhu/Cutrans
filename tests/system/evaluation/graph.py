"""Integration of Zig authors, recursive reads, validation and atomic edits over MCP."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "sdk"))
from client import Client, ToolError
import disk


def check(exe, runtime, tmp):
    home = tmp / "space"
    sources = [ROOT / "tests/system/probe", ROOT / "tests/system/fixtures/demo.rows",
               ROOT / "sdk/example/demo.dial", ROOT / "sdk/example/demo.scale"]
    archives = []
    for source in sources:
        path = tmp / f"{source.name}.cti"
        subprocess.run([sys.executable, "-B", ROOT / "sdk/pack.py", source, path],
                       cwd=tmp, check=True, stdout=subprocess.DEVNULL)
        archives.append(path)
    prepare_services(exe, home, runtime=runtime)
    def client():
        c = Client(exe, home=home, mode="isolated")
        c.env.update(CUTRANS_RUNTIME=str(runtime), HOME=str(tmp), TMPDIR=str(tmp) + "/")
        return c
    cases = []
    def call(operation, **kw):
        return c.call(operation, space=s, **kw)
    def state():
        return call("state")
    def fail(operation, error, **kw):
        before = state()
        call("env.flush")
        saved = disk.files(path)
        try:
            call(operation, **kw)
        except ToolError as exc:
            assert error in exc.payload["message"], exc
            if error == "HierarchyCycle":
                assert "/parts/@top/parent · 上级 left" in exc.payload["message"], exc
        else:
            raise AssertionError((operation, error, kw))
        assert state() == before and disk.files(path) == saved, error
        cases.append(error)
    def patch(target, **fields):
        return dict(id=target, patches=[dict(op="replace", path="/"+k, value=v) for k,v in fields.items()])
    def measure(target):
        return call("observe", id=target)["value"]["fraction"]
    def create(name, **values):
        return call("create", plugin=name, values=values)["id"]

    with client() as c:
        for archive in archives:
            installation = c.call("install", path=str(archive))
            assert c.call("install", path=str(archive)) == installation
        c.call("env.create", environment="graph")
        s = c.call("open", environment="graph")["space"]
        path = home / "Environments/graph"
        assert not state()["canUndo"] and not state()["canRedo"]
        dial = create("demo.dial")
        assert set(state()["packages"]) == {"demo.scale", "demo.dial"}
        a = create("demo.rows")
        b = create("demo.rows")
        u = create("test.probe", source=dial, scale=2, table=a, item="a")
        v = create("test.probe", source=u, scale=3)
        assert measure(v) == 1.5
        call("env.flush")
        before, file_before = state(), disk.files(path)
        preview = call("preview", revision=before["revision"], **patch(v, scale=5))
        assert preview["preview"] and preview["value"]["fraction"] == 2.5
        assert preview["revision"] == before["revision"] and state() == before
        assert measure(v) == 1.5 and disk.files(path) == file_before
        fail("preview", "ReferenceCycle", **patch(u, source=v))
        for op in ("preview", "patch"):
            fail(op, "HierarchyCycle", id=u, patches=[
                dict(op="replace", path="/parts/@top/parent", value="left")])
            fail(op, "DanglingMember", id=a, patches=[dict(op="remove", path="/rows/@a")])
        fail("batch", "DanglingMember", edits=[
            patch(v, scale=7), dict(id=a, patches=[dict(op="remove", path="/rows/@a")])])
        fail("delete", "MissingComposition", id=dial)
        fail("patch", "ProjectionMismatch", **patch(u, source=b))
        fail("patch", "ReferenceCycle", **patch(u, source=v))
        fail("patch", "DanglingMember", **patch(u, item="absent"))
        fail("patch", "RebindRequired", **patch(u, table=b))
        fail("action", "ProjectionMismatch", id=u, name="capture", args={"meter":a})
        fail("batch", "系数不能为零", edits=[patch(dial, amount=.75), patch(u, scale=0)])
        # This rotation would introduce a cycle if each item were committed separately.
        rev = state()["revision"]
        edits = [patch(u, source=v), patch(v, source=dial), patch(u, table=b), patch(u, item="a")]
        assert call("batch", edits=edits)["revision"] == rev + 1
        assert measure(u) == 1.5 and measure(v) == .75
        assert state()["canUndo"] and not state()["canRedo"]
        call("undo")
        assert measure(v) == 1.5 and state()["canRedo"]
        call("redo")
        assert measure(u) == 1.5
        call("action", id=u, name="capture", args={"meter":dial})
        assert measure(u) == .1875
        call("patch", **patch(u, other=dial))
        fail("observe", "UndeclaredReference", id=u)
        call("undo")
        old = state()["revision"]
        call("patch", **patch(u, scale=4))
        call("batch", revision=old, edits=[patch(u, table=a), patch(u, item="a")])
        assert measure(u) == 3
        fail("batch", "/scale", revision=old, edits=[patch(v, scale=6), patch(u, scale=8)])
        m = create("demo.dial")
        call("undo")
        saved = state()
        assert saved["next"] == m+1
        call("env.flush")
        assert not ({"canUndo","canRedo","space","environment"} & disk.read(path).keys())
        call("close")
    with client() as c:
        s = c.call("open", environment="graph")["space"]
        assert state()["comps"] == saved["comps"] and measure(u) == 3
        assert create("demo.dial") == m+1
        assert not state()["canRedo"]
    return dict(rejected=cases, reopened=3, next_after_undo=m+1, saved_revision=saved["revision"])


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as root:
        outcome = check(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), Path(root))
        report = json.dumps(outcome, ensure_ascii=False, indent=2)
        (Path(os.environ["CUTRANS_PROOF_DIR"]) / "graph32.json").write_text(report+"\n")
        print(report)
