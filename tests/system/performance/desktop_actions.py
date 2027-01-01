"""Compare the signed Cutrans desktops on a clean profile with the same offscreen actions.

Use dev_task.py run NAME -- python3 -B tests/system/performance/desktop_actions.py baseline
or replace baseline with compare once 87 and its frontends are frozen.
No real window, system clipboard, external project, or user configuration is used.
"""
import argparse
import ctypes
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[3]
SCRATCH = Path(os.environ["CUTRANS_SCRATCH_DIR"])
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"])
LIBC = ctypes.CDLL(None, use_errno=True)
TIMEBASE = (ctypes.c_uint32 * 2)()
if LIBC.mach_timebase_info(ctypes.byref(TIMEBASE)):
    raise RuntimeError("mach timebase unavailable")

# The displayed colour depends only on 'level'. The varying-size source rows
# remain editable; they are not traversed by this painting code.
SOURCE = """
#include "Cutrans.h"
CTV ct_render(CT *c, CTV v) {
    const int w = c->number(c->get(c->request,"width"));
    const int h = c->number(c->get(c->request,"height"));
    const int z = c->number(c->get(v,"level"));
    void *out;
    CTV image = c->buffer(c,(size_t)w*h*4,&out);
    if (!image) return 0;
    uint8_t *p = out;
    for (int y = 0; y < h; ++y) for (int x = 0; x < w; ++x) {
        *p++ = z; *p++ = x * 255 / w; *p++ = y * 255 / h; *p++ = 255;
    }
    return image;
}
"""
PLUGIN = "bench.matrix"
LEVELS = (72, 95, 127, 31)
SIZES = (100, 10000, 100000)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def sha(path):
    return digest(path.read_bytes())


def store(path, value):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n")


def values(size):
    return dict(level=31, tracks=[{"$id":f"r{i}", "name":f"Track {i:06d}"} for i in range(size)])


def manifest(abi):
    rows = dict(type="array", identity=True, label="name", title="Tracks",
                items=dict(type="object", fields=dict(name=dict(type="string"))))
    level = dict(type="integer", title="Level", min=0, max=255, default=31)
    return dict(abi=abi, name=PLUGIN, title="Bench", requires=["ct.media"], projection="ct.image",
                schema=dict(type="object", fields=dict(level=level, tracks=rows)))


def memory(pid):
    # macOS rusage_info_v4. RSS and physical charge are distinct measurements.
    u = (ctypes.c_uint64 * 37)()
    if LIBC.proc_pid_rusage(pid, 4, ctypes.byref(u)):
        raise OSError(ctypes.get_errno(), "proc_pid_rusage")
    return dict(rss=u[8], charge=u[9], peakCharge=u[30], cpuNs=(u[2]+u[3])*TIMEBASE[0]//TIMEBASE[1])


def setup(directory):
    env = dict(os.environ, HOME=str(directory), TMPDIR=str(directory)+"/", CFFIXED_USER_HOME=str(directory),
               CUTRANS_HOME=str(directory/"profile"))
    for k in list(env):
        if k.startswith("CUTRANS_") and k != "CUTRANS_HOME":
            env.pop(k)
    return env


class Desktop:
    def __init__(self, abi, work, sizes, services=None, release=None):
        self.abi = abi
        self.release = release or ROOT / f"out/Cutrans 0.{abi} · 构建 {abi+50}"
        self.app = self.release / f"Cutrans 0.{abi}.app"
        self.sdk = self.release/"SDK"
        self.gui = self.app/"Contents/MacOS/cutrans"
        self.cli = self.gui.with_name("cutrans-headless")
        meta = json.loads((self.release/"frozen.json").read_bytes())
        if (sha(self.gui), sha(self.cli), sha(self.release/f"Cutrans-SDK-0.{abi}.zip")) != (
                meta["binary"], meta["headless"], meta["archive"]):
            raise RuntimeError("binary or SDK changed since freeze")
        subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", self.app], check=True)
        for path, expected in meta["sdk"].items():
            if sha(self.sdk/path) != expected:
                raise RuntimeError("SDK change "+path)
        spec = importlib.util.spec_from_file_location("client"+str(abi), self.sdk/"client.py")
        client = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(client)
        self.client = client.Client
        self.base = work / f"v{abi}"
        self.base.mkdir()
        self.env = setup(self.base)
        self.record = dict(banner=meta["version"], binary=meta["binary"], headless=meta["headless"],
                           sdk=meta["archive"], source=digest(SOURCE.encode()), datasets={})
        if abi == 39:
            folder = (services or self.release/"Plugins").resolve()
            start = time.monotonic_ns()
            self.record["frontendPackages"] = client.install_services(
                self.cli, self.base/"profile",folder,env=self.env.copy(), services=["gui","mcp"])
            self.record["serviceInstallMs"] = (time.monotonic_ns()-start)/1e6
            self.record["serviceSHA"] = {name:sha(folder/(name+".cti")) for name in self.record["frontendPackages"]}
        src = self.base / PLUGIN
        src.mkdir()
        (src/"plugin.c").write_text(SOURCE)
        store(src/"plugin.json", manifest(abi))
        with self.connect() as c:
            for folder, libs in ((self.sdk/"media", []), (src, ["--lib", self.sdk/"media"])):
                archive = self.base / (folder.name+".cti")
                subprocess.run([sys.executable, "-B", self.sdk/"pack.py", folder, archive, *libs],
                               cwd=self.base, env=self.env, stdout=subprocess.DEVNULL, check=True)
                c.call("install", path=str(archive))
            for size in sizes:
                name = f"Rows{size}"
                c.call("env.create", environment=name)
                space = c.call("open", environment=name)["space"]
                data = values(size)
                self.record["datasets"][name] = digest(json.dumps(data, sort_keys=True).encode())
                r = c.call("create", space=space, plugin=PLUGIN, values=data, title="Bench")
                assert r["id"] == 1
                assert c.call("env.flush", space=space)["savedRevision"] == 1
                c.call("close", space=space)

    def connect(self, mode="isolated"):
        c = self.client(self.cli, home=self.env["CUTRANS_HOME"], mode=mode)
        c.env = self.env.copy()
        return c

    def command(self, size, steps, output):
        args = [self.gui, "--silent", "--nanoui-dark", "--nanoui-snapshot="+str(output),
                "--nanoui-script="+";".join(steps)]
        if size is not None:
            args += ["--studio", "--environment", f"Rows{size}", "--id", "1"]
        return args


NS = time.monotonic_ns
MB = 1024 ** 2


def timed_files(paths):
    ts = [path.stat().st_mtime_ns for path in paths]
    if any(b <= a for a, b in zip(ts, ts[1:])):
        raise RuntimeError(("markers not ordered", ts))
    return ts


def background():
    # Sample between, never inside, the timed workloads. Record aggregate
    # activity, not command lines, names of other apps or process IDs.
    lines = subprocess.check_output(["/bin/ps", "-A", "-o", "comm="],text=True).splitlines()
    names = [Path(p).name for p in lines]
    return dict(build=sum(names.count(x) for x in ("zig","clang","clang++","cc1")),
                otherEditors=sum(names.count(x) for x in ("cutrans","cutrans-headless")),
                load1=os.getloadavg()[0])


def system_sample(pid):
    # Include descendants in case the launcher starts a separate frontend.
    # The summed physical charges count how much is charged, not unique pages.
    pids = [pid]
    seen = set(pids)
    for parent in pids:
        kids = (ctypes.c_int * 128)()
        num = LIBC.proc_listchildpids(parent, ctypes.byref(kids), ctypes.sizeof(kids))
        if num > 0:
            for k in kids:
                if k > 0 and k not in seen:
                    pids.append(k)
                    seen.add(k)
    samples = [memory(p) for p in pids]
    return dict(n=len(pids), **{key:sum(r[key] for r in samples) for key in samples[0]})


def until(process, action, seconds=10):
    end = NS()+int(seconds*1e9)
    while NS() < end:
        value = action()
        if value:
            return value
        if process.poll() is not None:
            raise RuntimeError(("desktop exited",process.returncode,process.stderr.read().decode()[-1500:]))
        time.sleep(.002)
    raise TimeoutError(action)


def finish(process):
    raw, log = process.communicate(timeout=25)
    if process.returncode:
        raise RuntimeError((process.returncode,raw[-300:],log[-1200:]))
    state = json.loads(raw)
    assert not state["message"],state
    return state


def sample(app, size, label, reflow=None):
    """Measure the real desktop, including its launcher if any. No debug builds."""
    with tempfile.TemporaryDirectory(dir=app.base) as folder:
        tmp = Path(folder)
        markers, steps = {}, []

        def mark(name, *verbs):
            path = tmp/(name+".json")
            steps.extend(verbs)
            steps.append(f"targets:{path}")
            markers[name] = path

        mark("start")
        # Include a period without actions or MCP traffic. NanoUI still
        # pumps one frame per 50 ms in its offscreen 'live' mode.
        mark("ready", "live:0.16")
        mark("rest", "live:0.41")
        mark("control")
        mark("settle", "wait:0")
        mark("frames", "wait:1.99166")
        if reflow is not None:
            widths = (1240,1280) if reflow else (1280,1280)
            mark("resized", *(f"resize:{w}x800" for w in widths*12))
        elif size:
            for level in LEVELS:
                mark(f"edit{level}", "id:field/level", f"type:{level}", "key:enter")
            mark("picked","id:row/tracks/@r2")
            mark("last","id:row/tracks/@r3")
        mark("done","live:0.07")
        # Do not race generation of the final PNG when sampling the live process.
        steps.extend(["live:0.09", f"targets:{tmp/'capture.json'}"])
        snap = tmp/"last.png"
        cmd = app.command(size, steps, snap)
        env = app.env if size else setup(tmp)
        outside = background()
        start = time.time_ns()
        with subprocess.Popen(cmd, env=env, cwd=app.base, stdout=subprocess.PIPE,stderr=subprocess.PIPE) as p:
            try:
                until(p,markers["ready"].is_file,25)
                time.sleep(.035)
                t0, m0 = NS(), system_sample(p.pid)
                time.sleep(.28)
                m1, t1 = system_sample(p.pid), NS()
                assert not markers["rest"].exists(), "quiet period was interrupted"
                until(p, markers["done"].is_file,35)
                m2 = system_sample(p.pid)
                assert not (tmp/"capture.json").exists()
                state = finish(p)
            finally:
                if p.poll() is None:
                    p.kill()
                    p.wait()
        end = time.time_ns()
        ts = dict(zip(markers, timed_files(markers.values())))
        rows = {key:json.loads(path.read_bytes()) for key,path in markers.items()}

        def between(a,b):
            return (ts[b]-ts[a])/1e6

        assert 0 < ts["start"]-start < end-start
        assert len(set(m['n'] for m in (m0,m1,m2))) == 1
        result = dict(abi=app.abi, scene=size or "home", label=label, count=m1["n"],
                      firstMs=(ts["start"]-start)/1e6, idleCorePct=(m1["cpuNs"]-m0["cpuNs"])*100/(t1-t0),
                      beforeMiB=m1["charge"]/MB, afterMiB=m2["charge"]/MB, rssMiB=m2["rss"]/MB,
                      peakMiB=m2["peakCharge"]/MB, stampMs=between("rest","control"),
                      settleMs=between("control","settle"), forced120Ms=between("settle","frames"),
                      endMs=(end-start)/1e6, services=state.get("services"),
                      shotSHA=sha(snap), windows=state["windows"], revision=state["revision"], outside=outside)
        assert 0 <= result["idleCorePct"] and state["windows"] == 1
        if app.abi == 39:
            result.update(viewReads=state["viewReads"], viewWrites=state["viewWrites"])
            for svc in ("gui", "schema", "canvas"):
                # A clean home must not dispatch any optional editing service.
                assert (result["services"][svc]["calls"] > 0) == bool(size), state
        if reflow is not None:
            assert state["id"] == 1 and state["zone"] == "space"
            result.update(scene="vary" if reflow else "same",resizeMs=between("frames","resized"))
        elif size:
            assert state["id"] == 1 and state["zone"] == "space"
            level_ms = []
            prev = "frames"

            def one(name, target):
                e, = [entry for entry in rows[name] if entry["id"] == target]
                return e

            assert one("start","field/level")["value"] == "31"
            for level in LEVELS:
                name = f"edit{level}"
                level_ms.append(between(prev,name))
                assert one(name,"field/level")["value"] == str(level)
                prev = name
            for key,n in [("picked",2), ("last",3)]:
                assert one(key,"row/tracks/@r"+str(n))["selected"]
            row_count = sum(item["id"].startswith("row/tracks/") for item in rows["frames"])
            assert 4 <= row_count <= 12
            result.update(editsMs=level_ms, selectMs=[between(prev,"picked"),between("picked","last")],
                          rowCount=row_count)
            with app.connect() as c:
                space = c.call("open", environment=f"Rows{size}")["space"]
                level = c.call("read", space=space, id=1, path="/level")
                assert level["revision"] == state["revision"] and level["value"] == LEVELS[-1]
                item = c.call("read", space=space, id=1, path=f"/tracks/@r{size-1}/name")
                assert item["value"] == f"Track {size-1:06d}",item
        else:
            assert state["zone"] == "home" and state["revision"] == -1 and state["packages"] == 0
        if label in ("cold", "r0"):
            scene = result["scene"]
            (PROOF/f"v{app.abi}-{scene}-{label}.png").write_bytes(snap.read_bytes())
        print(app.abi, result["scene"], label, f"first {result['firstMs']:.2f} ms",
              f"redraw {result['forced120Ms']:.2f} ms", f"edits {median(result.get('editsMs',[0])):.2f} ms",
              f"charge {result['afterMiB']:.1f} MiB",flush=True)
        return result


def expected_hash(w, h, value):
    assert w > 0 and h > 0
    row = bytearray(w*4)
    row[0::4] = bytes([value])*w
    row[1::4] = bytes((x*255)//w for x in range(w))
    row[3::4] = b"\xff"*w
    data = hashlib.sha256()
    for y in range(h):
        row[2::4] = bytes([(y*255)//h])*w
        data.update(row)
    return data.hexdigest()


def cross(app, label, size=100):
    """MCP input to registration of a new desktop frame, plus independent pixel checks."""
    with tempfile.TemporaryDirectory(dir=app.base) as folder:
        tmp = Path(folder)
        ready = tmp/"ready.json"
        shot = tmp/"shot.png"
        steps = [f"targets:{ready}", "live:2.2"]
        outside = background()
        with subprocess.Popen(app.command(size, steps, shot), env=app.env, cwd=tmp,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as p:
            try:
                until(p, ready.is_file)
                with app.connect("attach") as c:
                    space = c.call("open", environment=f"Rows{size}")["space"]
                    c.call("frame.watch", space=space, enabled=True)
                    seen = []
                    for level in LEVELS:
                        # Stagger end checks between 50 ms offscreen pumps.
                        time.sleep((level%17)*.001)
                        t0 = NS()
                        patch = dict(op="replace", path="/level", value=level)
                        rev = c.call("patch", space=space, id=1, patches=[patch])["revision"]
                        t1 = NS()
                        queries = 0

                        def visible():
                            nonlocal queries
                            queries += 1
                            frames = c.call("frame.list", space=space)["frames"]
                            current = [f for f in frames if f["desktop"] and f["id"]==1
                                       and f["viewId"]=="stage" and f["revision"]==rev]
                            if len(current) == 1:
                                return current[0]
                        f = until(p, visible)
                        t2 = NS()
                        raw = tmp/"frame.rgba"
                        item = c.call("frame.get", space=space, frame=f["frame"],
                                      delivery=dict(encoding="file", path=str(raw)))
                        w, h = f["width"], f["height"]
                        assert (item["width"], item["height"], item["bytes"]) == (w,h,w*h*4)
                        digest1 = sha(raw)
                        assert digest1 == expected_hash(w,h,level), (f,item,raw.read_bytes()[:16])
                        c.call("frame.release", space=space,frame=item["frame"])
                        raw.unlink()
                        seen.append(dict(level=level, revision=rev, frame=f["frame"], queries=queries,
                                         width=w, height=h, rgbaSHA=digest1,
                                         submitMs=(t1-t0)/1e6, displayMs=(t2-t0)/1e6))
                    c.call("frame.watch", space=space, enabled=False)
                    assert c.call("env.flush",space=space)["savedRevision"]==rev
                state = finish(p)
                assert state["id"] == 1 and state["revision"] == rev and state["windows"]==1
            finally:
                if p.poll() is None:
                    p.kill()
                    p.wait()
        print(app.abi, label, "MCP to desktop", [round(x["displayMs"],2) for x in seen], flush=True)
        return dict(abi=app.abi, label=label, scene=size, seen=seen, shotSHA=sha(shot), outside=outside)


def history(app):
    """Control without GUI. Change a sibling scalar with the same 100k rows."""
    points, latency = {}, []
    with app.connect() as c:
        pid = c.process.pid
        points["before"] = memory(pid)
        space = c.call("open", environment="Rows100000")["space"]

        def read(path):
            return c.call("read", space=space,id=1,path=path)["value"]

        def record(key, expected):
            assert read("/level") == expected
            assert read("/tracks/@r99999/name") == "Track 099999"
            c.call("env.flush", space=space)
            points[str(key)] = memory(pid)

        record(0,31)
        previous = c.call("read",space=space,id=1,path="/level")["revision"]
        for n in range(1,69):
            change = dict(op="replace", path="/level", value=LEVELS[(n-1)%4])
            t0 = NS()
            rev = c.call("patch", space=space,id=1,patches=[change])["revision"]
            latency.append((NS()-t0)/1e6)
            assert rev == previous+n
            if n in (1,4,8,16,32,48,64,68):
                record(n,change["value"])
        for op, level in (("undo",127),("redo",31)):
            c.call(op,space=space)
            record(op,level)
        c.call("close", space=space)
        points["closed"] = memory(pid)
    print(app.abi, "history 0..68, MiB",
          {n:round(p["charge"]/MB,1) for n,p in points.items()}, "patch median ms",round(median(latency),2),flush=True)
    return dict(abi=app.abi,points=points,patchMs=latency)


def measurements(runs, abi):
    rows = [r for r in runs if r["abi"] == abi and r["label"].startswith("r")]
    summary = {}

    def stat(series):
        vals = sorted(series)
        return dict(n=len(vals), median=round(median(vals),5), low=round(vals[0],5),
                    high=round(vals[-1],5), p95=round(vals[math.ceil(.95*len(vals))-1],5))

    for name in ("home", *SIZES,"same","vary"):
        group = [r for r in rows if r["scene"] == name and "seen" not in r]
        if not group:
            continue
        stats = {}
        for col in ("firstMs","idleCorePct","peakMiB","rssMiB","afterMiB","beforeMiB",
                    "stampMs","settleMs","forced120Ms"):
            stats[col] = stat(r[col] for r in group)
        stats["extraFrameMs"] = stat((r["forced120Ms"]-r["settleMs"])/120 for r in group)
        if "resizeMs" in group[0]:
            stats["oneResizeMs"] = stat(r["resizeMs"]/24 for r in group)
        for key in ("editsMs", "selectMs"):
            if key in group[0]:
                stats[key] = stat(ms for r in group for ms in r[key])
        if group[0].get("services"):
            for key in ("viewReads", "viewWrites"):
                stats[key] = stat(r[key] for r in group)
            for svc in ("gui", "schema", "canvas"):
                stats[svc+"Calls"] = stat(r["services"][svc]["calls"] for r in group)
                stats[svc+"Ms"] = stat(r["services"][svc]["ns"]/1e6 for r in group)
        summary[str(name)] = stats
    exchanges = [f for r in rows if "seen" in r for f in r["seen"]]
    if exchanges:
        summary["exchange"] = {k:stat(f[k] for f in exchanges) for k in ("submitMs","displayMs")}
    return summary


def verify(args):
    """Independent evidence consistency check, also suitable for dev_task finish."""
    proof = args.verify_dir or PROOF
    doc = json.loads((proof/"compare.json").read_bytes())
    assert doc["pixels"]["v36"] == doc["pixels"]["v37"] and len(doc["pixels"]["v36"]) == 4
    assert doc["apps"]["v36"]["datasets"] == doc["apps"]["v37"]["datasets"]
    assert doc["benchmarkSHA"] == sha(Path(__file__))
    for abi in (36,37):
        app = doc["apps"][f"v{abi}"]
        release = ROOT / f"out/Cutrans 0.{abi} · 构建 {abi+50}"
        if abi == 39 and args.release:
            release = args.release
        gui = release/f"Cutrans 0.{abi}.app/Contents/MacOS/cutrans"
        assert sha(gui) == app["binary"] and sha(gui.with_name("cutrans-headless")) == app["headless"]
        assert sha(release/f"Cutrans-SDK-0.{abi}.zip") == app["sdk"]
        if abi == 39:
            providers = args.services or release/"Plugins"
            for name, expected in app["serviceSHA"].items():
                assert sha(providers/(name+".cti")) == expected
        stats = measurements(doc["runs"],abi)
        assert stats == doc["summary"][f"v{abi}"]
        assert all(stats[scene]["firstMs"]["n"] >= 4 for scene in ("home","100","10000","100000"))
        assert stats["exchange"]["displayMs"]["n"] >= 16
        if abi == 39:
            for service in ("guiCalls", "canvasCalls", "schemaCalls"):
                assert stats["home"][service]["high"] == 0
                assert stats["100000"][service]["low"] > 0
            assert stats["vary"]["guiCalls"]["low"] > stats["same"]["guiCalls"]["high"]
        for run in doc["runs"]:
            if run["abi"] != abi:
                continue
            if "seen" in run:
                assert [s["level"] for s in run["seen"]] == list(LEVELS)
                for s in run["seen"]:
                    assert s["rgbaSHA"] == expected_hash(s["width"],s["height"],s["level"])
            elif run["label"] in ("cold","r0"):
                assert sha(proof/f'v{abi}-{run["scene"]}-{run["label"]}.png') == run["shotSHA"]
        extra = json.loads((proof/f"history{abi}.json").read_bytes())
        assert extra["apps"][f"v{abi}"]["headless"] == app["headless"]
        assert len(extra["history"]["patchMs"]) == 68
        assert extra["history"]["points"]["closed"]["cpuNs"] > 0
    print("Verified signed input hashes, marker summaries, screenshots, per-frame RGBA and history controls.")


def run(args):
    if args.command == "verify":
        return verify(args)
    versions = [36] if args.command=="baseline" else [36,37]
    def build_id(abi):
        return "v"+str(abi)
    sizes = SIZES if args.command != "history" else (100000,)
    runs = []
    captures = [None, *sizes]
    with tempfile.TemporaryDirectory(dir=SCRATCH) as folder:
        home = Path(folder)
        if args.command == "history":
            versions = [args.abi]
        app = {abi:Desktop(abi, home, sizes, args.services, args.release if abi==39 else None)
               for abi in versions}
        info = dict(
            machine=subprocess.check_output(["sysctl","-n","machdep.cpu.brand_string"],text=True).strip(),
            platform=subprocess.check_output(["sw_vers","-productVersion"],text=True).strip(),
            benchmarkSHA=sha(Path(__file__)), apps={build_id(k):v.record for k,v in app.items()},
            runs=runs, start=time.time())
        if args.command == "history":
            info["history"] = history(app[args.abi])
            store(PROOF/("history"+str(args.abi)+".json"),info)
            return
        for k,v in app.items():
            assert v.record["source"] == app[36].record["source"]
            assert v.record["datasets"] == app[36].record["datasets"]
            for size in captures:
                runs.append(sample(v,size,"cold"))
            runs.append(cross(v, "cold"))
        for iteration in range(args.rounds):
            # Reverse app order each round. Reverse the row sequence every
            # two rounds so both apps see small and large scenes first.
            order = versions[::-1] if iteration%2 else versions
            scenes = captures[::-1] if (iteration//2)%2 else captures
            label = "r"+str(iteration)
            for size in scenes:
                for k in order:
                    runs.append(sample(app[k],size,label))
            for reflow in (False, True) if iteration%2 else (True, False):
                for k in order:
                    runs.append(sample(app[k],100,label,reflow))
            for k in order:
                runs.append(cross(app[k],label))
            store(SCRATCH/(args.command+"-partial.json"),info)
        info["elapsed"] = time.time()-info["start"]
        info["summary"] = {build_id(k):measurements(runs,k) for k in versions}
        for k in versions:
            for size in sizes:
                rev = 1
                for r in runs:
                    if r["abi"]==k and r["scene"] in ("same","vary") and size==100:
                        assert r["revision"]==rev
                    if r["abi"]==k and r["scene"]==size:
                        rev += len(LEVELS)
                        actual = r["seen"][-1]["revision"] if "seen" in r else r["revision"]
                        assert actual==rev,(r,rev)
        info["pixels"] = {build_id(k):sorted({(s["level"],s["width"],s["height"],s["rgbaSHA"])
                            for r in runs if r["abi"]==k for s in r.get("seen",[])}) for k in versions}
        if len(versions)>1:
            assert info["pixels"]["v36"]==info["pixels"]["v37"],info["pixels"]
        store(PROOF/(args.command+".json"),info)
        print("Finished",len(runs),"runs in",round(info["elapsed"],1),"seconds")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("baseline","compare","history","verify"))
    parser.add_argument("--verify-dir",type=Path)
    parser.add_argument("--abi",type=int,choices=[36,37],default=37)
    parser.add_argument("--rounds",type=int,default=4)
    parser.add_argument("--services",type=Path)
    parser.add_argument("--release",type=Path)
    opts = parser.parse_args()
    if opts.rounds<1:
        parser.error("need at least one round")
    run(opts)
