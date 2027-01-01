"""Desktop observation exchange through public MCP and real NanoUI targets.

python3 -B tools/dev_task.py run TASK -- python3 -B tests/system/desktop/gui_frames.py
"""
import argparse
import base64
from contextlib import contextmanager
import ctypes
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services
from sdk_fixture import dependency

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "sdk")]
import freeze
from client import Client, ToolError

NAME = "观察交接"
PLUGIN = "sample.colorclock"
LIBC = ctypes.CDLL(None, use_errno=True)
TIMEBASE = (ctypes.c_uint32 * 2)()
if LIBC.mach_timebase_info(ctypes.byref(TIMEBASE)):
    raise OSError("mach_timebase_info failed")
SOURCE = r"""
#include "Cutrans.h"
#include <string.h>

static CTV plate(CT *c, CTV values, int mode) {
    const int w=c->number(c->get(c->request,"width"));
    const int h=c->number(c->get(c->request,"height"));
    const double time=c->number(c->get(c->request,"t"));
    const int tick=(int)(time*1000.0);
    const int bands=c->number(c->get(values,"bands"));
    void *data;
    CTV out=c->buffer(c,(size_t)w*h*4,&data);
    if (!out) return NULL;
    uint8_t *p=data;
    for (int y=0;y<h;y++) for (int x=0;x<w;x++) {
        double u=(double)x/w, v=(double)y/h;
        double dx=u-.5, dy=v-.5;
        int index=(int)((u+.35*v)*bands+time);
        int glow=(index%2 == 0);
        int disk=(dx*dx+dy*dy<.052);
        int mark=(mode && (x%(w/8+1)<2 || y%(h/8+1)<2));
        int ink=mode==1 ? 28 : 236;
        *p++=mark ? ink : disk ? 249 : glow ? 31 : 57;
        *p++=mark ? ink : disk ? 170+50*v : 66+90*u;
        *p++=mark ? ink : disk ? 59 : 123+68*v;
        *p++=mark || disk ? 255 : 160+84*v;
    }
    // Near-transparent, nonzero color components cannot survive the
    // premultiply/unpremultiply round trip. Also identify the sampled instant.
    uint8_t *a=data;
    a[0]=tick; a[1]=tick>>8; a[2]=83+mode; a[3]=1;
    return out;
}
CTV ct_render(CT *c, CTV v) {
    if (c->appearance(c)!=NULL) return c->fail(c,"appearance leaked into projection");
    return plate(c,v,0);
}
CTV ct_draw(CT *c, CTV v, CTV view) {
    const char *name=c->text(c->appearance(c));
    return plate(c,v,!strcmp(name,"light") ? 1 : !strcmp(name,"dark") ? 2 : 3);
}
"""


def prepare(work, env, connect, sdk):
    source = work / PLUGIN
    source.mkdir()
    manifest = dict(abi=46, name=PLUGIN, title="分色时钟", requires=["ct.media"],
                    projection="ct.video", icon="shape",
                    schema=dict(type="object", fields=dict(
                        bands=dict(type="integer", title="色带数", min=1, max=20, default=7))),
                    editors=dict(grid=dict(target=PLUGIN, title="校样网格", primary=True,
                                           schema=dict(type="object", fields={}),
                                           **{"as": "image"})))
    freeze.save(source / "plugin.json", manifest)
    (source / "plugin.c").write_text(SOURCE)
    media = dependency(sdk, "ct.media")
    with connect("isolated") as client:
        for path in (media, source):
            pkg = work / (path.name + ".cti")
            libs = ["--lib", media] if path == source else []
            subprocess.run([sys.executable, "-B", sdk / "pack.py", path, pkg, *libs],
                           cwd=work, env=env, check=True)
            client.call("install", path=str(pkg))
        client.call("env.create", environment=NAME)
        s = client.call("open", environment=NAME)["space"]
        created = client.call("create", space=s, plugin=PLUGIN, values={})
        client.call("env.flush", space=s)
        return created["id"], client.call("state", space=s)["revision"]


def wait_until(action, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        val = action()
        if val:
            return val
        time.sleep(.008)
    raise AssertionError("Timed out waiting for " + str(action))


def footprint(pid):
    """macOS sys/resource.h, rusage_info_v4. Read the host alone, excluding Python."""
    # UUID (16 bytes), followed by 35 uint64 fields. RSS includes shared
    # mappings. The physical footprint is the OS charge, including compression.
    usage = (ctypes.c_uint64 * 37)()
    if LIBC.proc_pid_rusage(pid, 4, ctypes.byref(usage)):
        raise OSError(ctypes.get_errno(), "proc_pid_rusage")
    return dict(rssBytes=usage[8], footprintBytes=usage[9], peakFootprintBytes=usage[30],
                userNs=usage[2] * TIMEBASE[0] // TIMEBASE[1],
                systemNs=usage[3] * TIMEBASE[0] // TIMEBASE[1])


def run(desktop, work, proof, env, connect, target, revision, dark):
    theme = "dark" if dark else "light"
    markers = work / theme
    markers.mkdir()
    stage = markers / ("stage-" + theme + ".png")
    editor = markers / ("editor-" + theme + ".png")
    shown = markers / ("review-" + theme + ".png")
    script = ["resize:1040x700", "live:0.3", f"snap:{stage}", "live:2.5",
              f"targets:{markers}/review", f"snap:{shown}", "id:stage/dismissFrame",
              "live:0.15", "id:stage/next", "live:0.25", f"snap:{editor}", "live:1.1",
              "id:stage/previous", "live:0.25", "id:transport/play",
              f"targets:{markers}/playing", "live:1.7", "id:transport/pause",
              "live:0.2", f"targets:{markers}/paused", "live:1.6",
              f"targets:{markers}/escape", "key:escape", "live:0.25",
              f"targets:{markers}/restored", "live:0.2"]
    cmd = [desktop, "--studio", "--silent", "--environment", NAME, "--id", str(target),
           *(["--nanoui-dark"] if dark else []), "--nanoui-script=" + ";".join(script),
           "--nanoui-snapshot=" + str(markers / "end.png")]
    app = subprocess.Popen(cmd, env=env, cwd=work, stdout=subprocess.PIPE)
    report = {}
    try:
        def arrived(path):
            assert app.poll() is None, (theme, app.returncode, path)
            return path.exists() and path.stat().st_size

        wait_until(lambda: arrived(stage), timeout=30)
        with connect("attach") as client:
            s = client.call("open", environment=NAME)["space"]

            def call(op, **kw):
                return client.call("frame." + op, space=s, **kw)

            def latest():
                frames = [f for f in call("list")["frames"]
                          if f["desktop"] and f["viewId"] == "stage"]
                assert len(frames) <= 1, frames
                return frames[0] if frames else None

            def check(mode, after=-1, before=None):
                f = latest()
                if not f or f["request"]["t"] <= after or f["frame"] == before:
                    return None
                assert f["revision"] == revision and f["id"] == target, f
                try:
                    r = call("get", frame=f["frame"], delivery=dict(
                        crop=dict(x=0, y=0, width=1, height=1), encoding="rgba"))
                except ToolError as exc:
                    # A newer playback frame can supersede the listed one.
                    if exc.payload["err"] == "InvalidFrame":
                        return None
                    raise
                assert "observation" not in r
                assert r["sourceId"] == f["sourceId"] and r["backend"] == f["backend"] == "cpu"
                tick = int(f["request"]["t"] * 1000)
                marker = list(base64.b64decode(r["rgba"]))
                assert marker == [tick % 256, tick // 256, 83 + mode, 1], (marker, f)
                if r["frame"] is not None:
                    call("release", frame=r["frame"])
                return dict(f, marker=marker)

            assert latest() is None
            call("watch", enabled=True)
            still = report["still"] = wait_until(lambda: check(0))
            obs = still["observer"]
            assert still["request"]["t"] == 0
            r = client.call("observe", space=s, id=target, request=dict(
                t=1.25, width=640, height=360), delivery=dict(
                crop=dict(x=70, y=100, width=300, height=180),
                maxWidth=150, encoding="none"))
            assert (r["width"], r["height"]) == (150, 90)
            for wrong in (dict(observer="no-such-window"), dict(observer=obs, viewId="no-such-view")):
                try:
                    call("show", frame=r["frame"], **wrong)
                except ToolError as exc:
                    assert exc.payload["err"] == "NoDesktop", exc.payload
                else:
                    raise AssertionError(("Wrong desktop view accepted", wrong))
            assert call("show", frame=r["frame"]) == dict(observer=obs, viewId="stage", frame=r["frame"])
            assert call("release", frame=r["frame"])["released"]
            wait_until(lambda: arrived(editor))
            assert "stage/dismissFrame" in (markers / "review").read_text()
            report["editor"] = wait_until(lambda: check(2 if dark else 1, before=still["frame"]))
            assert report["editor"]["editor"] == PLUGIN + "/grid"
            assert report["editor"]["appearance"] == theme
            assert report["editor"]["sourceId"] != still["sourceId"]
            wait_until(lambda: arrived(markers / "playing"))
            first = wait_until(lambda: check(0, after=.02))
            second = wait_until(lambda: check(0, after=first["request"]["t"] + .15))
            report["playback"] = [first, second]
            wait_until(lambda: arrived(markers / "paused"))
            paused = report["paused"] = wait_until(lambda: check(0, after=second["request"]["t"]))
            report["beforeReview"] = call("stats")
            call("watch", enabled=False)
            call("watch", enabled=True)
            resumed = report["resumed"] = wait_until(lambda: check(0, before=paused["frame"]))
            assert resumed["request"]["t"] == paused["request"]["t"] and resumed["sourceId"] == paused["sourceId"]
            call("watch", enabled=False)
            call("show", observer=obs, frame=resumed["frame"])
            # The full-resolution review can borrow the original and the
            # already prepared display plane from the paused canvas.
            report["duringReview"] = call("stats")
            for metric in ("conversions", "copiedBytes", "readbacks", "readbackPayloadBytes"):
                assert report["duringReview"]["process"][metric] == report["beforeReview"]["process"][metric]
            time.sleep(.12)
            assert call("show", observer=obs, viewId="stage") == dict(observer=obs, viewId="stage", frame=None)
            time.sleep(.12)
            assert call("show", observer=obs, frame=resumed["frame"])["frame"] == resumed["frame"]
            assert client.call("state", space=s)["revision"] == revision
        raw, _ = app.communicate(timeout=12)
        assert app.returncode == 0, raw
        assert "stage/dismissFrame" in (markers / "escape").read_text()
        assert "stage/dismissFrame" not in (markers / "restored").read_text()
        state = json.loads(raw)
        assert not state["message"] and state["reviewFrame"] is None, state
        assert state["revision"] == revision and state["time"] == paused["request"]["t"], state
        report["captures"] = {f.name: freeze.sha(f) for f in (stage, editor, shown)}
        assert len(set(report["captures"].values())) == 3
        for path in (stage, editor, shown):
            path.replace(proof / path.name)
        return report
    finally:
        if app.poll() is None:
            app.kill()
            app.wait()
        app.stdout.close()


def playback_cost(desktop, work, env, connect, target, revision, trial, enabled):
    """Compare presentation overhead with and without a subscriber on a 2x offscreen stage."""
    start, end = work / f"start{trial}", work / f"end{trial}"
    script = ["resize:2530x1308", "live:0.5", f"targets:{start}", "live:1.4",
              "id:transport/play", "live:2.5", "id:transport/pause", "live:0.5",
              f"targets:{end}", "live:1"]
    cmd = [desktop, "--studio", "--silent", "--environment", NAME, "--id", str(target),
           "--nanoui-script=" + ";".join(script), "--nanoui-snapshot=" + str(work / "last.png")]
    app = subprocess.Popen(cmd, env=dict(env, CUTRANS_VIDEO_STATS="1"), cwd=work,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        wait_until(start.exists, timeout=25)
        with connect("attach") as client:
            s = client.call("open", environment=NAME)["space"]
            baseline = footprint(app.pid)
            client.call("frame.watch", space=s, enabled=enabled)
            samples = []

            def sample():
                samples.append(footprint(app.pid))
                return end.exists()

            wait_until(sample, timeout=25)
            memory = dict(beforeWatch=baseline, paused=samples[-1], n=len(samples),
                          sampledPeakRssBytes=max(r["rssBytes"] for r in samples))
            # All MCP inspections happen after pause. No frame.get or PNG
            # generation competes with presentation during the timed interval.
            pool = client.call("frame.stats", space=s)
            frames = [f for f in client.call("frame.list", space=s)["frames"]
                      if f["desktop"] and f["viewId"] == "stage"]
            assert len(frames) == int(enabled), frames
            if enabled:
                f = frames[0]
                assert (f["width"], f["height"]) == (3840, 2160), f
                assert f["revision"] == revision
                assert pool["pixelBytes"] == 3840 * 2160 * 4 and pool["blocks"] == 1, pool
                assert pool["frames"] == 1 and pool["peakBytes"] <= pool["budgetBytes"]
            else:
                assert pool["frames"] == pool["chargedBytes"] == 0, pool
        stdout, stderr = app.communicate(timeout=15)
        assert app.returncode == 0, stderr
        state = json.loads(stdout)
        assert not state["message"] and state["revision"] == revision, state
        if enabled:
            assert f["request"]["t"] == state["time"], (f, state)
        all_stats = [json.loads(x) for x in re.findall(rb"CUTRANS_VIDEO_STATS (\{.*\})", stderr)]
        streams = [x for x in all_stats if x["live_presented"]]
        assert len(streams) == 1, (state, all_stats)
        m = streams[0]
        cpu_ns = sum(samples[-1][k] - baseline[k] for k in ("userNs", "systemNs"))
        return dict(watch=enabled, trial=trial, seconds=state["time"],
                    cpuMs=round(cpu_ns / 1e6, 3),
                    elapsedPerPresentedMs=round(1000 * state["time"] / m["live_presented"], 3),
                    meanAgeMs=round(m["total_age_ns"] / m["live_presented"] / 1e6, 3),
                    meanVisibleAgeMs=round(m["total_visible_age_ns"] / m["visible_ticks"] / 1e6, 3),
                    stats=m, memory=memory, pool=pool)
    finally:
        if app.poll() is None:
            app.kill()
            app.wait()
        app.stdout.close()
        app.stderr.close()


@contextmanager
def fixture(dev_runtime):
    if dev_runtime:
        folder = Path(os.environ["CUTRANS_TASK_DIR"]) / "build/bin"
        desktop, host = folder / "cutrans", folder / "cutrans-headless"
        sdk = freeze.kit
    else:
        freeze.verify()
        bundle = freeze.release / freeze.app
        desktop, host = bundle / freeze.binary, bundle / freeze.headless
        sdk = freeze.release / "SDK"
    proof = Path(os.environ["CUTRANS_PROOF_DIR"]) / ("gui-frames-dev" if dev_runtime else f"gui-frames-{freeze.build}")
    proof.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as temp:
        work = Path(temp)
        env = dict(os.environ, HOME=temp, CFFIXED_USER_HOME=temp, TMPDIR=temp + "/",
                   CUTRANS_HOME=str(work / "profile"))
        env.pop("CUTRANS_RUNTIME", None)
        if dev_runtime:
            env["CUTRANS_RUNTIME"] = str(dev_runtime.resolve())

        prepare_services(host, env['CUTRANS_HOME'], env=env)
        def connect(mode):
            client = Client(host, mode=mode)
            client.env = env.copy()
            return client

        target, revision = prepare(work, env, connect, sdk)
        result = dict(build=freeze.build, desktop=freeze.sha(desktop), headless=freeze.sha(host),
                      revision=revision, source=freeze.digest(SOURCE.encode()))
        yield desktop, work, proof, env, connect, target, revision, result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dev-runtime", type=Path, help="Use a managed development build and this LLVM runtime")
    parser.add_argument("--bench", action="store_true", help="Compare 4K offscreen delivery with watch off/on")
    args = parser.parse_args()
    with fixture(args.dev_runtime) as (desktop, work, proof, env, connect, target, revision, result):
        if args.bench:
            result["runs"] = []
            for trial, watch in enumerate((False, True, True, False)):
                item = playback_cost(desktop, work, env, connect, target, revision, trial, watch)
                result["runs"].append(item)
                print({key: val for key, val in item.items() if key not in ("stats", "memory", "pool")}, flush=True)
            # The automation script calls runFor(0.05) before each frame.
            # Its clock does not represent the physical display refresh rate.
            def mean(enabled):
                samples = [r["elapsedPerPresentedMs"] for r in result["runs"] if r["watch"] == enabled]
                return sum(samples) / len(samples)
            result["method"] = ("3840×2160 离屏舞台，订阅关、开、开、关。NanoUI 每轮先运行 50 ms 事件循环，"
                                "按播放游标经过的秒数除以实际新呈现帧数。CPU 与常驻内存从订阅前采到暂停后，"
                                "包含播放前后固定的界面等待。差值包含调度、复制与像素转换，不能推算屏幕帧率上限。")
            result["addedMsPerPresented"] = round(mean(True) - mean(False), 3)
            print("Added ms per presentation", result["addedMsPerPresented"])
            freeze.save(proof / "playback-4k.json", result)
            return
        for dark in (False, True):
            result["dark" if dark else "light"] = run(
                desktop, work, proof, env, connect, target, revision, dark)
        freeze.save(proof / "exchange.json", result)
        print("Verified desktop ⇄ MCP, straight RGBA, cropped review, editor theme, playback", proof)


if __name__ == "__main__":
    main()
