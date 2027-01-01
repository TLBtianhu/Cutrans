"""Separate desktop output preparation from first-block rendering.

Run on a signed release, without concurrent playback. The warmup desktop
never requests a playback stream. The offline process never starts an output.
Compare with device_reuse.py using the same synthetic PCM and idle interval.
"""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from playback import monitoring as m
from playback.audio_meter import desktop_audio, now_ns
from playback.device_reuse import samples
from performance.desktop_actions import background
from service_fixture import install_packages
from freeze import save, sha


def decoder(connection, path, frames):
    """Same PCM, independent cursors. Only the media index may be reused."""
    request = dict(t=0, rate=m.RATE, frames=frames)
    # Bring up the same plugin and WAV transport without a media asset.
    # A fresh process below keeps the real first decode independent.
    with connection() as c:
        space = c.call("blank")["space"]
        empty = c.call("create", space=space, plugin="ct.decode.audio")["id"]
        start = now_ns()
        silent = c.call("observe", space=space, id=empty, request=request, stats=True)
        empty_ns = now_ns() - start
        wav = base64.b64decode(silent["audio"], validate=True)
        assert silent["channels"] == 2 and wav[wav.index(b"data", 12) + 8:] == bytes(frames * 8)
        r = c.call("runtime.resources")
        assert r["requests"] == r["device"]["generation"] == 0
    with connection() as c:
        name = "声源独读取样"
        c.call("env.create", environment=name)
        space = c.call("open", environment=name)["space"]
        aid = c.call("asset.import", space=space, path=str(path))["id"]
        cursors = [c.call("create", space=space, plugin="ct.decode.audio", values=dict(asset=aid))["id"]
                   for _ in range(3)]
        reference = b"".join(struct.pack("<f", m.sample(i, "a") / 32768) for i in range(frames))

        def sample(index):
            start = now_ns()
            reply = c.call("observe", space=space, id=cursors[index], request=request, stats=True)
            ns = now_ns() - start
            assert reply["channels"] == 1 and reply["stats"]["samples"][0]["id"] == cursors[index]
            wav = base64.b64decode(reply["audio"], validate=True)
            assert wav[wav.index(b"data", 12) + 8:] == reference
            r = c.call("runtime.resources", instances="all")
            assert not r["device"]["generation"] and r["entries"][0]["kind"] == "media-index/1"
            return dict(roundtripNs=ns, **{k: r[k] for k in ("requests", "creates", "hits", "idle")})

        cold, reused = sample(0), sample(1)
        assert reused["hits"] == cold["hits"] + 1 and reused["creates"] == cold["creates"]
        assert c.call("runtime.trim")["idle"] == 0
        rebuilt = sample(2)
        assert rebuilt["creates"] == reused["creates"] + 1
        return dict(noAssetNs=empty_ns, cold=cold, reused=reused, rebuilt=rebuilt,
                    sha256=hashlib.sha256(reference).hexdigest())


def retarget(desktop, connect, env, work, cut, ids):
    """Follow the window's ticket via MCP, then edit before Play."""
    before, changed, resized = (work / name for name in ("first", "changed", "resized"))
    target = ids["downstream"]
    steps = ["live:0.4", f"targets:{before}", "live:1.5", f"id:composition/{target}",
             "live:0.4", f"targets:{changed}", "live:1", "resize:1080x720", f"targets:{resized}",
             "live:1.5", "id:transport/play", "live:0.3", "id:transport/pause"]
    cmd = [desktop, "--studio", "--silent", "--environment", m.ENV, "--id", str(cut),
           "--nanoui-dark", f"--nanoui-snapshot={work / 'retarget.png'}", "--nanoui-script=" + ";".join(steps)]
    with subprocess.Popen(cmd, cwd=work, env=env, stdout=subprocess.PIPE) as proc:
        try:
            m.targets(proc, before)
            with connect("attach") as c:
                space = c.call("open", environment=m.ENV)["space"]

                def record(item):
                    rec, = c.call("job.list", space=space)["jobs"]
                    assert rec["id"] == item and rec["kind"] == "prepare" and rec["phase"] == "sample", rec
                    assert rec["status"] == "prepared", rec
                    return rec

                old = record(cut)
                m.targets(proc, changed)
                new = record(target)
                assert old["job"] != new["job"]
                m.targets(proc, resized)
                assert record(target) == new
                assert not c.call("playback.list")["sessions"]
                # This changes a nested input. Replaying the prepared block
                # would leak the old right channel into the first callback.
                patch = c.call("patch", space=space, id=ids["mix"], revision=new["baseRevision"],
                               patches=[dict(op="replace", path="/tracks/@b/mute", value=True)])
                assert patch["revision"] == new["baseRevision"] + 1
            reply = json.loads(proc.communicate(timeout=20)[0])
            assert proc.returncode == 0 and not reply["message"], reply
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
    final = reply["preparation"]
    assert final["job"] == new["job"] and final["revision"] == patch["revision"]
    assert reply["id"] == target and not reply["playbackSession"]
    stream = desktop_audio(reply["audio"])
    return dict(before=old, changed=new, afterEdit=final, stream=stream, checksum=samples(stream, 0, "a"))


def run(base, work, idle):
    sys.path.insert(0, str(base / "SDK"))
    from client import Client, install_services

    app, = base.glob("*.app")
    manifest = json.loads((base / "frozen.json").read_bytes())
    desktop, host, runtime = app / m.binary, app / m.headless, base / "Runtime" / m.compiler
    assert sha(desktop) == manifest["binary"] and sha(host) == manifest["headless"]
    assert sha(runtime) == manifest["compiler"] and sha(base / "SDK/client.py") == manifest["sdk"]["client.py"]
    subprocess.run(["codesign", "--verify", "--deep", "--strict", app], check=True)
    proof = Path(os.environ["CUTRANS_PROOF_DIR"]) / "prepare.json"
    report = dict(version=manifest["version"], desktop=sha(desktop), headless=sha(host), runtime=sha(runtime),
                  sdk=manifest["archive"], script=sha(Path(__file__)), idleSeconds=idle, passed=False)
    plugins, home = base / "Plugins", work / "home"
    env = dict(os.environ, HOME=str(work), TMPDIR=str(work) + "/", CFFIXED_USER_HOME=str(work),
               CUTRANS_HOME=str(home), CUTRANS_RUNTIME=str(runtime), CUTRANS_PROVIDERS="{}")
    install_services(host, home, plugins, env=env, services=["mcp", "gui", "encode.wav"])

    def connection(mode="isolated"):
        c = Client(host, mode=mode)
        c.env.update(env)
        return c

    def gap():
        print("Idle interval", time.time(), "UTC", time.strftime("%H:%M:%S", time.gmtime()), flush=True)
        before = now_ns()
        time.sleep(idle)
        return dict(gapNs=now_ns() - before, background=background())

    with connection() as c:
        install_packages(c, plugins, "ct.decode.audio", "ct.rack", "ct.tracks", "ct.mixer.faders", "ct.edit")
        space, ids = m.fixture(c, work)
        cut = c.call("create", space=space, plugin="ct.edit", values=dict(duration=12,
                     tracks=[dict(clips=[dict(source=ids["mix"], duration=12)])]))["id"]
        assert not c.call("env.flush", space=space)["pending"]
        report["inputs"] = [sha(work / name) for name in ("a.wav", "b.wav")]
    stamp = m.disk.stamp(home / "Environments" / m.ENV)
    empty = subprocess.check_output([desktop, "--studio", "--silent", f"--nanoui-snapshot={work / 'empty.png'}",
                                     "--nanoui-script=live:0.3"], cwd=work, env=env, timeout=30)
    blank = json.loads(empty)
    assert blank["preparation"] is None
    report["empty"] = blank["device"]
    assert report["empty"]["generation"] == report["empty"]["creates"] == report["empty"]["callbacks"] == 0

    # First-block request is identical to render_audio.zig. This includes
    # MCP, WAV packaging and transport, so report it as a separate roundtrip.
    offline = report["offline"] = gap()
    with connection() as c:
        space = c.call("open", environment=m.ENV)["space"]
        frames = 3072
        request = dict(signal="audio", rate=m.RATE, frames=frames, t=0)
        offline["roundtripNs"] = []
        for _ in range(2):
            start = now_ns()
            result = c.call("observe", space=space, id=cut, request=request, stats=True)
            offline["roundtripNs"].append(now_ns() - start)
            assert result["channels"] == 2 and any(int(row["id"]) == cut for row in result["stats"]["samples"])
            wav = base64.b64decode(result["audio"], validate=True)
            pos = wav.index(b"data", 12) + 8
            assert struct.unpack_from("<I", wav, pos - 4)[0] == frames * 8
            pcm = wav[pos:pos + frames * 8]
            assert pcm == m.expected("ab", 0, frames)
            offline["sha256"] = hashlib.sha256(pcm).hexdigest()
        offline["device"] = c.call("runtime.resources")["device"]
        assert offline["device"]["generation"] == 0
    save(proof, report)
    print("Offline first / repeat (ns)", offline["roundtripNs"], flush=True)
    # Reopen before the individual decoder probes. Process-local decode state
    # is gone but any native code the runtime has already compiled is usable.
    with connection() as c:
        space = c.call("open", environment=m.ENV)["space"]
        start = now_ns()
        reopened = c.call("observe", space=space, id=cut, request=request, stats=True)
        offline["reopenNs"] = now_ns() - start
        assert reopened["audio"] == result["audio"] and not c.call("runtime.resources")["device"]["generation"]
    report["decoder"] = decoder(connection, work / "a.wav", frames)
    save(proof, report)
    device = report["prewarm"] = gap()
    cmd = [desktop, "--studio", "--silent", "--environment", m.ENV, "--id", str(cut),
           "--nanoui-dark", f"--nanoui-snapshot={work / 'idle.png'}", "--nanoui-script=live:1"]
    launch = now_ns()
    result = json.loads(subprocess.check_output(cmd, cwd=work, env=env, timeout=30))
    d = result["device"]
    preparation = result["preparation"]
    device.update(device=d, launchToRequestNs=d["requestedNs"] - launch, audio=result["audio"],
                  preparation=preparation)
    save(proof, report)
    assert not result["message"] and not result["playbackSession"] and result["id"] == cut
    assert not result["callbacks"] and result["time"] == 0 and d["streams"] == 0
    assert preparation and preparation["id"] == cut and preparation["status"] == "prepared"
    assert preparation["phase"] == "sample" and preparation["sampleNs"] > 0
    assert preparation["revision"] == preparation["baseRevision"]
    assert d["generation"] == d["starts"] == d["creates"] == 1 and d["callbacks"] > 0
    assert d["startedNs"] >= d["startNs"] and d["firstCallbackNs"] is not None
    assert not d["error"] and device["launchToRequestNs"] > 0
    assert m.disk.stamp(home / "Environments" / m.ENV) == stamp
    report["retarget"] = retarget(desktop, connection, env, work, cut, ids)
    report["passed"] = True
    save(proof, report)
    print("Output startup / platform call (ns)", d["startedNs"], d["startedNs"] - d["startNs"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, default=m.release)
    parser.add_argument("--idle-seconds", type=int, default=40)
    args = parser.parse_args()
    if args.idle_seconds < 0 or not __debug__:
        parser.error("Use a nonnegative idle interval and enable Python assertions.")
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        run(args.release.resolve(strict=True), Path(tmp), args.idle_seconds)
