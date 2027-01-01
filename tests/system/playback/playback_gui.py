"""Exercise the real NanoUI stage and CoreAudio callback with an isolated tone."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from playback.playback import ROOT, fixture

sys.path.insert(0, str(ROOT / "tools"))
from freeze import app, binary, compiler, release, verify
import disk
from service_fixture import prepare_services


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("desktop", type=Path, nargs="?", default=release / app / binary)
    args = parser.parse_args()
    exe = args.desktop.resolve()
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        work = Path(tmp)
        home = work / "audio"
        env = dict(os.environ, HOME=tmp, CFFIXED_USER_HOME=tmp, TMPDIR=tmp + "/", CUTRANS_HOME=str(home))
        sdk = ROOT / "sdk"
        if exe.is_relative_to(release):
            verify()
            sdk = release / "SDK"
            env["CUTRANS_RUNTIME"] = str(release / "Runtime" / compiler)
        sys.path.insert(0, str(sdk))
        # The hidden inspector returns an audio observation when it reports
        # the new composition. The actual playback path consumes PCM.
        prepare_services(exe, home, env=env, services=["gui", "encode.wav"])
        media, tone = fixture(work, env, sdk)
        common = [exe, "--environment", "示波"]
        subprocess.run([*common, "--install", media, "--install", tone, "--create", "test.tone",
                        "--nanoui-hidden"], check=True, env=env, cwd=work, stdout=subprocess.DEVNULL)
        path = home / "Environments/示波"
        def stamp():
            return disk.stamp(path)
        before = stamp()
        reports = {"desktop": hashlib.sha256(exe.read_bytes()).hexdigest()}

        def stage(name, script, keep=False, revision=1):
            out = (proof if keep else work) / (name + ".png")
            cmd = [*common, "--studio", "--id", "1", "--silent", "--nanoui-dark",
                   f"--nanoui-snapshot={out}", "--nanoui-script=wait:0.5;" + script]
            result = json.loads(subprocess.check_output(cmd, cwd=work, env=env, timeout=60))
            print(name, result, flush=True)
            assert result["revision"] == revision and result["id"] == 1 and not result["message"], result
            if revision == 1:
                assert stamp() == before, "播放和定位不应更改磁盘内容"
            reports[name] = result
            return result

        idle = stage("idle", "")
        assert idle["callbacks"] == 0 and idle["time"] == 0, idle
        jump = "id:transport/seek;type:2;key:enter"
        seek = stage("seek", jump)
        assert abs(seek["time"] - 2) < 0.02 and seek["callbacks"] == 0, seek
        play = stage("stage-audio", "click:播放;live:1.5;click:暂停", keep=True)
        assert play["peak"] > 0 and play["callbacks"] > 0 and play["time"] >= 1.2, play
        assert play["underruns"] == 0, play
        tabs = stage("tabs", "click:播放;live:0.3;click:完整编辑器;live:0.3;click:CUT;live:0.3;"
                     "click:分组与素材;live:0.3;click:后台任务;live:0.3;click:预览与编辑;live:0.3;click:暂停")
        assert tabs["audio"]["output_frames"] >= 72000 and tabs["audio"]["switches"] == 0, tabs
        assert tabs["audio"]["missing_frames"] == 0, tabs
        reset = stage("reset", jump + ";id:transport/reset")
        assert reset["time"] == 0 and reset["callbacks"] == 0, reset
        reports["navigation_unchanged"] = True
        change = stage("edit", "click:播放;live:0.4;id:field/gain;type:0.03;key:enter;live:0.5;click:暂停",
                       revision=2)
        assert change["peak"] > play["peak"] * 2.8 and change["underruns"] == 0, change
        assert change["audio"]["switches"] == 1 and change["audio"]["first_update_frame"] > 0, change
        saved = disk.read(path)
        assert saved["revision"] == 2 and saved["comps"]["1"]["values"] == {"gain": 0.03}, saved
        (proof / "playback-gui.json").write_text(json.dumps(reports, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
