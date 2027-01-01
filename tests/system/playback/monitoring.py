"""Compare the factory mixer and track editors with the work, WAV and device callbacks.

Run via tools/dev_task.py run. GUI and MCP use the signed app and the matching
SDK. All CoreAudio output is silenced after the callback has measured it.
"""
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
import time
import wave

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1] / "tools"))
import disk
from desktop.geometry import point, surface
from freeze import app, binary, compiler, headless, release, save, sha
from frontends.runtime import Peer
from playback.audio_meter import check_device, now_ns, wait_frames, wait_update
from service_fixture import install_packages
from views.presentation import targets, wait

ENV = "监听核对"
TRACKS = "ct.tracks.editor/main"
FADERS, MATRIX, SPATIAL = (f"ct.mixer.{name}/main" for name in ("faders", "matrix", "spatial"))
RATE = 48000
FIRST = 613
COUNT = 1531
REQUEST = dict(width=768, height=420, rate=RATE, frames=COUNT, t=FIRST / RATE)


def sample(i, key):
    # Two distinguishable non-musical test signals. Integer samples and a
    # power-of-two divisor make the 16-bit to float conversion exact.
    return (i * 137 % 4093) - 2046 if key == "a" else 1535 - i * 37 % 3071


def fixture(c, work, *, decoder="ct.decode.audio"):
    c.call("env.create", environment=ENV)
    space = c.call("open", environment=ENV)["space"]

    def make(plugin, **values):
        return c.call("create", space=space, plugin=plugin, values=values)["id"]

    rows = []
    for key, pan in (("a", -1), ("b", 1)):
        path = work / (key + ".wav")
        with wave.open(str(path), "wb") as wav:
            wav.setparams((1, 2, RATE, 0, "NONE", ""))
            wav.writeframes(b"".join(struct.pack("<h", sample(i, key)) for i in range(RATE * 12)))
        asset = c.call("asset.import", space=space, path=str(path))["id"]
        rows.append({"$id": key, "name": "同名", "source": make(decoder, asset=asset), "pan": pan})
    tracks = make("ct.tracks", tracks=rows)
    mix = make("ct.mixer", groups=[{"$id": k, "name": "同名"} for k in "ab"],
               tracks=[{"$id": k, "name": "同名", "source": tracks, "member": k, "group": k} for k in "ab"])
    downstream = make("ct.rack", source=mix)
    assert not c.call("env.flush", space=space)["pending"]
    return space, dict(tracks=tracks, mix=mix, downstream=downstream)


def expected(keys, first=FIRST, count=COUNT, *, was=None, cut=None):
    """Interleaved stereo. At a live change reconstruct the exact 256-frame crossfade."""
    assert first + count <= RATE * 12
    def channel(i, key):
        weight = int(key in keys)
        if was is not None and i < cut + 256:
            old = int(key in was)
            weight = old + (weight - old) * max(i - cut + 1, 0) / 256
        return sample(i + first, key) / 32768 * weight if weight else 0.0
    return b"".join(struct.pack("<ff", channel(i, "a"), channel(i, "b")) for i in range(count))


def check_wav(wav, keys, label, count=COUNT):
    assert wav[:4] == b"RIFF" and wav[8:12] == b"WAVE"
    assert struct.unpack_from("<HHIIHH", wav, wav.index(b"fmt ") + 8) == (3, 2, RATE, RATE * 8, 8, 32)
    pos = wav.index(b"data", 12) + 8
    assert struct.unpack_from("<I", wav, pos-4)[0] == count * 8
    data, ref = wav[pos:pos + count * 8], expected(keys, count=count)
    assert data == ref, (label, keys, sha256(data).hexdigest(), sha256(ref).hexdigest())
    return wav


def check_samples(reply, keys):
    assert reply["channels"] == 2
    return check_wav(base64.b64decode(reply["audio"], validate=True), keys, reply.get("editor"))


def observe(c, view, keys, **options):
    reply = c.call("observe", **view, request=REQUEST, delivery=dict(encoding="none"), **options)
    wav = check_samples(reply, keys)
    # Asking for audio alone must leave the earlier pointer observation valid.
    audio = c.call("observe", **view, request=dict(REQUEST, signal="audio"))
    assert audio["transport"] == "audio" and not audio["pointer"] and audio["observation"] == 0
    assert not audio.get("frame") and not audio.get("targets") and check_samples(audio, keys) == wav
    if reply.get("frame"):
        c.call("frame.release", space=view["space"], frame=reply["frame"])
    return reply


def output(c, space, ids, tracks="ab", mix="ab"):
    """The native projection, public player and an actual downstream consumer."""
    result = {}
    for name, level in (("tracks", tracks), ("mix", mix), ("downstream", mix)):
        query = dict(player="ct.tracks") if name == "tracks" else {}
        r = c.call("observe", space=space, id=ids[name], request=REQUEST, stats=True, **query)
        result[name] = sha256(check_samples(r, level)).hexdigest()
        if name == "downstream":
            assert ids["mix"] in {row["id"] for row in r["stats"]["samples"]}
    return result


def listening(mute="", solo="", groups=""):
    return dict(mute=list(mute), solo=list(solo), groups=list(groups))


def click(c, view, before, action, key, *, cancel=False):
    frame = observe(c, view, before, targetQuery=dict(key=key, action="monitor-" + action))
    hit, = frame["targets"]
    assert frame["pointer"] and not frame["preview"]
    hand = dict(scope(view), observation=frame["observation"])
    at = dict(x=hit["x"] + hit["w"] / 2, y=hit["y"] + hit["h"] / 2)
    c.call("pointer", **hand, phase="down", **at)
    if cancel:
        assert c.call("pointer", **hand, phase="cancel")["cancelled"]
    else:
        c.call("pointer", **hand, phase="up", **at)


def scope(view):
    return {field: view[field] for field in ("space", "observer", "viewId")}


def named(space, ids, name, observer):
    return dict(space=space, id=ids[name], editor=TRACKS if name == "tracks" else FADERS,
                observer=observer, viewId=name)


def stereo_checksum(pcm):
    value = 0
    for left, right in struct.iter_unpack("<II", pcm):
        value = ((value * 16777619 + left) * 16777619 + right) & 0xffffffffffffffff
    return value


def device(state, keys, first=FIRST, was=None):
    check_device(state)
    frames = state["outputFrames"]
    cut = state.get("firstUpdateFrame")
    assert state["rate"] == RATE and frames > RATE // 5 and "error" not in state, state
    assert state["switches"] == int(was is not None), state
    if was is not None:
        assert 0 < cut < frames - 256 and state["firstBlendFrames"] == 256, state
    pcm = expected(keys, first, frames, was=was, cut=cut)
    value = stereo_checksum(pcm)
    assert value and str(value) == state["checksum"], (keys, was, value, state)
    return dict(state, referenceChecksum=str(value), before=was, after=keys)


def live(a, b, left, right, ids, revision):
    for c, view in ((a, left), (b, right)):
        c.call("view.create", **scope(view), id=view["id"])
        c.call("view", **view)
        observe(c, view, "ab")
    if left["editor"] == FADERS:
        click(a, left, "ab", "solo", "/tracks/@a", cancel=True)
        assert observe(a, left, "ab")["view"]["monitor"] == listening()
    initial = {}
    for c, name, target in ((a, "left", left), (b, "right", right),
                            (b, "work", dict(space=left["space"], id=left["id"]))):
        initial[name] = c.call("playback.start", **target, t=FIRST / RATE, session=name, silent=True)
    wait_frames(a, "left", RATE // 3)
    start = now_ns()
    if left["editor"] == FADERS:
        click(a, left, "ab", "mute", "/tracks/@a")
    else:
        a.call("view", **left, settings=dict(track="b", solo=True))
    wait_update(a, "left", start)
    samples = {}
    for name, c, view, keys in (("left", a, left, "b"), ("right", b, right, "ab")):
        reply = observe(c, view, keys)
        samples[name] = dict(settings=reply["view"], wav=sha256(base64.b64decode(reply["audio"])).hexdigest())
    samples["work"] = output(b, left["space"], ids)
    assert samples["left"]["wav"] != samples["right"]["wav"] == samples["work"]["downstream"]
    wait_frames(a, "left", a.call("playback.status", session="left")["outputFrames"] + RATE // 4)
    results = dict(left=device(a.call("playback.stop", session="left"), "b", was="ab"))
    # Close the view while its own monitor and the two unrelated streams run.
    a.call("playback.start", **left, session="closing", silent=True)
    wait_frames(a, "closing", RATE // 5)
    a.call("view.close", **scope(left))
    streams = {r["session"]: r for r in b.call("playback.list")["sessions"]}
    assert set(streams) == {"right", "work", "closing"}, streams
    invalid = streams["closing"]
    assert not invalid["playing"] and invalid["error"] == "MissingView", invalid
    stopped = a.call("playback.stop", session="closing")
    assert stopped["checksum"] == invalid["checksum"] and stopped["outputFrames"] == invalid["outputFrames"]
    observe(b, right, "ab")
    wait_frames(b, "right", streams["right"]["outputFrames"] + RATE // 4)
    for name in ("right", "work"):
        results[name] = device(b.call("playback.stop", session=name), "ab")
    for name, state in results.items():
        assert state["revision"] == state["observedRevision"] == revision
        if name != "work":
            view = left if name == "left" else right
            assert (state["id"], state["space"]) == (view["id"], view["space"])
            assert all(state["monitor"][k] == view[k] for k in ("editor", "observer", "viewId")), state
            start_generation = initial[name]["monitor"]["generation"]
            assert state["monitor"]["generation"] == start_generation + (name == "left"), state
        else:
            assert not state.get("monitor")
    assert not b.call("playback.list")["sessions"]
    results["single"] = samples
    results["closedView"] = dict(frames=stopped["outputFrames"], error=invalid["error"])
    a.call("view.create", **scope(left), id=left["id"])
    a.call("view", **left)
    return results


def shared(a, b, mix, other):
    """One state shared by three editors only inside this observer's view."""
    for editor in (FADERS, MATRIX, SPATIAL):
        view = dict(mix, editor=editor)
        a.call("view", **view)
        for action, heard in (("mute", "b"), ("solo", "a")):
            click(a, view, "ab", action, "/tracks/@a")
            value = listening(**{action: "a"})
            for check in (FADERS, MATRIX, SPATIAL):
                assert observe(a, dict(mix, editor=check), heard)["view"]["monitor"] == value
            assert observe(b, other, "ab")["view"]["monitor"] == listening()
            click(a, view, heard, action, "/tracks/@a")
    a.call("view", **mix, settings=dict(strips="编组"))
    click(a, mix, "ab", "mute", "/groups/@a")
    assert observe(a, mix, "b")["view"]["monitor"] == listening(groups="a")
    observe(b, other, "ab")
    click(a, mix, "b", "reset", "/monitor")
    assert observe(a, mix, "ab")["view"]["monitor"] == listening()
    a.call("view", **mix, settings=dict(strips="输入"))
    click(a, mix, "ab", "solo", "/tracks/@a")
    observe(a, mix, "a")
    other_key = scope(other)
    doc = b.call("view.read", **other_key)
    doc["document"]["states"]["monitor"] = dict(type="ct.mixer.monitor/listening", value=listening(mute="a"))
    b.call("view.write", **other_key, document=doc["document"], token=doc["token"])
    assert observe(b, other, "b")["view"]["monitor"] == listening(mute="a")
    observe(a, mix, "a")


def stems(c, space, target, folder, keys):
    """Exercise the mixer's own WAV writer across its 16,384-frame block boundary."""
    count = 16453
    args = dict(start=FIRST / RATE, duration=count / RATE, rate=RATE)
    task = c.call("job.start", space=space, id=target, name="stems", args=args)["job"]
    deadline = time.monotonic() + 10
    while (job := c.call("job.status", space=space, job=task))["status"] in ("queued", "running"):
        assert time.monotonic() < deadline, job
        time.sleep(.01)
    assert job["status"] == "ready" and not job["stale"], job
    assets = c.call("job.commit", space=space, job=task)["createdAssets"]
    assert len(assets) == 2
    folder.mkdir()
    files = {}
    for key, ident in zip("ab", assets):
        path = folder / f"stem-{key}.wav"
        c.call("asset.export", space=space, id=ident, path=str(path))
        check_wav(path.read_bytes(), key if key in keys else "", path.name, count=count)
        files[key] = sha(path)
    return dict(frames=count, files=files)


def independent(host, env, plugins, work, bundle, ids, pins, reference, *, mix="ab"):
    """A fresh recipient only gets the computation packages, MCP and the WAV encoder."""
    from client import Client, install_services

    home = work / ("recipient-" + bundle.name)
    clean = dict(env, CUTRANS_HOME=str(home))
    install_services(host, home, plugins, services=["mcp", "encode.wav"], env=clean)
    client = Client(host, mode="isolated")
    client.env = clean
    with client as c:
        c.call("env.import", path=str(bundle), environment=ENV)
        space = c.call("open", environment=ENV)["space"]
        assert not c.call("view.list", space=space)["views"]
        assert set(disk.packages(home)) == set(pins) | {"ct.mcp", "ct.wav"}
        assert output(c, space, ids, mix=mix) == reference
        r = c.call("observe", space=space, id=ids["downstream"], request=REQUEST)
        path = work / (bundle.name + ".wav")
        path.write_bytes(check_samples(r, mix))
        assert sha(path) == reference["mix"] == reference["downstream"]
        return dict(wav=sha(path), samples=COUNT * 2, packages=sorted(disk.packages(home)),
                    stems=stems(c, space, ids["mix"], work / ("stems-" + bundle.name), mix))


def edit(c, space, ids, bundle):
    """Reopen saved VIEWs. CUT edits must affect the work only when explicitly requested."""
    mix = named(space, ids, "mix", "author")
    tracks = named(space, ids, "tracks", "author")
    second = named(space, ids, "mix", "check")
    for view, label in ((mix, "solo"), (tracks, "focus"), (second, "mute")):
        assert not c.call("view.open", **scope(view), name=label)["warnings"]
    original = c.call("state", space=space)
    revision = original["revision"]

    def write(view, mutate):
        nonlocal revision
        record = c.call("read", space=space, id=view["id"])
        assert record["revision"] == revision
        mutate(record["value"])
        result = c.call("write", space=space, id=view["id"], revision=revision, values=record["value"])
        revision += 1
        assert result["revision"] == revision

    def undo():
        nonlocal revision
        c.call("undo", space=space)
        revision += 1
        assert c.call("state", space=space)["revision"] == revision

    def check():
        observe(c, mix, "a")
        observe(c, second, "b")
        observe(c, tracks, "a")
        output(c, space, ids)

    check()
    exported = stems(c, space, ids["mix"], bundle.parent / "stems-author", "ab")
    revision += 1
    undo()
    check()
    for view in (mix, tracks):
        write(view, lambda values: values["tracks"].reverse())
        check()
    # The new row has the same label, source and slot, but a fresh object key.
    def replace(values):
        del values["tracks"][1]["$id"]

    write(mix, replace)
    assert c.call("read", space=space, id=mix["id"])["value"]["tracks"][1]["$id"] != "a"
    for view in (mix, second):
        observe(c, view, "ab")
    output(c, space, ids)
    undo()
    check()
    # Remove the consumer before deleting a published member.
    write(mix, lambda values: values["tracks"].pop())
    write(tracks, replace)
    assert not c.call("view.attach", **scope(tracks))["focus"]["keys"]
    assert not observe(c, tracks, "")["view"]["track"]
    output(c, space, ids, mix="b")
    for _ in range(4):
        undo()
    assert c.call("state", space=space)["comps"] == original["comps"]
    for path, value, heard in (("/tracks/@b/solo", True, "b"), ("/groups/@a/mute", True, "b"),
                               ("/stem", "b", "b"), ("/tracks/@b/mute", True, "a")):
        c.call("patch", space=space, id=mix["id"], revision=revision,
               patches=[dict(op="replace", path=path, value=value)])
        revision += 1
        if path == "/tracks/@b/mute":
            changed = output(c, space, ids, mix=heard)
            observe(c, second, "")
            c.call("env.export", space=space, path=str(bundle), includePackages=True)
        else:
            output(c, space, ids, mix=heard)
            observe(c, mix, "")
        undo()
    assert c.call("state", space=space)["comps"] == original["comps"]
    return dict(revision=revision, changed=changed, originalRestored=True, stems=exported)


def desktop(gui, env, work, proof, connect, ids, revision, name, press=None):
    """Measure the published desktop frame, then verify the geometry again at the click."""
    editor = FADERS if name == "mix" else TRACKS
    probe = name == "mix" and press is None
    label = "measure" if probe else name
    before, ready, playing = (work / f"{label}-{key}" for key in ("before", "ready", "playing"))
    steps = ["resize:1300x820", "live:0.45", f"targets:{ready}", "live:1.6", f"targets:{before}", "live:0.4"]
    if not probe:
        action = "at:" + press if name == "mix" else "id:view/field/solo"
        steps += [action, "live:0.35", "id:transport/play", "live:0.2", f"targets:{playing}", "live:2"]
    shot = (work if probe else proof) / f"monitor-{label}.png"
    args = [gui, "--studio", "--environment", ENV, "--id", str(ids[name]), "--silent",
            "--nanoui-dark" if name == "mix" else "--nanoui-light",
            f"--nanoui-snapshot={shot}", "--nanoui-script=" + ";".join(steps)]
    with subprocess.Popen(args, cwd=work, env=env, stdout=subprocess.PIPE) as proc:
        try:
            targets(proc, ready)
            with connect("attach") as c:
                space = c.call("open", environment=ENV)["space"]
                stage, = [v for v in c.call("view.list", space=space)["views"] if v["id"] == ids[name]]
                view = dict(space=space, observer=stage["observer"], viewId=stage["viewId"])
                c.call("view.attach", **view)
                c.call("frame.watch", space=space, enabled=True)
                c.call("view.update", **view, states=dict(desktop=dict(type="ct.gui/desk",
                       value=dict(source=editor, aspect=-1))), focus=dict(path="/tracks", keys=["a"]))
                rows = {r["id"]: r for r in targets(proc, before)}
                if name == "mix":
                    box = surface(rows, "image/stage")
                    frame = next(r for r in c.call("frame.list", space=space)["frames"] if
                                 r["desktop"] and r.get("surface") == "image/stage" and r["id"] == ids[name] and
                                 r.get("editor") == editor and all(r[k] == view[k] for k in ("observer", "viewId")))
                    page = c.call("frame.targets", space=space, frame=frame["frame"],
                                  targetQuery=dict(key="/tracks/@a", action="monitor-solo"))
                    hit, = page["targets"]
                    at = point(box, (hit["x"] + hit["w"]/2) / frame["width"],
                               (hit["y"] + hit["h"]/2) / frame["height"])
                    if not probe:
                        assert press == at, (press, at)
                else:
                    assert rows["view/field/solo"]["available"] and not rows["view/field/solo"]["selected"]
                c.call("frame.watch", space=space, enabled=False)
                if not probe:
                    targets(proc, playing)
                    stream, = wait(proc, lambda: c.call("playback.list")["sessions"], "GUI playback")
                    assert stream["monitor"]["editor"] == editor and stream["id"] == ids[name], stream
                    assert all(stream["monitor"][k] == view[k] for k in ("observer", "viewId"))
                    wait_frames(c, stream["session"], RATE // 2)
                    observe(c, dict(view, editor=editor, id=ids[name]), "a")
                    output(c, space, ids)
                    stopped = device(c.call("playback.stop", session=stream["session"]), "a", first=0)
            result = json.loads(proc.communicate(timeout=15)[0])
            assert not proc.returncode and not result["message"] and result["revision"] == revision, result
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=10)
    if probe:
        return at
    assert str(result["audio"]["checksum"]) == stopped["checksum"]
    assert result["audio"]["output_frames"] == stopped["outputFrames"]
    assert result["callbacks"] == stopped["callbacks"]
    return dict(click=action, screenshot=sha(shot), device=stopped, gui=result["audio"])


def run(base, plugins, work, proof, trial_bin=None):
    from client import Client, install_services

    gui = trial_bin / binary.name if trial_bin else base / app / binary
    host = trial_bin / headless.name if trial_bin else base / app / headless
    runtime = base / "Runtime" / compiler
    frozen = json.loads((base / "frozen.json").read_bytes())
    if not trial_bin:
        assert sha(gui) == frozen["binary"] and sha(host) == frozen["headless"]
    assert sha(runtime) == frozen["compiler"]
    assert sha(base / "SDK/client.py") == frozen["sdk"]["client.py"]
    report = dict(desktop=sha(gui), host=sha(host), runtime=sha(runtime), sdk=frozen["archive"],
                  version="trial" if trial_bin else frozen["version"])
    home = work / "author"
    env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/",
               CUTRANS_HOME=str(home), CUTRANS_RUNTIME=str(runtime), CUTRANS_PROVIDERS="{}")
    services = install_services(host, home, plugins, env=env, services=["mcp", "gui", "encode.wav"])

    def connect(mode):
        client = Client(host, mode=mode)
        client.env = env
        return client

    folder = home / "Environments" / ENV
    clean, changed = work / "listening", work / "output"
    with Peer(dict(exe=host, settings=dict(cwd=work, env=env)), "serve") as owner:
        editors = [editor.split("/")[0] for editor in (FADERS, MATRIX, SPATIAL, TRACKS)]
        installed = install_packages(owner, plugins, "ct.decode.audio", "ct.rack", *editors)
        report["packages"] = {name: sha(plugins / (name + ".cti")) for name in sorted(installed | set(services))}
        space, ids = fixture(owner, work)
        stamp = disk.stamp(folder)
        original = disk.read(folder)
        pins, revision = original["packages"], original["revision"]
        assert not set(pins).intersection(editors + ["ct.mixer.monitor"])
        with connect("attach") as a, connect("attach") as b:
            reference = output(a, space, ids)
            report.update(ids=ids, revision=revision, wav=reference, streams={})
            for name in ("mix", "tracks"):
                left, right = [named(space, ids, name, who) for who in ("author", "check")]
                print("核对", left["editor"], "两位观察者及作品播放", flush=True)
                report["streams"][name] = live(a, b, left, right, ids, revision)
                if name == "mix":
                    shared(a, b, left, right)
                    b.call("view.save", **scope(right), name="mute")
                    mix, other = left, right
                else:
                    a.call("view", **left, settings=dict(track="a", solo=True))
                    b.call("view", **right, settings=dict(track="b", solo=True))
                    observe(a, left, "a")
                    observe(b, right, "b")
                    observe(a, mix, "a")
                    observe(b, other, "b")
                a.call("view.save", **scope(left), name="solo" if name == "mix" else "focus")
                assert output(a, space, ids) == reference
            a.call("view.flush")
            state = a.call("state", space=space)
            assert state["comps"] == original["comps"] and state["revision"] == revision and state["packages"] == pins
            exported = b.call("env.export", space=space, path=str(clean), includePackages=True)
            assert exported["packages"] == pins and not (clean / "Views").exists()
            assert disk.stamp(folder) == stamp
    print("核对独立用户导出和舞台播放", flush=True)
    report["recipient"] = independent(host, env, plugins, work, clean, ids, pins, reference)
    args = (gui, env, work, proof, connect, ids, revision)
    press = desktop(*args, "mix")
    report["gui"] = dict(mix=desktop(*args, "mix", press), tracks=desktop(*args, "tracks"))
    assert disk.stamp(folder) == stamp
    report["unchangedFiles"] = len(stamp)
    print("核对进程重开、重排、删除、显式输出编辑和撤销", flush=True)
    with connect("isolated") as c:
        space = c.call("open", environment=ENV)["space"]
        report["cut"] = edit(c, space, ids, changed)
        assert c.call("env.flush", space=space)["savedRevision"] == report["cut"]["revision"]
    assert disk.read(folder)["comps"] == original["comps"]
    report["explicitOutput"] = independent(host, env, plugins, work, changed, ids, pins,
                                           report["cut"]["changed"], mix="a")
    assert report["explicitOutput"]["wav"] != report["recipient"]["wav"]
    assert report["cut"]["stems"] == report["recipient"]["stems"]
    for key in "ab":
        same = report["explicitOutput"]["stems"]["files"][key] == report["recipient"]["stems"]["files"][key]
        assert same == (key == "a"), key
    return report


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("请保留 Python 断言")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, default=release)
    parser.add_argument("--plugins", type=Path)
    parser.add_argument("--trial-bin", type=Path, help="Use both pre-freeze executables with the selected SDK and runtime")
    args = parser.parse_args()
    base = args.release.resolve(strict=True)
    plugins = (args.plugins or base / "Plugins").resolve(strict=True)
    sys.path.insert(0, str(base / "SDK"))
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    if args.trial_bin:
        proof /= "trial"
        proof.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as temp:
        report = run(base, plugins, Path(temp), proof, args.trial_bin.resolve() if args.trial_bin else None)
    save(proof / "monitoring.json", report)
    print("PASS 混音和分轨监听、图内开关、两位观察者、设备样本、下游与独立导出", proof)
