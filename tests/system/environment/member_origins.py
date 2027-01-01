"""Reopen offline CUT edits without silently rebinding a forwarded member."""
import argparse
import json
import os
from pathlib import Path
import sys
import tempfile

SDK = Path(__file__).resolve().parents[3] / "sdk"
sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(SDK)]
from client import Client, ToolError
from packages.catalog import fixtures
from service_fixture import prepare_services
import disk


def table(folder):
    return json.loads((folder / "environment.json").read_bytes())


def edit(folder, number, change):
    path = folder / f"Compositions/{number}.cut"
    doc = json.loads(path.read_bytes())
    change(doc)
    path.write_text(json.dumps(doc, ensure_ascii=False))


def replace(number, field, value):
    return dict(id=number, patches=[dict(op="replace", path="/" + field, value=value)])


def check(host, runtime, tmp):
    home = tmp / "home"
    saved = home / "Environments/origins"
    outside = tmp / "export"
    os.environ.update(CUTRANS_RUNTIME=str(runtime), HOME=str(tmp), CFFIXED_USER_HOME=str(tmp),
                      TMPDIR=str(tmp) + "/")
    prepare_services(host, home, runtime=runtime, services="mcp")

    def client():
        return Client(host, home=home, mode="isolated")

    def flush():
        status = c.call("env.flush", space=space)
        assert status["revision"] == status["savedRevision"] and not status["pending"], status
        index = table(saved)
        assert index["revision"] == status["savedRevision"]
        return index

    def create(plugin, **values):
        return c.call("create", space=space, plugin=plugin, values=values)["id"]

    with client() as c:
        for archive in fixtures(tmp, SDK):
            c.call("install", path=archive)
        c.call("env.create", environment="origins")
        space = c.call("open", environment="origins")["space"]
        rows = [{"$id": key, "title": key.upper(), "group": "", "raw": height, "secret": 0}
                for key, height in (("a", 10), ("b", 15))]
        first = create("cat.source", rows=rows)
        second = create("cat.source", rows=rows[::-1])
        inner = create("cat.relay", input=first)
        outer = create("cat.relay", input=inner)
        sink = create("cat.sink", source=outer)
        assert "memberOrigins" not in flush()
        c.call("patch", space=space, **replace(sink, "choice", "a"))
        initial = flush()
        assert set(initial["memberOrigins"]) == {str(sink)}
        assert set(initial["memberOrigins"][str(sink)]) == {"/choice#a"}
        c.call("close", space=space)

    # Restore identical public catalogs by a harmless hand edit. Neither a
    # different ordering nor a changed title switches the selected object.
    edit(saved, first, lambda d: d["values"]["rows"].reverse())
    edit(saved, sink, lambda d: d.update(title="标题已改"))
    with client() as c:
        space = c.call("open", environment="origins")["space"]
        state = c.call("state", space=space)
        assert state["revision"] == initial["revision"] + 1 and not state["canUndo"]
        assert state["comps"][str(sink)]["title"] == "标题已改"
        assert c.call("read", space=space, id=sink, path="/choice")["value"] == "a"
        catalogs = [c.call("catalog", space=space, id=n, collection="nodes")["items"]
                    for n in (first, second, outer)]
        assert catalogs[0] == catalogs[1] == catalogs[2]
        assert [item["$id"] for item in catalogs[0]] == ["b", "a"]
        assert flush()["memberOrigins"] == initial["memberOrigins"]
        c.call("env.export", space=space, path=str(outside))
        assert table(outside)["memberOrigins"] == initial["memberOrigins"]
        c.call("close", space=space)

    # Change only the inner relay. Both the direct ref and selected key on
    # the sink still match. Even an unsuccessful import must leave no copy.
    rejected = {}
    for folder, op, args in ((saved, "open", dict(environment="origins")),
                             (outside, "env.import", dict(environment="rejected", path=str(outside)))):
        edit(folder, inner, lambda d: d["values"].update(input=second))
        before = disk.stamp(folder)
        with client() as c:
            try:
                c.call(op, **args)
            except ToolError as error:
                assert error.payload["err"] == "RebindRequired", error
                assert all(part in error.payload["message"] for part in (
                    f"Compositions/{sink}.cut /choice", f"来源 #{outer}", "成员 a", f"目录 #{second}")), error
                rejected[op] = error.payload["err"]
            else:
                raise AssertionError((op, "silently rebound choice"))
        assert disk.stamp(folder) == before
        assert not (home / "Environments/rejected").exists()

    # A new valid key is an explicit selection. After adoption, deliberately
    # switch the relay back and reselect the same key in one batch.
    edit(saved, sink, lambda d: d["values"].update(choice="b"))
    with client() as c:
        space = c.call("open", environment="origins")["space"]
        adopted = flush()
        assert adopted["revision"] == initial["revision"] + 2
        assert c.call("read", space=space, id=inner, path="/input")["value"] == second
        assert c.call("read", space=space, id=sink, path="/choice")["value"] == "b"
        c.call("batch", space=space, revision=adopted["revision"],
               edits=[replace(inner, "input", first), replace(sink, "choice", "b")])
        rebound = flush()
        assert rebound["memberOrigins"] != adopted["memberOrigins"]
        c.call("undo", space=space, revision=rebound["revision"])
        undone = flush()
        assert undone["memberOrigins"] == adopted["memberOrigins"]
        assert c.call("read", space=space, id=inner, path="/input")["value"] == second
        c.call("redo", space=space, revision=undone["revision"])
        redone = flush()
        assert redone["memberOrigins"] == rebound["memberOrigins"]
        c.call("close", space=space)

    with client() as c:
        space = c.call("open", environment="origins")["space"]
        assert c.call("state", space=space)["revision"] == redone["revision"]
        assert c.call("read", space=space, id=inner, path="/input")["value"] == first
        sink_doc = json.loads((saved / f"Compositions/{sink}.cut").read_bytes())
        assert set(sink_doc) == {"plugin", "title", "values"}
        assert sink_doc["values"] == dict(source=outer, file=0, choice="b", same=0)
        # Copy only the selected closure. The new IDs must participate in
        # the destination fingerprint even if no logical key has changed.
        target = c.call("blank")["space"]
        copied = c.call("env.copy", space=target, roots=[sink], **{"from": space})
        target_sink = copied["ids"][0]
        assert target_sink != sink and str(second) not in copied["map"]
        c.call("env.save", space=target, environment="copied")
        target_index = table(home / "Environments/copied")["memberOrigins"]
        assert target_index[str(target_sink)] != redone["memberOrigins"][str(sink)]
        reopened = c.call("open", environment="copied")["space"]
        assert c.call("read", space=reopened, id=target_sink, path="/choice")["value"] == "b"
        c.call("patch", space=space, **replace(sink, "choice", ""))
        assert "memberOrigins" not in flush()
    return dict(rejected=rejected, sameCatalog=True, explicitReselection=True, undoRedo=True,
                copied=dict(old=sink, new=target_sink),
                revisions=[entry["revision"] for entry in (initial, adopted, rebound, undone, redone)])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host", type=Path)
    parser.add_argument("runtime", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as work:
        report = check(args.host.resolve(), args.runtime.resolve(), Path(work))
    text = json.dumps(report, ensure_ascii=False, indent=2)
    (Path(os.environ["CUTRANS_PROOF_DIR"]) / "member-origins.json").write_text(text + "\n")
    print(text)


if __name__ == "__main__":
    main()
