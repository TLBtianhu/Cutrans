"""Cross-check a GPU-only player in the NanoUI stage and public MCP.

Run in a managed task. Pass --app and --sdk for final acceptance, or
--bin and --runtime for a development build. The stage renders in Metal
offscreen on macOS. Its screenshots never call the host pixel endpoint.
"""
from argparse import ArgumentParser
from base64 import b64decode
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from delivery.metal_chain import ROOT, DEFAULT, EXAMPLES, MONITOR, ENV, check, compiler_environment, pack, reference, verify_instances
from delivery.video_region import pixels


def timed_surface(src):
    # The instrumented monitor selects a texture case using the requested time.
    path = src / "sunset/plugin.json"
    manifest = json.loads(path.read_bytes())
    manifest["formats"]["atelier.surface"]["request"]["fields"]["t"] = dict(type="number", default=0)
    path.write_text(json.dumps(manifest, ensure_ascii=False))


def prepare(work, sdk, connect):
    src = work / "source"
    shutil.copytree(EXAMPLES, src)
    timed_surface(src)
    player = src / "monitor"
    body = Path(__file__).with_suffix(".m").read_text()
    (player / "platform/apple.m").write_text(body)
    packages = pack(work, sdk, src)
    av = shutil.copytree(player, src / "av")
    manifest = json.loads((player / "plugin.json").read_text())
    manifest["name"] = MONITOR + ".av"
    manifest["player"]["as"] = "av"
    (av / "plugin.json").write_text(json.dumps(manifest))
    (av / "platform/apple.m").write_text("#define TEST_AV\n" + body)
    av_pack = work / "av.cti"
    subprocess.run([sys.executable, "-B", sdk / "pack.py", av, av_pack,
                    "--lib", src / "sunset"], cwd=work, env=compiler_environment(), check=True)
    with connect() as c:
        for pkg in packages:
            c.call("install", path=str(pkg))
        c.call("env.create", environment=ENV)
        s = c.call("open", environment=ENV)["space"]
        sky = c.call("create", space=s, plugin="atelier.sunset")["id"]
        tone = c.call("create", space=s, plugin="atelier.duotone",
                      values=dict(source=sky, strength=75))["id"]
        c.call("env.flush", space=s)
    return sky, tone, av_pack


def oracle(size, amounts):
    expected = reference(size, 63, amounts)
    expected[:8] = bytes((149, 54, 32, 128, 0, 0, 0, 0))
    return expected


def counters(c, s):
    return c.call("frame.stats", space=s)["process"]


def repeated(c, s, tone):
    def observe(t):
        return c.call("observe", space=s, id=tone, player=MONITOR,
                      request=dict(t=t, width=337, height=193), delivery=dict(encoding="none"))

    before = counters(c, s)
    first = observe(107)
    one = c.call("frame.stats", space=s)
    second = observe(108)
    two = c.call("frame.stats", space=s)
    assert first["sourceId"] == second["sourceId"]
    assert one["pixelBytes"] == two["pixelBytes"] and two["blocks"] == 1
    assert two["process"]["blocks"] == 1 and two["frames"] == 2
    for frame in (first, second):
        get = c.call("frame.get", space=s, frame=frame["frame"], delivery=dict(
            crop=dict(x=0, y=0, width=2, height=1), encoding="rgba"))
        assert list(b64decode(get["rgba"])) == [149, 54, 32, 128, 0, 0, 0, 0]
        for item in (frame, get):
            c.call("frame.release", space=s, frame=item["frame"])
    after = counters(c, s)
    assert after["readbacks"] == before["readbacks"] + 1
    assert after["readbackPayloadBytes"] - before["readbackPayloadBytes"] == 8
    assert after["liveBytes"] == before["liveBytes"]
    # Ask the plugin to check an ARC weak reference, independently of the
    # bytes reported by frame.stats. The original texture must be gone.
    witness = observe(109)
    c.call("frame.release", space=s, frame=witness["frame"])
    return dict(sourceId=first["sourceId"], allocations=two["blocks"], frames=two["frames"],
                textureBytes=two["pixelBytes"], reads=after["readbacks"]-before["readbacks"],
                weakReferenceCleared=True)


def pressure(c, s, tone):
    # High resolution but tiny wire deliveries. The held texture, its optional
    # CPU plane and the observation metadata must each obey their own budget.
    records = []
    for t in range(6):
        r = c.call("observe", space=s, id=tone, player=MONITOR,
                   request=dict(t=t, width=3840, height=2160), delivery=dict(encoding="none"))
        get = c.call("frame.get", space=s, frame=r["frame"], delivery=dict(
            crop=dict(x=0, y=0, width=2, height=1), encoding="rgba"))
        assert list(b64decode(get["rgba"])) == [149, 54, 32, 128, 0, 0, 0, 0]
        c.call("frame.release", space=s, frame=get["frame"])
        row = c.call("frame.stats", space=s)
        assert row["chargedBytes"] <= row["budgetBytes"]
        proc = row["process"]
        assert proc["cachedReadbackBytes"] <= proc["readbackBudgetBytes"]
        records.append(dict(frames=row["frames"], evicted=row["evictions"],
                            textureBytes=proc["textureBytes"], readbackBytes=proc["readbackBytes"]))
    assert records[-1]["evicted"] > records[0]["evicted"]
    for item in c.call("frame.list", space=s)["frames"]:
        c.call("frame.release", space=s, frame=item["frame"])
    assert counters(c, s)["liveBytes"] == 0
    return records


def measure(c, s, tone, timecode, size, av=False, trim=False):
    w, h = size
    before = counters(c, s)
    r = c.call("observe", space=s, id=tone, player=MONITOR + (".av" if av else ""),
               request=dict(t=timecode, width=w, height=h, frames=64, rate=48000),
               delivery=dict(encoding="none"))
    assert r["backend"] == "metal" and r["frame"] and "image" not in r, r
    if av:
        assert r["transport"] == "av" and len(b64decode(r["audio"])) >= 64 * 4
    f = r["frame"]
    if trim:
        # No CPU copy exists yet. Returning all three command queues and
        # pipelines must not take the displayed texture away from its owner.
        ready = counters(c, s)
        assert ready["readbacks"] == before["readbacks"] and ready["textureBytes"] > 0
        idle = c.call("runtime.resources", instances="all")
        verify_instances(idle, {"atelier.sunset": 2, "atelier.duotone": 2, MONITOR: 2})
        freed = c.call("runtime.trim", instances="all")
        verify_instances(freed, {})
        assert freed["trimmed"] == 3, freed
        assert counters(c, s)["textureBytes"] == ready["textureBytes"]
    p = c.call("frame.point", space=s, frame=f, x=2, y=1)
    assert (p["x"], p["y"]) == (2, 1)
    desc = c.call("frame.get", space=s, frame=f, delivery=dict(encoding="none", maxWidth=23))
    assert desc["sourceId"] == r["sourceId"]
    waiting = counters(c, s)
    assert waiting["readbacks"] == before["readbacks"] and waiting["textureBytes"] > 0
    assert waiting["readbackBytes"] == before["readbackBytes"]
    assert waiting["displayBytes"] == 0
    sample = dict(encoding="rgba", crop=dict(x=0, y=0, width=2, height=1))
    marker = c.call("frame.get", space=s, frame=f, delivery=sample)
    assert list(b64decode(marker["rgba"])) == [149, 54, 32, 128, 0, 0, 0, 0]
    after = counters(c, s)
    assert after["readbacks"] == before["readbacks"] + 1
    assert after["readbackPayloadBytes"] - before["readbackPayloadBytes"] == 8
    assert after["readbackBytes"] - before["readbackBytes"] == os.sysconf("SC_PAGESIZE")
    full = c.call("frame.get", space=s, frame=f)
    assert full["sourceId"] == r["sourceId"]
    digest = check(pixels(full), oracle(size, [75]))
    complete = counters(c, s)
    assert complete["readbacks"] == after["readbacks"] + 1
    assert complete["readbackPayloadBytes"] - after["readbackPayloadBytes"] == w*h*4
    # A full plane supersedes the first idle crop and can serve a different one.
    edge = c.call("frame.get", space=s, frame=f, delivery=dict(
        encoding="rgba", crop=dict(x=w-1, y=h-1, width=1, height=1)))
    assert b64decode(edge["rgba"]) == oracle(size, [75])[-4:]
    assert counters(c, s)["readbacks"] == complete["readbacks"]
    c.call("frame.release", space=s, frame=edge["frame"])
    for item in (r, marker, desc, full):
        assert c.call("frame.release", space=s, frame=item["frame"])["released"]
    end = counters(c, s)
    assert end["liveBytes"] == before["liveBytes"] and not end["readbackFailures"], end
    if trim:
        assert c.call("runtime.resources")["creates"] == idle["creates"]
    return dict(timecode=timecode, size=size, sha256=digest, av=av, trimmedBeforeRead=trim,
                texture=waiting["textureBytes"], readback=after["readbackBytes"],
                reads=end["readbacks"]-before["readbacks"], bytesAfterRelease=end["liveBytes"])


def headless(connect, tone, report):
    from client import ToolError
    with connect() as c:
        s = c.call("open", environment=ENV)["space"]
        report["pixels"] = [measure(c, s, tone, t, DEFAULT, trim=t in (100, 102)) for t in (100, 101, 102, 103)]
        assert len(set(row["sha256"] for row in report["pixels"])) == 1
        # A page-aligned destination can be imported directly by Metal.
        report["pixels"].append(measure(c, s, tone, 100, (512, 256)))
        report["faults"] = []
        for t in (104, 105, 106):
            try:
                c.call("observe", space=s, id=tone, player=MONITOR,
                       request=dict(t=t, width=337, height=193), delivery=dict(encoding="none"))
            except ToolError as e:
                report["faults"].append(dict(t=t, err=e.payload["err"], detail=str(e)))
            else:
                raise AssertionError(f"invalid texture returned at t={t}")
            assert not c.call("frame.list", space=s)["frames"]
            assert counters(c, s)["liveBytes"] == 0
        assert "InvalidMetalDimensions" in str(report["faults"][0])
        assert all("Metal display requires" in r["detail"] for r in report["faults"][1:])
        report["recovery"] = measure(c, s, tone, 100, DEFAULT)
        report["sameTexture"] = repeated(c, s, tone)
        report["pressure4K"] = pressure(c, s, tone)


def await_marker(proc, action):
    until = time.monotonic() + 20
    while time.monotonic() < until:
        if proc.poll() is not None:
            raise AssertionError((proc.returncode, proc.stdout.read()[-800:]))
        value = action()
        if value:
            return value
        time.sleep(.01)
    raise TimeoutError("desktop did not reach the expected frame")


def screenshot(path, work, amount):
    # Independently identify four flat colour regions in the actual desktop.
    bmp = work / "snapshot.bmp"
    subprocess.run(["/usr/bin/sips", "-s", "format", "bmp", path, "--out", bmp],
                   check=True, stdout=subprocess.DEVNULL)
    raw = bmp.read_bytes()
    counts = []
    for r, g, b in ((255, 232, 164), (140, 63, 105), (70, 42, 84), (25, 25, 56)):
        red = (r*(100-amount) + b*amount + 50)//100
        blue = (b*(100-amount) + r*amount + 50)//100
        counts.append(raw.count(bytes((blue, g, red))))
    assert min(counts) > 1000, (amount, counts)
    return dict(file=path.name, hash=sha256(path.read_bytes()).hexdigest(), matchingPixels=counts)


def desktop(exe, work, proof, connect, env, sky, tone, report):
    first, second = [proof / f"metal36-{name}.png" for name in ("desktop", "review")]
    detail = proof / "metal37-region.png"
    marker, reviewing = work / "ready", work / "reviewing"
    playing, paused = work / "playing", work / "paused"
    actions = ["resize:1040x700", "live:0.5", f"snap:{first}", f"targets:{marker}", "live:3.0",
               f"snap:{second}", f"targets:{reviewing}", "live:1.5", f"snap:{detail}",
               "id:stage/dismissFrame", "live:0.25", "id:transport/play",
               f"targets:{playing}", "live:1.35", "id:transport/pause", f"targets:{paused}", "live:0.7"]
    proc = subprocess.Popen([exe, "--studio", "--silent", "--environment", ENV, "--id", str(tone),
                             "--nanoui-dark", "--nanoui-script=" + ";".join(actions),
                             "--nanoui-snapshot=" + str(work / "end.png")],
                            cwd=work, env=env, stdout=subprocess.PIPE)
    try:
        await_marker(proc, marker.exists)
        with connect("attach") as c:
            s = c.call("open", environment=ENV)["space"]
            c.call("frame.watch", space=s, enabled=True)

            def latest(after=-1):
                return next((f for f in c.call("frame.list", space=s)["frames"]
                             if f["desktop"] and f["id"] == tone and f["player"] == MONITOR and f["request"]["t"] > after), None)

            shown = await_marker(proc, latest)
            assert shown["backend"] == "metal", shown
            initial = counters(c, s)
            assert initial["textureBytes"] and not initial["readbacks"], initial

            def peek(_):
                with connect("attach") as other:
                    return other.call("frame.get", space=s, frame=shown["frame"], delivery=dict(
                        crop=dict(x=0, y=0, width=2, height=1), encoding="rgba"))

            with ThreadPoolExecutor(max_workers=4) as pool:
                reads = list(pool.map(peek, range(4)))
            for read in reads:
                assert read["sourceId"] == shown["sourceId"]
                assert list(b64decode(read["rgba"])) == [149, 54, 32, 128, 0, 0, 0, 0]
                c.call("frame.release", space=s, frame=read["frame"])
            shared = counters(c, s)
            assert shared["readbacks"] == 1, shared
            assert shared["readbackPayloadBytes"] == 8, shared
            # Reverse direction. Release the number before the GUI draws.
            source = c.call("observe", space=s, id=sky, player=MONITOR,
                            request=dict(t=101, width=768, height=432), delivery=dict(encoding="none"))
            assert source["backend"] == "metal"
            view = dict(observer=shown["observer"], viewId=shown["viewId"])
            c.call("frame.show", space=s, frame=source["frame"], **view)
            crop = dict(x=444, y=174, width=40, height=28)
            tile = c.call("frame.get", space=s, frame=source["frame"],
                          delivery=dict(crop=crop, encoding="none", maxWidth=20))
            c.call("frame.release", space=s, frame=source["frame"])
            await_marker(proc, reviewing.exists)
            assert counters(c, s)["readbacks"] == shared["readbacks"]
            c.call("frame.show", space=s, frame=tile["frame"], **view)
            c.call("frame.release", space=s, frame=tile["frame"])
            transfer = counters(c, s)
            assert transfer["readbackPayloadBytes"] == 8 + 40 * 28 * 4, transfer
            await_marker(proc, playing.exists)
            play = await_marker(proc, lambda: latest(.05))
            nxt = await_marker(proc, lambda: latest(play["request"]["t"] + .12))
            assert play["backend"] == nxt["backend"] == "metal"
            await_marker(proc, paused.exists)
            final = counters(c, s)
            assert final["readbacks"] == 2 and not final["readbackFailures"], final
            report["gui"] = dict(still=shown, initial=initial, consumers=len(reads), shared=shared,
                                 review=transfer, reviewCrop=crop,
                                 playback=[play, nxt], final=final)
            c.call("frame.watch", space=s, enabled=False)
        raw, _ = proc.communicate(timeout=10)
        assert proc.returncode == 0 and not json.loads(raw)["message"], raw
        report["gui"]["screens"] = [screenshot(first, work, 75), screenshot(second, work, 0)]
        # The cropped sun occupies almost the entire stage. Sampling at
        # the original origin (or applying x/y twice) would show sky instead.
        bmp = work / "crop.bmp"
        subprocess.run(["/usr/bin/sips", "-s", "format", "bmp", detail, "--out", bmp],
                       check=True, stdout=subprocess.DEVNULL)
        count = bmp.read_bytes().count(bytes((164, 232, 255)))
        assert count > 200_000, count
        report["gui"]["screens"].append(dict(file=detail.name, hash=sha256(detail.read_bytes()).hexdigest(),
                                             matchingPixels=[count]))
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        proc.stdout.close()


def run(args, work, proof):
    from client import Client, install_services
    env = dict(HOME=str(work), TMPDIR=str(work)+"/", CFFIXED_USER_HOME=str(work),
               CUTRANS_HOME=str(work/"profile"), PATH="/no-tools")
    if args.runtime:
        runtime = args.runtime.resolve()
        if runtime.suffix == ".zip":
            with zipfile.ZipFile(runtime) as z:
                z.extractall(work)
            runtime = work / "Runtime" / "libcutrans-llvm.dylib"
            runtime.chmod(0o755)
        env["CUTRANS_RUNTIME"] = str(runtime)
    exe = args.bin.resolve() / "cutrans"
    host = exe.with_name("cutrans-headless")
    services = install_services(host, work/"profile", args.services, env=env)

    def connect(mode="isolated"):
        client = Client(host, mode=mode)
        client.env = env.copy()
        return client

    report = dict(host=sha256(host.read_bytes()).hexdigest(), services=services)
    sky, tone, av = prepare(work, args.sdk.resolve(), connect)
    headless(connect, tone, report)
    if not args.headless:
        report.update(desktop=sha256(exe.read_bytes()).hexdigest())
        desktop(exe, work, proof, connect, env, sky, tone, report)
    with connect() as c:
        c.call("install", path=str(av))
        s = c.call("open", environment=ENV)["space"]
        report["av"] = measure(c, s, tone, 101, DEFAULT, av=True)
    (proof / "metal36.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    parser = ArgumentParser()
    parser.add_argument("--sdk", type=Path, default=ROOT / "sdk")
    parser.add_argument("--app", type=Path)
    parser.add_argument("--bin", type=Path)
    parser.add_argument("--runtime", type=Path)
    parser.add_argument("--services", type=Path, help="Independent CTI service catalogue")
    parser.add_argument("--headless", action="store_true")
    params = parser.parse_args()
    if params.app:
        params.bin = params.app / "Contents/MacOS"
        params.services = params.services or params.app.resolve().parent / "Plugins"
    if not params.bin:
        parser.error("Supply --app or --bin")
    if not params.services:
        parser.error("A standalone binary requires --services")
    sys.path.insert(0, str(params.sdk.resolve()))
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as folder:
        run(params, Path(folder), Path(os.environ["CUTRANS_PROOF_DIR"]))
