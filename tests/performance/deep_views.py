"""Time an actual edit and recovery with 1, 4 and 16 deep saved views.

Each run uses a new owner process, a fresh MCP connection and the same
already-installed packages. Check every saved layer, also on idle views.
"""
import argparse
import json
import os
import shutil
import statistics
import sys
import tempfile
from pathlib import Path
from time import perf_counter_ns as clock

from view_state import describe, digest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "system"))
from navigation import trail as t
import disk


def measure(base, work, repeats):
    sdk = shutil.copytree(base / "SDK", work / "SDK")
    sys.path.insert(0, str(sdk))
    from client import Client

    host = next(base.glob("Cutrans *.app/Contents/MacOS/cutrans-headless"))
    home = work / "user"
    env = dict(os.environ, CUTRANS_HOME=str(home), CUTRANS_RUNTIME=str(base / "Runtime/libcutrans-llvm.dylib"),
               HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/")
    launch = dict(exe=host, settings=dict(env=env, cwd=work))

    def connect():
        c = Client(host, mode="attach")
        c.env = env
        return c

    sizes = (1, 4, 16)
    keys = [dict(observer="author", viewId="left" if not i else "copy-" + str(i)) for i in range(max(sizes))]
    with t.Peer(launch, "serve") as owner:
        for archive in (base / "Plugins/ct.mcp.cti", t.package(work, sdk)):
            owner.call("install", path=str(archive))
        owner.call("env.create", environment="scale")
        space = owner.call("open", environment="scale")["space"]
        chain = t.build_chain(owner, space)
        rev = owner.call("env.flush", space=space)["revision"]
        with connect() as a, connect() as b:
            origin = t.walk(a, b, dict(space=space, **keys[0]), "left", chain)
            for item in keys[1:]:
                a.call("view.open", space=space, **item, name="left")
                a.call("view.save", space=space, **item, name=item["viewId"])
            for n in sizes:
                a.call("view.remember", space=space, profile=str(n), items=keys[:n])
            a.call("view.flush")
    folder = home / "Environments/scale"
    before = disk.stamp(folder)
    initial = disk.stamp(home / "Views")
    original = json.loads((home / "Views/left.view").read_bytes())
    assert len(original["entries"]) == t.DEPTH + 1 and disk.view_entry(original) == origin
    results = []
    last = origin["position"]
    for rep in range(repeats):
        for count in (sizes if rep % 2 == 0 else sizes[::-1]):
            with t.Peer(launch, "serve") as owner:
                s = owner.call("open", environment="scale")["space"]
                with connect() as a:
                    start = clock()
                    reply = a.call("view.resume", space=s, profile=str(count))
                    elapsed = clock() - start
                    assert not reply["warnings"] and [v["viewId"] for v in reply["views"]] == [k["viewId"] for k in keys[:count]]
                    for i, item in enumerate(keys[:count]):
                        doc = a.call("view.read", space=s, **item)["document"]
                        assert doc == (origin if i else dict(origin, position=last))
                    samples = []
                    for i in range(120):
                        last = dict(x=1000 * len(results) + i + .25)
                        start = clock()
                        v = a.call("view.update", space=s, **keys[0], position=last)
                        end = clock()
                        assert v["position"] == last
                        if i >= 20:
                            samples.append(end - start)
                    a.call("view.flush")
                    assert a.call("state", space=s)["revision"] == rev
                    saved = a.call("view.saved", name="left")["document"]
                    assert disk.view_entry(saved) == dict(origin, position=last)
                    entries = original["entries"]
                    active = original["active"]
                    assert saved == dict(original, entries={**entries, active: dict(entries[active], position=last)})
                    results.append(dict(count=count, pid=owner.p.pid, resumeMs=elapsed/1e6, edit=describe(samples)))
            assert disk.stamp(folder) == before
            now = disk.stamp(home / "Views")
            assert set(now) == set(initial) and all(now[p] == initial[p] for p in initial if str(p) != "left.view")
    assert len({r["pid"] for r in results}) == len(results)
    totals = {}
    for n in sizes:
        batch = [r for r in results if r["count"] == n]
        resume = describe([round(r["resumeMs"]*1e6) for r in batch])
        totals[n] = dict(resumeMs=resume["median_ms"], resumeP95Ms=resume["p95_ms"],
                         editUs=statistics.median(r["edit"]["median_ms"] for r in batch)*1000,
                         editP95Us=statistics.median(r["edit"]["p95_ms"] for r in batch)*1000)
    return dict(host=digest(host.read_bytes()), depth=t.DEPTH, entriesPerView=len(original["entries"]),
                runs=results, summary=totals, untouched=15,
                bytesPerView=(home / "Views/copy-1.view").stat().st_size, revision=rev)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--release", required=True, type=Path)
    p.add_argument("--repeats", type=int, default=4)
    args = p.parse_args()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        result = measure(args.release.resolve(), Path(tmp), args.repeats)
    output = Path(os.environ["CUTRANS_PROOF_DIR"]) / "deep-views.json"
    output.write_text(json.dumps(result, indent=2) + "\n")
    print(result["summary"])
