"""Foreground playback of a delivered composition, using each release's own SDK.

Run via tools/dev_task.py in an exclusive timing window. Prewarm both
versions, alternate visible desktop windows, then verify device samples
and paused desktop frames offline. Device output stays muted throughout.
"""
import argparse
import base64
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from playback.audio_meter import check_device
from playback.forecast import ROOT, cpu, extract, finish, frontpid, total
from freeze import binary, files, headless, save, sha
from desktop.gui_frames import footprint

BUILDS = {88: "0.37", 89: "0.38"}
MODES = ("demand", "cache", "predict")
START = 36
RATE = 48000
SCRATCH = Path(os.environ["CUTRANS_SCRATCH_DIR"])
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"])


def read(path):
    return json.loads(path.read_bytes())


def clone(src, dst):
    assert not dst.exists() and dst.is_relative_to(SCRATCH)
    subprocess.run(["/bin/cp", "-cR", src, dst], check=True)


def context(work, mode="cache"):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CUTRANS_", "NANOUI_"))}
    env.update(HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/",
               CUTRANS_HOME=str(work / "profile"), CUTRANS_VIDEO_STATS="1",
               CUTRANS_VIDEO_CACHE_MIB="0" if mode == "demand" else "64",
               CUTRANS_VIDEO_PREFETCH="1" if mode == "predict" else "0")
    return env


def load_sample(pid):
    """One aggregate background load sample, without retaining process names."""
    counts = dict(app=0., compile=0., archive=0., total=0.)
    rows = subprocess.check_output(["ps", "-axo", "pid=,pcpu=,comm="], text=True)
    for line in rows.splitlines():
        process, percent, name = line.split(None, 2)
        value = float(percent)
        counts["total"] += value
        if int(process) == pid:
            counts["app"] += value
        elif Path(name).name in {"zig", "clang", "clang++", "ld", "cc1", "swift-frontend"}:
            counts["compile"] += value
        elif Path(name).name in {"ditto", "hdiutil", "gzip", "zip", "tar", "xz"}:
            counts["archive"] += value
    return {k: round(v, 1) for k, v in counts.items()}


class Edition:
    def __init__(self, build):
        self.build = build
        title = "Cutrans " + BUILDS[build]
        self.base = ROOT / "out" / f"{title} · 构建 {build}"
        self.source = ROOT / "out" / f"急性恋愛中毒 · 构建 {build}" / "作品环境"
        self.app = self.base / (title + ".app")
        self.gui, self.host = self.app / binary, self.app / headless
        self.info = PROOF / f"input-{build}.json"
        self.pointer = SCRATCH / f"seed-{build}.json"
        spec = importlib.util.spec_from_file_location(f"client{build}", self.base / "SDK/client.py")
        self.sdk = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.sdk)

    def client(self, env, mode="isolated"):
        c = self.sdk.Client(self.host, mode=mode)
        c.env = env
        return c

    def command(self):
        return [self.gui, "--studio", "--environment", "试听", "--id", "1", "--silent", "--nanoui-dark"]

    def prepare(self):
        frozen = read(self.base / "frozen.json")
        assert frozen["version"] == f"Cutrans {BUILDS[self.build]}.0 ({self.build})"
        assert files(self.app) == frozen["app"] and files(self.base / "SDK") == frozen["sdk"]
        subprocess.run(["codesign", "--verify", "--deep", "--strict", self.app], check=True)
        work = Path(tempfile.mkdtemp(dir=SCRATCH))
        env = context(work)
        stamp = files(self.source)
        clone(self.source, work / "handoff")
        assert files(work / "handoff") == stamp
        packages = self.sdk.install_services(self.host, work / "profile", self.base / "Plugins", env=env)
        reference = {}
        with self.client(env) as c:
            c.call("env.import", path=str(work / "handoff"), environment="试听")
            s = c.call("open", environment="试听")["space"]
            rev = c.call("read", space=s, id=1, metadataOnly=True)["revision"]
            for t in (36., 38., 36.):
                request = dict(t=t, width=320, height=180, rate=RATE, frames=1024)
                data = c.call("observe", space=s, id=1, request=request)
                for key in ("audio", "image"):
                    digest = hashlib.sha256(data[key].encode()).hexdigest()
                    assert reference.setdefault(f"{t}/{key}", digest) == digest
        # Compile GUI services before timing. New windows clone this closed, warmed profile.
        cmd = [*self.command(), "--nanoui-script=resize:1050x680;id:transport/seek;type:36;key:enter;live:0.7",
               f"--nanoui-snapshot={work}/warm.png"]
        state = json.loads(subprocess.check_output(cmd, cwd=work, env=env, timeout=60))
        assert state["revision"] == rev and not state["message"] and state["time"] == START, state
        saved = dict(build=self.build, source=stamp, reference=reference, revision=rev, sdk=frozen["archive"],
                     desktop=sha(self.gui), host=sha(self.host), services=packages)
        save(self.info, saved)
        save(self.pointer, dict(profile=str(work / "profile"), input=sha(self.info)))
        print("prepared", self.build, rev, reference, flush=True)

    def profile(self):
        seed = read(self.pointer)
        assert seed["input"] == sha(self.info)
        return Path(seed["profile"])


def monitor(edition, env, proc, work, start, duration):
    def elapsed():
        if proc.poll() is not None:
            raise RuntimeError((work / "stderr").read_text()[-1500:])
        delta = time.monotonic() - start
        if delta > duration + 20:
            raise TimeoutError("desktop playback")
        return delta

    while True:
        elapsed()
        ping = subprocess.run([edition.host, "mcp", "--attach"], env=env, cwd=work, timeout=5,
                              capture_output=True, input=b'{"jsonrpc":"2.0","id":1,"method":"ping"}\n')
        if ping.returncode == 0:
            break
        time.sleep(.1)
    active = None
    series = []
    with edition.client(env, "attach") as c:
        while not (work / "paused.json").exists():
            wall = elapsed()
            sessions = c.call("playback.list")["sessions"]
            if sessions:
                session, = sessions
                assert session["id"] == 1 and session["silent"] and session["rate"] == RATE
                space = session["space"]
                if not series:
                    c.call("frame.watch", space=space, enabled=True)
                metrics = {key: session[key] for key in (
                    "silent", "revision", "position", "rate", "outputFrames", "callbacks", "underruns",
                    "missingFrames", "maxGapFrames", "maxCallbackNs", "maxRenderNs", "firstCallbackNs",
                    "firstSignalNs", "peak", "checksum", "queuedFrames")}
                series.append(dict(wallMs=round(wall * 1000, 2), session=metrics, memory=footprint(proc.pid)))
                if active is None and session["position"] - START >= duration / 2:
                    active = frontpid() == proc.pid
                    series[-1]["load"] = load_sample(proc.pid)
            time.sleep(.15)
        assert active and series, (active, len(series))
        frames = c.call("frame.list", space=space)["frames"]
        candidates = [f for f in frames if f["desktop"] and f["id"] == 1]
        shown = max(candidates, key=lambda f: (f["t"], f["width"] * f["height"]))
        assert shown["observer"] == "stage-1" and shown["viewId"] == "stage", shown
        final = {key: shown[key] for key in ("t", "revision", "width", "height", "observer", "viewId")}
        image = c.call("frame.get", space=space, frame=shown["frame"], delivery={"encoding": "rgba"})
        final["rgba"] = hashlib.sha256(base64.b64decode(image["rgba"], validate=True)).hexdigest()
        return series, final


def trial(edition, work, mode, duration):
    work.mkdir()
    clone(edition.profile(), work / "profile")
    env = context(work, mode)
    script = ("drag:1050x680;id:transport/seek;type:36;key:enter;wait:0.65;"
              f"id:transport/play;wait:{duration};id:transport/pause;wait:0.25;"
              f"targets:{work}/paused.json;wait:0.65;menukey:q")
    with (work / "stderr").open("w") as err, (work / "stdout").open("w") as out:
        begin = cpu()
        start = time.monotonic()
        proc = subprocess.Popen([*edition.command(), "--nanoui-play=" + script], cwd=work, env=env,
                                stdout=out, stderr=err)
        try:
            series, final = monitor(edition, env, proc, work, start, duration)
            usage = finish(proc, 15)
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=10)
    elapsed = time.monotonic() - start
    video = extract((work / "stderr").read_text())
    assert not proc.returncode and max(x["peak_bytes"] for x in video) <= int(env["CUTRANS_VIDEO_CACHE_MIB"]) * 2**20
    state = series[-1]["session"]
    check_device(state)
    assert state["position"] >= START + duration - .65 and final["t"] >= state["position"] - .01, (final, state)
    assert state["revision"] == final["revision"] == read(edition.info)["revision"]
    return dict(build=edition.build, mode=mode, flag=int(mode == "predict"), activeAtMidpoint=True, series=series,
                elapsed=round(elapsed, 4), script=script.replace(str(work), "$WORK"), final=final, videoStats=video,
                **usage, cpuChildrenSeconds=round(cpu() - begin, 4),
                audio=dict(callbacks=state["callbacks"], underruns=state["underruns"],
                           missing_frames=state["missingFrames"], output_frames=state["outputFrames"]))


def play(duration, rounds):
    releases = {b: Edition(b) for b in BUILDS}
    info = [read(e.info) for e in releases.values()]
    assert info[0]["reference"] == info[1]["reference"]
    contents = [{k: v for k, v in item["source"].items() if "/Compositions/" in k or "/Assets/" in k}
                for item in info]
    assert contents[0] and contents[0] == contents[1]
    order = [(b, mode) for i, mode in enumerate(MODES) for b in ((88, 89) if i % 2 == 0 else (89, 88))]
    if rounds == 2:
        order += order[::-1]
    base = Path(tempfile.mkdtemp(dir=SCRATCH))
    started = time.monotonic()
    runs = []
    for i, (build, mode) in enumerate(order):
        row = trial(releases[build], base / str(i), mode, duration)
        name = f"trial-{i:02}.json"
        save(PROOF / name, row)
        runs.append(name)
        values = total([row], row["flag"])
        print(i, build, mode, row["elapsed"], row["final"]["width"], row["final"]["height"],
              values["meanVisibleMs"], values["held_ticks"], values["blank_ticks"], flush=True)
    save(PROOF / "runs.json", dict(duration=duration, rounds=rounds, order=order, runs=runs,
                                   elapsed=round(time.monotonic() - started, 3),
                                   inputs=[sha(e.info) for e in releases.values()]))


def verify_device(c, space, rows):
    # Compare every observed prefix with independent stereo Float32 pulls.
    # These are device frames before muting. No PCM is written to disk.
    checks = {}
    for row in rows:
        for sample in row["series"]:
            s = sample["session"]
            n = s["outputFrames"]
            if n > 0:
                assert checks.setdefault(n, int(s["checksum"])) == int(s["checksum"])
                assert abs((s["position"] - START) * RATE - n) < 1
    value = 0
    size = 3072
    digest = hashlib.sha256()
    for start in range(0, max(checks), size):
        request = dict(t=START + start/RATE, rate=RATE, frames=size, width=1, height=1, signal="audio")
        wav = base64.b64decode(c.call("observe", space=space, id=1, request=request)["audio"], validate=True)
        assert wav[:4] == b"RIFF" and struct.unpack_from("<HHIIHH", wav, 20) == (3, 2, RATE, 8*RATE, 8, 32)
        assert wav[50:54] == b"data" and len(wav[58:]) == size*8
        digest.update(wav[58:])
        for n, (left, right) in enumerate(struct.iter_unpack("<II", wav[58:]), start+1):
            value = ((value*16777619 + left)*16777619 + right) & 0xffffffffffffffff
            if n in checks:
                assert checks[n] == value, (n, checks[n], value)
    return dict(uniquePrefixChecks=len(checks), throughFrame=max(checks), offlineFrames=start+size,
                pcmSHA256=digest.hexdigest())


def verify():
    manifest = read(PROOF / "runs.json")
    totals, devices = [], {}
    for idx, b in enumerate(BUILDS):
        edition = Edition(b)
        info = read(edition.info)
        assert sha(edition.info) == manifest["inputs"][idx] and files(edition.source) == info["source"]
        assert sha(edition.gui) == info["desktop"] and sha(edition.host) == info["host"]
        rows = [read(PROOF / name) for name, item in zip(manifest["runs"], manifest["order"]) if item[0] == b]
        work = Path(tempfile.mkdtemp(dir=SCRATCH))
        clone(edition.profile(), work / "profile")
        with edition.client(context(work, "demand")) as c:
            space = c.call("open", environment="试听")["space"]
            for row in rows:
                frame = row["final"]
                request = dict(t=frame["t"], width=frame["width"], height=frame["height"], signal="image")
                image = c.call("observe", space=space, id=1, request=request, delivery={"encoding": "rgba"})
                assert frame["rgba"] == hashlib.sha256(base64.b64decode(image["rgba"], validate=True)).hexdigest()
            devices[b] = verify_device(c, space, rows)
        for mode in MODES:
            selected = [r for r in rows if r["mode"] == mode]
            assert len(selected) == manifest["rounds"]
            values = total(selected, int(mode == "predict"))
            peak = max(s["memory"]["peakFootprintBytes"] for r in selected for s in r["series"])
            totals.append(dict(build=b, mode=mode, **values, peakFootprintBytes=peak))
        print("verified", b, devices[b], flush=True)
    save(PROOF / "summary.json", dict(**manifest, totals=totals, devices=devices, sourceUnchanged=True,
                                     pausedPixelsMatched=len(manifest["runs"])))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--duration", default=3.5, type=float)
    parser.add_argument("--rounds", default=2, type=int, choices=(1, 2))
    args = parser.parse_args()
    assert 3 <= args.duration <= 10
    with tempfile.TemporaryDirectory(dir=SCRATCH) as folder:
        SCRATCH = Path(folder)
        for n in BUILDS:
            Edition(n).prepare()
        play(args.duration, args.rounds)
        verify()
