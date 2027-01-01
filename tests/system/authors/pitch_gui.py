"""Exercise playback and note editing on the signed NanoUI desktop in a new home."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services
from playback.audio_meter import check_pcm, live_revision
from authors.pitch import ROOT, ENVIRONMENT, FS, ORIGIN, build, check_tuning, decode, request, sha

sys.path.insert(0, str(ROOT / "tools"))
from freeze import app, binary, compiler, headless, release, verify
import disk


def check(work, proof, kernel, gui, cli, runtime, sdk):
    record = verify() if any(p.is_relative_to(release) for p in (gui, cli, runtime, sdk)) else None
    packages = build(work, sdk, kernel)
    home = work / "profile"
    env = dict(os.environ, HOME=str(work), TMPDIR=str(work) + "/", CFFIXED_USER_HOME=str(work),
               CUTRANS_HOME=str(home), CUTRANS_RUNTIME=str(runtime))
    from client import Client
    report = dict(version=record["version"] if record else "development", gui=sha(gui.read_bytes()),
                  headless=sha(cli.read_bytes()), runtime=sha(runtime.read_bytes()),
                  packages={p.stem: sha(p.read_bytes()) for p in packages})

    prepare_services(cli, home, env=env)
    def session():
        c = Client(cli, home=home, mode="isolated")
        c.env.update(env)
        return c

    def call(operation, **args):
        return c.call(operation, space=space, **args)

    def render(start=ORIGIN + FS, frames=FS // 4):
        q = request(start, frames)
        return decode(call("observe", id=target, request=q), q)

    with session() as c:
        for archive in packages:
            assert c.call("install", path=str(archive))["name"] == archive.stem
        c.call("env.create", environment=ENVIRONMENT)
        space = c.call("open", environment=ENVIRONMENT)["space"]
        tone = call("create", plugin="test.vowel32")["id"]
        target = call("create", plugin="test.pitch32", values={"source": tone})["id"]
        job = call("job.start", id=target, name="analyze", args={})["job"]
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            job_state = call("job.status", job=job)
            if job_state["status"] not in ("queued", "running"):
                break
            time.sleep(.02)
        assert job_state["status"] == "ready" and not job_state["stale"], job_state
        call("job.commit", job=job)
        changes = [dict(op="replace", path="/notes/@head/shift", value=1.25)]
        call("patch", id=target, patches=changes, revision=call("state")["revision"])
        initial = call("read", id=target)
        revision = initial["revision"]
        before = render()
        reference = render(13 * FS, 8 * FS)
        check_tuning(before, FS, 1.25)
        report["before"] = dict(revision=revision, audio=sha(before), shift=1.25)

    def stage(label, script):
        png = proof / ("pitch-" + label + ".png")
        cmd = [gui, "--studio", "--silent", "--environment", ENVIRONMENT, "--id", str(target),
               "--nanoui-dark", f"--nanoui-snapshot={png}", "--nanoui-script=wait:0.5;" + script]
        result = json.loads(subprocess.check_output(cmd, env=env, cwd=work, timeout=90))
        print(label, result, flush=True)
        assert png.stat().st_size > 10000 and not result["message"] and result["id"] == target, result
        stats = result["audio"]
        assert stats["underruns"] == stats["missing_frames"] == stats["max_gap_frames"] == 0, stats
        report[label] = result
        return result

    path = home / "Environments" / ENVIRONMENT
    stamp = disk.stamp(path)
    seek = "click:跳到秒;type:13;key:enter;"
    preview = stage("preview", seek + "click:播放;live:1.2;click:暂停;")
    assert preview["revision"] == revision and disk.stamp(path) == stamp
    assert preview["callbacks"] > 0 and preview["peak"] > 0 and preview["time"] > 14, preview
    initial_stats = preview["audio"]
    n = initial_stats["output_frames"]
    initial_stats["reference_checksum"] = check_pcm(initial_stats["checksum"], n, reference[:4*n])
    change = stage("edit", seek + "click:前半段;click:播放;live:0.5;click:1.25;type:4;key:enter;live:0.8;click:暂停;")
    assert change["revision"] == revision + 1 and change["callbacks"] > 0 and change["peak"] > 0, change
    with session() as c:
        space = c.call("open", environment=ENVIRONMENT)["space"]
        actual = call("read", id=target)
        expected = initial["value"]
        assert expected["notes"][0]["$id"] == "head"
        expected["notes"][0]["shift"] = 4
        assert actual["revision"] == revision + 1 and actual["value"] == expected
        after = render()
        assert after != before
        check_tuning(after, FS, 4)
        stats = change["audio"]
        cut = stats["first_update_frame"]
        n = stats["output_frames"]
        assert stats["switches"] == 1 and 0 < cut < n, stats
        expected_pcm = live_revision(reference, render(13 * FS + cut, n - cut), stats)
        stats["reference_checksum"] = check_pcm(stats["checksum"], n, expected_pcm)
        report["after"] = dict(revision=actual["revision"], audio=sha(after), shift=4)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kernel", type=Path, default=ROOT.parent / "调音插件开发")
    args = parser.parse_args()
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        os.environ["TMPDIR"] = tmp
        report = check(Path(tmp), proof, args.kernel.resolve(), release / app / binary, release / app / headless,
                       release / "Runtime" / compiler, release / "SDK")
        (proof / "pitch-gui.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
