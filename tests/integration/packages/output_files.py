"""Compare file jobs with asset proposals using the standalone SDK.

Run under dev_task.py. Add --large for a real 4+ GiB MOV followed by a 4+ GiB
RF64 WAV. Only one large file exists at a time. ffprobe checks both containers.
"""
import argparse
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tests/system"))
from sdk_fixture import sdk_libraries

PYTHON = [sys.executable, "-B"]
ACTIONS = {"ct.edit": ("export", "movie"), "ct.mixer": ("stems", "stems"),
           "ct.space": ("exportGLB", "glb"), "ct.subtitle": ("exportSRT", "srt"),
           "ct.score.sheet": ("exportMidi", "midi")}


def probe(path):
    details = subprocess.check_output(["ffprobe", "-v", "error", "-of", "json", "-show_entries",
                                       "stream=codec_name,duration_ts,nb_frames,channels", path])
    return json.loads(details)["streams"]


def check_movie(path, frames, samples, large):
    with path.open("rb") as movie:
        movie.seek(20)
        assert movie.read(8) == (b"\0\0\0\1mdat" if large else b"\0\0\0\x08wide")
        if large:
            size, = struct.unpack(">Q", movie.read(8))
            assert size > 2**32
            movie.seek(20 + size)
        else:
            size, kind = struct.unpack(">I4s", movie.read(8))
            assert kind == b"mdat"
            movie.seek(28 + size)
        moov = movie.read()
        assert moov[4:8] == b"moov"
        assert moov.count(b"co64" if large else b"stco") == 2
    video, audio = probe(path)
    assert video["codec_name"] == "mjpeg" and int(video["nb_frames"]) == frames
    assert audio["codec_name"] == "pcm_s16le" and audio["channels"] == 2
    assert audio["duration_ts"] == video["duration_ts"] == samples
    if large:
        # Only the last frame is red. The last 4096 stereo samples are also
        # unique, so a wrapped offset cannot pass by decoding earlier silence.
        for kind, fmt, count in (("v", "rgb24", 16 * 16 * 3), ("a", "s16le", 48000 * 4)):
            media = ["-pix_fmt", fmt, "-f", "rawvideo"] if kind == "v" else ["-f", fmt]
            payload = subprocess.check_output(["ffmpeg", "-v", "error", "-ss", str(frames - 1), "-i", path,
                                               "-map", f"0:{kind}:0", *media, "pipe:1"])
            assert len(payload) == count
            if kind == "v":
                assert min(payload[::3]) > 240 and max(payload[1::3] + payload[2::3]) < 15
            else:
                assert payload == bytes(4 * (48000 - 4096)) + struct.pack("<hh", 8192, -16384) * 4096


def check_wave(path, channels, frames):
    data_size = frames * channels * 4
    with path.open("rb") as audio:
        if data_size > 2**32:
            assert audio.read(20) == b"RF64\xff\xff\xff\xffWAVEds64\x1c\0\0\0"
            assert struct.unpack("<QQQI", audio.read(28)) == (data_size + 84, data_size, frames, 0)
            stream, = probe(path)
            assert stream["codec_name"] == "pcm_f32le" and stream["duration_ts"] == frames
        else:
            assert struct.unpack("<4sI4s", audio.read(12)) == (b"RIFF", data_size + 48, b"WAVE")
        assert struct.unpack("<4sIHH", audio.read(12)) == (b"fmt ", 16, 3, channels)
        audio.seek(24, 1)
        assert struct.unpack("<4sI", audio.read(8)) == (b"data", min(data_size, 2**32 - 1))
        start = audio.tell()
        assert path.stat().st_size == start + data_size
        expected = [0.] * channels
        channel = 0 if path.name.startswith("01") else 1
        expected[channel] = (.25, -.5)[channel]
        for frame in (0, 16383, 16384, frames - 1):
            audio.seek(start + frame * channels * 4)
            assert audio.read(channels * 4) == struct.pack(f"<{channels}f", *expected)


def verify(work, large):
    modules = {p.name: p for p in (work / "src").iterdir()}
    pcm = work / "source.f32"
    pcm.write_bytes(struct.pack("<ff", .25, -.5) * 16384)
    source = json.dumps(dict(channels=2, latency=0, pcm={"$file": str(pcm)}))
    report = {}

    def pair(name, values, args, validate, *, resets=0, big=False):
        action, field = ACTIONS[name]
        cmd = [modules[name], *sdk_libraries(modules, name), "--action", action,
               "--args", json.dumps(args), "--values", json.dumps(values)]
        if name == "ct.mixer":
            cmd.extend(["--format", "1=ct.audio", "--read", "1=" + source])
        if big and name == "ct.edit":
            last, pulse = work / "red.rgba", work / "pulse.f32"
            last.write_bytes(bytes((255, 0, 0, 255)) * 16 * 16)
            pulse.write_bytes(struct.pack("<ff", .25, -.5) * 4096)
            cmd.extend(["--format", "1=ct.image", "--read", "1=" + json.dumps({"$file": str(last)}),
                        "--format", "2=ct.audio", "--read", "2=" + json.dumps(
                            dict(channels=2, latency=0, pcm={"$file": str(pulse)}))])

        def run(folder, *mode):
            # Act as mock.py's parent process so the instrumented child uses a
            # fresh directory and the files remain available for decoding.
            return subprocess.run([*PYTHON, work / "SDK/mock.py", "--_trial", folder, *cmd, *mode],
                                  cwd=work, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

        with tempfile.TemporaryDirectory(dir=work) as tmp:
            exported = run(tmp, "--output")
            assert exported.returncode == 0, (name, exported.returncode, exported.stderr)
            result = json.loads(exported.stdout)
            assert not result.get("stored") and result["result"][field] in (0, [])
            assert result.get("outputResets", 0) == resets
            memory = result["memory"]
            assert memory["current"]["bytes"] == 0 and memory["allocations"] == memory["releases"]
            if big:
                assert memory["peak"]["bytes"] < 32 * 1024**2
            files = result["files"]
            for entry in files:
                path = Path(tmp) / "output" / entry["name"]
                assert entry["bytes"] == path.stat().st_size
                if big:
                    assert entry["bytes"] > 2**32
                validate(path)
        with tempfile.TemporaryDirectory(dir=work) as tmp:
            proposal = run(tmp)
            if big:
                assert proposal.returncode and "MiB" in proposal.stderr.decode(), proposal.stderr
            else:
                assert proposal.returncode == 0, proposal.stderr
                reply = json.loads(proposal.stdout)
                assert not reply.get("files") and reply["result"][field]
                assert [(a["bytes"], a["sha256"]) for a in reply["stored"]] == [
                    (e["bytes"], e["sha256"]) for e in files]
        label = name + ("-large" if big else "")
        report[label] = dict(files=files, outputResets=resets, peakManagedBytes=memory["peak"]["managedBytes"],
                             asset="size limit" if big else "identical")
        print(label, report[label], flush=True)

    def srt(path):
        assert path.read_bytes() == "1\r\n00:00:00,125 --> 00:00:01,000\r\n第一行\r\n第二行\r\n\r\n".encode()

    def midi(path):
        data = path.read_bytes()
        assert struct.unpack(">4sIHHH", data[:14]) == (b"MThd", 6, 1, 2, 960)
        cursor = 14
        for _ in range(2):
            tag, size = struct.unpack_from(">4sI", data, cursor)
            assert tag == b"MTrk"
            cursor += 8 + size
            assert data[cursor - 4:cursor] == b"\0\xff/\0"
        assert cursor == len(data)

    def glb(path):
        data = path.read_bytes()
        tag, version, length, directory, kind = struct.unpack("<4sIII4s", data[:20])
        assert (tag, version, length, kind) == (b"glTF", 2, len(data), b"JSON")
        scene = json.loads(data[20:20 + directory])
        assert len(scene["meshes"]) == 2 and length > 65536
        binary = scene["buffers"][0]["byteLength"]
        assert struct.unpack_from("<I4s", data, 20 + directory) == (binary, b"BIN\0")
        assert binary + 28 + directory == length

    pair("ct.subtitle", dict(cues=[dict(start=.125, end=1, text="第一行\n第二行")]), {}, srt)
    pair("ct.score.sheet", dict(notes=[dict(beat=.25, duration=.5, pitch=60)]), {}, midi)
    pair("ct.space", dict(meshes=[dict(shape="box"), dict(shape="torus")]), {}, glb)
    pair("ct.edit", dict(duration=.35), dict(width=64, height=32, fps=29, title="试片.mov"),
         lambda path: check_movie(path, 11, 16800, False), resets=11)
    tracks = [dict(name="共用/轨:道", source=1, input=i, out=i) for i in (1, 2)]
    # At four channels, a block contains exactly 65,536 floats per track.
    pair("ct.mixer", dict(channels=4, tracks=tracks), dict(rate=32768, duration=1),
         lambda path: check_wave(path, 4, 32768), resets=2)
    assert [item["name"] for item in report["ct.mixer"]["files"]] == ["01 · 共用_轨_道.wav", "02 · 共用_轨_道.wav"]
    if large:
        final = [dict(clips=[dict(source=1, start=22499, duration=1)]),
                 dict(clips=[dict(source=2, start=22500 - 4096 / 48000, duration=4096 / 48000)])]
        pair("ct.edit", dict(duration=22500, tracks=final), dict(width=16, height=16, fps=1),
             lambda path: check_movie(path, 22500, 22500 * 48000, True), resets=22500, big=True)
        pair("ct.mixer", dict(channels=128, tracks=tracks[:1]), dict(rate=32768, duration=256.5),
             lambda path: check_wave(path, 128, 513 * 16384), resets=513, big=True)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk", type=Path, default=ROOT / "sdk")
    parser.add_argument("--large", action="store_true")
    options = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as folder:
        author = Path(folder) / "author"
        subprocess.run([*PYTHON, ROOT / "tools/plugins/plugin.py", "export", *ACTIONS, "--sdk", options.sdk,
                        "--out", author], check=True)
        results = verify(author, options.large)
    (Path(os.environ["CUTRANS_PROOF_DIR"]) / "output-sdk.json").write_text(
        json.dumps(results, indent=2, ensure_ascii=False) + "\n")
