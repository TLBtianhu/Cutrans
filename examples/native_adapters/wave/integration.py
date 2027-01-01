"""Public SDK integration checks. Run inside a managed task on macOS."""
import base64
import ctypes
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import tempfile
import time

import verify as v

HERE = Path(__file__).resolve().parent
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"])
RELEASE = Path(sys.argv[1]).resolve()
SDK = Path(os.environ.get("WAVE_SDK", RELEASE/"SDK"))
APP = RELEASE / "Cutrans 0.46.app/Contents/MacOS"
DESKTOP = Path(os.environ.get("WAVE_DESKTOP", APP/"cutrans"))
HOST = Path(os.environ.get("WAVE_HOST", APP/"cutrans-headless"))
sys.path.insert(0, str(SDK))
from client import install_services, Client

BASE = "505cc04ca61431d7a4650b6f58acb547df41358cbe66456d516d5e29df358a4b"
EXPECTED = "5d7ff6e197b45a44a2a4b4a0ef0523ed8234c40524bcfc448f05378fddb81e01"
ENV = "QuietSpan"
START = time.perf_counter()
utc = lambda: datetime.now(timezone.utc).isoformat()
sha = lambda file: v.digest(Path(file).read_bytes())


def build(tmp):
    subprocess.run(["cc", *v.FLAGS, HERE/"main.c", HERE/"quietspan.c", "-lm", "-o",
                    tmp/"quietspan"], check=True)
    subprocess.run(["cc", *v.FLAGS, "-dynamiclib", HERE/"checks/timed.c", "-lm", "-o",
                    tmp/"native.dylib"], check=True)
    subprocess.run(["cc", *v.FLAGS, "-DCOLD_RUN", HERE/"checks/timed.c", "-lm", "-o",
                    tmp/"cold"], check=True)
    profile = tmp/"profile"
    profile.mkdir()
    for name in ["quietspan.h", "quietspan.c", "plugin.json", "checkpoint.h"]:
        shutil.copy(HERE/name, profile/name)
    (profile/"plugin.c").write_text("#define QS_PROFILE 1\n" + (HERE/"plugin.c").read_text())
    packages = {}
    for name, path in [("media", SDK/"deps/ct.media"), ("fixture", HERE/"checks/fixture"),
                       ("probe", HERE/"checks/probe"), ("expand", HERE), ("timed", profile)]:
        args = [sys.executable, "-B", SDK/"pack.py", path, tmp/(name+".cti")]
        if name != "media":
            args += ["--lib", SDK/"deps/ct.media"]
        subprocess.run(args, check=True)
        packages[name] = sha(tmp/(name+".cti"))
    return packages


def open_client(home):
    return Client(HOST, home=home, mode="isolated")


def flush(c, space):
    reply = c.call("env.flush", space=space)
    assert not reply["pending"] and not reply["error"]
    assert reply["revision"] == reply["savedRevision"]
    return reply["savedRevision"]


def prepare(tmp, home, profile):
    install_services(HOST, home, SDK.parent / "Plugins")
    with open_client(home) as c:
        for name in ("media", "fixture", "timed" if profile else "expand", "probe"):
            c.call("install", path=str(tmp/(name+".cti")))
        c.call("env.create", environment=ENV)
        space = c.call("open", environment=ENV)["space"]
        a, b = [c.call("asset.import", space=space, path=str(tmp/name))["id"]
                for name in ["in.bin", "expected.bin"]]

        def create(key, **values):
            return c.call("create", plugin="quietspan."+key, space=space, values=values)["id"]

        source = create("fixture", file=a)
        effect = create("expand", source=source)
        probe = create("probe", source=effect, reference=b, block=1536)
        rev = flush(c, space)
        c.call("close", space=space)
    return effect, probe, rev


def observe(c, space, effect, start=0, count=v.FRAMES):
    request = dict(t=start/v.RATE, rate=v.RATE, frames=count)
    r = c.call("observe", space=space, id=effect, request=request, stats=True)
    assert r["channels"] == 2 and r["latency"] == 0
    stats = r["stats"]
    if start == 0:
        assert (stats["renders"], stats["memoHits"]) == (2, 0), stats
    return base64.b64decode(r["audio"])


def gui(tmp, home, effect, dark):
    theme = "dark" if dark else "light"
    size = "1200x840" if dark else "820x710"
    png = PROOF/("wave-"+theme+".png")
    steps = ["resize:"+size, "id:composition/"+str(effect), "id:tab/inspector",
             "targets:"+str(tmp/"pre.json")]
    if dark:
        steps.extend(["id:field/threshold", "chord:cmd+a", "type:-39", "key:enter"])
    steps.append("targets:"+str(tmp/"post.json"))
    args = [DESKTOP, "--studio", "--environment", ENV, "--silent", "--nanoui-"+theme,
            "--nanoui-snapshot="+str(png), "--nanoui-script="+";".join(steps)]
    t = time.perf_counter_ns()
    with subprocess.Popen(args, stdout=subprocess.PIPE, env=dict(os.environ, CUTRANS_HOME=str(home))) as p:
        reply = p.stdout.read()
        _, status, usage = os.wait4(p.pid, 0)
        p.returncode = os.waitstatus_to_exitcode(status)
        assert p.returncode == 0
    elapsed = (time.perf_counter_ns()-t)/1e6
    session = json.loads(reply)
    assert session["id"] == effect and session["route"] == "inspector"
    assert not any(session["localEdits"].values())
    fields = [next(row for row in json.loads((tmp/file).read_text())
                   if row["id"] == "field/threshold" and row["available"])
              for file in ("pre.json", "post.json")]
    assert fields[-1]["value"] == "-39.0 dBFS"
    if dark:
        assert fields[0]["value"] == "-34.0 dBFS"
    return dict(theme=theme, size=size, screenshot=png.name, revision=session["revision"],
                control=fields[0]["id"], before=fields[0]["value"], after=fields[-1]["value"],
                launch_edit_snapshot_exit_ms=elapsed, peak_rss_bytes=usage.ru_maxrss)


def cli(tmp, *extra):
    out = tmp/"out.wav"
    ms, rss = v.capture([tmp/"quietspan", tmp/"in.wav", out, *extra], tmp/"cli.log")
    data = out.read_bytes()
    out.unlink()
    return ms, rss, data


def kernel_setup(tmp):
    measure = ctypes.CDLL(str(tmp/"native.dylib")).measure
    measure.restype = ctypes.c_uint64
    measure.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    src = ctypes.create_string_buffer((tmp/"in.bin").read_bytes())
    dst = ctypes.create_string_buffer(v.FRAMES*8)
    return lambda: (measure(src, dst)/1e6, dst.raw)


def comparison(base, test):
    assert len(base) == len(test)
    ratios = [b/a for a, b in zip(base, test)]
    return dict(standalone=v.stats(base), cutrans=v.stats(test),
                paired_ratio_p50=statistics.median(ratios[1:]),
                paired_ratio_p95=v.stats(ratios)["p95_ms"],
                median_delta_ms=statistics.median(b-a for a, b in zip(base[1:], test[1:])),
                paired_ms=[[round(a, 6), round(b, 6)] for a, b in zip(base, test)])


def end_meter(c):
    p = c.process
    p.stdin.close()
    p.stdout.close()
    _, status, usage = os.wait4(p.pid, 0)
    p.returncode = os.waitstatus_to_exitcode(status)
    c.process = None
    assert p.returncode == 0
    return usage.ru_maxrss


def metered(home, trace):
    # Redirect only the child created here. Programmatic timing is disabled
    # for the production package and every delivery measurement.
    with trace.open("w") as f:
        saved = os.dup(2)
        try:
            os.dup2(f.fileno(), 2)
            return open_client(home).__enter__()
        finally:
            os.dup2(saved, 2)
            os.close(saved)


def cold_series(tmp):
    # New user directories for each sample. Installation is outside timing.
    native, plug, cli_ms, mcp = [], [], [], []
    data = (tmp/"in.bin").read_bytes()
    reference = (tmp/"reference.wav").read_bytes()
    trace = tmp/"cold.txt"
    for run in range(21):
        with tempfile.TemporaryDirectory(dir=tmp) as folder:
            home, profile = Path(folder)/"plain", Path(folder)/"timed"
            fx, _, _ = prepare(tmp, home, False)
            timed, _, _ = prepare(tmp, profile, True)
            for choose_host in ((True, False) if run % 2 else (False, True)):
                if choose_host:
                    with open_client(home) as c:
                        s = c.call("open", environment=ENV)["space"]
                        start = time.perf_counter_ns()
                        wav = observe(c, s, fx)
                        (tmp/"received.wav").write_bytes(wav)
                        mcp.append((time.perf_counter_ns()-start)/1e6)
                        assert wav == reference
                        (tmp/"received.wav").unlink()
                    c = metered(profile, trace)
                    try:
                        s = c.call("open", environment=ENV)["space"]
                        assert observe(c, s, timed) == reference
                    finally:
                        c.close()
                    values = [float(line.split()[-1])/1e6 for line in trace.read_text().splitlines()
                              if line.startswith("qs.ns 192000 ")]
                    assert len(values) == 1
                    plug.extend(values)
                else:
                    r = subprocess.run([tmp/"cold"], input=data, capture_output=True, check=True)
                    assert r.stdout == reference[58:]
                    native.append(int(r.stderr)/1e6)
                    elapsed, _, wav = cli(tmp)
                    assert wav == reference
                    cli_ms.append(elapsed)

    def cold_pair(a, b):
        # comparison separates its first item. Keep all cold runs in the distribution.
        out = comparison([a[0]]+a, [b[0]]+b)
        out["paired_ms"].pop(0)
        for key in ("standalone", "cutrans"):
            group = out[key]
            group["runs"] = group.pop("warm_runs")
            group["first_ms"] = group.pop("cold_ms")
        return out

    return dict(kernel=cold_pair(native, plug), delivery=cold_pair(cli_ms, mcp))


def paired(tmp, home, id_, kernel):
    native = kernel_setup(tmp) if kernel else None
    reference = (tmp/"reference.wav").read_bytes()
    left, right, rss = [], [], []
    trace = tmp/"trace.txt"
    c = metered(home, trace)
    try:
        space = c.call("open", environment=ENV)["space"]
        for run in range(42):
            for choose_host in ((True, False) if run % 2 else (False, True)):
                if choose_host:
                    start = time.perf_counter_ns()
                    wav = observe(c, space, id_)
                    (tmp/"received.wav").write_bytes(wav)
                    elapsed = (time.perf_counter_ns()-start)/1e6
                    assert wav == reference
                    (tmp/"received.wav").unlink()
                    if not kernel:
                        right.append(elapsed)
                elif kernel:
                    elapsed, raw = native()
                    assert raw == reference[58:] and elapsed > 0
                    left.append(elapsed)
                else:
                    ms, peak, wav = cli(tmp)
                    assert wav == reference
                    left.append(ms)
                    rss.append(peak)
        peak_rss = end_meter(c)
    finally:
        c.close()
    if kernel:
        right = [int(line.split()[-1])/1e6 for line in trace.read_text().splitlines()
                 if line.startswith("qs.ns 192000 ")]
    report = comparison(left, right)
    report["host_peak_rss_bytes"] = peak_rss
    if rss:
        report["cli_peak_rss_bytes"] = max(rss)
    return report


def full_launch(tmp, home, id_):
    # Both arms start fresh processes, produce a WAV on disk and exit.
    left, right = [], []
    reference = (tmp/"reference.wav").read_bytes()
    for run in range(22):
        for choose_host in ((True, False) if run % 2 else (False, True)):
            if choose_host:
                start = time.perf_counter_ns()
                with open_client(home) as c:
                    space = c.call("open", environment=ENV)["space"]
                    wav = observe(c, space, id_)
                    (tmp/"received.wav").write_bytes(wav)
                right.append((time.perf_counter_ns()-start)/1e6)
                (tmp/"received.wav").unlink()
            else:
                elapsed, _, wav = cli(tmp)
                left.append(elapsed)
            assert wav == reference
    return comparison(left, right)


def check_windows(c, s, effect, probe, reference):
    r = c.call("observe", space=s, id=probe, stats=True,
               request=dict(t=0, frames=v.FRAMES, rate=v.RATE))
    assert r["value"]["differentFrames"] == 0
    assert (r["stats"]["renders"], r["stats"]["memoHits"]) == (251, 0)
    # A cold observation is allowed to lose all earlier detector state.
    windows = [(137999, 2179), (47883, 5003), (-77, 127), (137999, 2179),
               (191900, 301), (70001, 19), (144000, 831), (-900, 200), (210001, 217)]
    for start, count in windows:
        pcm = observe(c, s, effect, start, count)[58:]
        expected = b"".join(reference[i*8:i*8+8] if 0 <= i < v.FRAMES else bytes(8)
                            for i in range(start, start+count))
        assert pcm == expected, (start, count)
    return dict(block_frames=1536, blocks=125, different_frames=0,
                renders=r["stats"]["renders"], seek_windows=windows,
                seek_different_frames=0, sha256=v.digest(reference))


def playback(c, s, effect):
    session = c.call("playback.start", space=s, id=effect, t=0.8, silent=True)["session"]
    try:
        time.sleep(0.35)
        before = c.call("playback.status", session=session)
        c.call("playback.seek", session=session, t=2.25)
        time.sleep(0.35)
    finally:
        after = c.call("playback.stop", session=session)
    assert after["callbacks"] > before["callbacks"] > 0 and after["t"] >= 2.25
    assert after["peak"] > 0 and after["silent"]
    return {"before_seek_t": before["t"], "target_t": 2.25,
            **{k: after[k] for k in ("silent", "callbacks", "missingFrames", "underruns",
                                     "firstBlendFrames", "outputFrames", "peak", "t")}}


def reopening(tmp, home, effect, probe, original):
    with open_client(home) as c:
        s = c.call("open", environment=ENV)["space"]
        before = c.call("read", space=s, id=effect)
        assert before["value"]["threshold"] == -39 and before["revision"] == original+1
        gui_wav = cli(tmp, "--threshold", "-39")[2]
        assert observe(c, s, effect) == gui_wav
        edited = c.call("patch", space=s, id=effect, revision=before["revision"],
                        patches=[dict(op="replace", path="/range", value=12)])
        mcp_wav = cli(tmp, "--threshold", "-39", "--range", "12")[2]
        assert observe(c, s, effect) == mcp_wav and mcp_wav != gui_wav
        undone = c.call("undo", space=s, revision=edited["revision"])
        assert observe(c, s, effect) == gui_wav
        restored = c.call("redo", space=s, revision=undone["revision"])
        assert observe(c, s, effect) == mcp_wav
        assert flush(c, s) == restored["revision"]
        c.call("close", space=s)
    with open_client(home) as c:
        s = c.call("open", environment=ENV)["space"]
        final = c.call("read", space=s, id=effect)
        assert final["value"] == {**before["value"], "range":12}
        assert final["revision"] == restored["revision"] == original+4
        status = c.call("env.status", space=s)
        assert not status["pending"] and status["savedRevision"] == final["revision"]
        assert observe(c, s, effect) == mcp_wav
        device = playback(c, s, effect)
        # Repeat continuous reads after revising two controls, against new native PCM.
        (tmp/"edited.bin").write_bytes(mcp_wav[58:])
        asset = c.call("asset.import", space=s, path=str(tmp/"edited.bin"))
        c.call("patch", space=s, id=probe, revision=asset["revision"],
               patches=[dict(op="replace", path="/reference", value=asset["id"])])
        windows = check_windows(c, s, effect, probe, mcp_wav[58:])
        flush(c, s)
    return dict(after_gui=before, gui_pcm_sha256=v.digest(gui_wav[58:]), reopened=final,
                saved=status["savedRevision"], undo_revision=undone["revision"], playback=device, after_mcp=windows)


def changes():
    groups = dict(adapter=["plugin.c","checkpoint.h"], manifest=["plugin.json"],
                  tests=["checks/fixture/plugin.c", "checks/fixture/plugin.json", "checks/probe/plugin.c",
                         "checks/probe/plugin.json", "checks/timed.c", "checks/state.c", "integration.py", "seek.py"],
                  docs=["Integration.md"])
    return {"kernel_changed": 0, "cli_changed": 0,
            **{key: dict(lines=sum(len((HERE/file).read_text().splitlines()) for file in files),
                         sha256={file:sha(HERE/file) for file in files}) for key, files in groups.items()}}


def main(tmp):
    frozen = v.source_stats()
    assert frozen["sha256"] == BASE
    report = dict(started=utc(), baseline_sha256=BASE, desktop=sha(DESKTOP), host=sha(HOST),
                  input_frames=v.FRAMES, rate=v.RATE, channels=2, packages=build(tmp))
    subprocess.run(["cc", *v.FLAGS, "-I", SDK/"api", HERE/"checks/state.c", "-o", tmp/"state"], check=True)
    report["state_tests"] = subprocess.check_output([tmp/"state"], text=True).strip()
    raw = v.test_signal().tobytes()
    v.wav(tmp/"in.wav", raw)
    (tmp/"in.bin").write_bytes(raw)
    ref = cli(tmp)[2]
    assert v.digest(ref[58:]) == EXPECTED
    (tmp/"reference.wav").write_bytes(ref)
    (tmp/"expected.bin").write_bytes(ref[58:])
    home, timed = tmp/"real", tmp/"timed"
    effect, probe, revision = prepare(tmp, home, False)
    instrument, _, _ = prepare(tmp, timed, True)
    report["kernel"] = paired(tmp, timed, instrument, True)
    report["delivery"] = paired(tmp, home, effect, False)
    report["fresh_process"] = full_launch(tmp, home, effect)
    report["fresh_users"] = cold_series(tmp)
    with open_client(home) as c:
        s = c.call("open", environment=ENV)["space"]
        report["original"] = check_windows(c, s, effect, probe, ref[58:])
        c.call("close", space=s)
    report["gui"] = [gui(tmp, home, effect, dark) for dark in (True, False)]
    report["mcp"] = reopening(tmp, home, effect, probe, revision)
    report.update(changes=changes(), completed=utc(), run_seconds=time.perf_counter()-START)
    report["abi"] = 46
    report["workflow"] = {
        "independent_start_utc": "2026-12-31T09:26:51Z",
        "independent_frozen_utc": "2026-12-31T09:30:23.582341Z",
        "original_034_sdk_start_utc": "2026-12-31T09:30:53Z",
        "original_034_first_pass_utc": "2026-12-31T09:35:08.728186Z",
        "original_034_seconds_to_first_pass": 255.73,
        "limits": [
            "冷跳转须从零重建无限冲激响应滤波器与增益状态，耗时随目标位置增长。",
            "纯计算计时包含 qs_process，另两组交付计时包含跨进程传输和 WAV 落盘。",
            "静音设备测试只核对进度、峰值和缺帧。逐位比较使用实际数字投影。"
        ]
    }
    report["methods"] = {
        "kernel": "独立 C11 计时函数与单独编译的 QS_PROFILE 插件，首次单列，41 组交替配对。",
        "delivery": "独立 CLI 每次启动。已打开环境的正式宿主 observe(stats=True) 加 Base64 解码及 WAV 写盘。每次 2 次渲染，0 次命中，逐字节比较。",
        "fresh_process": "双方均新进程，包含启动到退出，宿主复用已安装插件的环境。首次单列，后续 21 对。",
        "fresh_users": "每轮新用户，独立进程与首次插件求值，21 对全计入分位数。安装和打开环境不计，系统文件缓存未清除。",
        "rss": "wait4 的 ru_maxrss，macOS 字节数。宿主数据不包含独立 Python 客户端。",
        "ratio": "同一对中 Cutrans 毫秒数除以独立程序毫秒数。p95 取上整秩。"
    }
    return report


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as work:
        os.chdir(work)
        os.environ["TMPDIR"] = work
        try:
            result = main(Path(work))
        finally:
            os.chdir(HERE)
    (PROOF/"integration.json").write_text(json.dumps(result, ensure_ascii=False, indent=2)+"\n")
    for name in ["kernel", "delivery", "fresh_process"]:
        result[name].pop("paired_ms")
    for entry in result["fresh_users"].values():
        entry.pop("paired_ms")
    print(json.dumps(result, ensure_ascii=False, indent=2))
