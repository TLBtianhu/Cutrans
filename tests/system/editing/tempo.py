"""Exercise tempo boundaries via the public SDK and signed MCP executable."""
import argparse
import base64
from hashlib import sha256
import io
import json
import math
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import time
import wave
import zipfile


PACKAGES = ("ct.timeline", "ct.media", "ct.multitrack", "ct.score.sheet", "ct.score.voice",
            "ct.score", "ct.score.tracks", "ct.listen", "ct.singing.voice", "ct.singing",
            "ct.score.sheet.editor", "ct.singing.editor")


def bank(path):
    """One steady test signal, sufficient to check onset and phase across a seek."""
    data = io.BytesIO()
    with wave.open(data, "wb") as w:
        w.setparams((1, 2, 24000, 0, "NONE", ""))
        w.writeframes(b"".join(struct.pack("<h", round(8000 * math.sin(math.tau * i / 96)))
                               for i in range(24000)))
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("tone.wav", data.getvalue())
        z.writestr("oto.ini", "tone.wav=あ,50,130,-900,80,25\r\n".encode("cp932"))


def register_bank(call, song, path):
    bank(path)
    asset = call("asset.import", path=str(path))["id"]
    job = call("job.start", id=song, name="importBank", args=dict(file=asset))["job"]
    until = time.monotonic() + 45
    while (s := call("job.status", job=job))["status"] in ("queued", "running"):
        assert time.monotonic() < until, s
        time.sleep(.02)
    assert s["status"] == "ready", s
    call("job.commit", job=job)


def boundary(call, proof):
    # Multiplying before dividing would put the change one float later.
    sheet = call("create", plugin="ct.score.sheet", values=dict(bpm=117,
        tempos=[dict(beat=1.5, bpm=60)],
        notes=[dict(beat=1.5, duration=1, pitch=60)]))["id"]
    values = call("observe", id=sheet)["value"]
    on = values["notes"][0]["on"]
    off = values["notes"][0]["off"]
    assert abs(on - 10 / 13) < 1e-15 and abs(off - 23 / 13) < 1e-15
    editor = "ct.score.sheet.editor/main"
    call("view", id=sheet, editor=editor, settings=dict(range=dict(first=20/39, span=10/39 + 3.5), lowPitch=54, rows=12))
    revision = call("state")["revision"]

    def sample(t, label):
        r = call("observe", id=sheet, editor=editor, request=dict(t=t, width=442, height=264))
        png = base64.b64decode(r["image"], validate=True)
        if proof:
            (proof / f"tempo-{label}.png").write_bytes(png)
        rgb = subprocess.check_output(["ffmpeg", "-nostdin", "-v", "error", "-i", "pipe:0",
            "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"], input=png)
        # The key area is 42 pixels, then 100 pixels/beat. Pitch 60 is row 5.
        i = (442 * 134 + 160) * 3
        bpm = b"".join(rgb[y*1326:y*1326 + 120] for y in range(24))
        return rgb[i:i+3].hex(), sha256(bpm).hexdigest()

    before, edge, after, end = [sample(t, name) for t, name in (
        (on - 1/48000, "before"), (on, "on"), (on + 1/48000, "after"), (off, "off"))]
    assert call("state")["revision"] == revision

    # Grab the centre, then move the pointer by .25 beat. It should not
    # jump to the note's start or end when dragging from a scrolled view.
    gestures = {}
    note, = call("read", id=sheet)["value"]["notes"]
    for tool, expected in (("move", dict(note, beat=1.75)), ("resize", dict(note, duration=1.25))):
        call("view", id=sheet, editor=editor, settings=dict(
            range=dict(first=20/39, span=10/39 + 3.5), lowPitch=54, rows=12, tool=tool))
        shot = call("observe", id=sheet, editor=editor, request=dict(t=on, width=442, height=264))
        for phase, x in (("down", 142), ("drag", 167), ("up", 167)):
            call("pointer", observation=shot["observation"], phase=phase, x=x, y=134)
        result, = call("read", id=sheet)["value"]["notes"]
        assert result == expected, (tool, result)
        gestures[tool] = dict(beat=result["beat"], duration=result["duration"])
        call("undo")
        assert call("read", id=sheet)["value"]["notes"] == [note]
    return dict(on=on, off=off, colors=[v[0] for v in (before, edge, after, end)],
                bpmChangedAtOn=before[1] != edge[1] == after[1] == end[1], gestures=gestures)


def pcm(call, item, first, count, rate, channels, *, tracks=None):
    request = dict(t=first / rate, rate=rate, frames=count)
    if tracks is not None:
        request["trackKeys"] = tracks
    reply = call("observe", id=item, request=request, **({"player": "ct.score.tracks"} if tracks is not None else {}))
    assert reply["channels"] == channels and reply["latency"] == 0
    raw = base64.b64decode(reply["audio"], validate=True)
    start = raw.index(b"data") + 8
    data = raw[start:]
    assert len(data) == channels * count * 4 and all(math.isfinite(s) for s, in struct.iter_unpack("<f", data))
    return data


def bend(call, song, original, proof):
    # Beat 2.375 is at 1.375 s, halfway through [.5, 2.25).
    # The view starts at beat 1 and has 160 pixels per beat.
    editor = "ct.singing.editor/main"
    settings = dict(note=original["notes"][0]["$id"], tool="bend",
                    range=dict(first=.5, span=2), lowPitch=54, rows=12)
    call("view", id=song, editor=editor, settings=settings)
    point = 40 + 160 * (2.375 - 1)
    y = 42 + 20 * (54 + 12 - 61 - .5)
    req = dict(width=680, height=282, t=1.375)
    base = pcm(call, song, 66000, 1024, 48000, 1)
    shot = call("observe", id=song, editor=editor, request=req)
    for phase in ("down", "up"):
        call("pointer", observation=shot["observation"], phase=phase, x=point, y=y)
    saved, = call("read", id=song)["value"]["notes"][0]["bend"]
    assert (saved["at"], saved["cents"]) == (.5, 100), saved
    assert pcm(call, song, 66000, 1024, 48000, 1) != base
    shot = call("observe", id=song, editor=editor, request=req)
    (proof / "tempo-bend.png").write_bytes(base64.b64decode(shot["image"], validate=True))
    # Cross the first tempo change when dragging backwards. At beat 1.875
    # the local time is .9375 s, exactly a quarter of the way into this note.
    for phase, dx in (("down", 0), ("drag", -80), ("up", -80)):
        call("pointer", observation=shot["observation"], phase=phase, x=point + dx, y=y)
    moved, = call("read", id=song)["value"]["notes"][0]["bend"]
    assert moved == dict(saved, at=.25), moved
    call("undo")
    assert call("read", id=song)["value"]["notes"][0]["bend"] == [saved]
    call("undo")
    assert call("read", id=song)["value"] == original
    assert pcm(call, song, 66000, 1024, 48000, 1) == base
    return dict(at=saved["at"], moved=moved["at"], restored=True)


def check(release, work, dist, proof):
    sys.path.insert(0, str(release / "SDK"))
    from client import Client, ToolError, install_services
    host = release / "Cutrans 0.46.app/Contents/MacOS/cutrans-headless"
    home = work / "home"
    env = dict(os.environ, HOME=str(work), TMPDIR=str(work) + "/", CFFIXED_USER_HOME=str(work),
               CUTRANS_HOME=str(home))
    env.pop("CUTRANS_RUNTIME", None)
    install_services(host, home, release / "Plugins", env=env, services=["mcp", "encode.wav", "encode.png"])
    report = dict(host=sha256(host.read_bytes()).hexdigest(), packages={}, rates={})

    def connect():
        client = Client(host, mode="isolated")
        client.env = env
        return client

    def call(op, **args):
        return c.call(op, space=space, **args)

    def create(name, **values):
        return call("create", plugin=name, values=values)["id"]

    with connect() as c:
        for name in PACKAGES:
            file = release / "Plugins" / (name + ".cti")
            if dist:
                file, = (dist / name).glob("*/" + file.name)
            report["packages"][name] = sha256(file.read_bytes()).hexdigest()
            c.call("install", path=str(file))
        c.call("env.create", environment="tempo")
        space = c.call("open", environment="tempo")["space"]
        edge = report["boundary"] = boundary(call, proof)
        before, on, after, end = edge["colors"]
        assert before == end and before != on == after and edge["bpmChangedAtOn"], edge

        # One held tone spanning two changes. The first beat is silent.
        sheet = create("ct.score.sheet", bpm=120, tempos=[dict(beat=2, bpm=60), dict(beat=3, bpm=240)],
                       notes=[dict(beat=1, duration=3, pitch=60)])
        note, = call("observe", id=sheet)["value"]["notes"]
        assert (note["on"], note["off"]) == (.5, 2.25)
        piano = create("ct.score", source=sheet, release=.125)
        tracks = create("ct.score.tracks", tracks=[
            {"$id": key, "source": sheet, "release": .125, "channel": channel}
            for key, channel in (("a", 1), ("b", 2))])
        song = create("ct.singing")
        call("action", id=song, name="fromScore", args=dict(source=sheet))
        register_bank(call, song, work / "bank.zip")
        original = call("read", id=song)["value"]
        assert original["bpm"] == 120 and [t["bpm"] for t in original["tempos"]] == [60, 240]
        assert original["notes"][0]["beat"] == 1
        report["bend"] = bend(call, song, original, proof)
        for bad in (dict(bpm=401), dict(bpm=120, tempos=[dict(beat=2, bpm=19)])):
            source = create("ct.score.sheet", **bad, notes=[dict(beat=2)])
            revision = call("state")["revision"]
            try:
                call("action", id=song, name="fromScore", args=dict(source=source))
            except ToolError as error:
                assert "BPM" in str(error), error
            else:
                raise AssertionError("Unsupported tempo was silently accepted")
            assert call("read", id=song)["value"] == original and call("state")["revision"] == revision

        revision = call("state")["revision"]
        for key in ("a", "b"):
            path = f"/tracks/@{key}/source"
            member = dict(collection="tracks", key=key)
            for t in (-.25, 0., 1., 2., 2.25):
                hit = call("locate", id=tracks, path=path, request=dict(position=dict(t=t), member=member))
                assert hit["source"] == sheet and hit["positions"] == [dict(position=dict(t=t))]
                back = call("locate", id=tracks, path=path, request=dict(position=dict(t=t), reverse=True))
                assert back["positions"] == [dict(position=dict(t=t), member=member)]
                assert call("locate", id=piano, path="/source", request=dict(position=dict(t=t)))["positions"] == [dict(position=dict(t=t))]

        for rate in (44100, 48000, 96000):
            first, last = -129, math.ceil(2.375 * rate) + 19
            result = report["rates"][rate] = {}
            # Revisit the same range out of order at the onset, page boundaries,
            # tempo changes, note-off and release tail. Include one-frame windows.
            for name, item, channels in (("piano", piano, 2), ("voice", song, 1)):
                frame = channels * 4
                whole = pcm(call, item, first, last - first, rate, channels)
                audible = rate//2 if item == piano else math.floor(.42 * rate) - 1
                stop = math.ceil((2.375 if item == piano else 2.25) * rate)
                assert not any(whole[:(audible-first)*frame])
                assert any(whole[(audible-first)*frame:(audible-first+rate//50)*frame]), name
                assert any(whole[(stop-first-256)*frame:(stop-first)*frame]), name
                assert not any(whole[(stop-first)*frame:]), name
                # Half frames round away from zero, independent of the partition.
                # Pick a half frame that survives conversion to seconds and back.
                for half, rounded in ((-.5, -1), (rate + 2.5, rate + 3)):
                    assert half / rate * rate == half
                    count = rate//2 + 512 if half < 0 else 257
                    part = pcm(call, item, half, count, rate, channels)
                    i = (rounded-first)*frame
                    assert part == whole[i:i+count*frame], (rate, name, half)
                cuts = [first, 0, audible, audible+1, rate//2+113, rate-1, rate, rate+1,
                        rate + 1024, 2*rate-1, 2*rate + 75, 9*rate//4, last]
                for lo, hi in reversed(list(zip(cuts, cuts[1:]))):
                    part = pcm(call, item, lo, hi-lo, rate, channels)
                    assert part == whole[(lo-first)*frame:(hi-first)*frame], (rate, name, lo, hi)
                result[name] = dict(sha256=sha256(whole).hexdigest(), frames=last-first, blocks=len(cuts)-1)
                if item == piano:
                    assert pcm(call, tracks, first, last-first, rate, 2, tracks=[]) == whole
                    # Both tracks use this sheet. Only one selects the note's channel.
                    offset = (rate-117-first) * frame
                    excerpt = whole[offset:offset + 251*frame]
                    assert any(excerpt)
                    assert pcm(call, tracks, rate-117, 251, rate, 2, tracks=["a"]) == excerpt
                    assert not any(pcm(call, tracks, rate-117, 251, rate, 2, tracks=["b"]))
        assert call("state")["revision"] == revision
        assert call("env.flush")["savedRevision"] == revision
    with connect() as c:
        space = c.call("open", environment="tempo")["space"]
        assert call("read", id=song)["value"] == original
        for name, item, channels in (("piano", piano, 2), ("voice", song, 1)):
            sample = report["rates"][48000][name]
            data = pcm(call, item, -129, sample["frames"], 48000, channels)
            assert sha256(data).hexdigest() == sample["sha256"]
        report["reopenedRevision"] = call("state")["revision"]
        assert report["reopenedRevision"] == revision
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("release", type=Path)
    parser.add_argument("--dist", type=Path, help=f"Use all {len(PACKAGES)} packages from an isolated author build")
    args = parser.parse_args()
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        result = check(args.release.resolve(), Path(tmp), args.dist.resolve() if args.dist else None, proof)
    (proof / "tempo92.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print("谱面、演奏和歌声的变速点、分块与重开验证通过", result["boundary"])


if __name__ == "__main__":
    main()
