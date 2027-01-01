"""Measure file-bound vs unbound view writes and resume after process exit.

Run under dev_task.py run with --release pointing at a frozen release.
All times include the local SDK's synchronous MCP call. One process per cold
start, keeping the installed CTIs, generated machine code and OS caches.
"""
import argparse
from collections import defaultdict
import json
import os
from pathlib import Path
import statistics
import sys
import tempfile
from time import perf_counter_ns

from view_state import describe, digest, fixture, position, prepare, read_timeline, timeline
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "system"))
from disk import stamp, view_entry


NAME = "恢复计时"
VIEW = dict(observer="operator", viewId="main")
FILE = "work"
EDITOR = "ct.edit.editor/main"
WARMUP = 20
ROUNDS = 200
PAIRS = 3
STARTS = 4  # cold start pairs per profile


def check_file(data, doc):
    stored = json.loads(data)
    assert len(stored["entries"]) == 1 and view_entry(stored) == doc


def logical_digest(doc):
    # The two isolated users get different environment UUIDs.
    state = {k: v for k, v in doc.items() if k != "environment"}
    return digest(json.dumps(state, sort_keys=True).encode())


def writes(c, key, root, home, bound):
    """Identical view identity, logical inputs and editor settings in both arms."""
    c.call("view.create", **key, id=root, **position(12.25), **timeline(8),
           focus=dict(path="/tracks", keys=["picture"]))
    c.call("view", **key, id=root, editor=EDITOR, settings=dict(tool="移动", bpm=138, showBeats=True))
    filename = FILE if bound else "copy"
    path = home / "Views" / (filename + ".view")
    c.call("view.save", **key, name=filename, autosave=bound)
    c.call("view.flush")
    saved = path.read_bytes()
    initial = c.call("view.read", **key)
    check_file(saved, initial["document"])
    assert (initial.get("name") or "") == (filename if bound else "")
    view = c.call("view.attach", **key)
    samples = defaultdict(list)

    # Continuous writes may coalesce. Measure the acknowledgment separately
    # from the barrier and from the total for the measured burst.
    for phase, count in (("warmup", WARMUP), ("burst", ROUNDS), ("serial", 51)):
        start = perf_counter_ns()
        for i in range(count):
            first = 9.014 + i / 256
            args = dict(key, generation=view["generation"], **timeline(first))
            t0 = perf_counter_ns()
            view = c.call("view.update", **args)
            t1 = perf_counter_ns()
            if phase == "serial":
                c.call("view.flush")
                t2 = perf_counter_ns()
                samples["flush_after_one"].append(t2 - t1)
                samples["write_and_flush"].append(t2 - t0)
            elif phase == "burst":
                samples["range_write"].append(t1 - t0)
            assert read_timeline(view) == dict(first=first, span=5.75)
        end = perf_counter_ns()
        c.call("view.flush")
        flushed = perf_counter_ns()
        if phase == "burst":
            burst = dict(through_last_reply_ms=(end-start)/1e6, tail_flush_ms=(flushed-end)/1e6,
                         through_flush_ms=(flushed-start)/1e6)
        doc = c.call("view.read", **key)["document"]
        assert read_timeline(doc) == read_timeline(view)
        assert doc["target"] == root and doc["editor"] == EDITOR
        assert doc["editors"][EDITOR]["bpm"] == 138 and doc["focus"]["keys"] == ["picture"]
        assert doc["position"] == {"t": 12.25}
        if bound:
            check_file(path.read_bytes(), doc)
            assert path.read_bytes() != saved
        else:
            assert path.read_bytes() == saved and initial["document"] != doc
    if bound:
        c.call("view.remember", space=key["space"], items=[VIEW])
        c.call("view.flush")
    c.call("view.close", **key)
    return doc, dict(initialView=logical_digest(initial["document"]),
                     results={k: describe(v) for k, v in samples.items()}, burst=burst,
                     bytes=path.stat().st_size, changed=path.read_bytes() != saved)


def restart(connect, doc, revision, resume):
    """An isolated Client owns its entire runtime. No other process holds the space."""
    client = connect("isolated")
    start = perf_counter_ns()
    with client as c:
        initialized = perf_counter_ns()
        proc = c.process
        s = c.call("open", environment=NAME)["space"]
        opened = perf_counter_ns()
        if resume:
            result = c.call("view.resume", space=s)
        else:
            result = c.call("view.create", space=s, **VIEW, id=doc["target"])
        ready = perf_counter_ns()
        # Include the same first read in both arms. The control must start
        # empty despite sharing exactly the same on-disk environment and files.
        loaded = c.call("view.read", space=s, **VIEW)
        read = perf_counter_ns()
        current = loaded["document"]
        if resume:
            assert len(result["views"]) == 1 and not result["warnings"], result
            assert current == doc and loaded["name"] == FILE
            view = c.call("state", space=s, **VIEW)["view"]
            assert view["editor"] == EDITOR and view["settings"]["range"] == read_timeline(doc)
            assert view["settings"]["bpm"] == 138 and view["settings"]["tool"] == "移动"
        else:
            assert current["target"] == doc["target"] and not current.get("position")
            assert not current.get("states") and not current.get("editor") and not loaded.get("name")
        assert c.call("env.status", space=s)["savedRevision"] == revision
        c.call("view.flush")
    assert proc.returncode == 0
    return dict(pid=proc.pid, resume=resume, ns=dict(
        initialize=initialized-start, open=opened-initialized,
        resume_or_create=ready-opened, through_open=opened-start,
        through_view=ready-start, through_read=read-start))


def order(i):
    return [False, True] if i % 2 == 0 else [True, False]


def trial(release, temp, i):
    _, env, connect, info = prepare(release, temp)
    home = Path(env["CUTRANS_HOME"])
    folder = home / "Environments" / NAME
    docs, results, fresh = [], {}, []
    with connect("isolated") as c:
        proc = c.process
        s, _, _, root, revision, contents = fixture(c, NAME)
        assert c.call("env.flush", space=s)["savedRevision"] == revision
        original = stamp(folder)
        assert len(original) >= 5
        for bound in order(i):
            doc, row = writes(c, dict(space=s, **VIEW), root, home, bound)
            docs.append(doc)
            results["autosave" if bound else "memory"] = row
        assert docs[0] == docs[1]
        assert results["autosave"]["initialView"] == results["memory"]["initialView"]
        assert c.call("env.status", space=s)["revision"] == revision
    assert proc.returncode == 0
    check_file((home / "Views" / (FILE + ".view")).read_bytes(), doc)
    view_files = stamp(home / "Views")
    for j in range(STARTS):
        for resume in order(i + j):
            fresh.append(restart(connect, doc, revision, resume))
    assert stamp(folder) == original
    assert stamp(home / "Views") == view_files
    assert len({proc.pid, *(t["pid"] for t in fresh)}) == 2 * STARTS + 1
    return dict(**info, revision=revision, contents=contents,
                initialView=results["memory"]["initialView"], logicalView=logical_digest(doc),
                unchangedFiles=len(original), setupPid=proc.pid,
                writes=results, starts=fresh)


def summarize(trials):
    assert len(trials) == PAIRS
    for row in trials:
        for key in ("contents", "revision", "host", "version", "packages", "initialView", "logicalView"):
            assert row[key] == trials[0][key], key
    writes = {}
    for mode in ("memory", "autosave"):
        rows = [t["writes"][mode] for t in trials]
        writes[mode] = {k: {m: statistics.median(r["results"][k][m] for r in rows)
                            for m in ("median_ms", "p95_ms")} for k in rows[0]["results"]}
        writes[mode]["burst"] = {k: statistics.median(r["burst"][k] for r in rows)
                                 for k in rows[0]["burst"]}
    starts = {}
    for resume in (False, True):
        rows = [r["ns"] for t in trials for r in t["starts"] if r["resume"] == resume]
        starts["resume" if resume else "create"] = {k: describe([r[k] for r in rows]) for k in rows[0]}
    deltas = defaultdict(list)
    for t in trials:
        for i in range(0, len(t["starts"]), 2):
            pair = {r["resume"]: r["ns"] for r in t["starts"][i:i+2]}
            for k in pair[True]:
                deltas[k].append(pair[True][k] - pair[False][k])
    starts["pairedResumeMinusCreate"] = {k: describe(samples) for k, samples in deltas.items()}
    return dict(pairs=PAIRS, warmup=WARMUP, rounds=ROUNDS, startsPerArm=PAIRS * STARTS,
                initialView=trials[0]["initialView"], logicalView=trials[0]["logicalView"],
                bytes=trials[0]["writes"]["autosave"]["bytes"],
                scope="MCP --isolated, process cold, installed CTIs and machine cache retained, no GUI",
                writes=writes, starts=starts, trials=trials)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, required=True)
    parser.add_argument("--trial", type=int, choices=range(PAIRS),
                        help="Run just one arm of an interleaved comparison")
    args = parser.parse_args()
    rows = []
    for i in (range(PAIRS) if args.trial is None else [args.trial]):
        with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
            rows.append(trial(args.release.resolve(), Path(tmp), i))
    report = summarize(rows) if args.trial is None else rows[0]
    path = Path(os.environ["CUTRANS_PROOF_DIR"]) / "viewfiles.json"
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    print(path, report["writes"], report["starts"])
