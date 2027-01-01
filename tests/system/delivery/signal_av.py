"""Verify selective AV reads with an isolated SDK, then run the same packages on the host."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import wave
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services
from sdk_fixture import copy_sdk, sdk_libraries

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools"))
from plugins.factory import compiler_environment
from plugins.plugin import package_inputs

RATE = 48000
PYTHON = [sys.executable, "-B"]


def digest(data):
    return hashlib.sha256(data).hexdigest()


def build(work, sdk, plugins):
    # Only the compiler processes need llvm-link for platform adapters.
    env = compiler_environment()
    sources = {"ct.timeline": sdk / "deps/ct.timeline", "ct.media": sdk / "deps/ct.media", "ct.curve": sdk / "deps/ct.curve"}
    for name in ("ct.decode", "ct.decode.image", "ct.decode.audio", "ct.decode.video", "ct.edit", "ct.edit.editor", "ct.process"):
        src = ROOT / "plugins/src" / name
        assert json.loads((src / "plugin.json").read_bytes())["name"] == name
        for relative in package_inputs(ROOT / "plugins", src):
            dest = work / relative
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / "plugins" / relative, dest)
        sources[name] = work / "src" / name
    packages = {}
    for name, src in sources.items():
        archive = work / (name + ".cti")
        libs = sdk_libraries(sources, name)
        subprocess.run([*PYTHON, sdk / "pack.py", src, archive, *libs], cwd=work, check=True,
                       env=env, stdout=subprocess.DEVNULL)
        if plugins:
            shipped = plugins / archive.name
            assert archive.read_bytes() == shipped.read_bytes(), f"independent build differs from {shipped}"
            archive = shipped
        packages[name] = archive
    return packages


def mock_reads(work, sdk):
    # Fixed upstream fixtures expose the precise requests made by every plugin.
    env = compiler_environment()
    image = work / "pixels"
    image.write_bytes(b"\x18\x86\xaa\xff" * 32 * 16)
    samples = work / "samples"
    samples.write_bytes(struct.pack("<ff", .5, -.25) * 4096)
    av = dict(image={"$file": str(image)}, audio=dict(pcm={"$file": str(samples)}, channels=2, latency=93))

    def run(name, signal, values, frames=4096):
        req = dict(t=.01, width=32, height=16, frames=frames, rate=RATE, signal=signal)
        fixture = av if signal == "both" else {signal: av[signal]}
        out = json.loads(subprocess.check_output([
            *PYTHON, sdk / "mock.py", work / "src" / name, "--lib", sdk / "deps/ct.media", "--lib", sdk / "deps/ct.curve",
            "--format", "1=ct.av", "--read", "1=" + json.dumps(fixture),
            "--values", json.dumps(values), "--request", json.dumps(req)], cwd=work, env=env))
        assert set(out["result"]) == set(fixture)
        if "audio" in fixture:
            assert out["result"]["audio"]["latency"] == 93
        return [row["request"]["signal"] for row in out["reads"]]

    reads = {}
    timeline = json.loads(subprocess.check_output([
        *PYTHON, sdk / "mock.py", work / "src/ct.edit.editor", "--lib", work / "src/ct.edit",
        "--lib", sdk / "deps/ct.media", "--lib", sdk / "deps/ct.curve", "--lib", sdk / "deps/ct.timeline",
        "--draw", "--editor", "ct.edit.editor/timeline", "--format", "1=ct.av",
        "--values", json.dumps(dict(tracks=[dict(clips=[dict(source=1)])]))], cwd=work, env=env))
    assert "reads" not in timeline and "preview" not in timeline
    assert timeline["result"]["bytes"] == 640 * 360 * 4
    reads["timeline"] = []
    for signal in ("audio", "image", "both"):
        # The second block of an AV pull and the two reference pictures for
        # interpolation must not trigger work for the unneeded component.
        clips = [dict(source=1)]
        params = dict(source=1)
        if signal == "audio":
            # No fixture is supplied for the mask: reading it would fail.
            params["mask"] = 2
            clips.append(dict(source=1, gain=0))
        if signal == "image":
            clips.append(dict(source=1, opacity=0))
        tracks = dict(tracks=[dict(clips=clips)])
        edit = run("ct.edit", signal, tracks, frames=8192)
        process = run("ct.process", signal, params)
        assert edit == ([signal] if signal == "image" else [signal, "audio"]), edit
        assert process == ([signal] if signal == "audio" else [signal, "image", "image"]), process
        reads[signal] = dict(edit=edit, process=process)
    return reads


def assets(work):
    def chunk(name, body):
        return struct.pack(">I", len(body)) + name + body + struct.pack(">I", zlib.crc32(name + body))

    still = work / "still.png"
    still.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">2I5B", 2, 1, 8, 6, 0, 0, 0))
                      + chunk(b"IDAT", zlib.compress(b"\0\xaa\x80\x23\xff\x10\x22\x82\xff"))
                      + chunk(b"IEND", b""))
    sound = work / "test.wav"
    with wave.open(str(sound), "wb") as wav:
        wav.setparams((2, 2, RATE, 0, "NONE", ""))
        # Distinct nonperiodic test samples make a one-frame/channel slip visible.
        wav.writeframes(b"".join(struct.pack("<hh", (n * 137 % 4093) - 2046, 1535 - n * 37 % 3071)
                                 for n in range(RATE // 2)))
    return still, sound


def pcm(reply):
    data = base64.b64decode(reply["audio"], validate=True)
    assert data[:4] == b"RIFF" and data[8:12] == b"WAVE"
    at = 12
    while at + 8 <= len(data):
        chunk, size = struct.unpack_from("<4sI", data, at)
        at += 8
        if chunk == b"data":
            assert size == reply["channels"] * reply["request"]["frames"] * 4
            return data[at:at+size]
        at += size + size % 2
    raise AssertionError("missing float samples")


def variable_movie(path):
    """Retimestamp the test export without re-encoding any image or audio."""
    mov = bytearray(path.read_bytes())

    def atom(parent, name):
        start, end = parent
        while start + 8 <= end:
            size, kind = struct.unpack_from(">I4s", mov, start)
            assert 8 <= size <= end-start
            if kind == name:
                return start+8, start+size
            start += size
        raise AssertionError(name)

    # The factory export has a trailing moov, video first. Only its timing
    # changes. The data offsets and total movie duration remain unchanged.
    moov = atom((0, len(mov)), b"moov")
    trak = atom(moov, b"trak")
    box = trak
    for tag in (b"mdia", b"minf", b"stbl", b"stts"):
        box = atom(box, tag)
    assert struct.unpack_from(">6I", mov, box[0]) == (0, 2, 8, 2000, 1, 1280)
    struct.pack_into(">4I", mov, box[0]+8, 5, 1700, 4, 2195)
    # Leave an empty 25 ms edit before the first sample, trim the same
    # duration off the tail. Movie and video track both use 48000 ticks/s.
    edits = struct.pack(">I4sI4s8I", 48, b"edts", 40, b"elst", 0, 2,
                        1200, 0xffffffff, 65536, 16080, 0, 65536)
    for begin, end in (moov, trak):
        struct.pack_into(">I", mov, begin-8, end-begin+8+len(edits))
    after_header = atom(trak, b"tkhd")[1]
    mov[after_header:after_header] = edits
    path.write_bytes(mov)


def exercise(work, host, runtime, packages, ffmpeg=None):
    from client import Client, ToolError

    prepare_services(host, work / 'home', runtime=runtime)
    client = Client(host, mode="isolated", home=work / "home")
    client.env.update(CUTRANS_RUNTIME=str(runtime), HOME=str(work), TMPDIR=str(work) + "/")
    with client as c:
        for name, archive in packages.items():
            assert c.call("install", path=str(archive))["name"] == name
        c.call("env.create", environment="signal")
        space = c.call("open", environment="signal")["space"]

        def call(op, **kw):
            return c.call(op, space=space, **kw)

        def create(plugin, **values):
            return call("create", plugin=plugin, values=values)["id"]

        def read(target, signal=None, *, editor=None, **kwargs):
            req = dict(width=128, height=64, rate=RATE, frames=8237)
            if target != matte:
                req["t"] = 2190.4 / RATE
            req.update(kwargs)
            if signal is not None:
                req["signal"] = signal
            extra = dict(editor=editor) if editor else {}
            return call("observe", id=target, request=req, **extra)

        def compare(target, **kwargs):
            audio, image, full, default = (read(target, key, **kwargs) for key in ("audio", "image", "both", None))
            for result, key in zip((audio, image, full, default), ("audio", "image", "both", "both")):
                assert result["request"]["signal"] == key
                # A monitor hands raw audio to playback. Projection requests
                # keep the AV envelope even when only sound was requested.
                monitor = kwargs.get("editor") == "ct.edit.editor/main" and key == "audio"
                assert result["transport"] == ("audio" if monitor else "av") and result["format"] == "ct.av"
                if monitor:
                    assert not result.get("targets")
                assert ("image" in result) == (key != "audio")
                for k in ("audio", "channels", "latency"):
                    assert (k in result) == (key != "image"), (k, result.keys())
            assert image["image"] == full["image"] == default["image"]
            for k in ("audio", "channels", "latency"):
                assert audio[k] == full[k] == default[k]
            return full

        still, tone = (call("asset.import", path=str(file))["id"] for file in assets(work))
        picture = create("ct.decode", asset=still)
        sound = create("ct.decode", asset=tone)
        matte = create("ct.decode.image", asset=still)
        raw = create("ct.decode.audio", asset=tone)
        image = compare(picture)
        audio = compare(sound)
        assert not any(pcm(image)) and image["image"] != audio["image"]
        static = read(matte)
        assert "t" not in static["request"] and static["image"] == image["image"]
        assert any(pcm(audio)) and read(raw)["audio"] == audio["audio"]
        try:
            read(sound, "video")
        except ToolError as exc:
            invalid = exc.payload["err"]
        else:
            raise AssertionError("invalid signal accepted")

        # Export a short, real movie through the factory package. Its second half
        # has a different picture and the sound contains distinct stereo samples.
        base = create("ct.edit", duration=.36, tracks=[
            dict(clips=[dict(source=picture, duration=.1875, gain=0),
                        dict(source=picture, start=.1875, duration=.1875, gain=0, opacity=.3)]),
            dict(clips=[dict(source=sound, opacity=0)])])
        assert compare(base)["audio"] == audio["audio"]
        job = call("job.start", id=base, name="export", args=dict(width=64, height=32, fps=24))["job"]
        deadline = time.monotonic() + 20
        while True:
            status = call("job.status", job=job)
            if status["status"] == "ready":
                break
            assert status["status"] in ("queued", "running") and time.monotonic() < deadline, status
            time.sleep(.02)
        movie, = call("job.commit", job=job)["createdAssets"]
        rendered = create("ct.decode.video", asset=movie)
        # The first visibly changed frame is frame 5, fully on the new clip.
        first = read(rendered, t=4.5/24)["image"]
        second = read(rendered, t=5.5/24)["image"]
        assert first != second
        assert read(rendered, t=5/24)["image"] == second
        assert read(rendered, t=5/24-.1/RATE)["image"] == first
        path = work / "variable.mov"
        call("asset.export", id=movie, path=str(path))
        variable_movie(path)
        vfr = call("asset.import", path=str(path))["id"]
        transparent = read(rendered, t=1)["image"]
        assert transparent not in (first, second)
        for shift in (0, -.031, .013):
            probe = create("ct.decode.video", asset=vfr, offset=shift)
            cut = 1200 + 5*1700
            for tick, expected in ((cut, second), (cut-.1, first), (1200, first), (1199.9, transparent),
                                   (cut+.1, second), (17280, transparent), (17279.9, second)):
                frame = read(probe, t=tick/RATE-shift)
                assert frame["image"] == expected, (shift, tick)
        if ffmpeg:
            # An H.264 stream with the original movie's 12288 Hz clock. With
            # a fixed 600000000 Hz lookup, 31 of the 47 cuts returned frame n-1.
            path = work / "boundaries.mp4"
            raw = b"".join(bytes([20 if i % 2 else 200, 100, 80])*64*32 for i in range(48))
            subprocess.run([ffmpeg, "-v", "error", "-f", "rawvideo", "-s", "64x32", "-pix_fmt", "rgb24",
                            "-framerate", "24", "-i", "pipe:0", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                            "-video_track_timescale", "12288", path], input=raw, cwd=work, check=True)
            h264 = create("ct.decode.video", asset=call("asset.import", path=str(path))["id"])
            def picture_at(frame):
                return read(h264, t=frame/24, width=64, height=32)["image"]
            previous = picture_at(.5)
            for frame in range(1, 48):
                current = picture_at(frame+.5)
                assert current != previous and picture_at(frame) == current, frame
                previous = current
        video = create("ct.decode", asset=movie, offset=.25 / RATE)
        interpolated = create("ct.process", source=video, mask=matte)
        # Picture and PCM mapping deliberately round to different source frames.
        clip = dict(source=interpolated, start=3.85 / RATE, speed=1.25, **{"in": .25 / RATE})
        target = create("ct.edit", tracks=[dict(clips=[clip])])
        revision = call("state")["revision"]
        source = compare(video)
        assert source["image"] != read(video, "image", t=.3)["image"]
        assert compare(interpolated)["audio"] == source["audio"]
        result = compare(target)
        assert compare(target, editor="ct.edit.editor/main")["audio"] == result["audio"]
        # Delivery is a view of the image from the AV observation. Retaining
        # that view neither copies the PCM nor changes what the video renders.
        thumb = call("frame.get", frame=result["frame"], delivery=dict(maxWidth=32))
        assert thumb["frame"] != result["frame"] and (thumb["width"], thumb["height"]) == (32, 16)
        assert call("frame.release", frame=result["frame"])["released"]
        full = call("frame.get", frame=thumb["frame"])
        assert full["image"] == result["image"] and (full["width"], full["height"]) == (128, 64)
        assert full["sourceId"] == thumb["sourceId"] == result["sourceId"]
        for delivered in (thumb, full):
            assert not {"audio", "channels", "latency"}.intersection(delivered)
            assert call("frame.release", frame=delivered["frame"])["released"]
        samples = pcm(result)
        assert any(samples)
        # The picture is at 2733.4375 source frames, but the first output
        # sample interpolates between frames 2732 and 2733 at fraction .9375.
        reference = read(interpolated, "image", t=2733.4375 / RATE)
        assert reference["image"] == result["image"]
        neighbour = read(video, "audio", t=2732 / RATE, frames=2)
        left, right, left2, right2 = struct.unpack("<4f", pcm(neighbour))
        assert samples[:8] == struct.pack("<2f", left + .9375 * (left2-left), right + .9375 * (right2-right))
        for first, size in ((4096, 4141), (0, 4096), (2037, 517), (8200, 37)):
            segment = read(target, "audio", t=(2190+first) / RATE, frames=size)
            assert pcm(segment) == samples[first*8:(first+size)*8], (first, size)
        assert read(target, "image", frames=1)["image"] == result["image"]
        assert call("state")["revision"] == revision
        return dict(pcm=digest(samples), image=digest(base64.b64decode(result["image"])),
                    frames=len(samples)//8, invalidSignal=invalid, revision=revision,
                    retainedSource=full["sourceId"], frameReplay=dict(width=full["width"], thumbnail=thumb["width"], audio="audio" in full),
                    h264Cuts=47 if ffmpeg else None,
                    variableRate=dict(durations=[1700, 2195], emptyTicks=1200, rate=RATE, checks=21))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--host", type=Path, required=True)
    p.add_argument("--runtime", type=Path, required=True)
    p.add_argument("--sdk", type=Path, default=ROOT / "sdk")
    p.add_argument("--plugins", type=Path, help="also require byte-for-byte matches with these factory archives")
    p.add_argument("--ffmpeg", help="also test H.264 frame boundaries with this ffmpeg executable (libx264)")
    args = p.parse_args()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        work = Path(tmp).resolve()
        sdk = copy_sdk(args.sdk, work / "SDK")
        sys.path.insert(0, str(sdk))
        packages = build(work, sdk, args.plugins.resolve() if args.plugins else None)
        report = dict(packages={k: digest(v.read_bytes()) for k, v in packages.items()},
                      host=digest(args.host.read_bytes()), reads=mock_reads(work, sdk))
        report.update(exercise(work, args.host.resolve(), args.runtime.resolve(), packages, args.ffmpeg))
        assert report["host"] == digest(args.host.read_bytes()), "host replaced during test"
        text = json.dumps(report, indent=2)
        (Path(os.environ["CUTRANS_PROOF_DIR"]) / "signal-av.json").write_text(text + "\n")
        print(text)


if __name__ == "__main__":
    main()
