#!/usr/bin/env python3
"""Exercise both real local soundbanks in a new profile using public SDK/MCP and NanoUI.

Run after tools/plugins/banks.py, in the same dev_task or pass --receipts. The report
keeps PCM hashes and interface evidence. No voice material is copied into the
factory package or public SDK.
"""
import argparse
import hashlib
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

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools"))
from plugins.banks import REI, TETO, PROBE, RATE, SOURCES, FIELD, VOICE, cli, install_banks, install_engine, observe, runtime, save, sha


def pcm(wav, rate, count):
    assert wav[:4] == b"RIFF" and wav[8:12] == b"WAVE"
    tag, channels, hz = struct.unpack_from("<HHI", wav, wav.index(b"fmt ") + 8)
    raw = wav[wav.index(b"data") + 8:]
    assert (tag, channels, hz, len(raw)) == (3, 1, rate, count * 4), (tag, channels, hz, len(raw))
    return raw


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def bare_install(release, base, packages):
    """Soundbank installation must work with just the declaring package."""
    home = base / "bare"
    host, env = runtime(release, base, home)

    def call(op, **args):
        row = json.dumps(dict(op=op, args=args)) + "\n"
        return json.loads(subprocess.check_output([host, "run", "--isolated"], env=env,
                                                  input=row, text=True, timeout=60))

    engine = call("install", path=str(release / "Plugins" / (VOICE + ".cti")))
    assert engine["name"] == VOICE
    install_banks(release, base, home, packages)
    names = sorted(item["name"] for item in call("plugins")["plugins"])
    assert set(names) == {VOICE, REI.name, TETO.name} and not call("service.list")["services"], names
    return names


def check(release, base, proof, packages, device):
    sys.path.insert(0, str(release / "SDK"))
    from client import ToolError, install_services
    root = base / "data"
    name = "双声库测试"
    exe = release / "Cutrans 0.46.app/Contents/MacOS/cutrans"
    report = dict(gui=sha(exe), host=sha(exe.with_name("cutrans-headless")), voices={}, menu=[])
    report["installedWithoutServices"] = bare_install(release, base, packages)
    def connection():
        return cli(release, base, root)
    def calc(bank):
        started = time.monotonic_ns()
        wav = observe(c, space, song)
        elapsed = (time.monotonic_ns()-started)/1e6
        raw = pcm(wav, RATE, RATE)
        values = [x for x, in struct.iter_unpack("<f", raw)]
        assert all(map(math.isfinite, values))
        power = math.sqrt(sum(x*x for x in values) / RATE)
        assert power > 1e-4, (bank.key, power)
        assert digest(wav) == packages[bank.name]["probeSha256"], (bank.key, "import result differs")
        return dict(key=bank.key, packageDigest=packages[bank.name]["digest"],
                    pcm=digest(raw), rms=power, firstObserveMs=elapsed)
    def check_chunks():
        tested = []
        for rate in (44100, 48000, 96000):
            whole = pcm(observe(c, space, song, 0, rate, rate), rate, rate)
            for first, frames in ((0, 511), (rate//8-121, 1024), (rate//2, 4096),
                                  (rate*7//8-300, 777), (rate//4+1, 1)):
                part = pcm(observe(c, space, song, first, frames, rate), rate, frames)
                assert whole[first*4:(first+frames)*4] == part, (rate, first, frames)
            tested.append(dict(rate=rate, windows=5, pcm=digest(whole)))
        return tested
    def inputs():
        return c.call("read", space=space, id=song)
    def choose(bank):
        current = inputs()
        return c.call("patch", space=space, id=song, revision=current["revision"],
                      patches=[dict(op="replace", path="/singer", value=bank.key)])
    def options(*banks):
        response = c.call("candidates", space=space, id=song, path="/singer")
        assert response["kind"] == "resource"
        items = {row["value"]:row for row in response["items"]}
        assert set(items) == {"", *(b.key for b in banks)}, items
        for bank in banks:
            row = items[bank.key]
            assert row["label"] == bank.title and row["format"] == FIELD
            assert row["avatar"] == "avatar.png" and row["preview"] == "试听.wav"
        report["menu"].append(list(items))
    def verify_saved(bank):
        flush = c.call("env.flush", space=space)
        assert flush["savedRevision"] == flush["revision"] and not flush["pending"]
        env = json.loads((root / "Environments" / name / "environment.json").read_bytes())
        selected = {b.name:env["plugins"][b.name] for b in SOURCES if b.name in env["plugins"]}
        assert selected == {bank.name:packages[bank.name]["digest"]}, selected
        assert env["assets"] == {} and inputs()["value"]["singer"] == bank.key
        return flush["revision"]
    def meter(bank, install=None):
        from playback.audio_meter import check_device, check_pcm, wait_frames
        session = c.call("playback.start", space=space, id=song, silent=True, t=0.0)["session"]
        try:
            first = wait_frames(c, session, RATE//4)
            if install:
                start = time.monotonic_ns()
                c.call("install", path=packages[install.name]["package"])
                elapsed = (time.monotonic_ns()-start) / 1e6
                after = c.call("playback.status", session=session)
                report["whilePlaying"] = dict(install=install.name, elapsedMs=elapsed,
                    beforeFrame=first["outputFrames"], afterFrame=after["outputFrames"])
            wait_frames(c, session, RATE//2)
        finally:
            status = c.call("playback.stop", session=session)
        check_device(status)
        assert status.get("firstUpdateFrame") is None, status
        metrics = {k: status[k] for k in ("rate", "callbacks", "outputFrames", "underruns",
                   "missingFrames", "peak", "firstUpdateFrame") if k in status}
        frames, rate = status["outputFrames"], status["rate"]
        ref = pcm(observe(c, space, song, 0, frames, rate), rate, frames)
        metrics["checksum"] = check_pcm(status["checksum"], frames, ref)
        report["voices"][bank.name]["device"] = metrics

    def switch_during_note(write):
        from playback.audio_meter import check_device, check_pcm, live_revision, now_ns, wait_frames, wait_update
        session = c.call("playback.start", space=space, id=song, silent=True, t=0.0)["session"]
        try:
            playing = wait_frames(c, session, RATE // 4)
            rate = playing["rate"]
            head = pcm(observe(c, space, song, 0, rate, rate), rate, rate)
            sent = now_ns()
            c.call("write", space=space, **write)
            wait_update(c, session, sent)
            wait_frames(c, session, rate * 2 // 3)
        finally:
            status = c.call("playback.stop", session=session)
        check_device(status)
        frames, at = status["outputFrames"], status["firstUpdateFrame"]
        assert status["switches"] == 1 and rate // 8 < at < min(frames, rate * 7 // 8), status
        tail = pcm(observe(c, space, song, at, frames - at, rate), rate, frames - at)
        assert head[at*4:frames*4] != tail
        previous = struct.unpack_from("<f", head, (at-1)*4)[0]
        following = struct.unpack_from("<f", tail)[0]
        mixed = live_revision(head, tail, status)
        n = status["firstBlendFrames"]
        segment = struct.unpack_from(f"<{n+1}f", mixed, (at-1)*4)
        hard = (previous,) + struct.unpack_from(f"<{n}f", tail)
        old = struct.unpack_from(f"<{n}f", head, at*4)
        # Compare at the SAME content frame. A natural pitch slope remains
        # even with no edit, so also measure the edit-induced difference.
        deviation = abs(segment[1] - old[0])
        assert deviation <= abs(following - old[0])/n + 1e-6
        def peak_step(values):
            return max(abs(x-y) for x,y in zip(values, values[1:]))
        return dict(frame=at, rate=rate, frames=frames, callbacks=status["callbacks"],
                    underruns=status["underruns"], missingFrames=status["missingFrames"],
                    blendFrames=n, blendMs=n * 1000/rate,
                    stepAtSwitch=abs(previous - segment[1]), hardSwitchStep=abs(previous - following),
                    firstEditDelta=deviation, hardEditDelta=abs(following-old[0]),
                    peakStepInBlend=peak_step(segment), peakStepWithoutBlend=peak_step(hard),
                    editToDeviceMs=(status["startedNs"] + status["firstUpdateNs"] - sent) / 1e6,
                    checksum=check_pcm(status["checksum"], frames, mixed))

    install_services(exe.with_name("cutrans-headless"), root, release / "Plugins", env=connection().env)
    with connection() as c:
        install_engine(c, release / "Plugins")
        c.call("env.create", environment=name)
        space = c.call("open", environment=name)["space"]
        song = c.call("create", space=space, plugin="ct.singing", values=PROBE)["id"]
        original = inputs()
        options()
        assert not any(pcm(observe(c, space, song), RATE, RATE))
        c.call("install", path=packages[REI.name]["package"])
        options(REI)
        assert inputs() == original
        choose(REI)
        report["voices"][REI.name] = calc(REI)
        report["voices"][REI.name]["windows"] = check_chunks()
        rev = verify_saved(REI)
        if device:
            meter(REI, install=TETO)
        else:
            c.call("install", path=packages[TETO.name]["package"])
        options(*SOURCES)
        assert verify_saved(REI) == rev
        assert calc(REI)["pcm"] == report["voices"][REI.name]["pcm"]
        try:
            c.call("patch", space=space, id=song, revision=rev,
                   patches=[dict(op="replace", path="/singer", value="local.adachi-rei/unknown")])
        except ToolError as exc:
            report["badKey"] = str(exc)
        else:
            raise AssertionError("未拦截不存在的声库对象")
        assert verify_saved(REI) == rev

    env = connection().env
    choice = TETO.key.replace("/", "%2F")
    for theme in ("dark", "light"):
        script = ["id:tab/inspector", "id:field/singer", "live:0.25",
                  f"targets:{base}/options.json", f"snap:{proof}/banks33-{theme}-menu.png"]
        if theme == "light":
            script += [f"id:option/singer/{choice}", "live:0.25"]
        cmd = [exe, "--studio", "--silent", "--environment", name, "--id", str(song),
               "--nanoui-" + theme, f"--nanoui-snapshot={proof}/banks33-{theme}.png",
               "--nanoui-script=" + ";".join(script)]
        result = subprocess.run(cmd, cwd=base, env=env, timeout=45, capture_output=True)
        if result.returncode:
            raise AssertionError((result.stdout[-800:],result.stderr[-1400:]))
        shown = json.loads(result.stdout)
        targets = json.loads((base / "options.json").read_bytes())
        assert not shown["message"] and shown["revision"] == rev + int(theme == "light"), shown
        expected = {"option/singer/" + source.key.replace("/", "%2F") for source in SOURCES}
        assert expected <= {r["id"] for r in targets if r.get("available")}, targets
        report[theme] = dict(revision=shown["revision"], options=sorted(expected))
    with connection() as c:
        space = c.call("open", environment=name)["space"]
        assert verify_saved(TETO) == rev + 1
        report["voices"][TETO.name] = calc(TETO)
        report["voices"][TETO.name]["windows"] = check_chunks()
        if device:
            meter(TETO)
        assert report["voices"][TETO.name]["pcm"] != report["voices"][REI.name]["pcm"]
        before = inputs()
        write = dict(id=song, revision=before["revision"], values=dict(before["value"], singer=REI.key))
        if device:
            report["switchFromTetoToRei"] = switch_during_note(write)
        else:
            c.call("write", space=space, **write)
        verify_saved(REI)
        assert calc(REI)["pcm"] == report["voices"][REI.name]["pcm"]
        c.call("undo", space=space)
        verify_saved(TETO)
        assert calc(TETO)["pcm"] == report["voices"][TETO.name]["pcm"]
        c.call("redo", space=space)
        verify_saved(REI)
        c.call("env.export", space=space, path=str(base / "交接"))
        assert not (base / "交接/Packages").exists()
        # Keep this export local and temporary. It includes the selected soundbank.
        c.call("env.export", space=space, path=str(base / "本机副本"), includePackages=True)
        selected = base / "本机副本/Packages"
        assert (selected / REI.name).is_dir() and not (selected / TETO.name).exists()
        report["copyWithPackages"] = sorted(p.name for p in selected.iterdir() if p.is_dir())
    with connection() as c:
        c.call("uninstall", plugin=REI.name, force=True)
        try:
            c.call("open", environment=name)
        except ToolError as exc:
            report["missingPackage"] = str(exc)
        else:
            raise AssertionError("移除使用中的本地包后不应自动换成其他歌手")
        c.call("install", path=packages[REI.name]["package"])
        space = c.call("open", environment=name)["space"]
        report["reopenedRevision"] = verify_saved(REI)
        assert calc(REI)["pcm"] == report["voices"][REI.name]["pcm"]
        c.call("env.import", environment="交接副本", path=str(base / "交接"))
        space = c.call("open", environment="交接副本")["space"]
        assert calc(REI)["pcm"] == report["voices"][REI.name]["pcm"]
    return report


def check_default(release, proof, packages, home):
    """Exercise the default path in a temporary HOME, with no real user writes."""
    from client import Client
    frozen = json.loads((release / "frozen.json").read_bytes())
    expected = set(json.loads((release / "Plugins/index.json").read_bytes()))
    expected.update(("ct.speech.samples", "ct.speech.models", *(b.name for b in SOURCES)))
    profile = "Cutrans-46"
    exe = release / "Cutrans 0.46.app/Contents/MacOS/cutrans-headless"
    assert sha(exe) == frozen["headless"]
    client = Client(exe, mode="isolated")
    client.env.update(HOME=str(home), CFFIXED_USER_HOME=str(home), TMPDIR=str(home) + "/")
    client.env.pop("CUTRANS_HOME", None)
    client.env.pop("CUTRANS_RUNTIME", None)
    with client as c:
        assert not c.call("env.list")["environments"]
        assert {p["name"] for p in c.call("plugins")["plugins"]} == expected
        space = c.call("blank")["space"]
        song = c.call("create", space=space, plugin="ct.singing", values=PROBE)["id"]
        candidates = c.call("candidates", space=space, id=song, path="/singer")
        choices = {r["value"]: r["label"] for r in candidates["items"]}
        assert choices == {"": "无", **{b.key:b.title for b in SOURCES}}
        heard = {}
        for b in SOURCES:
            current = c.call("read", space=space, id=song)
            c.call("patch", space=space, id=song, revision=current["revision"],
                   patches=[dict(op="replace", path="/singer", value=b.key)])
            wav = observe(c, space, song)
            assert digest(wav) == packages[b.name]["probeSha256"]
            heard[b.name] = digest(pcm(wav, RATE, RATE))
        assert not c.call("env.list")["environments"]
    save(proof / "default.json", dict(choices=choices, pcm=heard, profile=profile,
                                      host=frozen["headless"], temporaryHome=True, defaultUntouched=True, temporarySpace=True))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("release", type=Path)
    p.add_argument("--receipts", type=Path)
    p.add_argument("--installed", type=Path, help="直接验证指定数据根目录已装的两份声库，所有写操作仍在临时配置内")
    p.add_argument("--device", action="store_true")
    p.add_argument("--default", action="store_true", help="把 --installed 的发行包放入临时 HOME 的默认位置，走一次实际启动")
    args = p.parse_args()
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    packages = json.loads((args.receipts or proof/"banks33-packages.json").read_bytes())
    if args.installed:
        for voice in SOURCES:
            expected = packages[voice.name]
            receipts = (args.installed.resolve() / "Packages" / voice.name).glob("*/package.json")
            receipt, = [f for f in receipts if json.loads(f.read_bytes())["digest"] == expected["digest"]]
            expected["package"] = str(receipt.parent)
            assert sha(receipt.parent / "files/声库.ctdata") == expected["bankSha256"]
            assert sha(receipt.parent / "files/试听.wav") == expected["probeSha256"]
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        report = check(args.release.resolve(), Path(tmp), proof, packages, args.device)
        if args.default:
            if not args.installed:
                p.error("--default 需要 --installed 指定本次交付的数据目录")
            home = Path(tmp) / "sandbox"
            profile = home / "Library/Application Support/Cutrans-46"
            profile.mkdir(parents=True)
            for name in ("Packages", "root.json"):
                subprocess.run(["/bin/cp", "-cR", args.installed.resolve() / name, profile / name], check=True)
            check_default(args.release.resolve(), proof, packages, home)
    report["installed"] = str(args.installed.resolve()) if args.installed else None
    save(proof / "banks33.json", report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
