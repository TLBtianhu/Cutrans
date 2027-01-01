"""Check the edit monitor against the work, another observer and the real GUI device."""
import argparse
import base64
from hashlib import sha256
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from playback import monitoring as m


ENV = "剪辑试听"
MAIN = "ct.edit.editor/main"
TIMELINE = "ct.edit.editor/timeline"
COLORS = dict(a="#E34625", b="#2458DC")


def fixture(c, work):
    """Each same-named track carries one coloured disc and one side of the stereo signal."""
    c.call("env.create", environment=ENV)
    space = c.call("open", environment=ENV)["space"]

    def make(plugin, **values):
        return c.call("create", space=space, plugin=plugin, values=values)["id"]

    layers = [{"$id": k, "strokes": [dict(color=color, size=.45, points=[dict(x=x, y=.5)])]}
              for (k, color), x in zip(COLORS.items(), (.25, .75))]
    canvas = make("ct.canvas", layers=layers)
    tracks = []
    for k in COLORS:
        path = work / (k + ".wav")
        with wave.open(str(path), "wb") as wav:
            wav.setparams((2, 2, m.RATE, 0, "NONE", ""))
            fmt = "<hxx" if k == "a" else "<xxh"
            wav.writeframes(b"".join(struct.pack(fmt, m.sample(i, k)) for i in range(12 * m.RATE)))
        asset = c.call("asset.import", space=space, path=str(path))["id"]
        audio = make("ct.decode.audio", asset=asset)
        picture = make("ct.canvas.image", source=canvas, layer=k)
        pair = make("ct.edit", duration=12, tracks=[
            {"$id": key, "clips": [dict(source=ident, duration=12)]}
            for key, ident in zip("ab", (picture, audio))])
        tracks.append({"$id": k, "name": "同名", "clips": [{"$id": "clip", "source": pair, "duration": 12}]})
    edit = make("ct.edit", tracks=tracks, duration=12)
    downstream = make("ct.picture", source=edit)
    assert not c.call("env.flush", space=space)["pending"]
    return space, (edit, downstream)


def pixels(raw, keys):
    counts = {key: raw.count(bytes.fromhex(color[1:] + "ff")) for key, color in COLORS.items()}
    for key, count in counts.items():
        assert count > 100 if key in keys else count == 0, (keys, counts)
    return counts


def capture(c, target, keys):
    frame = c.call("observe", **target, request=m.REQUEST, delivery=dict(encoding="rgba"), stats=True)
    wav = m.check_samples(frame, keys)
    raw = base64.b64decode(frame["rgba"], validate=True)
    width, height = m.REQUEST["width"], m.REQUEST["height"]
    assert len(raw) == width * height * 4
    if "editor" in target:
        raw = raw[:width * int(frame["plot"]["y"]) * 4]
        audio = c.call("observe", **target, request=dict(m.REQUEST, signal="audio"))
        assert not audio["pointer"] and not audio["observation"] and not audio.get("frame")
        assert m.check_samples(audio, keys) == wav
    if frame.get("frame"):
        c.call("frame.release", space=target["space"], frame=frame["frame"])
    return frame, dict(rgba=sha256(raw).hexdigest(), wav=sha256(wav).hexdigest(), pixels=pixels(raw, keys))


def output(c, space, ids, keys="ab"):
    edit, consumer = ids
    _, direct = capture(c, dict(space=space, id=edit), keys)
    frame, result = capture(c, dict(space=space, id=consumer), keys)
    assert any(s["id"] == edit and s["depth"] > 0 for s in frame["stats"]["samples"])
    assert result == direct
    return direct


def views(space, target):
    return [dict(space=space, id=target, editor=MAIN, observer=who, viewId="edit")
            for who in ("author", "check")]


def observe(c, view, hidden="", keys="ab"):
    frame, result = capture(c, view, keys)
    assert frame["view"]["hidden"] == hidden
    targets = {r["key"] for r in frame["targets"]}
    for k in "ab":
        path = "/tracks/@" + k
        assert path in targets and ((path + "/clips/@clip") in targets) == (k != hidden), targets
    return result


def switch(c, view, name, hidden):
    m.wait_frames(c, name, m.RATE // 3)
    sent = m.now_ns()
    c.call("view", **view, settings=dict(hidden=hidden))
    m.wait_update(c, name, sent)
    m.wait_frames(c, name, c.call("playback.status", session=name)["outputFrames"] + m.RATE // 4)


def live(a, b, space, ids, revision):
    left, right = views(space, ids[0])
    for c, view in ((a, left), (b, right)):
        c.call("view.create", **m.scope(view), id=ids[0])
        c.call("view", **view)
    reference = output(b, space, ids)
    both = observe(a, left)
    assert both == observe(b, right) and both["wav"] == reference["wav"]
    sessions = (("author", a, left), ("check", b, right), ("work", b, dict(space=space, id=ids[0])))
    for name, c, target in sessions:
        c.call("playback.start", **target, t=m.FIRST / m.RATE, session=name, silent=True)
    switch(a, left, "author", "b")
    streams = {}
    for name, c, target in sessions:
        state = c.call("playback.stop", session=name)
        assert state["observedRevision"] == state["revision"] == revision
        if name == "work":
            assert not state.get("monitor")
        else:
            assert all(state["monitor"][k] == target[k] for k in ("editor", "observer", "viewId"))
        streams[name] = m.device(state, "a", was="ab") if name == "author" else m.device(state, "ab")
    single = observe(a, left, "b", "a")
    assert observe(b, right) == both and output(b, space, ids) == reference
    picture = a.call("observe", **left, request=dict(m.REQUEST, signal="image"), delivery=dict(encoding="rgba"))
    preview = base64.b64decode(picture["rgba"])[:4 * m.REQUEST["width"] * int(picture["plot"]["y"])]
    assert not picture.get("audio") and sha256(preview).hexdigest() == single["rgba"]
    a.call("frame.release", space=space, frame=picture["frame"])
    timeline = a.call("observe", **dict(left, editor=TIMELINE), delivery=dict(encoding="none"),
                      request=dict(width=768, height=420, t=m.REQUEST["t"]))
    assert "hidden" not in timeline["view"]
    assert "/tracks/@b/clips/@clip" in {t["key"] for t in timeline["targets"]}
    a.call("frame.release", space=space, frame=timeline["frame"])
    assert observe(a, left, "b", "a") == single
    a.call("playback.start", **left, t=m.FIRST / m.RATE, session="restore", silent=True)
    switch(a, left, "restore", "")
    streams["restore"] = m.device(a.call("playback.stop", session="restore"), "ab", was="a")
    assert streams["restore"]["revision"] == revision and not a.call("playback.list")["sessions"]
    assert observe(a, left) == both
    a.call("view", **left, settings=dict(hidden="b"))
    b.call("view", **right, settings=dict(hidden="a"))
    opposite = observe(b, right, "a", "b")
    assert observe(a, left, "b", "a") == single and output(b, space, ids) == reference
    for c, view in ((a, left), (b, right)):
        c.call("view.save", **m.scope(view), name=view["observer"])
    a.call("view.flush")
    return dict(streams=streams, work=reference, full=both, author=single, check=opposite)


def edits(c, ids, result):
    """Reload the two VIEWs. Move, disable and replace rows by editing the CUT."""
    space = c.call("open", environment=ENV)["space"]
    left, right = views(space, ids[0])
    for view in (left, right):
        assert not c.call("view.open", **m.scope(view), name=view["observer"])["warnings"]

    def compare():
        assert observe(c, left, "b", "a") == result["author"]
        assert observe(c, right, "a", "b") == result["check"]
        assert output(c, space, ids) == result["work"]

    def change(op):
        item = c.call("read", space=space, id=ids[0])
        op(item["value"]["tracks"])
        return c.call("write", space=space, id=ids[0], revision=item["revision"], values=item["value"])["revision"]

    compare()
    revision = change(list.reverse)
    compare()
    c.call("patch", space=space, id=ids[0], revision=revision,
           patches=[dict(op="replace", path="/tracks/@a/muted", value=True)])
    disabled = output(c, space, ids, "b")
    assert disabled["wav"] == result["check"]["wav"]
    observe(c, left, "b", "")
    assert observe(c, right, "a", "b") == result["check"]
    c.call("undo", space=space)
    compare()
    change(lambda rows: rows[0].pop("$id"))
    replacement = c.call("read", space=space, id=ids[0])["value"]["tracks"][0]["$id"]
    assert replacement not in COLORS
    frame, picture = capture(c, left, "ab")
    assert frame["view"]["hidden"] == "" and picture == result["full"]
    assert f"/tracks/@{replacement}/clips/@clip" in {t["key"] for t in frame["targets"]}
    surviving, other = capture(c, right, "b")
    assert surviving["view"]["hidden"] == "a" and other == result["check"]
    assert output(c, space, ids) == result["work"]
    for _ in range(2):
        c.call("undo", space=space)
    assert observe(c, left) == result["full"]
    assert observe(c, right, "a", "b") == result["check"]
    assert output(c, space, ids) == result["work"]
    return dict(disabled=disabled, replacement=replacement, revision=c.call("env.flush", space=space)["savedRevision"])


def desktop(gui, env, work, proof, connect, ids, report):
    menu, hidden, playing, restored = [work / name for name in ("menu", "hidden", "playing", "restored")]
    masked, full = proof / "edit-masked.png", proof / "edit-restored.png"
    steps = ["resize:1120x820", "live:0.45", "id:stage/next", "id:view/inspector/more", "live:0.35",
             "id:view/field/hidden", f"targets:{menu}", "id:view/option/hidden/b", "live:0.4",
             f"targets:{hidden}", f"snap:{masked}", "id:transport/play", "live:0.2",
             f"targets:{playing}", "live:2", "id:view/field/hidden", "id:view/option/hidden/",
             "live:0.5", f"targets:{restored}", "live:1"]
    args = [gui, "--studio", "--environment", ENV, "--id", str(ids[0]), "--silent", "--nanoui-dark",
            f"--nanoui-snapshot={full}", "--nanoui-script=" + ";".join(steps)]
    with subprocess.Popen(args, cwd=work, env=env, stdout=subprocess.PIPE) as proc:
        try:
            choices = {row["id"]: row for row in m.targets(proc, menu)}
            labels = [choices["view/option/hidden/" + key]["label"] for key in "ab"]
            assert labels[0] != labels[1]
            m.targets(proc, playing)
            with connect("attach") as c:
                space = c.call("open", environment=ENV)["space"]
                stage, = [v for v in c.call("view.list", space=space)["views"] if v["id"] == ids[0]]
                view = dict(space=space, observer=stage["observer"], viewId=stage["viewId"], id=ids[0], editor=MAIN)
                c.call("view.attach", **m.scope(view))
                stream, = m.wait(proc, lambda: c.call("playback.list")["sessions"], "GUI playback")
                assert stream["id"] == ids[0] and all(stream["monitor"][k] == view[k]
                                                      for k in ("editor", "observer", "viewId"))
                m.wait_frames(c, stream["session"], m.RATE // 2)
                stopped = m.device(c.call("playback.stop", session=stream["session"]), "a", first=0)
                assert observe(c, view, "b", "a")["wav"] == report["author"]["wav"]
                assert output(c, space, ids) == report["work"]
                m.targets(proc, restored)
                assert observe(c, view)["wav"] == report["full"]["wav"]
            result = json.loads(proc.communicate(timeout=15)[0])
            assert not proc.returncode and not result["message"] and result["revision"] == report["revision"], result
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=10)
    assert str(result["audio"]["checksum"]) == stopped["checksum"]
    assert result["audio"]["output_frames"] == stopped["outputFrames"] and result["callbacks"] == stopped["callbacks"]

    def screen(path, targets, keys):
        rows = {row["id"]: row for row in json.loads(targets.read_bytes())}
        p = m.surface(rows, "image/stage")["pixels"]
        # Only the upper preview, without the timeline or the surrounding inspector.
        crop = f"crop={p['w']}:{p['h']//2}:{p['x']}:{p['y']}"
        raw = subprocess.check_output(["ffmpeg", "-nostdin", "-v", "error", "-i", path, "-vf", crop,
                                       "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgba", "pipe:1"], timeout=15)
        return dict(screenshot=m.sha(path), pixels=pixels(raw, keys))

    return dict(labels=labels, device=stopped, gui=result["audio"],
                masked=screen(masked, hidden, "a"), restored=screen(full, restored, "ab"))


def run(base, plugins, work, proof):
    from client import Client, install_services

    gui, host = base / m.app / m.binary, base / m.app / m.headless
    runtime = base / "Runtime" / m.compiler
    seal = json.loads((base / "frozen.json").read_bytes())
    assert m.sha(gui) == seal["binary"] and m.sha(host) == seal["headless"]
    assert m.sha(runtime) == seal["compiler"] and m.sha(base / "SDK/client.py") == seal["sdk"]["client.py"]
    home = work / "home"
    env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/",
               CUTRANS_HOME=str(home), CUTRANS_RUNTIME=str(runtime), CUTRANS_PROVIDERS="{}")
    services = install_services(host, home, plugins, env=env, services=["mcp", "gui", "encode.wav"])

    def connect(mode):
        client = Client(host, mode=mode)
        client.env = env
        return client

    folder = home / "Environments" / ENV
    with m.Peer(dict(exe=host, settings=dict(cwd=work, env=env)), "serve") as owner:
        installed = m.install_packages(owner, plugins, "ct.edit.editor", "ct.canvas", "ct.canvas.image",
                                       "ct.decode.audio", "ct.picture")
        space, ids = fixture(owner, work)
        stamp, original = m.disk.stamp(folder), m.disk.read(folder)
        revision = original["revision"]
        assert "ct.edit.editor" not in original["packages"]
        with connect("attach") as a, connect("attach") as b:
            print("核对两位观察者、剪辑监看和设备样本", flush=True)
            report = live(a, b, space, ids, revision)
        assert owner.call("state", space=space)["revision"] == revision
    report.update(version=seal["version"], host=seal["headless"], desktop=seal["binary"], sdk=seal["archive"],
                  runtime=seal["compiler"],
                  packages={k: m.sha(plugins / (k + ".cti")) for k in sorted(installed | set(services))},
                  revision=revision, unchangedFiles=len(stamp))
    print("核对剪辑舞台屏蔽开关和实际播放", flush=True)
    report["gui"] = desktop(gui, env, work, proof, connect, ids, report)
    assert m.disk.stamp(folder) == stamp
    print("核对重开、重排、替换、作品停用与撤销", flush=True)
    with connect("isolated") as c:
        report["cut"] = edits(c, ids, report)
    assert m.disk.read(folder)["comps"] == original["comps"]
    return report


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("请保留 Python 断言")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, default=m.release)
    parser.add_argument("--plugins", type=Path)
    args = parser.parse_args()
    base = args.release.resolve(strict=True)
    plugins = (args.plugins or base / "Plugins").resolve(strict=True)
    sys.path.insert(0, str(base / "SDK"))
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as temp:
        report = run(base, plugins, Path(temp), proof)
    m.save(proof / "edit-monitor.json", report)
    print("PASS 剪辑轨道屏蔽、设备样本、下游输出及显式停用", proof)
