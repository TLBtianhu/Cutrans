"""Validate lyric diagnostics with two locally installed, private voice banks.

Under dev_task.py run: python3 -B tests/system/resources/vocal_banks.py --release <release> --gui
Pass --plugins <CTI folder> to substitute locally rebuilt packages.
Only measurements and screenshots survive. No source environment or song is opened.
"""
import argparse
import base64
import json
import math
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from editing.vocal_edit import EDITOR, PACKAGES, PROOF, digest, note

BANKS = ("local.adachi-rei", "local.kasane-teto")
NAME = "单元音"
RATE = 48000
TAKE = "- い"
MISSING = "当前声库缺少指定录音，清空后按歌词匹配"
UNMATCHED = "没有匹配的录音，请检查歌词或指定录音"


def cells(frame):
    return {t["key"]: t for t in frame["targets"] if t["action"] == "select"}


def sample(client, item):
    result = client.call("observe", **item, request=dict(t=0, rate=RATE, frames=RATE//2))
    wav = base64.b64decode(result["audio"], validate=True)
    assert struct.unpack_from("<HHI", wav, wav.index(b"fmt ") + 8) == (3, 1, RATE)
    raw = wav[wav.index(b"data") + 8:]
    samples = struct.unpack(f"<{RATE//2}f", raw)
    assert all(map(math.isfinite, samples))
    return dict(sha256=digest(raw), rms=math.sqrt(sum(x*x for x in samples)/len(samples)))


def desktop(exe, env, work, connect, song, revision):
    """Choose another singer and clear the selected take in a real offscreen window."""
    surface = f"surface/{song}/{song}/{EDITOR}/root.2"
    steps = ["resize:1280x960", "live:0.3", "id:tab/inspector", "live:0.4", "id:row/notes/@one",
             f"targets:{work}/ready.json", "live:1.5", "id:field/singer",
             f"id:option/singer/{BANKS[0]}%2Fmain", "live:0.5", f"snap:{PROOF}/missing-window.png",
             f"targets:{work}/missing.json", "live:1.5", "id:field/notes/@one/alias",
             "chord:cmd+a", "key:backspace", "key:enter", "live:0.4",
             f"targets:{work}/automatic.json", "live:1.5"]
    command = [exe, "--studio", "--environment", NAME, "--silent", "--id", str(song), "--nanoui-dark",
               "--nanoui-script=" + ";".join(steps), "--nanoui-snapshot=" + str(PROOF / "automatic-window.png")]
    result = {}
    with subprocess.Popen(command, cwd=work, env=env, stdout=subprocess.PIPE) as proc:
        def wait(name):
            path = work / (name + ".json")
            deadline = time.monotonic() + 30
            while not path.exists() or not path.stat().st_size:
                assert proc.poll() is None and time.monotonic() < deadline, name
                time.sleep(.02)
            return {t["id"]: t for t in json.loads(path.read_bytes()) if t["available"]}

        try:
            wait("ready")
            with connect("attach") as c:
                space = c.call("open", environment=NAME)["space"]
                c.call("frame.watch", space=space, enabled=True)
                for stage, offset, label, alias in (("missing", 1, MISSING, TAKE), ("automatic", 2, "歌词", "")):
                    targets = wait(stage)
                    assert targets["row/notes/@one"]["selected"]
                    field = targets["field/notes/@one/alias"]
                    assert field["value"] == (alias or "未填写"), (stage, field)
                    row = c.call("read", space=space, id=song, path="/notes/@one")["value"]
                    assert row["alias"] == alias and row["lyric"] == "い"
                    frames = c.call("frame.list", space=space)["frames"]
                    shown = next(f for f in frames if f["desktop"] and f.get("surface") == surface)
                    assert shown["revision"] == revision + offset, shown
                    frame = c.call("frame.get", space=space, frame=shown["frame"], delivery=dict(encoding="none"))
                    hit = cells(frame)["/notes/@one/lyric"]
                    assert hit["value"] == "い" and hit["label"] == label, hit
                    result[stage] = dict(target=hit, alias=row["alias"], shown=field["value"], revision=shown["revision"],
                                         audio=sample(c, dict(space=space, id=song)))
                c.call("frame.watch", space=space, enabled=False)
            stdout, _ = proc.communicate(timeout=15)
            assert proc.returncode == 0 and json.loads(stdout)["revision"] == revision + 2
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=10)
    return result


def receipt(folder):
    path = folder / "package.json"
    raw = path.read_bytes()
    data = json.loads(raw)
    for row in data["files"]:
        source = folder / row["path"]
        assert source.stat().st_size == row["size"] and digest(source.read_bytes()) == row["sha256"]
    return dict(package=data["digest"], receipt=digest(raw))


def exercise(release, packages, work, replacements=None, gui=False):
    sys.path.insert(0, str(release / "SDK"))
    from client import Client, install_services
    host = release / "Cutrans 0.46.app/Contents/MacOS/cutrans-headless"
    home = work / "profile"
    plugins = release / "Plugins"
    env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/",
               CUTRANS_HOME=str(home), CUTRANS_RUNTIME=str(release / "Runtime/libcutrans-llvm.dylib"))
    install_services(host, home, plugins, env=env, services=None if gui else ["mcp", "encode.wav", "encode.png"])
    report = dict(host=digest(host.read_bytes()), rate=RATE, frames=RATE//2, plugins={}, banks={})
    folders = {}
    for name in BANKS:
        folder, = (packages / name).glob("*/package.json")
        folders[name] = folder.parent
        report["banks"][name] = dict(source=receipt(folder.parent))

    def connect(mode="isolated"):
        client = Client(host, home=home, mode=mode)
        client.env = env
        return client

    def read():
        return c.call("read", **item)

    def patch(path, value):
        c.call("patch", **item, revision=read()["revision"],
               patches=[dict(op="replace", path=path, value=value)])

    def pcm():
        return sample(c, item)

    def observe(name=None, width=600, theme="light"):
        before = read()
        result = c.call("observe", **item, editor=EDITOR, appearance=theme, stats=True,
                        request=dict(width=width, height=260, t=.12),
                        delivery=dict(encoding="png" if name else "none"))
        assert read() == before and not result["stats"]["renders"]
        if name:
            (PROOF / (name + ".png")).write_bytes(base64.b64decode(result["image"]))
        return cells(result)

    saved = {}
    with connect() as c:
        for name in PACKAGES:
            archive = (replacements or plugins) / (name + ".cti")
            c.call("install", path=str(archive))
            report["plugins"][name] = digest(archive.read_bytes())
        for name, path in folders.items():
            c.call("install", path=str(path))
        c.call("env.create", environment=NAME)
        space = c.call("open", environment=NAME)["space"]
        for index, name in enumerate(BANKS):
            row = report["banks"][name]
            other = BANKS[1-index]
            values = dict(bpm=120, singer=other + "/main", notes=[note("one", 0, "あ", duration=1)])
            song = c.call("create", space=space, plugin="ct.singing", values=values)["id"]
            item = dict(space=space, id=song)
            options = c.call("candidates", **item, path="/singer")["items"]
            assert {v["value"] for v in options} == {"", *(key+"/main" for key in BANKS)}
            initial = read()
            c.call("view", **item, editor=EDITOR, settings=dict(range=dict(first=0, span=4), note=""))
            frame = c.call("observe", **item, editor=EDITOR, request=dict(width=600, height=370, t=.12))
            hit, = [t for t in frame["targets"] if t["key"] == "/notes/@one/lyric" and t["action"] == "select"]
            for phase in ("down", "up"):
                c.call("pointer", space=space, observation=frame["observation"], phase=phase,
                       x=hit["x"]+hit["w"]/2, y=hit["y"]+hit["h"]/2)
            key = c.call("state", space=space)["view"]["settings"]["note"]
            assert key == "one" and read() == initial
            row["picked"] = key
            row["otherSinger"] = pcm()
            patch("/singer", name + "/main")
            row["a"] = pcm()
            assert row["a"] != row["otherSinger"]
            assert c.call("state", space=space)["view"]["settings"]["note"] == key
            c.call("action", **item, name="lyrics", revision=read()["revision"],
                   args=dict(note=key, end=key, text="い"))
            auto = read()["value"]
            assert auto["notes"][0]["lyric"] == "い"
            row["i"] = pcm()
            path = "/notes/@" + key + "/alias"
            patch(path, "あ")
            manual = read()["value"]
            assert manual["notes"][0]["alias"] == "あ" and manual["notes"][0]["lyric"] == "い"
            row["iAliasA"] = pcm()
            assert all(row[k]["rms"] > 1e-4 for k in ("a", "i", "iAliasA")), row
            assert row["i"] != row["iAliasA"] and row["i"] != row["a"]
            assert row["a"] == row["iAliasA"]
            c.call("undo", space=space)
            assert read()["value"] == auto and pcm() == row["i"]
            c.call("redo", space=space)
            assert read()["value"] == manual and pcm() == row["iAliasA"]
            patch(path, "missing-test-take")
            row["unknownAlias"] = pcm()
            assert row["unknownAlias"]["rms"] == 0
            c.call("undo", space=space)
            assert read()["value"] == manual and pcm() == row["iAliasA"]
            row["undoRedo"] = True
            saved[name] = (song, manual)
        # A real take that only one of these two banks provides. Keep the key,
        # switch singer, then clear the override to return to automatic lookup.
        lyric_path = "/notes/@one/lyric"
        patch(path, TAKE)
        first = pcm()
        assert first["rms"] > 1e-4
        ok = observe()[lyric_path]
        assert ok["label"] == "歌词"
        patch("/singer", BANKS[0] + "/main")
        assert read()["value"]["notes"][0]["alias"] == TAKE
        missing = pcm()
        assert missing["rms"] == 0
        hit = observe("missing-selected")[lyric_path]
        assert hit == dict(ok, label=MISSING), hit
        assert observe("missing-narrow", 224, "dark")[lyric_path]["label"] == MISSING
        tiny = observe("missing-tiny", 168)[lyric_path]
        assert tiny["w"] == 16 and tiny["value"] == "い" and tiny["label"] == MISSING
        assert pcm() == missing
        c.call("undo", space=space)
        assert pcm() == first and observe()[lyric_path] == ok
        c.call("redo", space=space)
        assert pcm() == missing and observe()[lyric_path] == hit
        patch(path, "")
        recovered = pcm()
        assert recovered == report["banks"][BANKS[0]]["i"]
        assert observe("automatic-selected")[lyric_path] == ok
        assert c.call("state", space=space)["view"]["settings"]["note"] == key
        report["crossBank"] = dict(alias=TAKE, teto=first, rei=missing, reiAutomatic=recovered, target=hit)
        for _ in range(3):
            c.call("undo", space=space)
        assert read()["value"] == manual and pcm() == row["iAliasA"]
        # Same lyric on an adjacent note, a covered note, a rest and an
        # unknown automatic lyric must not inherit the manual warning.
        notes = [note("one", 0, "い", alias=TAKE), note("under", 2, "い", alias=TAKE),
                 note("other", 2, "い", alias="あ"), note("rest", 3, "R", alias=TAKE),
                 note("unknown", 4, "missing-test-syllable")]
        song = c.call("create", space=space, plugin="ct.singing",
                      values=dict(singer=BANKS[0] + "/main", notes=notes))["id"]
        item = dict(space=space, id=song)
        c.call("view", **item, editor=EDITOR, settings=dict(range=dict(first=0, span=4), note="other"))
        labels = {k: v["label"] for k, v in observe("missing-unselected").items()}
        assert labels == {lyric_path: MISSING, "/notes/@other/lyric": "歌词", "/notes/@rest/lyric": "歌词",
                          "/notes/@unknown/lyric": UNMATCHED}, labels
        report["mixedNotes"] = labels
        patch("/singer", "")
        assert all(t["label"] == "歌词" for t in observe().values())
        c.call("undo", space=space)
        assert c.call("state", space=space)["view"]["settings"]["note"] == "other"
        desktop_song, unresolved = song, read()
        flush = c.call("env.flush", space=space)
        assert flush["revision"] == flush["savedRevision"] and not flush["pending"]
    with connect() as c:
        space = c.call("open", environment=NAME)["space"]
        for name, (song, values) in saved.items():
            item = dict(space=space, id=song)
            row = report["banks"][name]
            assert read()["value"] == values and pcm() == row["iAliasA"]
            assert row["a"] == report["banks"][BANKS[1-BANKS.index(name)]]["otherSinger"]
            assert receipt(folders[name]) == row["source"]
            row.update(reopened=True, inputIntact=True)
        item = dict(space=space, id=desktop_song)
        assert read() == unresolved and pcm() == missing and observe()[lyric_path] == hit
        patch("/singer", BANKS[1] + "/main")
        assert pcm() == first and observe()[lyric_path] == ok
        original = read()
        assert original["value"]["notes"] == unresolved["value"]["notes"]
        report["reopenedMissing"] = dict(revision=unresolved["revision"], originalBankRestored=True)
        c.call("env.flush", space=space)
    if gui:
        report["nanoUI"] = desktop(host.with_name("cutrans"), env, work, connect, desktop_song, original["revision"])
        assert report["nanoUI"]["missing"]["audio"] == missing
        assert report["nanoUI"]["automatic"]["audio"] == recovered
        with connect() as c:
            space = c.call("open", environment=NAME)["space"]
            item = dict(space=space, id=desktop_song)
            wanted = original["value"]
            wanted["singer"] = BANKS[0] + "/main"
            wanted["notes"][0]["alias"] = ""
            assert read()["value"] == wanted and pcm() == recovered
            assert observe()[lyric_path]["label"] == "歌词"
            report["nanoUI"]["reopened"] = True
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--release", required=True, type=Path)
    parser.add_argument("--packages", type=Path, default=Path("dev/users/main/Packages"))
    parser.add_argument("--plugins", type=lambda p: Path(p).resolve())
    parser.add_argument("--gui", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        report = exercise(args.release.resolve(), args.packages.resolve(), Path(tmp), args.plugins, args.gui)
    out = PROOF / "vocal-banks.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(out)
