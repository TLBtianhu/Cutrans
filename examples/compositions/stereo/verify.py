"""Run with Python -B and a release directory. Uses only that release and this example."""
import base64
import hashlib
import json
import math
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import time


PACKAGE = "bench.stereo"
ENVIRONMENT = "双声道测试"


def patch(c, item, path, value):
    old = c.call("read", **item, path=path)
    return c.call("patch", **item, revision=old["revision"],
                  patches=[dict(op="replace", path=old["stablePath"], value=value)])["revision"]


def samples(c, item, rate, first, count, keys=()):
    request = dict(t=first / rate, rate=rate, frames=count, trackKeys=list(keys))
    response = c.call("observe", **item, player=PACKAGE, request=request)
    assert response["channels"] == 2 and response["latency"] == 0
    wav = base64.b64decode(response["audio"])
    assert wav[:4] == b"RIFF" and wav[8:12] == b"WAVE"
    offset = 12
    while offset + 8 <= len(wav):
        chunk, size = struct.unpack_from("<4sI", wav, offset)
        offset += 8
        if chunk == b"fmt ":
            assert struct.unpack_from("<HHIIHH", wav, offset) == (3, 2, rate, rate * 8, 8, 32)
        if chunk == b"data":
            assert size == count * 8 and offset + size <= len(wav)
            return wav[offset:offset + size]
        offset += size + size % 2
    raise AssertionError("Missing float PCM data")


def verify_tracks(c, item, error):
    rows = c.call("catalog", **item, collection="tracks")["items"]
    assert [row["name"] for row in rows] == ["左声道", "右声道"]
    left, right = [row["$id"] for row in rows]
    results = {}
    for rate in (44100, 48000, 96000):
        first, count, split = -137, 3301, 717
        both = samples(c, item, rate, first, count)
        tail = samples(c, item, rate, first + split, count - split)
        assert both == samples(c, item, rate, first, split) + tail
        a = samples(c, item, rate, first, count, [left])
        b = samples(c, item, rate, first, count, [right])
        ordered = c.call("observe", **item, request=dict(
            t=first / rate, rate=rate, frames=count, trackKeys=[right, left]))["summary"]
        assert ordered["additive"] and ordered["latency"] == 0
        assert [track["$id"] for track in ordered["tracks"]] == [left, right]
        full = c.call("observe", **item, request=dict(
            t=first / rate, rate=rate, frames=count))["summary"]
        assert ordered == full
        for key, track in zip((left, right), full["tracks"]):
            one = c.call("observe", **item, request=dict(
                t=first / rate, rate=rate, frames=count, trackKeys=[key]))["summary"]
            assert one["tracks"] == [track]
        worst = 0
        for frame, stereo, l, r in zip(range(first, first + count),
                                       *(struct.iter_unpack("<ff", x) for x in (both, a, b))):
            assert l[1] == r[0] == 0 and (l[0], r[1]) == stereo
            worst = max(worst, abs(stereo[0] - math.sin(math.tau * 997 * frame / rate) / 16),
                        abs(stereo[1] - math.sin(math.tau * 2519 * frame / rate) / 32))
        assert worst < 2e-9
        results[rate] = dict(frames=count, max_abs_error=worst, sha256=hashlib.sha256(both).hexdigest())
    for keys in ([left, left], [""], ["unknown"]):
        try:
            samples(c, item, 48000, 0, 64, keys)
        except error:
            continue
        raise AssertionError(f"Accepted invalid track keys {keys}")
    return results


def play(c, item, start=0):
    return c.call("playback.start", **item, t=start, silent=True, player=PACKAGE)["session"]


def metrics(status):
    fields = ("session", "revision", "observedRevision", "t", "rate", "viewers", "silent",
              "outputFrames", "callbacks", "underruns", "missingFrames", "peak", "checksum",
              "switches", "skippedUpdates", "firstUpdateFrame")
    return {key: status[key] for key in fields}


def compare_stop(c, item, gui):
    # One callback can elapse during a status request. Compare completed runs of equal length.
    for _ in range(3):
        session = play(c, item)
        try:
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                status = c.call("playback.status", session=session)
                frames = gui["output_frames"] - status["outputFrames"]
                if frames <= 0:
                    break
                time.sleep(max(0.001, frames / status["rate"] - 0.025))
        finally:
            end = c.call("playback.stop", session=session)
        if end["outputFrames"] != gui["output_frames"]:
            continue
        assert end["callbacks"] == gui["callbacks"] > 0
        assert end["peak"] == gui["peak"] == 0.0625
        assert int(end["checksum"]) == gui["checksum"]
        assert end["missingFrames"] == end["underruns"] == gui["missing_frames"] == gui["underruns"] == 0
        return metrics(end)
    raise AssertionError("Could not stop on the same device frame")


def multi(c, item):
    sessions = [play(c, item), play(c, item, 2.5)]
    def statuses():
        rows = c.call("playback.list")["sessions"]
        assert sorted(s["session"] for s in rows) == sorted(sessions)
        return sorted(rows, key=lambda row: row["session"])

    time.sleep(0.15)
    before = statuses()
    start = time.monotonic()
    time.sleep(5.1)  # Intentionally no clients issuing requests.
    elapsed = time.monotonic() - start
    after = statuses()
    for a, b in zip(before, after):
        duration = (b["outputFrames"] - a["outputFrames"]) / b["rate"]
        assert b["silent"] and b["viewers"] == 0 and b["peak"] == 0.0625
        assert duration >= 5 and abs(duration - elapsed) < 0.1
        assert abs(b["t"] - a["t"] - duration) < 1e-8
    assert abs(abs(after[1]["t"] - after[0]["t"]) - 2.5) < 0.1
    ref = samples(c, item, 48000, 7, 512)
    note_revision = patch(c, item, "/note", "只修改备注")
    time.sleep(0.25)
    ignored = statuses()
    assert samples(c, item, 48000, 7, 512) == ref
    for status in ignored:
        assert status["observedRevision"] == note_revision
        assert status["switches"] == 0 and status["skippedUpdates"] == 1
        assert status["firstUpdateFrame"] is None
    level_revision = patch(c, item, "/tracks/0/level", 0.125)
    time.sleep(0.25)
    edited = statuses()
    new = samples(c, item, 48000, 7, 512)
    for (a, b), (x, y) in zip(struct.iter_unpack("<ff", ref), struct.iter_unpack("<ff", new)):
        assert (x, y) == (2 * a, b)
    for status in edited:
        assert status["revision"] == status["observedRevision"] == level_revision
        assert status["switches"] == status["skippedUpdates"] == 1
        assert status["firstUpdateFrame"] is not None and status["peak"] == 0.125
    end = [c.call("playback.stop", session=s) for s in sessions]
    assert all(e["missingFrames"] == e["underruns"] == 0 for e in end)
    assert c.call("playback.list")["sessions"] == []
    checkpoints = dict(before=before, after=after, note=ignored, level=edited, stop=end)
    return {"idle_seconds": elapsed, **{k: [metrics(s) for s in v] for k, v in checkpoints.items()}}


def verify(release, work, proof):
    sdk = release / "SDK"
    app = release / "Cutrans 0.49.app/Contents/MacOS"
    os.environ.update(CUTRANS_HOME=str(work / "home"), TMPDIR=str(work),
                      CUTRANS_RUNTIME=str(release / "Runtime/libcutrans-llvm.dylib"))
    sys.path.insert(0, str(sdk))
    from client import install_services, Client, ToolError
    lib = sdk / "audio/ct.multitrack"
    packages = {"ct.multitrack": (lib, []), PACKAGE: (Path(__file__).resolve().parent, ["--lib", lib])}
    for name, (source, args) in packages.items():
        pack = [sys.executable, "-B", sdk / "pack.py", source]
        subprocess.run([*pack, "--check", *args], cwd=work, check=True)
        subprocess.run([*pack, work / f"{name}.cti", *args], cwd=work, check=True)
    report = {"release": release.name, "plugin": PACKAGE}
    install_services(app / 'cutrans-headless', os.environ['CUTRANS_HOME'], sdk.parent / "Plugins")
    with Client(app / "cutrans-headless", mode="isolated") as c:
        for name in packages:
            c.call("install", path=str(work / f"{name}.cti"))
        c.call("env.create", environment=ENVIRONMENT)
        space = c.call("open", environment=ENVIRONMENT)["space"]
        item = dict(space=space, id=c.call("create", space=space, plugin=PACKAGE)["id"])
        report["tracks"] = verify_tracks(c, item, ToolError)
        try:
            chosen = c.call("playback.start", **item, silent=True)
        except ToolError as exc:
            report["implicit_player"] = exc.payload["err"]
        else:
            report["implicit_player"] = chosen["player"]
            c.call("playback.stop", session=chosen["session"])
        muted_revision = patch(c, item, "/mute", True)
        assert samples(c, item, 48000, 0, 512) == bytes(512 * 8)
        assert not c.call("env.flush", space=space)["pending"]
    script = (f"id:composition/{item['id']};click:总静音;click:左声道;"
              "click:播放;wait:48;click:暂停")
    result = subprocess.run([app / "cutrans", "--studio", "--environment", ENVIRONMENT, "--silent",
                             f"--nanoui-snapshot={proof}/form.png", f"--nanoui-script={script}"],
                            cwd=work, stdout=subprocess.PIPE, text=True, check=True, timeout=30)
    gui = json.loads(result.stdout)
    assert gui["revision"] == muted_revision + 1 and gui["id"] == item["id"]
    audio = gui["audio"]
    # Keep the uint64 checksum exact in readers that parse JSON numbers as doubles.
    report["gui"] = dict(revision=gui["revision"], outputFrames=audio["output_frames"],
                         callbacks=audio["callbacks"], peak=audio["peak"], checksum=str(audio["checksum"]),
                         missingFrames=audio["missing_frames"], underruns=audio["underruns"])
    with Client(app / "cutrans-headless", mode="isolated") as c:
        item["space"] = c.call("open", environment=ENVIRONMENT)["space"]
        state = c.call("read", **item)
        assert state["revision"] == gui["revision"] and state["value"]["mute"] is False
        report["mcp"] = compare_stop(c, item, gui["audio"])
        report["sessions"] = multi(c, item)
        assert not c.call("env.flush", space=item["space"])["pending"]
    (proof / "verification.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    print("Passed", release.name, "NanoUI / MCP", gui["audio"]["output_frames"], "frames",
          "checksum", gui["audio"]["checksum"], "report", proof / "verification.json")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        verify(Path(sys.argv[1]).resolve(), Path(tmp), Path(os.environ["CUTRANS_PROOF_DIR"]))
