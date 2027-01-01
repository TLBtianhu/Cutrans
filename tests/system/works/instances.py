"""Check the decoder's shared media indexes against a delivered production.

Run in a managed task with --reference pointing at an existing sample-comparison.json
from production.py. This script reads only the current environment format.
"""
import argparse
import os
from pathlib import Path
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "tests/system")]
import disk
import freeze
from frontends.runtime import Peer
from works.production import observation_hash
from works.work_grid import SOURCE, TITLE, read


def input_sizes(directory, doc):
    # Only the active audio and picture sources contribute indexes to the film.
    inputs = [read(directory / f"Compositions/{n}.cut")["values"]["asset"] for n in (3, 8)]
    return [doc["assets"][str(i)]["size"] for i in inputs]


def check_idle(result, sizes):
    """Read a quiet snapshot. Unmeasurable framework objects have counts only."""
    rows = result["entries"]
    assert not any(result[k] for k in ("active", "creating", "shrinking", "destroying", "leases", "failures"))
    assert result["idle"] == len(rows)
    assert result["idleBytes"] == result["bytes"] <= result["peakBytes"] <= result["budgetBytes"]
    assert not any(result[k] for k in ("activeBytes", "creatingBytes", "shrinkingBytes", "destroyingBytes"))
    sources = ("managedBytes", "knownBytes", "estimatedBytes")
    for info in (result, *rows, result["scratch"], result["detached"]):
        assert info["bytes"] == sum(info[k] for k in sources)
    for field in (*sources, "unknownCount", "bytes"):
        assert result[field] == sum(row[field] for row in rows), (field, result)
    assert not rows or len(rows) == len(sizes)
    # The file length is known even when the system shares its physical pages.
    # On the signed 64-bit target each index holds one pointer and two tickets.
    for row, size in zip(sorted(rows, key=lambda r: r["knownBytes"]), sorted(sizes)):
        assert (row["provider"], row["kind"], row["mode"]) == ("ct.decode", "media-index/1", "shared")
        assert row["status"] == "idle" and not row["leases"] and row["unknownCount"] == 1
        assert (row["managedBytes"], row["knownBytes"], row["estimatedBytes"]) == (40, size, 0), row
        assert row["bytes"] == size + 40 and row["createNs"] > 0
    cache = result["cache"]
    assert cache["currentBytes"] == cache["tableBytes"] + cache["inFlightBytes"]
    assert cache["currentBytes"] <= cache["peakBytes"] <= cache["limitBytes"]
    assert cache["sharedBytes"] <= min(cache["currentBytes"], cache["outputBytes"])
    assert cache["uniqueBytes"] == cache["currentBytes"] + cache["outputBytes"] - cache["sharedBytes"]
    assert cache["outputBytes"] <= cache["outputPeakBytes"]


def session(work, source, reference, seal):
    sys.path.insert(0, str(freeze.release / "SDK"))
    from client import Client, install_services
    from desktop.gui_frames import footprint

    host = freeze.release / freeze.app / freeze.headless
    profile = work / "recipient"
    env = {k: v for k, v in os.environ.items() if not k.startswith("CUTRANS_")}
    env.update(HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/", CUTRANS_HOME=str(profile))
    install_services(host, profile, freeze.release / "Plugins", env=env, services=["mcp", "encode.png", "encode.wav"])
    directory = source / "Environments" / TITLE
    doc = read(directory / "environment.json")
    assert doc["compositions"] == reference["compositionHash"] and doc["assets"] == reference["assetHash"]
    delivery = freeze.files(directory)
    sizes = input_sizes(directory, doc)
    for name, pin in doc["plugins"].items():
        path = freeze.release / "Plugins" / (name + ".cti")
        archive, = (source / "Packages" / name).glob("*/*.cti")
        assert pin == read(path)["sha256"] and path.read_bytes() == archive.read_bytes(), name
    samples = {row["t"]: row for row in reference["samples"]["1"]}
    anchors = (36, 153, 12.25, 61.125, 188.2, 0.041)
    assert all(set(samples[t]) == {"image", "audio", "t"} for t in anchors)
    names = ["剪辑甲", "剪辑乙"]

    def attach():
        client = Client(host, mode="attach")
        client.env = env
        return client

    def run(disabled):
        # Keep the installed packages and LLVM cache on restart. Only the
        # second process sets the instance budget to zero.
        if disabled:
            env["CUTRANS_INSTANCE_BYTES"] = "0"
        report = dict(zeroBudget=disabled, timings=[], snapshots={})
        with Peer(dict(exe=host, settings=dict(cwd=work, env=env)), "serve") as owner:
            assert not owner.call("env.list")["spaces"]
            report["pid"] = owner.p.pid

            def mark(label, trim=False, level=None):
                start = time.monotonic_ns()
                if level is not None:
                    result = owner.call("runtime.trim", level=level, instances="all")
                else:
                    result = owner.call("runtime.trim" if trim else "runtime.resources", instances="all")
                elapsed = time.monotonic_ns() - start
                check_idle(result, sizes)
                assert not result["scratch"]["bytes"] and not result["scratch"]["leaks"]
                assert not result["detached"]["leaks"]
                assert result["device"]["state"] == "closed" and result["device"]["streams"] == 0
                assert not result.get("deviceTrimRequested")
                report["snapshots"][label] = dict(resources=result, queryNs=elapsed, process=footprint(owner.p.pid))
                return result

            def wait_for_readers(state, label):
                # AVFoundation may outlive a decoder whose owner returned the index.
                deadline = time.monotonic() + 10
                while state["detached"]["allocations"] != state["detached"]["releases"]:
                    assert time.monotonic() < deadline, state["detached"]
                    time.sleep(.05)
                    state = mark(label)
                assert state["detached"]["bytes"] == state["detached"]["unknownCount"] == 0
                assert state["scratch"]["allocations"] == state["scratch"]["releases"]

            if not disabled:
                for name in names:
                    imported = owner.call("env.import", environment=name, path=str(source))
                    assert imported["revision"] == doc["revision"] and imported["packages"] == doc["plugins"]
            # Importing the same environment twice assigns a fresh identity
            # to the second copy. Only that one field may differ.
            report["environmentIds"] = []
            for name in names:
                target = profile / "Environments" / name
                copy = read(target / "environment.json")
                assert copy == dict(doc, id=copy["id"])
                report["environmentIds"].append(copy["id"])
                hashes = freeze.files(target)
                expected = dict(delivery)
                if name == names[1]:
                    expected["environment.json"] = freeze.sha(target / "environment.json")
                assert hashes == expected
            assert report["environmentIds"][0] == doc["id"] != report["environmentIds"][1]
            before = disk.stamp(profile / "Environments")
            with attach() as a, attach() as b:
                opened = []

                def new_space(client, name):
                    start = time.monotonic_ns()
                    space = client.call("open", environment=name)["space"]
                    opened.append(dict(space=space, name=name, ns=time.monotonic_ns() - start))
                    return space

                def sample(client, space, label, t):
                    request = dict(reference["settings"], t=t)
                    start = time.monotonic_ns()
                    # This bypasses cross-request projection reuse. It leaves
                    # private cursors and the shared instance store available.
                    result = client.call("observe", space=space, id=1, stats=True, request=request)
                    elapsed = time.monotonic_ns() - start
                    hashes = observation_hash(result, "1", t)
                    assert dict(t=t, **hashes) == samples[t], (label, space, t, hashes)
                    ids = {v["id"] for v in result["stats"]["samples"] if not v["memoHit"]}
                    assert {1, 6, 8} <= ids, ids
                    report["timings"].append(dict(label=label, space=space, t=t, ns=elapsed, **hashes))
                    if result.get("frame"):
                        client.call("frame.release", space=space, frame=result["frame"])

                def saved(client, space):
                    state = client.call("env.status", space=space)
                    assert state["revision"] == state["savedRevision"] == doc["revision"]
                    assert not state["pending"] and not state["error"]

                first, second = new_space(a, names[0]), new_space(b, names[1])
                assert first != second
                start = mark("opened")
                assert not start["entries"]
                sample(a, first, "first", 36)
                cold = mark("first")
                sample(b, second, "secondSpace", 36)
                warm = mark("secondSpace")
                for ta, tb in zip(anchors, reversed(anchors)):
                    sample(a, first, "interleaved", ta)
                    sample(b, second, "interleaved", tb)
                saved(a, first)
                saved(b, second)
                ready = mark("beforeTrim")
                cleared = mark("trim", trim=True)
                assert ready["idle"] == cleared["trimmed"] and not cleared["entries"]
                assert cleared["bytes"] == cleared["unknownCount"] == 0
                sample(b, second, "sameSpaceAfterTrim", 36)
                sample(a, first, "sameSpaceAfterTrim", 12.25)
                reuse = mark("afterUse")
                if not disabled:
                    assert reuse["creates"] == cleared["creates"] + 2 and reuse["idle"] == 2
                for client, space in ((a, first), (b, second)):
                    saved(client, space)
                    client.call("close", space=space)
                mark("closed")
                mark("trimBeforeReopen", trim=True)
                reopened = new_space(b, names[1])
                sample(b, reopened, "reopen", 36)
                rebuilt = mark("reopen")
                saved(b, reopened)
                b.call("close", space=reopened)
                # A fresh space has no private reader. Keep order balanced
                # after module compilation, with the same time and request.
                for n, clear in enumerate((True, False, False, True)):
                    label = "clear" if clear else "retain"
                    before_open = mark(f"beforeReopen{n}", trim=clear)
                    current = new_space(a, names[0])
                    sample(a, current, label, 36)
                    current_stats = mark(f"afterReopen{n}")
                    if not disabled:
                        counter = "creates" if clear else "hits"
                        assert current_stats[counter] > before_open[counter], (label, n)
                    saved(a, current)
                    a.call("close", space=current)
                final = mark("finalTrim", trim=True)
                assert not final["entries"] and final["creates"] == final["destroys"]
                report["opens"] = opened.copy()

                # Repeat without stats. Keep a reference to the original frame while
                # retiring the indexes and closing the other space. Re-reading the
                # frame must not call the decoder or take another instance lease.
                contexts = [new_space(c, name) for c, name in zip((a, b), names)]
                request = dict(reference["settings"], t=36)
                held = []
                for client, space in zip((a, b), contexts):
                    reply = client.call("observe", space=space, id=1, request=request)
                    assert dict(t=36, **observation_hash(reply, "1", 36)) == samples[36]
                    held.append(reply["frame"])
                active_frames = mark("holdingFrames")
                both = active_frames["cache"]
                assert both["tableBytes"] > 0 and both["outputBytes"] == both["sharedBytes"] > 0
                flushed = mark("holdingFramesAfterTrim", trim=True)
                for field in ("tableBytes", "sharedBytes", "outputBytes"):
                    assert flushed["cache"][field] == both[field]
                assert not flushed["entries"]
                assert b.call("frame.release", space=contexts[1], frame=held[1])["released"]
                b.call("close", space=contexts[1])
                remaining = mark("holdingOneFrame")
                for field in ("sharedBytes", "outputBytes"):
                    assert remaining["cache"][field] * 2 == both[field]
                assert 0 < remaining["cache"]["tableBytes"] < both["tableBytes"]
                again = a.call("frame.get", space=contexts[0], frame=held[0])
                assert observation_hash(again, "1", 36) == dict(image=samples[36]["image"])
                assert mark("reread")["requests"] == remaining["requests"]
                for frame in (held[0], again["frame"]):
                    assert a.call("frame.release", space=contexts[0], frame=frame)["released"]
                saved(a, contexts[0])
                a.call("close", space=contexts[0])
                done = mark("allClosed")
                assert not done["cache"]["currentBytes"] and not done["cache"]["outputBytes"]
                assert done["creates"] == done["destroys"]
                wait_for_readers(done, "drained")
                report["frameRetention"] = dict(opens=opened[-2:], image=samples[36]["image"],
                                                requests=remaining["requests"], frames=held)

                # Two frames may outlive all the cache entries and decoder
                # indexes that produced them. Keep this separate from the
                # timing trials and from unqualified runtime.trim above.
                peers = [(client, new_space(client, name)) for client, name in zip((a, b), names)]
                frames = []
                for client, space in peers:
                    reply = client.call("observe", space=space, id=1, request=request)
                    assert dict(t=36, **observation_hash(reply, "1", 36)) == samples[36]
                    frames.append(reply["frame"])
                loaded = mark("pressureLoaded")
                assert loaded["cache"]["tableBytes"] and loaded["cache"]["outputBytes"]
                for level in ("warning", "critical"):
                    response = mark(level, level=level)
                    assert response["pressure"]["lastLevel"] == level
                    if level == "warning":
                        assert response["idle"] == loaded["idle"]
                        assert not response["shrunk"] and not response["shrunkBytes"]
                        assert response["cache"]["tableBytes"] <= loaded["cache"]["tableBytes"]
                    else:
                        assert response["trimmed"] == loaded["idle"]
                        assert not response["cache"]["tableBytes"] and not response["idle"]
                    assert response["cache"]["outputBytes"] > 0
                    for (client, space), frame in zip(peers, frames):
                        reread = client.call("frame.get", space=space, frame=frame)
                        assert observation_hash(reread, "1", 36) == dict(image=samples[36]["image"])
                        assert client.call("frame.release", space=space, frame=reread["frame"])["released"]
                        saved(client, space)
                    assert mark(level + "Reread")["requests"] == loaded["requests"]
                for (client, space), frame in zip(peers, frames):
                    assert client.call("frame.release", space=space, frame=frame)["released"]
                    # The projection table should rebuild on ordinary demand.
                    # A render instance may still own a usable decoder cursor.
                    replay = client.call("observe", space=space, id=1, request=request)
                    assert dict(t=36, **observation_hash(replay, "1", 36)) == samples[36]
                    assert client.call("frame.release", space=space, frame=replay["frame"])["released"]
                    saved(client, space)
                rebuilt_frames = mark("pressureRecomputed")
                assert rebuilt_frames["cache"]["tableBytes"] > 0
                for client, space in peers:
                    client.call("close", space=space)
                released = mark("pressureClosed", trim=True)
                assert not released["cache"]["currentBytes"] and not released["cache"]["outputBytes"]
                assert not released["entries"] and released["creates"] == released["destroys"]
                wait_for_readers(released, "pressureDrained")
                report["pressureFrames"] = dict(opens=opened[-2:], frames=frames, replays=4, recomputations=2)
            assert not owner.call("env.list")["spaces"] and before == disk.stamp(profile / "Environments")
            if disabled:
                assert not final["budgetBytes"] and not final["creates"]
                assert final["requests"] == final["rejected"] > 0
                assert final["scratch"]["peakBytes"] >= max(sizes)
            else:
                assert warm["creates"] == cold["creates"] == 2
                assert warm["hits"] == cold["hits"] + 2 and not final["rejected"]
                assert rebuilt["creates"] > cleared["creates"] and rebuilt["idle"] == 2
                assert cold["entries"] == [dict(e, hits=e["hits"] - 1) for e in warm["entries"]]
                assert cold["bytes"] == warm["bytes"] == ready["bytes"]
            print("零预算" if disabled else "默认预算", "第一次和第二个空间首帧等待 ms",
                  [round(t["ns"]/1e6, 3) for t in report["timings"][:2]],
                  "清理前后闲置", ready["idle"], cleared["idle"], flush=True)
        return report

    return dict(version=seal["version"], host=seal["headless"], sdk=seal["archive"], revision=doc["revision"],
                settings=reference["settings"], decoder=doc["plugins"]["ct.decode"], sourceBytes=sizes,
                timing="Nanoseconds from MCP observe to parsed response, including encoding and transport. "
                       "Timing trials bypass the projection cache. The second process reuses the installed module cache.",
                trials=[run(False), run(True)])


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("请保留 Python 断言")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, default=SOURCE)
    parser.add_argument("--reference", type=Path, required=True)
    args = parser.parse_args()
    bundle = args.bundle.resolve(strict=True)
    original = disk.stamp(bundle)
    try:
        with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as temp:
            report = session(Path(temp), bundle, read(args.reference), freeze.check_delivery(freeze.release))
            report["reference"] = freeze.sha(args.reference)
    finally:
        assert disk.stamp(bundle) == original
    freeze.save(Path(os.environ["CUTRANS_PROOF_DIR"]) / "work-instances.json", report)
