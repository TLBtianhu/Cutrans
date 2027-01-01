"""Independent acceptance against a frozen public SDK and signed app."""
import base64
import ctypes
import json
import os
from pathlib import Path
import shutil
from statistics import median
import subprocess as sp
import sys
import tempfile
from time import perf_counter_ns

from baseline import ROOT, PROOF, digest, sha, isolate, compile_core

RELEASE = Path(sys.argv[1]).resolve()
SDK = RELEASE / "SDK"
BIN = RELEASE / "Cutrans 0.49.app/Contents/MacOS"
HEADLESS, DESKTOP = BIN / "cutrans-headless", BIN / "cutrans"
ENV = "Orbit"
sys.path.insert(0, str(SDK))
from client import install_services, Client, ToolError


def ms(start):
    return (perf_counter_ns()-start) / 1e6


def distribution(samples):
    ranked = sorted(samples)
    return dict(count=len(samples), median=median(samples), p95=ranked[(len(samples)*95-1)//100],
                max=max(samples))


def memory(pid):
    rss = sp.check_output(["ps", "-o", "rss=", "-p", str(pid)], text=True)
    vm = sp.run(["vmmap", "-summary", str(pid)], capture_output=True, text=True)
    footprint = [line.strip() for line in vm.stdout.splitlines() if "Physical footprint" in line]
    return dict(rss_KiB=int(rss), vmmap=footprint)


def expected(draw, w, h, t, tilt):
    buf = ctypes.create_string_buffer(w*h*4)
    draw(buf, 4*w, w, h, t, tilt)
    return buf.raw


def check_rgba(img, expected_bytes):
    actual = base64.b64decode(img.pop("rgba"))
    assert actual == expected_bytes, (sha(actual), sha(expected_bytes))
    img["sha256"] = sha(actual)
    return img


def release(c, s, *frames):
    for f in frames:
        assert c.call("frame.release", space=s, frame=f)["released"]


def expired(c, s, f):
    try:
        c.call("frame.get", space=s, frame=f, delivery={"encoding": "none"})
    except ToolError as err:
        assert err.payload["err"] == "InvalidFrame", err
        return err.payload["err"]
    raise AssertionError("expired frame accepted")


def pack(src, dest):
    sp.run([sys.executable, "-B", SDK / "pack.py", src, dest], check=True)


def isolated(tmp, cti, baseline):
    install_services(HEADLESS, os.environ['CUTRANS_HOME'], SDK.parent / "Plugins")
    start = perf_counter_ns()
    with Client(HEADLESS, mode="isolated") as c:
        timing = dict(mcp_initialize_ms=ms(start))
        tic = perf_counter_ns()
        c.call("install", path=str(cti))
        timing["install_ms"] = ms(tic)
        tic = perf_counter_ns()
        c.call("env.create", environment=ENV)
        s = c.call("open", environment=ENV)["space"]
        n = c.call("create", space=s, plugin="orbit.eclipse", title="晨昏线")["id"]
        timing["env_create_open_compose_ms"] = ms(tic)
        args = dict(space=s, id=n)
        tic = perf_counter_ns()
        im = c.call("observe", **args, delivery=dict(encoding="rgba"))
        raw = base64.b64decode(im.pop("rgba"))
        timing.update(first_observe_rgba_ms=ms(tic), startup_through_rgba_ms=ms(start))
        assert sha(raw) == baseline["cases"][0]["rgba"]
        release(c, s, im["frame"])
        checks = []
        tilt = 21
        for case in baseline["cases"]:
            w, h, t, angle = case["args"]
            if tilt != angle:
                rev = c.call("read", **args)["revision"]
                c.call("write", **args, values={"tilt": angle}, revision=rev)
                tilt = angle
            req = dict(width=w, height=h, t=t)
            out = c.call("observe", **args, request=req, delivery=dict(encoding="rgba"))
            checksum = sha(base64.b64decode(out["rgba"]))
            assert checksum == case["rgba"], (case, checksum)
            checks.append(dict(request=req, tilt=tilt, rgba=checksum))
            release(c, s, out["frame"])
        timings = {}
        for w, h in [(640, 360), (1920, 1080)]:
            req = dict(width=w, height=h, t=0.0)
            original = next(row["rgba"] for row in checks if row["request"] == req and row["tilt"] == 21)
            runs = {}
            for mode in ["uncached_none", "uncached_file", "cached_none", "cached_rgba", "cached_png"]:
                measure = mode.startswith("uncached")
                encoding = mode.split("_")[1]
                delivery = {"encoding": encoding}
                if encoding == "file":
                    delivery["path"] = str(tmp / "pixels.rgba")
                samples = []
                for i in range(12):
                    tic = perf_counter_ns()
                    im = c.call("observe", **args, request=req, stats=measure, delivery=delivery)
                    if encoding == "rgba":
                        pixels = base64.b64decode(im.pop("rgba"))
                    if encoding == "png":
                        png = base64.b64decode(im.pop("image"))
                    if encoding == "file":
                        pixels = Path(im["path"]).read_bytes()
                    samples.append(ms(tic))
                    if measure:
                        assert im["stats"]["renders"] == 1
                    if encoding in ("rgba", "file"):
                        assert sha(pixels) == original
                    if encoding == "file":
                        Path(im["path"]).unlink()
                    if encoding == "png":
                        assert png[:8] == b"\x89PNG\r\n\x1a\n"
                        if w == 640:
                            (PROOF / "orbit.png").write_bytes(png)
                    release(c, s, im["frame"])
                runs[mode] = distribution(samples[1:])
            timings[f"{w}x{h}"] = runs
        flushed = c.call("env.flush", space=s)
        assert flushed["savedRevision"] == flushed["revision"] and not flushed["pending"]
        stats = c.call("frame.stats", space=s)
        assert stats["frames"] == stats["blocks"] == stats["chargedBytes"] == 0
        output = dict(verify=checks, cold_ms=timing, observe_ms=timings,
                      saved=flushed, pool_after_release=stats, os=memory(c.process.pid))
    return n, output


def bench(tmp, baseline):
    # Build only the test timing wrapper in a separate home. No test code in orbit.eclipse.cti.
    src = tmp / "bench"
    src.mkdir()
    for name in ["orbit.c", "orbit.h", "plugin.json"]:
        shutil.copyfile(ROOT / name, src / name)
    shutil.copyfile(ROOT / "plugin.c", src / "adapter.c")
    shutil.copyfile(ROOT / "timing.c", src / "plugin.c")
    package = tmp / "tracing.cti"
    pack(src, package)
    result = {}
    logfile = tmp / "kernel.log"
    install_services(HEADLESS, tmp / 'timed', SDK.parent / "Plugins")
    with logfile.open("wb") as trace:
        saved = os.dup(2)
        try:
            os.dup2(trace.fileno(), 2)
            client = Client(HEADLESS, mode="isolated", home=tmp / "timed")
            client.__enter__()
        finally:
            os.dup2(saved, 2)
            os.close(saved)
        try:
            client.call("install", path=str(package))
            s = client.call("blank")["space"]
            n = client.call("create", space=s, plugin="orbit.eclipse")["id"]
            for case in (baseline["cases"][0], baseline["cases"][-1]):
                w, h, t, _ = case["args"]
                req = dict(width=w, height=h, t=t)
                for i in range(22):
                    im = client.call("observe", space=s, id=n, request=req, stats=True,
                                     delivery={"encoding":"none" if i else "rgba"})
                    if i == 0:
                        assert sha(base64.b64decode(im["rgba"])) == case["rgba"]
                    assert im["stats"]["renders"] == 1
                    release(client, s, im["frame"])
                result[f"{w}x{h}"] = {}
        except Exception:
            print(logfile.read_text()[-1000:])
            raise
        finally:
            client.close()
    samples = [int(line.split("=")[-1])/1e6 for line in logfile.read_text().splitlines()
               if line.startswith("orbit_draw_ns=")]
    assert len(samples) == 44, samples
    for key in result:
        result[key] = dict(first_ms=samples[0], warm_ms=distribution(samples[1:22]))
        samples = samples[22:]
    return result


def session(tmp):
    baseline = json.loads((PROOF / "baseline.json").read_text())
    assert all(digest(ROOT / file) == checksum for file, checksum in baseline["sources"].items())
    _, draw = compile_core(tmp)
    cti = tmp / "orbit.eclipse.cti"
    pack(ROOT, cti)
    report = dict(host=digest(HEADLESS), desktop=digest(DESKTOP),
                  sdk=digest(RELEASE / "Cutrans-SDK-0.49.zip"),
                  baseline=digest(PROOF / "baseline.json"), packages={cti.name:digest(cti)})
    n, report["mcp"] = isolated(tmp, cti, baseline)
    report["instrumented_ct_render"] = bench(tmp, baseline)
    print(report["instrumented_ct_render"])
    import desktop
    api = sys.modules[__name__]
    saved = report["mcp"]["saved"]["revision"]
    report["gui"] = desktop.desktop(tmp, draw, n, saved, api)
    report["reopen"] = desktop.reopen(tmp, n, saved + 2, api)
    report["screenshots"] = {f.name:digest(f) for f in sorted(PROOF.glob("*.png"))}
    report["lines"] = {s:len((ROOT / s).read_text().splitlines()) for s in
                       ["orbit.h", "orbit.c", "orbit_cli.c", "plugin.json", "plugin.c",
                        "timing.c", "baseline.py", "verify.py", "desktop.py"]}
    report["sources"] = {s:digest(ROOT / s) for s in report["lines"]}
    (PROOF / "integration.json").write_text(json.dumps(report, indent=2, ensure_ascii=False)+"\n")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as d:
        isolate(Path(d))
        session(Path(d))
