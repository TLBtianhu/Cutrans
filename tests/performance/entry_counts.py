"""Measure one multi-entry VIEW using the frozen SDK and signed MCP runtime.

python3 -B tests/performance/entry_counts.py --release "$d"

Each size gets its own fresh profile, then a new process for each repetition.
A flush time includes the RPC and any remaining background work. It does
not measure total writer CPU. Wall times include Python client overhead.
"""
import argparse
from collections import defaultdict
from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
from time import perf_counter_ns as clock

from view_state import describe, position, prepare, timeline
from view_files import EDITOR, FILE, VIEW, order, stamp, view_entry

SIZES = (1, 16, 100, 1000)
WARMUP = 20
BURST = 100
SERIAL = 31
SOURCE, COPY = "原环境", "迁入环境"
FOCUS = dict(path="/tracks", keys=["picture"])


def document(file, entry):
    return dict(file["entries"][entry], environment=file["environment"])


def check_live(c, key, file, *, all_entries=False):
    index = c.call("view.entries", **key)
    assert index["active"] == file["active"] and index["bindings"] == file["bindings"]
    rows = file["entries"]
    assert len(index["entries"]) == len(rows)
    assert {r["entry"]: r["target"] for r in index["entries"]} == {k: d["target"] for k, d in rows.items()}
    assert c.call("view.read", **key)["document"] == view_entry(file)
    names = list(rows)
    for name in (names if all_entries else {names[0], names[len(names)//2], names[-1]}):
        assert c.call("view.read", **key, entry=name)["document"] == document(file, name), name


def create_space(c, name, size):
    c.call("env.create", environment=name)
    s = c.call("open", environment=name)["space"]
    # Same titles and row keys in both environments, deliberately shifted IDs.
    for i in range(size):
        values = dict(duration=20, tracks=[{"$id": "picture", "name": "画面"}])
        r = c.call("create", space=s, plugin="ct.edit", title="同名", values=values)
        assert r["id"] == i+1
    return s, c.call("env.flush", space=s)["id"]


def setup(profile, count):
    _, env, connect, info = profile
    home = Path(env["CUTRANS_HOME"])
    path = home / "Views" / (FILE + ".view")
    with connect("isolated") as c:
        proc = c.process
        s, source_id = create_space(c, SOURCE, 3)
        _, dest_id = create_space(c, COPY, 4)
        key = dict(space=s, **VIEW)
        docs = {}
        begin = clock()
        for i in range(count):
            target = 1 if i == 0 and count > 1 else 2
            if i < 2:
                c.call("view.create" if not i else "view.update", **key, id=target, focus=FOCUS)
                c.call("view", **key, id=target, editor=EDITOR, settings=dict(tool="移动", bpm=138, showBeats=True))
                name = c.call("view.entries", **key)["active"]
            else:
                name = "angle-" + str(i)
                c.call("view.store", **key, entry=name)
            args = dict(**position(10 + i/256), **timeline(8 + i/256))
            c.call("view.update", **key, **args)
            item = c.call("view.read", **key)["document"]
            assert item.pop("environment") == source_id and item["target"] == target
            assert item["focus"] == FOCUS and item["editors"][EDITOR]["bpm"] == 138
            assert all(item[k] == v for k, v in args.items())
            docs[name] = item
        c.call("view.bind", **key, entry=name)
        built = clock()
        c.call("view.save", **key, name=FILE)
        c.call("view.flush")
        saved = clock()
        c.call("view.remember", space=s, items=[VIEW])
        c.call("view.flush")
        file = json.loads(path.read_bytes())
        assert len(docs) == count and file["entries"] == docs and file["active"] == name
        assert file["bindings"] == [dict(target=2, entry=name)]
        assert file["environment"] == source_id and source_id != dest_id
        check_live(c, key, file)
    assert proc.returncode == 0
    record = dict(pid=proc.pid, createMs=(built-begin)/1e6, saveAndFlushMs=(saved-built)/1e6,
                  fileBytes=path.stat().st_size)
    return info, record, (connect, path, file, dest_id)


def updates(c, key, phase, path, expected, samples, bound, rep):
    current = c.call("view.attach", **key)
    serial = phase == "serial"
    start = clock()
    for i in range(SERIAL if serial else WARMUP + BURST):
        t = 11 + rep/64 + i/256
        args = dict(key, generation=current["generation"], **position(t))
        before = clock()
        current = c.call("view.update", **args)
        replied = clock()
        if serial:
            c.call("view.flush")
            flushed = clock()
            samples["flushAfterOne"].append(flushed - replied)
            samples["updateAndFlush"].append(flushed - before)
            samples["serialUpdate"].append(replied - before)
        elif i >= WARMUP:
            samples["burstUpdate"].append(replied - before)
        assert current["position"] == {"t": t}
        if not serial and i == WARMUP - 1:
            c.call("view.flush")
            start = clock()
    if not serial:
        c.call("view.flush")
        end = clock()
        samples["burstReplies"].append(replied - start)
        samples["burstTailFlush"].append(end - replied)
        samples["burstThroughFlush"].append(end - start)
    if bound:
        expected["entries"][expected["active"]]["position"] = {"t": t}
    assert json.loads(path.read_bytes()) == expected
    assert c.call("view.read", **key)["document"] == dict(view_entry(expected), position={"t": t})


def check_inactive(c, key, path, file, other, token, rep, samples):
    """An active edit must not invalidate an inactive entry and vice versa."""
    from client import ToolError
    assert other != file["active"]
    before = c.call("view.read", **key)
    value = 3.25 + rep/64
    args = dict(key, entry=other, token=token,
                patches=[dict(op="replace", path="/position/t", value=value)])
    t = clock()
    c.call("view.patch", **args)
    samples["inactivePatch"].append(clock() - t)
    args["patches"][0]["value"] = value + .5
    try:
        c.call("view.patch", **args)
    except ToolError as err:
        assert err.payload["err"] == "StaleView", err
    else:
        raise AssertionError("accepted expired token")
    file["entries"][other]["position"] = {"t": value}
    after = c.call("view.read", **key)
    assert before["token"] == after["token"] and before["document"] == after["document"]
    c.call("view.flush")
    assert json.loads(path.read_bytes()) == file


def recalls(c, key, file, samples):
    # Two different entries on the same target. Check both directions.
    active = file["active"]
    second = next(k for k, d in file["entries"].items() if k != active and d["target"] == 2)
    for _ in range(SERIAL):
        for name in (second, active):
            t = clock()
            response = c.call("view.recall", **key, entry=name)
            samples.append(clock() - t)
            assert response["id"] == 2 and response["position"] == file["entries"][name]["position"]
            assert response["states"] == file["entries"][name]["states"]
    c.call("view.flush")


def remap(file, dest_id):
    moved = deepcopy(file)
    moved["environment"] = dest_id
    mapping = {}
    for row in [*moved["entries"].values(), *moved["bindings"]]:
        mapping[str(row["target"])] = row["target"] + 1
        row["target"] += 1
    return moved, mapping


def measure(case, rep, samples):
    connect, path, file, dest_id = case
    home = path.parents[1]
    previous = stamp(home / "Environments")
    start = clock()
    with connect("isolated") as c:
        proc = c.process
        s = c.call("open", environment=SOURCE)["space"]
        opened = clock()
        reply = c.call("view.resume", space=s)
        ready = clock()
        samples["resume"].append(ready - opened)
        samples["startThroughResume"].append(ready - start)
        main = dict(space=s, **VIEW)
        assert not reply["warnings"] and [v["name"] for v in reply["views"]] == [FILE], reply
        check_live(c, main, file)
        if len(file["entries"]) > 1:
            other, = [k for k, row in file["entries"].items() if row["target"] == 1]
            token = c.call("view.read", **main, entry=other)["token"]
        control = dict(main, viewId="memory")
        assert not c.call("view.open", **control, name=FILE)["warnings"]
        assert not c.call("view.read", **control).get("name")
        check_live(c, control, file)
        # Alternate size order every run and arm order every other run.
        for bound in order(rep // 2):
            costs = defaultdict(list)
            key, idle = (main, control) if bound else (control, main)
            baseline = c.call("view.read", **idle)
            untouched = stamp(path.parent)
            for phase in ("burst", "serial"):
                updates(c, key, phase, path, file, costs, bound, rep)
                assert c.call("view.read", **idle) == baseline
            if not bound:
                assert stamp(path.parent) == untouched
            for name, values in costs.items():
                samples[("bound." if bound else "memory.") + name].extend(values)
        if len(file["entries"]) > 1:
            for bound in order(rep // 2):
                tag = "bound.recall" if bound else "memory.recall"
                recalls(c, main if bound else control, file, samples[tag])
                assert json.loads(path.read_bytes()) == file
            check_inactive(c, main, path, file, other, token, rep, samples)
        c.call("view.close", **control)
        check_live(c, main, file)
        assert stamp(home / "Environments") == previous
        unchanged = stamp(path.parent)
        baseline = c.call("view.read", **main)
        rev = c.call("env.status", space=s)["revision"]
        # Only composition 3 changes. It never appears in this VIEW.
        for i in range(SERIAL):
            change = dict(op="replace", path="/duration", value=25 + i/64)
            t = clock()
            revision = c.call("patch", space=s, id=3, revision=rev, patches=[change])["revision"]
            samples["unrelatedCut"].append(clock() - t)
            assert revision == rev + 1
            rev = revision
        assert c.call("env.flush", space=s)["savedRevision"] == rev
        c.call("view.flush")
        assert c.call("view.read", **main) == baseline
        assert stamp(path.parent) == unchanged
        dest = c.call("open", environment=COPY)["space"]
        moved, mapping = remap(file, dest_id)
        key = dict(space=dest, **VIEW)
        t = clock()
        mapped = c.call("view.open", **key, name=FILE, mapping=mapping)
        samples["openWithMapping"].append(clock() - t)
        assert not mapped["warnings"]
        check_live(c, key, moved)
    assert proc.returncode == 0 and stamp(path.parent) == unchanged
    now = stamp(home / "Environments")
    assert now.keys() == previous.keys()
    folder = home / "Environments" / SOURCE
    assert json.loads((folder / "Compositions/3.cut").read_bytes())["values"]["duration"] == change["value"]
    assert json.loads((folder / "environment.json").read_bytes())["revision"] == rev
    for filename, info in now.items():
        if filename not in {SOURCE+"/environment.json", SOURCE+"/Compositions/3.cut"}:
            assert info == previous[filename], filename
    return proc.pid, rev


def migrate(case):
    from client import ToolError
    connect, path, file, dest_id = case
    before = stamp(path.parents[1] / "Environments")
    original = stamp(path.parent)[path.name]
    moved, mapping = remap(file, dest_id)
    with connect("isolated") as c:
        proc = c.process
        source = c.call("open", environment=SOURCE)["space"]
        assert not c.call("view.resume", space=source)["warnings"]
        check_live(c, dict(space=source, **VIEW), file, all_entries=True)
        s = c.call("open", environment=COPY)["space"]
        key = dict(space=s, **VIEW)
        if "1" in mapping:
            try:
                c.call("view.open", **key, name=FILE, mapping={"2": 3})
            except ToolError as err:
                assert err.payload["err"] == "MissingMapping", err
            else:
                raise AssertionError("inactive entry silently inherited wrong target")
            assert not c.call("view.list", space=s)["views"]
        reply = c.call("view.open", **key, name=FILE, mapping=mapping)
        assert not reply["warnings"], reply
        check_live(c, key, moved, all_entries=True)
        c.call("view.save", **key, name="mapped")
        c.call("view.remember", space=s, items=[VIEW])
        c.call("view.flush")
        saved = json.loads((path.parent / "mapped.view").read_bytes())
        assert saved["uid"] != file["uid"] and saved == dict(moved, uid=saved["uid"])
    assert proc.returncode == 0
    with connect("isolated") as c:
        fresh = c.process
        s = c.call("open", environment=COPY)["space"]
        assert not c.call("view.resume", space=s)["warnings"]
        check_live(c, dict(space=s, **VIEW), saved, all_entries=True)
    assert fresh.returncode == 0
    assert stamp(path.parent)[path.name] == original and stamp(path.parents[1] / "Environments") == before
    return dict(pids=[proc.pid, fresh.pid], checked=len(saved["entries"]),
                rejectedIncompleteMap="1" in mapping, sourceSha256=original[-1], mapping=mapping)


def run(release, root, repeats):
    cases, reports, samples = {}, {}, {}
    for n in SIZES:
        folder = root / str(n)
        folder.mkdir()
        info, row, cases[n] = setup(prepare(release, folder), n)
        if reports:
            assert info == reference
        else:
            reference = info
        reports[n] = dict(setup=row, pids=[])
        samples[n] = defaultdict(list)
    for rep in range(repeats):
        for n in (SIZES if rep % 2 == 0 else SIZES[::-1]):
            pid, revision = measure(cases[n], rep, samples[n])
            reports[n]["pids"].append(pid)
            reports[n]["finalRevision"] = revision
    for n in SIZES:
        assert reports[n]["finalRevision"] == 3 + repeats * SERIAL
        reports[n]["migrate"] = migrate(cases[n])
        reports[n]["costs"] = {key: describe(values) for key, values in samples[n].items()}
        print(n, reports[n]["costs"]["bound.burstUpdate"], flush=True)
    ids = [pid for r in reports.values() for pid in [r["setup"]["pid"], *r["pids"], *r["migrate"]["pids"]]]
    assert len(set(ids)) == len(ids)
    return dict(**reference, repeats=repeats, warmup=WARMUP, burst=BURST, serial=SERIAL, entries=reports,
                scope="isolated MCP, new process per size and repeat, warm machine cache, one bound file per profile",
                order="ascending/descending each run, memory/bound first every other run",
                statistics="pooled wall times in ms, flush includes MCP and outstanding work")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--release", type=Path, required=True)
    p.add_argument("--repeats", type=int, default=20)
    args = p.parse_args()
    if args.repeats < 1:
        p.error("positive repeats required")
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        report = run(args.release.resolve(), Path(tmp), args.repeats)
    out = Path(os.environ["CUTRANS_PROOF_DIR"]) / "entry-counts.json"
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
