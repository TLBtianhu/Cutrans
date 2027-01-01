"""Compare actual GPU source transfers with an optional, independently built reference.

Run inside dev_task with --app /path/Cutrans.app --sdk /path/SDK --services /path/Plugins.
Use --reference /path/to/release to compare builds of this ABI in separate profiles.
"""
from argparse import ArgumentParser
from base64 import b64decode
from contextlib import ExitStack
from hashlib import sha256
from importlib.util import spec_from_file_location, module_from_spec
import json
import os
from pathlib import Path
import random
import shutil
from statistics import median
import sys
import tempfile
import time
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from delivery.metal_chain import EXAMPLES, MONITOR, ROOT, pack
from delivery.metal_stage import oracle, timed_surface

WIDTH, HEIGHT = 3840, 2160
SMALL = dict(x=729, y=407, width=2, height=1)


def digest(file):
    return sha256(file.read_bytes()).hexdigest()


def launch(stack, folder, host, sdk, *, services, runtime=None):
    folder.mkdir()
    spec = spec_from_file_location("cutrans_" + folder.name, sdk / "client.py")
    lib = module_from_spec(spec)
    spec.loader.exec_module(lib)
    env = dict(HOME=str(folder), TMPDIR=str(folder)+"/", CFFIXED_USER_HOME=str(folder),
               CUTRANS_HOME=str(folder/"profile"), PATH="/no-tools")
    if runtime:
        if runtime.suffix == ".zip":
            with zipfile.ZipFile(runtime) as z:
                z.extractall(folder)
            runtime = folder / "Runtime" / "libcutrans-llvm.dylib"
            runtime.chmod(0o755)
        env["CUTRANS_RUNTIME"] = str(runtime)
    lib.install_services(host, folder/"profile", services, env=env, services="mcp")
    src = shutil.copytree(EXAMPLES, folder/"source")
    timed_surface(src)
    player = src/"monitor/platform/apple.m"
    shutil.copyfile(Path(__file__).with_name("metal_stage.m"), player)
    packages = pack(folder, sdk, src)
    cli = lib.Client(host, mode="isolated")
    cli.env = env
    c = stack.enter_context(cli)
    for package in packages:
        c.call("install", path=str(package))
    space = c.call("blank")["space"]
    sky = c.call("create", space=space, plugin="atelier.sunset")["id"]
    tone = c.call("create", space=space, plugin="atelier.duotone",
                  values=dict(source=sky, strength=75))["id"]
    def invoke(op, **args):
        return c.call(op, space=space, **args)
    source = dict(host=digest(host), code=digest(player), package=digest(packages[-1]))
    return invoke, tone, source


def observe(call, tone, t, size=(WIDTH, HEIGHT), **delivery):
    w, h = size
    r = call("observe", id=tone, player=MONITOR, request=dict(t=t, width=w, height=h),
             delivery=delivery or dict(encoding="none"))
    assert r["backend"] == "metal" and r["frame"]
    return r


def release(call, *frames):
    for row in frames:
        assert call("frame.release", frame=row["frame"])["released"]


def memory(call):
    return call("frame.stats")["process"]


def region(x, y, w, h):
    return dict(x=x, y=y, width=w, height=h)


def cropped(call, tone, root):
    size = (337, 193)
    raw = oracle(size, [75])
    checks = []
    for t in range(100, 104):
        origin = memory(call)
        r = observe(call, tone, t, size)
        first = region(29, 35, 171, 117)
        second = region(43, 50, 49, 31)
        edge = region(334, 191, 3, 2)
        previous = r
        for index, (area, limit, expected_reads) in enumerate(
              [(first, 171, 1), (second, 17, 1), (edge, 3, 2), (first, 7, 2)]):
            path = root / f"sample-{t}-{index}.rgba"
            out = call("frame.get", frame=previous["frame"],
                       delivery=dict(crop=area, maxWidth=limit, encoding="file", path=str(path)))
            assert out["crop"] == area and r["sourceId"] == out["sourceId"]
            w, h = area["width"], area["height"]
            dw, dh = limit, max(1, (limit*h + w//2)//w)
            assert (out["width"], out["height"]) == (dw, dh)
            def xy(x, y):
                return area["x"] + (2*x+1)*w//(2*dw), area["y"] + (2*y+1)*h//(2*dh)
            def pixel(x, y):
                begin = (y*size[0]+x)*4
                return raw[begin:begin+4]
            actual = path.read_bytes()
            assert actual == b"".join(pixel(*xy(x,y)) for y in range(dh) for x in range(dw))
            for x,y in [(0,0),(dw//2,dh//2),(dw-1,dh-1)]:
                p = call("frame.point", frame=out["frame"], x=x, y=y)
                assert xy(x,y) == (p["x"],p["y"])
            meta = memory(call)
            assert meta["readbacks"] == origin["readbacks"] + expected_reads
            assert meta["readbackPayloadBytes"] - origin["readbackPayloadBytes"] == 171*117*4 + (24 if expected_reads == 2 else 0)
            checks.append(dict(t=t, area=area, width=dw, height=dh, sha256=digest(path),
                               reads=expected_reads))
            release(call, previous)
            previous = out
        release(call, previous)
        # Delivery on the initial observation must follow the very same route.
        fresh = observe(call, tone, t+.1, size, crop=edge, encoding="rgba")
        assert b64decode(fresh["rgba"]) == b"".join(pixel(x,y) for y in (191,192) for x in range(334,337))
        release(call, fresh)
        assert memory(call)["liveBytes"] == origin["liveBytes"]
    return checks


def sample(call, tone, fixture, index):
    start = memory(call)
    t0 = time.perf_counter_ns()
    r = observe(call, tone, fixture + index/1000)
    t1 = time.perf_counter_ns()
    one = call("frame.get", frame=r["frame"], delivery=dict(crop=SMALL, encoding="rgba"))
    t2 = time.perf_counter_ns()
    two = call("frame.get", frame=r["frame"], delivery=dict(crop=SMALL, encoding="rgba"))
    t3 = time.perf_counter_ns()
    assert one["rgba"] == two["rgba"] and len(b64decode(one["rgba"])) == 8
    assert r["sourceId"] == one["sourceId"] == two["sourceId"]
    after = memory(call)
    release(call, r, one, two)
    assert memory(call)["liveBytes"] == start["liveBytes"]
    assert after["readbacks"] == start["readbacks"] + 1
    delta = {k:after[k] - start[k] for k in
             ("readbackBytes","readbackPayloadBytes","readbackStagingBytes") if k in after}
    assert delta["readbackPayloadBytes"] == 8 and delta["readbackBytes"] == os.sysconf("SC_PAGESIZE")
    assert delta["readbackStagingBytes"] == (256 if fixture == 100 else 0)
    return dict(describe=(t1-t0)/1e6, first=(t2-t1)/1e6, repeat=(t3-t2)/1e6,
                toFirst=(t2-t0)/1e6, rgba=one["rgba"], **delta)


def summary(rows):
    times = {}
    for key in ("describe","first","repeat","toFirst"):
        values = sorted(item[key] for item in rows)
        times[key] = dict(median=median(values), p95=values[(len(values)*95+99)//100-1])
    for key in rows[0]:
        if key.endswith("Bytes"):
            assert len({row[key] for row in rows}) == 1
            times[key] = rows[0][key]
    return times


def run(params, work, proof):
    with ExitStack() as stack:
        current = launch(stack, work/"candidate", params.host, params.sdk, services=params.services,
                         runtime=params.runtime)
        records = {"candidate":current}
        if params.reference:
            ref = params.reference.resolve()
            old = next(ref.glob("*.app"))/"Contents/MacOS/cutrans-headless"
            records["reference"] = launch(stack, work/"reference", old, ref/"SDK", services=ref/"Plugins")
        report = dict(inputs={k:v[2] for k,v in records.items()}, crops=cropped(*current[:2], work))
        assert len({v[2]["code"] for v in records.values()}) == 1
        modes = []
        full = {}
        for tool, record in records.items():
            for label,t in [("private",100),("shared",102)]:
                key = tool+"-"+label
                path = work/(key+".rgba")
                r = observe(*record[:2], t, encoding="file", path=str(path))
                assert path.stat().st_size == WIDTH*HEIGHT*4
                full[key] = digest(path)
                release(record[0], r)
                modes.append((key, tool, t))
        assert len(set(full.values())) == 1
        report["full"] = full
        rows = {key:[] for key,_,_ in modes}
        rng = random.Random(87)
        for i in range(params.repeats + 2):
            rng.shuffle(modes)
            for key, tool, t in modes:
                row = sample(*records[tool][:2], t, i)
                if i >= 2:
                    rows[key].append(row)
        assert len({row["rgba"] for group in rows.values() for row in group}) == 1
        report["samples"] = rows
        report["results"] = {k:summary(v) for k,v in rows.items()}
        print(json.dumps(report["results"], indent=2))
        (proof/"metal37.json").write_text(json.dumps(report, indent=2, ensure_ascii=False)+"\n")


if __name__ == "__main__":
    p = ArgumentParser()
    p.add_argument("--sdk", type=Path, default=ROOT/"sdk")
    p.add_argument("--app", type=Path)
    p.add_argument("--bin", type=Path)
    p.add_argument("--runtime", type=Path)
    p.add_argument("--services", type=Path)
    p.add_argument("--reference", type=Path)
    p.add_argument("--repeats", type=int, default=25)
    args = p.parse_args()
    if args.app:
        args.bin = args.app.resolve()/"Contents/MacOS"
        args.services = args.services or args.app.resolve().parent/"Plugins"
    if not args.bin or not args.services or args.repeats < 1:
        p.error("Supply --app or --bin and --services, and at least one trial")
    args.host = args.bin.resolve()/"cutrans-headless"
    args.sdk = args.sdk.resolve()
    if args.runtime:
        args.runtime = args.runtime.resolve()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        run(args, Path(tmp), Path(os.environ["CUTRANS_PROOF_DIR"]))
