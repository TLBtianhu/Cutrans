"""Compare target queries, delivery crops and editor viewports on a signed MCP host.

Run in dev_task.run with --release pointing to the signed directory.
Uses the released plugins. No sound is requested.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time


class ReplyMeter:
    """Count the received JSON line before client.py parses its content blocks."""
    def __init__(self, source):
        self.source = source
        self.bytes = 0

    def readline(self):
        line = self.source.readline()
        self.bytes = len(line.encode("utf-8"))
        return line

    def close(self):
        self.source.close()


def check_page(reply, expected, offset=0, limit=64):
    assert reply["targetCount"] == len(expected)
    assert reply["targets"] == expected[offset:offset + limit]
    if limit and offset + limit < len(expected):
        assert reply["nextTargetOffset"] == offset + limit
    else:
        assert "nextTargetOffset" not in reply


def directory(client, meter, space, frame, record):
    """Read a complete directory independently of the filter on the initial delivery."""
    def retained():
        stats = client.call("frame.stats", space=space)
        assert stats["borrows"] == 0
        ids = [f["frame"] for f in client.call("frame.list", space=space)["frames"]]
        assert frame in ids
        return (ids, stats["evictions"], stats["pixelBytes"], stats["metadataBytes"],
                stats["process"]["readbacks"])

    before = retained()
    rows, costs = [], []
    start = time.perf_counter_ns()
    while True:
        offset = len(rows)
        page = client.call("frame.targets", space=space, frame=frame,
                           targetQuery=dict(offset=offset, limit=256))
        assert page["frame"] == frame and not {"image", "rgba", "audio"}.intersection(page)
        costs.append(meter.bytes)
        if not offset:
            total = page["targetCount"]
        assert page["targetCount"] == total
        assert len(page["targets"]) == min(total - offset, 256)
        rows.extend(page["targets"])
        if "nextTargetOffset" not in page:
            break
        assert page["nextTargetOffset"] == len(rows) < total
    elapsed = (time.perf_counter_ns() - start) / 1e6
    assert len(rows) == total == len({(r["key"], r["action"]) for r in rows})
    assert retained() == before
    digest = hashlib.sha256(json.dumps(rows, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    record.update(targets=total, targetsSha256=digest, allPages=len(costs),
                  allPagesBytes=sum(costs), allPagesMs=round(elapsed, 3))
    return rows


def measure(client, meter, space, plugin, values, t, wide, narrow, desired):
    editor = plugin + ".editor/main"
    cid = client.call("create", space=space, plugin=plugin, values=values)["id"]
    scope = dict(space=space, id=cid)
    before = client.call("read", **scope)
    review = dict(space=space, observer="proof", viewId=str(cid))
    other = dict(space=space, observer="overview", viewId=str(cid))
    keyed = dict(space=space, observer="author", viewId=str(cid))
    for identity in (review, other, keyed):
        client.call("view.create", **identity, id=cid)
        client.call("view", **identity, id=cid, editor=editor, settings=wide)
    request = dict(width=1000, height=500, t=t)
    none = dict(encoding="none")
    crop = dict(x=400, y=0, width=100, height=500)
    result = {}

    def read(label, method, **args):
        elapsed, sizes = [], []
        for i in range(4):
            start = time.perf_counter_ns()
            item = client.call(method, **args)
            elapsed.append((time.perf_counter_ns() - start) / 1e6)
            sizes.append(meter.bytes)
            if i < 3 and method in ("observe", "frame.get"):
                assert item["frame"] is not None
                client.call("frame.release", space=space, frame=item["frame"])
        result[label] = dict(returned=len(item["targets"]), matched=item["targetCount"], bytes=sizes[-1],
                             warmMedianMs=round(statistics.median(elapsed[1:]), 3))
        return item

    def observe(label, actor, **kwargs):
        return read(label, "observe", **actor, id=cid, editor=editor, request=request, delivery=none, **kwargs)

    base = observe("wide", other)
    assert base["frame"] is not None
    full = directory(client, meter, space, base["frame"], result["wide"])
    check_page(base, full)
    assert result["wide"]["bytes"] < 16 * 1024
    target, = [r for r in full if r["key"] == desired]
    key_action = dict(key=desired, action=target["action"])
    source = dict(space=space, frame=base["frame"])
    check_page(read("byTarget", "frame.targets", **source, targetQuery=key_action), [target])
    check_page(client.call("frame.targets", **source, targetQuery=dict(limit=0)), full, limit=0)
    check_page(client.call("frame.targets", **source, targetQuery=dict(offset=len(full))), full, len(full))
    check_page(client.call("frame.targets", **source, targetQuery=dict(key=desired.split("@")[0])), [])
    check_page(client.call("frame.targets", **source, targetQuery=dict(key_action, action="other")), [])
    assert result["byTarget"]["bytes"] < 2048

    part = read("crop", "frame.get", space=space, frame=base["frame"], delivery=dict(none, crop=crop))
    assert part["width"] == crop["width"] and part["sourceId"] == base["sourceId"]
    cropped = [r for r in full if r["x"] < crop["x"] + crop["width"] and r["x"] + r["w"] > crop["x"]]
    assert 0 < len(cropped) < len(full)
    check_page(part, cropped)
    assert directory(client, meter, space, part["frame"], result["crop"]) == cropped
    point = read("point", "frame.point", space=space, frame=part["frame"], x=3, y=5)
    assert (point["x"], point["y"]) == (403, 5)
    check_page(point, [])
    result["pointBytes"] = result["point"]["bytes"]
    assert result["pointBytes"] < 2048
    # Re-delivering a crop uses the full original. Filtering precedes paging.
    matches = [r for r in full if r["action"] == target["action"]]
    restored = client.call("frame.get", space=space, frame=part["frame"], delivery=none,
                           targetQuery=dict(action=target["action"], offset=1, limit=3))
    check_page(restored, matches, 1, 3)
    assert restored["sourceId"] == base["sourceId"] and restored["width"] == request["width"]
    client.call("frame.release", space=space, frame=restored["frame"])

    start = time.perf_counter_ns()
    client.call("view", **review, id=cid, editor=editor, settings=narrow)
    result["changeView"] = dict(bytes=meter.bytes, ms=round((time.perf_counter_ns()-start)/1e6, 3))
    detail = observe("narrow", review, targetQuery=key_action)
    local = directory(client, meter, space, detail["frame"], result["narrow"])
    assert 0 < len(local) < len(full)
    target, = [r for r in local if r["key"] == desired]
    check_page(detail, [target])
    x, y = target["x"] + target["w"] / 2, target["y"] + target["h"] / 2
    point = read("hit", "frame.point", space=space, frame=detail["frame"], x=x, y=y)
    assert (point["x"], point["y"]) == (int(x), int(y))
    check_page(point, [r for r in local if r["x"] <= int(x) < r["x"] + r["w"]
                      and r["y"] <= int(y) < r["y"] + r["h"]])
    assert target in point["targets"]
    for phase in ("down", "drag", "up"):
        start = time.perf_counter_ns()
        reply = client.call("pointer", **review, observation=detail["observation"], phase=phase, x=x, y=y)
        result[phase] = dict(bytes=meter.bytes, ms=round((time.perf_counter_ns()-start)/1e6, 3))
        if phase != "up":
            assert set(reply) == {"preview", "observation", "id", "revision"} and reply["preview"]
            assert meter.bytes < 512
        if phase == "drag":
            draft = client.call("pointer", **review, observation=detail["observation"], phase=phase,
                                x=x, y=y, includeValues=True)
            result["requestedDraftBytes"] = meter.bytes
            assert draft["values"] == before["value"]
            again = client.call("pointer", **review, observation=detail["observation"], phase=phase, x=x, y=y)
            assert again == reply
    selected = client.call("state", **review)["view"]["settings"]
    field = "cue" if plugin == "ct.subtitle" else "note"
    assert selected[field] == "k1024", (selected, target)
    peer = observe("peerAfter", other)
    check_page(peer, full)
    assert directory(client, meter, space, peer["frame"], result["peerAfter"]) == full
    assert before == client.call("read", **scope)
    for item in (base, part, detail, peer):
        client.call("frame.release", space=space, frame=item["frame"])
    assert not client.call("frame.list", space=space)["frames"]
    result["selectionReplyBytes"] = sum(result[k]["bytes"] for k in ("changeView", "narrow", "down", "up"))
    result.update(selection=selected[field], revision=before["revision"])
    # Compare primary selection through an existing named view, without a stroke.
    path = "/cues" if plugin == "ct.subtitle" else "/notes"
    leaf = "text" if plugin == "ct.subtitle" else "lyric"
    at = path + "/@k1024/" + leaf
    widths = {}

    def call(op, **kwargs):
        reply = client.call(op, **kwargs)
        widths[op] = meter.bytes
        return reply

    rec = call("view.attach", **keyed)
    assert rec["id"] == cid
    update = call("view.update", **keyed, generation=rec["generation"], focus=dict(path=path, keys=["k1024"]))
    assert update["focus"]["keys"] == ["k1024"]
    settings = call("view", **keyed, id=cid, editor=editor)["settings"]
    assert client.call("state", **keyed)["view"]["settings"] == settings
    result["fullStateBytes"] = meter.bytes
    assert settings[field] == selected[field] and all(settings[k] == v for k, v in wide.items())
    assert not client.call("view.attach", **other)["focus"]["keys"]
    assert before == client.call("read", **scope)
    old = call("read", **scope, path=at)
    replacement = "改" if plugin == "ct.subtitle" else "息"
    call("patch", **scope, revision=old["revision"], patches=[dict(op="replace", path=at, value=replacement)])
    assert client.call("read", **scope, path=at)["value"] == replacement
    widths["confirm"] = meter.bytes
    assert client.call("read", **scope, path=at.replace("1024", "1025"))["value"] == old["value"]
    client.call("undo", space=space)
    assert client.call("read", **scope)["value"] == before["value"]
    result["byKey"] = widths
    assert sum(widths.values()) < 2048
    result["id"] = cid
    return result


def desktop(host, env, work, cid, revision):
    """Use the existing window's named view. Confirm selection after virtualization."""
    from client import Client
    path = work / "first.json"
    after = work / "last.json"
    image = Path(os.environ["CUTRANS_PROOF_DIR"]) / "keyed-roll.png"
    narrow = image.with_name("keyed-narrow.png")
    steps = ["resize:1280x960", "live:0.4", "id:tab/inspector", "live:0.5", "id:row/notes/@k0",
             "live:0.2", f"targets:{path}", "live:2.5", f"targets:{after}", f"snap:{image}",
             "resize:840x1020", "live:0.3", f"snap:{narrow}", "resize:840x760", "live:0.25"]
    cmd = [host.with_name("cutrans"), "--studio", "--environment", "取景", "--silent", "--id", str(cid),
           "--nanoui-script=" + ";".join(steps), "--nanoui-snapshot=" + str(work / "last.png")]
    with subprocess.Popen(cmd, env=env, cwd=work, text=True, stdout=subprocess.PIPE) as proc:
        try:
            deadline = time.monotonic() + 30
            while not path.exists():
                assert proc.poll() is None and time.monotonic() < deadline
                time.sleep(.02)
            link = Client(host, mode="attach")
            link.env = env
            with link as c:
                [space] = [r["space"] for r in c.call("env.list")["spaces"] if r["environment"] == "取景"]
                [view] = [v for v in c.call("view.list", space=space)["views"] if v["id"] == cid]
                scope = dict(space=space, observer=view["observer"], viewId=view["viewId"])
                record = c.call("view.attach", **scope)
                assert record["focus"]["keys"] == ["k0"], record
                record = c.call("view.update", **scope, generation=record["generation"],
                                focus=dict(path="/notes", keys=["k1024"]))
                assert record["focus"]["keys"] == ["k1024"]
                assert c.call("read", space=space, id=cid, path="/notes/@k1024/lyric")["revision"] == revision
            out, _ = proc.communicate(timeout=30)
            assert proc.returncode == 0 and json.loads(out)["revision"] == revision
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=10)
    rows = {r["id"]: r for r in json.loads(after.read_bytes()) if r["id"].startswith("row/notes/")}
    keys = [k for k, v in rows.items() if v["selected"]]
    assert keys == ["row/notes/@k1024"], (keys, list(rows)[:10])
    line = rows[keys[0]]
    assert line["visiblePixels"] == line["pixels"]
    return dict(fromKey="k0", selected=keys, visible=line.get("visiblePixels"), pixels=line["pixels"],
                mountedRows=len(rows), revision=revision)


def exercise(release, work):
    sys.path.insert(0, str(release / "SDK"))
    from client import Client, install_services
    home = work / "profile"
    host = release / "Cutrans 0.49.app/Contents/MacOS/cutrans-headless"
    shelf = release / "Plugins"
    env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/",
               CUTRANS_HOME=str(home), CUTRANS_PROVIDERS="{}")
    env.pop("CUTRANS_RUNTIME", None)
    install_services(host, home, shelf, env=env)
    client = Client(host, home=home, mode="isolated")
    client.env = env
    report = dict(host=hashlib.sha256(host.read_bytes()).hexdigest(), plugins={}, trials={})
    with client as c:
        meter = ReplyMeter(c.process.stdout)
        c.process.stdout = meter
        for name in ("ct.timeline", "ct.media", "ct.mlx", "ct.speech.asr", "ct.listen", "ct.singing.voice", "ct.score.sheet",
                     "ct.singing", "ct.singing.editor", "ct.subtitle", "ct.subtitle.editor"):
            path = shelf / (name + ".cti")
            assert c.call("install", path=str(path))["name"] == name
            report["plugins"][name] = hashlib.sha256(path.read_bytes()).hexdigest()
        c.call("env.create", environment="取景")
        space = c.call("open", environment="取景")["space"]
        for step in (2, .25, .002):
            cues = [{"$id": f"k{i}", "text": "相同", "start": i*step, "end": (i+.875)*step}
                    for i in range(2048)]
            # Same width as generated row keys, reproducible across independent runs.
            suggestions = [dict({"$id": format(i, "024x")}, cue=r["$id"], text=r["text"],
                                start=r["start"], end=r["end"], oldStart=r["start"], oldEnd=r["end"])
                           for i, r in enumerate(cues)]
            report["trials"][f"subtitle-{step}s"] = measure(
                c, meter, space, "ct.subtitle", dict(cues=cues, suggestions=suggestions),
                1024.4*step, dict(range=dict(first=max(0, 1024.4*step-2.4), span=6)),
                dict(range=dict(first=max(0, 1024.4*step-.4), span=1)), "/cues/@k1024")
        rows = [{"$id": f"k{i}", "lyric": "R", "beat": i*.25, "duration": .25, "pitch": 60}
                for i in range(2048)]
        report["trials"]["singing"] = measure(
            c, meter, space, "ct.singing", dict(notes=rows, bpm=120), 128,
            dict(range=dict(first=64, span=128)),
            dict(range=dict(first=126, span=4)), "/notes/@k1024/lyric")
        saved = c.call("env.flush", space=space)
        assert not saved["pending"] and not saved["error"]
    report["desktop"] = desktop(host, env, work, report["trials"]["singing"]["id"], saved["savedRevision"])
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        data = exercise(args.release.resolve(), Path(tmp).resolve())
    (Path(os.environ["CUTRANS_PROOF_DIR"]) / "scope.json").write_text(json.dumps(data, indent=2) + "\n")
    print(data["desktop"])
    for name, record in data["trials"].items():
        print(name, record["down"]["bytes"], record["byKey"], sum(record["byKey"].values()))
