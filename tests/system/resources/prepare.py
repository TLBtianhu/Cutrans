"""Exercise actual ct.space and ct.decode.video providers under memory pressure.

Use --capture-only for an independent image / mesh baseline. Each run starts
with a clean, isolated profile. The desktop script observes registered stage
pixels via MCP while the same desktop process handles memory notifications.
"""

import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
import tempfile
from time import monotonic, perf_counter_ns, sleep

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import disk
from frontends.runtime import Peer
from service_fixture import install_packages

NAME = "资源准备与回收"
SIZES = dict(width=320, height=180, t=0)
RGBA = dict(encoding="rgba")
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"])


def digest(data):
    return sha256(data).hexdigest()


def scene_values():
    return dict(sky="stars", camera=dict(yaw=0, pitch=0),
                meshes=[{"$id": "planet", "name": "中心球体", "shape": "sphere",
                         "color": "#3D8AF7", "sx": 2.5, "sy": 2.5, "sz": 2.5},
                        {"$id": "ring", "name": "外环", "shape": "torus", "rx": 58,
                         "color": "#F5A862", "sx": 4.6, "sy": 4.6, "sz": 4.6}])


def create(owner, s, plugin, values):
    return owner.call("create", space=s, plugin=plugin, values=values)["id"]


def fixture(owner, work, home):
    movie = work / "chart.mov"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                    "testsrc2=size=320x180:rate=24:duration=2", "-pix_fmt", "yuv420p",
                    "-c:v", "libx264", "-threads", "1", "-g", "48", "-bf", "3", movie],
                   check=True, timeout=20)
    owner.call("env.create", environment=NAME)
    s = owner.call("open", environment=NAME)["space"]
    aid = owner.call("asset.import", space=s, path=str(movie))["id"]
    ids = dict(scene=create(owner, s, "ct.space", scene_values()),
               video=create(owner, s, "ct.decode.video", dict(asset=aid)))
    job = owner.call("job.start", space=s, id=ids["scene"], name="exportGLB", args=dict(t=0))
    key = dict(space=s, job=job["job"])
    deadline = monotonic() + 20
    while job["status"] in ("queued", "running"):
        assert monotonic() < deadline, job
        sleep(.01)
        job = owner.call("job.status", **key)
    assert job["status"] == "ready" and not job["stale"], job
    asset, = owner.call("job.commit", **key)["createdAssets"]
    owner.call("env.flush", space=s)
    folder = home / "Environments" / NAME
    saved = disk.read(folder)
    assert saved["comps"][str(ids["scene"])]["values"]["glb"] == asset
    glb = saved["assets"][str(asset)]
    assert glb["size"] > 1024 and glb["title"].endswith("glb")
    return s, ids, aid, saved["revision"], folder, dict(glb=glb["sha"], movie=digest(movie.read_bytes()))


def stage_pixels(reply):
    raw = base64.b64decode(reply["rgba"], validate=True)
    assert len(raw) == reply["width"] * reply["height"] * 4 > 0
    assert len(set(raw)) > 40
    return digest(raw)


def release(c, s, r):
    if r.get("frame") is not None:
        assert c.call("frame.release", space=s, frame=r["frame"])["released"]


def sample(c, s, target, *, hold=False, request=SIZES, **options):
    start = perf_counter_ns()
    result = c.call("observe", space=s, id=target, request=request, delivery=RGBA, stats=True, **options)
    ns = perf_counter_ns() - start
    assert any(entry["id"] == target for entry in result["stats"]["samples"])
    pixels = stage_pixels(result)
    if not hold:
        release(c, s, result)
    return dict(ns=ns, rgba=pixels, frame=result["frame"] if hold else None)


def compare_held(c, s, held):
    for old in held.values():
        new = c.call("frame.get", space=s, frame=old["frame"], delivery=RGBA)
        assert stage_pixels(new) == old["rgba"]
        release(c, s, new)


def pick(c, s, scene):
    key = dict(space=s, observer="建模", viewId="调角度")
    c.call("view.create", **key, id=scene)
    args = dict(**key, id=scene, editor="ct.space.editor/main")
    c.call("view", **args, settings=dict(selected=""))
    shot = c.call("observe", **args, request=SIZES, delivery=RGBA)
    stroke = dict(**key, observation=shot["observation"], x=160, y=90)
    c.call("pointer", **stroke, phase="down")
    selected = c.call("observe", **args, request=SIZES, delivery=RGBA)
    assert selected["preview"] and selected["view"]["selected"] == "planet"
    assert stage_pixels(selected) != stage_pixels(shot)
    assert c.call("pointer", **stroke, phase="cancel")["cancelled"]
    intact = c.call("observe", **args, request=SIZES, delivery=RGBA)
    assert stage_pixels(intact) == stage_pixels(shot)
    for item in shot, selected, intact:
        release(c, s, item)
    c.call("view.close", **key)
    return stage_pixels(selected)


def snapshot(c, level=None):
    r = (c.call("runtime.trim", level=level, instances="all") if level else
         c.call("runtime.resources", instances="all"))
    assert not r["active"] and not r["leases"]
    assert not r["scratch"]["leaks"] and not r["scratch"]["bytes"]
    return {k: r[k] for k in ("requests", "hits", "creates", "destroys", "idle", "bytes", "rejected",
                               "failures", "cancelled", "unknownCount", "managedBytes", "knownBytes", "estimatedBytes",
                               "scratch", "detached", "cache", "entries", "pressure",
                               "trimmed", "shrunk", "shrunkBytes", "evictedResults") if k in r}


def preview_cost(c, s, scene):
    # Force a fresh raster pass. Include MCP dispatch but no transfer of pixels
    # in the timings. Compare the actual rendered frame outside that interval.
    request = dict(width=640, height=360, t=0)
    elapsed = []
    hashes = []
    for i in range(11):
        start = perf_counter_ns()
        r = c.call("observe", space=s, id=scene, request=request, delivery=dict(encoding="none"), stats=True)
        elapsed.append(perf_counter_ns() - start)
        assert r["stats"]["renders"] == 1 and not r["stats"]["memoHits"]
        if i in (0, 10):
            pixels = c.call("frame.get", space=s, frame=r["frame"], delivery=RGBA)
            hashes.append(stage_pixels(pixels))
            release(c, s, pixels)
        release(c, s, r)
    assert hashes[0] == hashes[1]
    return dict(request=request, rgba=hashes[0], elapsedNs=elapsed, medianNs=median(elapsed))


def memory(c, s, ids, aid, cold, expected):
    start = snapshot(c)
    assert start["scratch"]["allocations"] == start["scratch"]["releases"] > 0
    assert start["scratch"]["peakBytes"] >= SIZES["width"] * 32 * 4 * 4
    assert start["idle"] == 1 and start["entries"][0]["kind"] == "media-index/1"
    next_cursor = create(c, s, "ct.decode.video", dict(asset=aid))
    final_cursor = create(c, s, "ct.decode.video", dict(asset=aid))
    warning = snapshot(c, "warning")
    assert warning["idle"] == 1 and warning["bytes"] == start["bytes"] and not warning["shrunk"]
    assert warning["pressure"]["lastLevel"] == "warning"
    compare_held(c, s, cold)
    warm = {"video": sample(c, s, next_cursor), "scene": sample(c, s, ids["scene"])}
    reused = snapshot(c)
    assert reused["hits"] == start["hits"] + 1 and reused["creates"] == start["creates"]
    critical = snapshot(c, "critical")
    assert not critical["bytes"] and not critical["idle"] and critical["trimmed"] == 1
    assert critical["pressure"]["lastLevel"] == "critical"
    compare_held(c, s, cold)
    rebuilt = {"video": sample(c, s, final_cursor), "scene": sample(c, s, ids["scene"])}
    restored = snapshot(c)
    assert restored["creates"] == start["creates"] + 1
    for r in warm, rebuilt:
        assert all(r[k]["rgba"] == expected[k] for k in r)
    return dict(before=start, warning=warning, reused=reused, critical=critical,
                restored=restored, warm=warm, rebuilt=rebuilt)


def compare_fresh(c, ids, expected):
    s = c.call("open", environment=NAME)["space"]
    results = {k: sample(c, s, i) for k, i in ids.items()}
    assert all(v["rgba"] == expected[k] for k, v in results.items())
    r = snapshot(c)
    assert r["rejected"] and not r["creates"] and not r["bytes"]
    return dict(samples=results, resources=r)


def after_close(c, s):
    c.call("close", space=s)
    c.call("runtime.trim")

    def closed():
        r = snapshot(c)
        return r if not (r["bytes"] or r["unknownCount"] or r["detached"]["bytes"] or
                         r["detached"]["unknownCount"] or r["cache"]["outputBytes"] or
                         r["cache"]["currentBytes"]) else None

    result = wait_for(closed)
    assert result["creates"] == result["destroys"]
    for k in ("scratch", "detached"):
        assert result[k]["allocations"] == result[k]["releases"] and not result[k]["leaks"]
    return result


def wait_for(condition, seconds=4):
    deadline = monotonic() + seconds
    while not (r := condition()):
        assert monotonic() < deadline, condition
        sleep(.005)
    return r


def desktop(gui, settings, connect, name, target, expected, revision, *, pressure):
    ready = settings["cwd"] / f"{name}-ready.json"
    shot = PROOF / f"prepare-{name}.png"
    script = f"resize:930x640;live:0.4;targets:{ready};live:2.5"
    cmd = [gui, "--studio", "--environment", NAME, "--id", str(target), "--silent",
           f"--nanoui-snapshot={shot}", f"--nanoui-script={script}"]
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, **settings) as proc:
        try:
            wait_for(lambda: ready.exists() or proc.poll() is not None, seconds=25)
            assert proc.poll() is None
            with connect() as c:
                s = c.call("open", environment=NAME)["space"]
                c.call("frame.watch", space=s, enabled=True)

                def registered():
                    rows = c.call("frame.list", space=s)["frames"]
                    return next((r for r in rows if r["desktop"] and r["surface"] == "image/stage" and
                                 r["id"] == target and r["revision"] == revision), None)

                original = wait_for(registered, seconds=2)
                assert original["encoding"] == "none"
                c.call("frame.watch", space=s, enabled=False)

                def get(**args):
                    r = c.call("frame.get" if "frame" in args else "observe", space=s, delivery=RGBA, **args)
                    result = stage_pixels(r)
                    release(c, s, r)
                    return result

                rgba = get(frame=original["frame"])
                request = original["request"]
                report = dict(request=request, rgba=rgba)
                source = dict(id=target, request=request, stats=True)
                if original.get("editor"):
                    source.update({k: original[k] for k in ("editor", "observer", "viewId")})
                assert get(**source) == rgba, (name, original)
                if pressure:
                    report["before"] = snapshot(c)
                    for level in ("warning", "critical"):
                        report[level] = snapshot(c, level)
                        assert get(frame=original["frame"]) == get(**source) == rgba
                assert sample(c, s, target)["rgba"] == expected
                assert c.call("state", space=s)["revision"] == revision
            out, _ = proc.communicate(timeout=10)
            assert proc.returncode == 0 and shot.stat().st_size > 512
            final = json.loads(out)
            assert final["id"] == target and final["revision"] == revision and not final["message"], final
            report["screenshot"] = digest(shot.read_bytes())
            return report
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=10)


def cancel(a, b, s, ids, aid, expected):
    from client import ToolError

    # Separate compositions for a dense preview and a fresh decoder cursor.
    # Use resource changes to prove work started; avoid sleep-based races.
    scene = scene_values()
    scene["meshes"] = [dict(scene["meshes"][1], **{"$id": f"r{i}", "ry": i * 7, "x": (i-8)/8})
                       for i in range(16)]
    dense = create(a, s, "ct.space", scene)
    target = create(a, s, "ct.decode.video", dict(asset=aid))
    recorded = {}
    request = dict(t=1.5, width=1920, height=1080)
    for name, old, winner in (("scene", dense, "video"), ("video", target, "scene")):
        before = snapshot(b, "critical")["requests"]
        latest = dict(demand="latest", observer="拖动", viewId=name, demandTarget="stage")
        with ThreadPoolExecutor(1) as pool:
            def displaced():
                try:
                    a.call("observe", space=s, id=old, stats=True, request=request,
                           delivery=dict(encoding="none"), **latest)
                except ToolError as exc:
                    assert exc.payload["err"] == "Superseded", exc.payload
                    return perf_counter_ns()
                raise AssertionError(f"{name}: old result completed before it was replaced")

            future = pool.submit(displaced)
            deadline = monotonic() + 5
            while True:
                r = b.call("runtime.resources")
                if (name == "scene" and r["scratch"]["bytes"]) or (name == "video" and r["requests"] > before):
                    break
                assert monotonic() < deadline and not future.done(), name
            started = perf_counter_ns()
            shot = sample(b, s, ids[winner], **latest)
            assert shot["rgba"] == expected[winner]
            replaced = future.result(timeout=10)

        def settled():
            now = b.call("runtime.resources")
            return not (now["creating"] or now["active"] or now["scratch"]["bytes"])

        wait_for(settled)
        recorded[name] = dict(winner=winner, activeBytes=r["scratch"]["bytes"], creating=r["creating"],
                              superseded=True, supersededNs=replaced - started, winnerNs=shot["ns"],
                              settledByNs=perf_counter_ns() - started, resources=snapshot(b))
        # Re-run the interrupted composition itself and compare against an
        # exact render. Switching back to the normal scene is a separate check.
        again = sample(a, s, old, request=request, **latest)
        assert again["rgba"] == sample(b, s, old, request=request)["rgba"]
        recorded[name]["restart"] = again
        assert sample(a, s, ids[name], **latest)["rgba"] == expected[name]
    return recorded


def run(release_dir, work, capture_only, baseline):
    sys.path.insert(0, str(release_dir / "SDK"))
    from client import Client, install_services
    seal = json.loads((release_dir / "frozen.json").read_bytes())
    host, = release_dir.glob("*.app/Contents/MacOS/cutrans-headless")
    gui = host.with_name("cutrans")
    plugins = release_dir / "Plugins"
    assert digest(gui.read_bytes()) == seal["binary"] and digest(host.read_bytes()) == seal["headless"]
    assert digest((release_dir / "SDK/client.py").read_bytes()) == seal["sdk"]["client.py"]
    report = dict(host=seal["headless"], desktop=seal["binary"], sdk=seal["archive"], captureOnly=capture_only)
    report["plugins"] = {name: digest((plugins / f"{name}.cti").read_bytes())
                         for name in ("ct.space", "ct.space.editor", "ct.decode", "ct.decode.video")}
    home = work / "home"
    env = {k: v for k, v in os.environ.items() if not k.startswith("CUTRANS_")}
    env.update(CUTRANS_HOME=str(home), HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work)+"/")
    install_services(host, home, plugins, env=env, services=["gui", "mcp"])
    launch = dict(exe=host, settings=dict(cwd=work, env=env))

    def connect():
        c = Client(host, mode="attach")
        c.env = env
        return c

    with Peer(launch, "serve") as owner:
        install_packages(owner, plugins, "ct.space.editor", "ct.decode.video")
        s, ids, aid, revision, folder, expected = fixture(owner, work, home)
        with connect() as a, connect() as b:
            cold = {"scene": sample(a, s, ids["scene"], hold=True)}
            report["afterScene"] = snapshot(a)
            if not capture_only:
                scratch = report["afterScene"]["scratch"]
                assert scratch["allocations"] == scratch["releases"] > 0
                assert scratch["peakBytes"] >= SIZES["width"] * 32 * 4 * 4 * 2
            cold["video"] = sample(a, s, ids["video"], hold=True)
            report["afterVideo"] = snapshot(a)
            expected.update({k: row["rgba"] for k, row in cold.items()})
            expected["pick"] = pick(b, s, ids["scene"])
            report["preview"] = preview_cost(b, s, ids["scene"])
            report.update(ids=ids, reference=expected, cold=cold)
            if baseline:
                reference = json.loads(baseline.read_bytes())
                assert reference["captureOnly"] and reference["reference"] == expected, (reference["reference"], expected)
                assert reference["preview"]["rgba"] == report["preview"]["rgba"]
                report["referenceHost"] = reference["host"]
            if not capture_only:
                report["memory"] = memory(a, s, ids, aid, cold, expected)
                report["cancel"] = cancel(a, b, s, ids, aid, expected)
                revision = owner.call("state", space=s)["revision"]
            for row in cold.values():
                release(a, s, row)
            owner.call("env.flush", space=s)
            stamp = disk.stamp(folder)
            report["afterClose"] = after_close(a, s)
    report["revision"] = revision
    for name, target in ids.items():
        report[name] = desktop(gui, launch["settings"], connect, name, target, expected[name], revision,
                               pressure=not capture_only)
        if baseline:
            assert report[name]["request"] == reference[name]["request"]
            assert report[name]["rgba"] == reference[name]["rgba"]
    if not capture_only:
        env.update(CUTRANS_INSTANCE_BYTES="0")
        with Peer(launch, "serve") as owner:
            owner.call("runtime.resources")
            with connect() as c:
                report["zero"] = compare_fresh(c, ids, expected)
        assert disk.stamp(folder) == stamp
    report["ok"] = True
    return report


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--release", required=True, type=Path)
    p.add_argument("--capture-only", action="store_true")
    p.add_argument("--baseline", type=Path)
    args = p.parse_args()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as path:
        result = run(args.release.resolve(), Path(path), args.capture_only, args.baseline)
    file = PROOF / ("prepare-input.json" if args.capture_only else "prepare.json")
    file.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
    print(file, result["reference"])
