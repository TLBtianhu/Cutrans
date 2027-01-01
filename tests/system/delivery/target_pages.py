"""Measure a dense, frozen frame from MCP and one supplied by NanoUI.

Each run uses a fresh profile, SDK and provider packages from its own build.
The measured queries use one retained frame, with no image encoding.
"""
import argparse
import base64
import hashlib
import json
import math
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time

PROOF = Path(os.environ["CUTRANS_PROOF_DIR"])
NONE = dict(encoding="none")
NAME = "目录复核"


class Meter:
    def __init__(self, pipe):
        self.pipe = pipe
        self.bytes = 0

    def readline(self):
        answer = self.pipe.readline()
        self.bytes = len(answer.encode())
        return answer

    def close(self):
        self.pipe.close()


def digest(rows):
    return hashlib.sha256(json.dumps(rows, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def data():
    step = .002
    cues = [{"$id": f"k{i}", "text": "相同", "start": i*step, "end": (i+.875)*step}
            for i in range(2048)]
    suggestions = [dict({"$id": format(i, "024x")}, cue=r["$id"], text=r["text"],
                        start=r["start"], end=r["end"], oldStart=r["start"], oldEnd=r["end"])
                   for i, r in enumerate(cues)]
    return dict(cues=cues, suggestions=suggestions)


def read(c, frame, meter, query, plot, cursor=False):
    q = dict(query, limit=256)
    rows, wire = [], 0
    start = time.perf_counter_ns()
    for i in range(500):
        page = c.call("frame.targets", **frame, targetQuery=q)
        wire += meter.bytes
        assert page["frame"] == frame["frame"]
        assert page.get("plot") == plot
        rows.extend(page["targets"])
        if q.get("count", True):
            assert page["targetCount"] >= len(rows)
        else:
            assert "targetCount" not in page
        if "nextTargetOffset" not in page:
            assert "nextTargetCursor" not in page
            break
        assert len(rows) == page["nextTargetOffset"] > 0
        if cursor:
            q.update(cursor=page["nextTargetCursor"])
        else:
            q.update(offset=page["nextTargetOffset"])
    else:
        raise AssertionError("unbounded paging")
    elapsed = (time.perf_counter_ns() - start) / 1e6
    assert len(rows) == page.get("targetCount", len(rows))
    return rows, dict(ms=elapsed, bytes=wire, pages=i+1)


def timed(fn, n):
    values = []
    for _ in range(n):
        start = time.perf_counter_ns()
        fn()
        values.append((time.perf_counter_ns() - start) / 1e6)
    return summary(values)


def summary(times):
    return dict(samples=len(times), medianMs=round(statistics.median(times), 4),
                p95Ms=round(sorted(times)[math.ceil(.95 * len(times))-1], 4),
                minMs=round(min(times), 4), maxMs=round(max(times), 4))


def fees(c, space):
    x = c.call("frame.stats", space=space)
    assert x["borrows"] == 0
    return {k: x[k] for k in ["frames", "chargedBytes", "metadataBytes", "pixelBytes", "evictions"]}


def bench(c, scope, meter, image, rounds):
    before = fees(c, scope["space"])
    plot = image.get("plot")
    if plot:
        w, h = image["sourceWidth"], image["sourceHeight"]
        assert (plot["mapping"], plot["a"], plot["b"]) == ("linear", 0, 6)
        for key, expected in dict(x=w*.125, y=h*.5, w=w*.84, h=h*.47).items():
            assert math.isclose(plot[key], expected, abs_tol=1e-6), (plot, key, expected)
    full, _ = read(c, scope, meter, {}, plot)
    assert len(full) == len(set((r["key"], r["action"]) for r in full))
    row = full[len(full)//2]
    query = dict(action=row["action"])
    filtered = [r for r in full if r["action"] == query["action"]]
    assert len(full) == image["targetCount"] == 12288
    output = dict(stats=before, targets=len(full), sha256=digest(full), plot=plot,
                  pixels=[image["sourceWidth"], image["sourceHeight"]], revision=image["revision"])
    cases = [("all", {}, False, full), ("filtered", query, False, filtered),
             ("allCursor", {}, True, full), ("filteredCursor", query, True, filtered),
             ("selected", dict(count=False, fields=["key","action"]), True,
              [dict(key=r["key"], action=r["action"]) for r in full]),
             ("selectedFiltered", dict(query, count=False, fields=["key"]), True,
              [dict(key=r["key"]) for r in filtered])]
    for name, q, cursor, expected in cases:
        times = []
        for i in range(rounds + 1):
            rows, cost = read(c, scope, meter, q, plot, cursor)
            assert rows == expected
            if i:
                times.append(cost["ms"])
        output[name] = dict(summary(times), bytes=cost["bytes"], pages=cost["pages"], rows=len(rows))

    def single():
        hit = c.call("frame.targets", **scope, targetQuery=dict(query, key=row["key"]))
        assert hit["targetCount"] == 1 and hit["targets"] == [row]

    output["key"] = dict(timed(single, 51), bytes=meter.bytes)
    output["count"] = timed(lambda: c.call("frame.targets", **scope, targetQuery=dict(limit=0)), 51)
    output["filteredCount"] = timed(
        lambda: c.call("frame.targets", **scope, targetQuery=dict(query, limit=0)), 51)
    assert fees(c, scope["space"]) == before
    # Time making a new handle for the retained frame, excluding release.
    samples = []
    for i in range(52):
        start = time.perf_counter_ns()
        copy = c.call("frame.get", **scope, delivery=NONE)
        elapsed = (time.perf_counter_ns() - start) / 1e6
        wire = meter.bytes
        assert copy["sourceId"] == image["sourceId"] and copy["targets"] == image["targets"]
        assert copy.get("plot") == plot
        assert c.call("frame.release", space=scope["space"], frame=copy["frame"])["released"]
        if i:
            samples.append(elapsed)
    output["frameGet"] = dict(summary(samples), bytes=wire)
    assert fees(c, scope["space"]) == before
    # Read the original once outside the timing loop. This checks the retained
    # pixels separately from the keys and bounds of every target.
    rgba = c.call("frame.get", **scope, delivery=dict(encoding="rgba"))
    assert rgba["sourceId"] == image["sourceId"]
    raw = base64.b64decode(rgba["rgba"], validate=True)
    assert len(raw) == image["sourceWidth"] * image["sourceHeight"] * 4
    output["rgbaSha256"] = hashlib.sha256(raw).hexdigest()
    assert c.call("frame.release", space=scope["space"], frame=rgba["frame"])["released"]
    return output


def check(c, scope, image):
    from client import ToolError
    first = image["nextTargetCursor"]
    # Observe and frame.get create different frame numbers even for a shared original.
    clone = c.call("frame.get", **scope, delivery=NONE, targetQuery=dict(limit=1, count=False))
    same = dict(scope, frame=clone["frame"])
    shift = c.call("frame.targets", **same,
                   targetQuery=dict(cursor=clone["nextTargetCursor"], fields=["key"], limit=2))
    assert shift["targets"] == [dict(key=r["key"]) for r in image["targets"][1:3]]
    next_page = c.call("frame.targets", **scope, targetQuery=dict(cursor=first, count=False, limit=3))
    assert next_page["targets"] == c.call("frame.targets", **scope,
                                           targetQuery=dict(offset=64, limit=3))["targets"]
    bad = [(scope, dict(cursor=first, offset=0)), (same, dict(cursor=first)),
           (scope, dict(action="other", cursor=first)), (scope, dict(key="/cue", cursor=first)),
           (scope, dict(cursor=first+"!")), (scope, dict(cursor=first, limit=0)),
           (scope, dict(fields=[])), (scope, dict(fields=["key","key"])),
           (scope, dict(count=False, limit=0)), (scope, dict(fields=["unknown"])),
           (dict(scope, x=0, y=0), dict(cursor=first))]
    for call, query in bad:
        try:
            c.call("frame.point" if "x" in call else "frame.targets", **call, targetQuery=query)
        except ToolError as e:
            assert e.payload["err"] == "InvalidTargetQuery", e
        else:
            raise AssertionError(query)
    c.call("frame.release", **same)
    return dict(rejections=len(bad), cursorReplay=first == c.call(
        "frame.targets", **scope)["nextTargetCursor"])


def gui(connect, host, env, work, cid, editor, label, window_height):
    signals = work / "ready.json"
    script = (f"resize:1280x{window_height};id:composition/{cid};id:tab/stage;id:canvas/{editor};"
              f"live:0.35;targets:{signals};live:6")
    cmd = [host.with_name("cutrans"), "--studio", "--silent", "--environment", NAME,
           f"--nanoui-script={script}", f"--nanoui-snapshot={work / (label + '.png')}"]
    with subprocess.Popen(cmd, env=env, cwd=work, text=True, stdout=subprocess.PIPE) as proc:
        try:
            end = time.monotonic() + 45
            while not signals.is_file() or not signals.stat().st_size:
                assert proc.poll() is None and time.monotonic() < end
                time.sleep(.02)
            roots = {r["id"]: r for r in json.loads(signals.read_bytes())}
            assert roots["image/stage"]["label"] == editor
            with connect("attach") as c:
                meter = c.process.stdout = Meter(c.process.stdout)
                [space] = [r["space"] for r in c.call("env.list")["spaces"] if r["environment"] == NAME]
                who = dict(space=space, observer="stage-1", viewId="stage")
                current = c.call("view.attach", **who)
                updated = c.call("view.update", **who, generation=current["generation"],
                                 states={"timeline": {"type": "ct.timeline/range",
                                                        "value": {"first": 0, "span": 6}}})
                assert updated["states"]["timeline"]["value"] == {"first": 0, "span": 6}
                time.sleep(.35)  # exclude layout invalidation from the query measurements
                c.call("frame.watch", space=space, enabled=True)
                end = time.monotonic()+3
                while True:
                    visible = [f for f in c.call("frame.list", space=space)["frames"]
                               if f["desktop"] and f["id"] == cid and f["surface"] == "image/stage"]
                    if visible:
                        break
                    assert time.monotonic() < end
                    time.sleep(.015)
                picture = c.call("frame.get", space=space, frame=visible[0]["frame"], delivery=NONE)
                assert "observation" not in picture and picture["targetCount"] > 256
                c.call("frame.watch", space=space, enabled=False)
                scope = dict(space=space, frame=picture["frame"])
                report = bench(c, scope, meter, picture, 3)
                report["window"] = [1280, window_height]
                report["source"] = picture["surface"]
                c.call("frame.release", **scope)
                assert c.call("view.attach", **who)["states"] == updated["states"]
                assert c.call("state", **who)["revision"] == report["revision"]
            out, _ = proc.communicate(timeout=30)
            assert proc.returncode == 0 and not json.loads(out)["layoutIssue"], out
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=10)
    return report


def exercise(host, sdk, shelf, work, rounds, label, window_height, runtime=None):
    sys.path.insert(0, str(sdk))
    from client import Client, install_services
    home = work / "profile"
    env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/",
               CUTRANS_HOME=str(home), CUTRANS_PROVIDERS="{}")
    env.pop("CUTRANS_RUNTIME", None)
    if runtime is not None:
        env["CUTRANS_RUNTIME"] = str(runtime)
    install_services(host, home, shelf, env=env)
    def connect(mode):
        c = Client(host, home=home, mode=mode)
        c.env = env
        return c
    report = dict(host=hashlib.sha256(host.read_bytes()).hexdigest(),
                  desktopHost=hashlib.sha256(host.with_name("cutrans").read_bytes()).hexdigest(),
                  packages={}, data=digest(data()))
    with connect("isolated") as c:
        meter = c.process.stdout = Meter(c.process.stdout)
        catalogue = json.loads((shelf/"index.json").read_bytes())

        def install(name):
            if name in report["packages"]:
                return
            for dep in catalogue[name]["requires"]:
                install(dep)
            archive = shelf / (name + ".cti")
            assert c.call("install", path=str(archive))["name"] == name
            report["packages"][name] = hashlib.sha256(archive.read_bytes()).hexdigest()
            assert report["packages"][name] == catalogue[name]["sha256"]

        provider, = [name for name, spec in catalogue.items() if spec["editors"].get("main") == "ct.subtitle"]
        editor = report["editor"] = provider + "/main"
        install(provider)
        assert "ct.subtitle" in report["packages"]
        c.call("env.create", environment=NAME)
        s = c.call("open", environment=NAME)["space"]
        cid = c.call("create", space=s, plugin="ct.subtitle", values=data())["id"]
        view = dict(space=s, observer="reader", viewId="stage")
        c.call("view.create", **view, id=cid)
        settings = dict(range=dict(first=0, span=6))
        c.call("view", **view, id=cid, editor=editor, settings=settings)
        request = dict(width=1000, height=500, t=1024.4*.002)
        original = c.call("read", space=s, id=cid)

        def draw():
            return c.call("observe", **view, id=cid, editor=editor, request=request, delivery=NONE)

        for _ in range(2):
            c.call("frame.release", space=s, frame=draw()["frame"])

        samples = []
        for _ in range(rounds):
            start = time.perf_counter_ns()
            picture = draw()
            samples.append((time.perf_counter_ns()-start)/1e6)
            c.call("frame.release", space=s, frame=picture["frame"])
        image = draw()
        scope = dict(space=s, frame=image["frame"])
        report["observe"] = dict(summary(samples), bytes=meter.bytes)
        assert image["targetCount"] == 12288
        report["mcp"] = bench(c, scope, meter, image, rounds)
        report["query"] = check(c, scope, image)
        c.call("frame.release", **scope)
        assert fees(c,s)["frames"] == 0 and fees(c,s)["chargedBytes"] == 0
        assert c.call("read", space=s, id=cid) == original
        c.call("env.flush", space=s)
    report["desktop"] = gui(connect, host, env, work, cid, editor, label, window_height)
    assert report["desktop"]["revision"] == report["mcp"]["revision"]
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, required=True)
    parser.add_argument("--label", required=True)
    parser.add_argument("--rounds", type=int, default=9)
    parser.add_argument("--window-height", type=int, default=800,
                        help="Logical height, to hold the actual canvas size fixed across layout changes")
    args = parser.parse_args()
    if args.rounds < 1 or Path(args.label).name != args.label:
        parser.error("rounds must be positive and label a single filename")
    release = args.release.resolve()
    host, = release.glob("Cutrans *.app/Contents/MacOS/cutrans-headless")
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        report = exercise(host, release / "SDK", release / "Plugins", Path(tmp), args.rounds, args.label, args.window_height)
    (PROOF/(args.label+".json")).write_text(json.dumps(report, indent=2)+"\n")
    print(json.dumps(report))

