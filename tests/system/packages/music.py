#!/usr/bin/env python3
"""Import a small voicebank, sing a melody, then listen to it again.

The voicebank is made up here from harmonics and noise. It shows that names,
timing and pitch are right. It says nothing about how a real singer sounds."""
import argparse, base64, io, math, os, random, struct, tempfile, time, wave, zipfile
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import install_packages, prepare_services

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "sdk"))
from client import Client, ToolError

RATE = 48000
MELODY = [("か", 0, 1, 60), ("え", 1, 1, 62), ("る", 2, 1, 64), ("の", 3, 1, 65), ("う", 4, 1, 64), ("た", 5, 1, 62), ("が", 6, 1.5, 60)]


def recording(kana, vowel, pitch=220.0, seconds=1.1):
    """0.1 s of nothing, a consonant, then a steady vowel."""
    formants = {"a": (800, 1300), "i": (300, 2400), "u": (350, 1200), "e": (500, 1900), "o": (480, 900)}[vowel]
    noise = random.Random(kana)
    out, phase, hiss = [], 0.0, 0.0
    for i in range(int(44100 * seconds)):
        t = i / 44100
        phase += pitch / 44100
        level = max(0.0, min(1.0, (t - 0.17) / 0.03)) * min(1.0, (seconds - t) / 0.05)
        v = 0.0
        if level:
            for h in range(1, 18):
                f = h * pitch
                v += sum(1 / (1 + ((f - c) / 130) ** 2) for c in formants) / h ** 0.4 * math.sin(2 * math.pi * h * phase)
        if 0.1 < t < 0.17 and kana != vowel:
            hiss = noise.uniform(-1, 1) * 0.5
            v += hiss
        out.append(int(max(-1, min(1, v * 0.22 * (level or 1))) * 30000))
    data = io.BytesIO()
    with wave.open(data, "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(44100)
        w.writeframes(struct.pack(f"<{len(out)}h", *out))
    return data.getvalue()


def voicebank(path):
    names = dict(か="a", え="e", る="u", の="o", う="u", た="a", が="a", あ="a", お="o", い="i")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        rows = []
        for kana, vowel in names.items():
            z.writestr(old(f"声/{kana}.wav"), recording(kana, vowel))
            rows.append(f"{kana}.wav=,100,140,-950,80,30")
        rows += ["いない.wav=い2,0,0,0,0,0", "broken line"]
        z.writestr(old("声/oto.ini"), "\r\n".join(rows).encode("cp932"))
        z.writestr("声/readme.txt", b"synthetic")


class Old(zipfile.ZipInfo):
    """Voicebanks from Windows keep names in Shift JIS without saying so."""

    def _encodeFilenameFlags(self):
        return self.filename.encode("cp932"), self.flag_bits & ~0x800


def old(name):
    info = Old(name)
    info.compress_type = zipfile.ZIP_DEFLATED
    return info


def main():
    p = argparse.ArgumentParser()
    p.add_argument("host", type=Path)
    p.add_argument("runtime", type=Path)
    p.add_argument("plugins", type=Path)
    p.add_argument("--keep", type=Path, help="写出歌声 WAV 和画面数据，便于人工检查")
    o = p.parse_args()
    checks = 0

    def check(ok, what):
        nonlocal checks
        if not ok:
            raise AssertionError(what)
        checks += 1

    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"], prefix="cutrans-music-") as tmp:
        prepare_services(o.host.resolve(), Path(tmp) / 'home', runtime=o.runtime)
        c = Client(o.host.resolve(), home=Path(tmp) / "home", mode="isolated")
        c.env = dict(os.environ, CUTRANS_HOME=tmp + "/home", HOME=tmp, CFFIXED_USER_HOME=tmp, TMPDIR=tmp + "/", CUTRANS_RUNTIME=str(o.runtime.resolve()))
        voicebank(Path(tmp) / "voice.zip")
        with c:
            install_packages(c, o.plugins, "ct.singing.editor", "ct.analysis")
            space = c.call("blank")["space"]
            call = lambda tool, /, **k: c.call(tool, space=space, **k)
            read = lambda i: call("read", id=i)["value"]

            def job(i, name, **args):
                j = call("job.start", id=i, name=name, args=args)["job"]
                while (s := call("job.status", job=j))["status"] in ("queued", "running"):
                    time.sleep(0.02)
                if s["status"] != "ready":
                    raise AssertionError(f"{name}: {s.get('error')}")
                call("job.commit", job=j)

            def sound(i, first, frames):
                reply = call("observe", id=i, request=dict(t=first / RATE, rate=RATE, frames=frames))
                data = base64.b64decode(reply["audio"], validate=True)
                return data[data.index(b"data") + 8:]

            song = call("create", plugin="ct.singing", values=dict(bpm=100))["id"]
            zipped = call("asset.import", path=tmp + "/voice.zip")["id"]
            job(song, "importBank", file=zipped)
            check(read(song)["bank"] > 0, "没有得到声库")
            sheet = call("create", plugin="ct.score.sheet", values=dict(bpm=100, notes=[dict(beat=b, duration=d, pitch=n) for _, b, d, n in MELODY]))["id"]
            call("action", id=song, name="fromScore", args=dict(source=sheet))
            call("action", id=song, name="lyrics", args=dict(text="かえる、のうたが"))
            notes = read(song)["notes"]
            check([n["lyric"] for n in notes] == [m[0] for m in MELODY], "歌词没有按顺序填入")
            try:
                call("action", id=song, name="lyrics", args=dict(text="あ" * 9))
                check(False, "歌词太多时应当拒绝")
            except ToolError as e:
                check("9 个字" in str(e), f"错误说明不清楚：{e}")

            whole = sound(song, 0, 4 * RATE)
            check(any(whole), "没有唱出声音")
            size = len(whole) // (4 * RATE)
            for first, frames in ((0, 700), (48000, 2048), (100001, 4096), (191000, 1000), (50003, 1)):
                check(sound(song, first, frames) == whole[first * size:(first + frames) * size], f"从 {first} 帧跳播的声音不一致")
            if o.keep:
                o.keep.write_bytes(base64.b64decode(call("observe", id=song, request=dict(t=0, rate=RATE, frames=5 * RATE))["audio"]))

            study = call("create", plugin="ct.analysis", values=dict(source=song, slow=75, fast=130, shortest=120))["id"]
            job(study, "measure")
            heard = read(study)
            long = [n for n in heard["notes"] if n["duration"] > 0.25]
            check(len(long) == len(MELODY), f"听到 {len(long)} 个音，应当是 {len(MELODY)} 个")
            for n, (kana, beat, length, pitch) in zip(long, MELODY):
                check(abs(n["pitch"] - pitch) < 0.12, f"{kana} 唱成了 {n['pitch']}，应当是 {pitch}")
                check(abs(n["start"] - beat * 0.6) < 0.09, f"{kana} 从 {n['start']} 秒开始，应当是 {beat * 0.6}")
            check(heard["key"] % 12 in (0, 5, 7, 9), f"调不对：{heard['key']}")

            # The measured line becomes bends that keep the melody in place.
            job(song, "follow", source=song)
            bends = [p["cents"] for n in read(song)["notes"] for p in n["bend"]]
            check(bends and sorted(abs(b) for b in bends)[len(bends) // 2] < 25, "跟随自己的歌声后音高变了")

            # Write, move, stretch, bend and erase a note with the pointer. The
            # grid is 400 points wide after 40 of keys, 8 beats, 22 semitones.
            ruler, lyrics, row_height = 22, 20, 20
            grid_top = ruler + lyrics
            def stroke(tool, *points):
                call("view", id=song, editor="ct.singing.editor/main", settings=dict(view, tool=tool))
                shot = call("observe", id=song, editor="ct.singing.editor/main", request=dict(width=440, height=grid_top + view["rows"] * row_height, t=0, rate=RATE, frames=1024))
                for k, (beat, pitch) in enumerate(points + points[-1:]):
                    phase = "down" if k == 0 else "up" if k == len(points) else "drag"
                    row = view["lowPitch"] + view["rows"] - pitch - 0.5
                    call("pointer", observation=shot["observation"], phase=phase,
                         x=40 + beat * 50, y=grid_top + row * row_height)
                view["note"] = call("state")["view"]["settings"]["note"]
                return [n for n in read(song)["notes"] if n["beat"] >= 16]

            view = dict(range=dict(first=9.6, span=4.8), lowPitch=54, rows=22, grid=4, length=1)
            n, = stroke("move", (1.1, 60))
            check((n["beat"], n["pitch"], n["duration"]) == (17, 60, 1), f"写音符的位置不对：{n}")
            n, = stroke("move", (1.3, 60), (2.3, 64))
            check((n["beat"], n["pitch"]) == (18, 64), f"拖动音符的位置不对：{n}")
            n, = stroke("move", (2.95, 64), (3.45, 64))
            check((n["beat"], n["duration"]) == (18, 1.5), f"拉长音符不对：{n}")
            n, = stroke("bend", (2.75, 65), (2.75, 63))
            check(len(n["bend"]) == 1 and abs(n["bend"][0]["at"] - 0.5) < 0.01 and n["bend"][0]["cents"] == -100, f"弯音点不对：{n['bend']}")
            check(not stroke("erase", (2.2, 64)), "没有擦掉音符")
    print(f"歌声与分析通过，共 {checks} 项")


if __name__ == "__main__":
    main()
