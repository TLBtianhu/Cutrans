"""Compare implicit and explicit audio selection in isolated MCP and NanoUI sessions."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services
from playback.playback import ROOT, fixture

sys.path.insert(0, str(ROOT / "tools"))
from freeze import app, binary, compiler, headless, release, save, sha, verify


def exercise(work, home, host, desktop, sdk_root):
    env = dict(os.environ, HOME=str(work), TMPDIR=str(work) + "/", CFFIXED_USER_HOME=str(work),
               CUTRANS_HOME=str(home))
    media, tone = fixture(work, env, sdk_root)
    sdk = work / "SDK"
    sys.path.insert(0, str(sdk))
    from client import Client, ToolError

    def pack(source, *libs):
        path = work / (source.name + ".cti")
        cmd = [sys.executable, "-B", sdk / "pack.py", source, path]
        for lib in libs:
            cmd.extend(["--lib", lib])
        subprocess.run(cmd, check=True, cwd=work, env=env, stdout=subprocess.DEVNULL)
        return str(path)

    tracks = sdk / "deps/ct.multitrack"
    original = work / "bench.stereo"
    shutil.copytree(ROOT / "examples/compositions/stereo", original)
    # Separate this example's producer and player to test the external-only
    # case. The unmodified original is installed later as a second provider.
    plain = work / "bench.raw"
    plain.mkdir()
    manifest = json.loads((original / "plugin.json").read_text())
    # The opaque projection has no selected player until the user resolves
    # the ambiguity. Keep Play available to surface the choice explicitly.
    manifest.update(name=plain.name, presentation={"transport": True})
    manifest.pop("player")
    (plain / "plugin.json").write_text(json.dumps(manifest))
    code = (original / "plugin.c").read_text()
    (plain / "plugin.c").write_text(code[:code.index("CTV ct_play(")])

    def external(name, missing=False):
        adapter = work / name
        adapter.mkdir()
        deps = ["ct.multitrack"] + (["demo.scale"] if missing else [])
        (adapter / "plugin.json").write_text(json.dumps(dict(
            name=name, title=name, abi=46, requires=deps, player={"for": "ct.multitrack", "as": "audio"})))
        # A distinctive, exactly representable level proves which provider ran.
        (adapter / "plugin.c").write_text("""
#include "audio/PCM.h"
CTV ct_play(CT *c, CTV v) {
    CTAudioWindow w;
    if (!ct_audio_window(c,c->request,&w)) return NULL;
    void *data = NULL;
    CTV pcm = c->buffer(c,ct_pcm_size(w.frames,1),&data);
    if (!pcm || !data) return NULL;
    for (int i=0; i<w.frames; i++) ((float*)data)[i] = 0.125f;
    return ct_audio_value(c,pcm,1,0);
}
""")
        return pack(adapter, tracks, *([sdk / "example/demo.scale"] if missing else []))

    report = {}
    prepare_services(host, home)
    client = Client(host, home=home, mode="isolated")
    client.env.update(env)
    with client as c:
        for archive in (media, tone, pack(tracks), pack(plain, tracks), external("a.incomplete", True)):
            c.call("install", path=str(archive))
        c.call("env.create", environment="players")
        space = c.call("open", environment="players")["space"]

        def create(plugin):
            return c.call("create", space=space, plugin=plugin)["id"]

        def reject(item, error, **kw):
            try:
                c.call("playback.start", space=space, id=item, silent=True, **kw)
            except ToolError as exc:
                assert exc.payload["err"] == error, exc
                assert not c.call("playback.list")["sessions"]
                return exc.payload["message"]
            raise AssertionError("unexpected playback")

        def check(item, expected, **kw):
            start = c.call("playback.start", space=space, id=item, silent=True, **kw)
            assert start["player"] == expected, start
            time.sleep(.25)
            stop = c.call("playback.stop", session=start["session"])
            assert stop["player"] == expected and stop["peak"] > 0 and stop["underruns"] == 0, stop
            return dict(player=stop["player"], peak=stop["peak"], frames=stop["outputFrames"])

        direct = create("test.tone")
        report["direct"] = check(direct, "")
        report["explicitNative"] = check(direct, "test.tone", player="test.tone")
        raw = create(plain.name)
        report["missing"] = reject(raw, "NoAudio")
        reject(raw, "MissingDependency", player="a.incomplete")
        c.call("install", path=external("a.external"))
        report["unique"] = check(raw, "a.external")
        c.call("install", path=pack(original, tracks))
        own = create(original.name)
        report["own"] = check(own, original.name)
        report["override"] = check(own, "a.external", player="a.external")
        assert report["own"]["peak"] == .0625 and report["override"]["peak"] == .125
        reject(own, "PlayerFormatMismatch", player="test.tone")
        reject(own, "MissingPlayer", player="ct.multitrack")
        reject(own, "MissingPlayer", player="")
        message = reject(raw, "AmbiguousPlayer")
        assert "a.external" in message and original.name in message and "a.incomplete" not in message
        report["ambiguous"] = message
        assert c.call("observe", space=space, id=own)["transport"] == "opaque"
        assert c.call("observe", space=space, id=own, player=original.name)["transport"] == "audio"
        assert "a.external" not in c.call("state", space=space)["packages"]
        assert not c.call("env.flush", space=space)["pending"]

    def stage(item, script):
        cmd = [desktop, "--studio", "--environment", "players", "--id", str(item), "--silent",
               "--nanoui-script=wait:0.4;" + script, f"--nanoui-snapshot={work}/preview.png"]
        result = json.loads(subprocess.check_output(cmd, cwd=work, env=env, timeout=30))
        return {k: result[k] for k in ("peak", "callbacks", "underruns", "message")}

    play = "id:transport/play;live:0.5;id:transport/pause"
    report["guiOwn"] = stage(own, play)
    report["guiAmbiguous"] = stage(raw, "id:transport/play")
    report["guiSelected"] = stage(raw, "id:stage/next;" + play)
    assert report["guiOwn"]["peak"] == .0625 and report["guiSelected"]["peak"] == .125, report
    for key in ("guiOwn", "guiSelected"):
        assert report[key]["callbacks"] and not report[key]["underruns"] and not report[key]["message"], report
    # The window explains the choice in words and still names every candidate.
    message = report["guiAmbiguous"]["message"]
    assert "多个播放器" in message and "a.external" in message and original.name in message, message
    assert report["guiAmbiguous"]["callbacks"] == 0
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", type=Path, default=release / app / headless)
    parser.add_argument("--desktop", type=Path, default=release / app / binary)
    parser.add_argument("--runtime", type=Path, default=release / "Runtime" / compiler)
    args = parser.parse_args()
    host, desktop, runtime = (p.resolve() for p in (args.host, args.desktop, args.runtime))
    sdk = ROOT / "sdk"
    if any(p.is_relative_to(release) for p in (host, desktop, runtime)):
        verify()
        sdk = release / "SDK"
    os.environ["CUTRANS_RUNTIME"] = str(runtime)
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        work = Path(tmp)
        report = exercise(work, work / "home", host, desktop, sdk)
        report.update(host=sha(host), desktop=sha(desktop), runtime=sha(runtime))
        print(report)
        save(Path(os.environ["CUTRANS_PROOF_DIR"]) / "players.json", report)


if __name__ == "__main__":
    main()
