"""ABI 46 integration via public packer, mock, NanoUI and MCP. Use dev_task.py run."""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services

ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "examples/async_delivery"
TILES, RELAY = "demo.tiles34", "demo.relay34"
SAMPLE = dict(width=96, height=60)
LARGE = dict(width=1920, height=1080)
APP = "Cutrans 0.46.app"
SPACE = "色带测试"


def digest(b):
    return hashlib.sha256(b).hexdigest()


def elapsed(t):
    return round(1000*(time.perf_counter()-t), 3)


def poll(check, timeout=10):
    until = time.monotonic()+timeout
    while True:
        result = check()
        if result:
            return result
        assert time.monotonic() < until, "timed out waiting for probe"
        time.sleep(.004)


def package(sdk, work, env):
    paths = []
    for package in (TILES, RELAY):
        dest = work / (package+".cti")
        cmd = [sys.executable, "-B", sdk/"pack.py", SRC/package, dest]
        if package == RELAY:
            cmd.extend(["--lib", SRC/TILES])
        subprocess.run(cmd, cwd=work, env=env, check=True)
        paths.append(dest)
    return paths


def events(log, hue):
    if not log.exists():
        return []
    return [(name, int(thread), int(n)) for h, name, thread, n in
            (line.split() for line in log.read_text().splitlines()) if int(h) == hue]


def sequence(log, hue, path="done", repeats=1, immediate=False):
    trace = events(log, hue)
    want = (["render", "release"] if path == "direct" else
            ["render", "start", "reject", "join", "release"] if path == "reject" else
            ["render", "start", "paint", path, "exit", "join", "release"])
    assert [x[0] for x in trace] == want * repeats, (hue,trace)
    for i in range(0, len(trace), len(want)):
        threads = {key: thread for key, thread, _ in trace[i:i+len(want)]}
        if "join" in threads:
            assert threads["start"] == threads["join"] == threads["render"]
        if "paint" in threads:
            assert (threads["start"] == threads["paint"]) == immediate
            assert threads["paint"] == threads["exit"]
    return [x[0] for x in trace]


def mock(sdk, work, env):
    out = {}
    log = work / "mock.log"
    for key in ("direct","worker","immediate","fail","reject","cancel"):
        if log.exists():
            log.unlink()
        cmd = [sys.executable,"-B",sdk/"mock.py",SRC/TILES,"--request",json.dumps(SAMPLE),
               "--values",json.dumps({"mode":"worker" if key=="cancel" else key})]
        if key == "cancel":
            cmd.append("--cancel-pending")
        proc = subprocess.run(cmd, cwd=work, env=dict(env, CT_PENDING_TEST_LOG=str(log)),
                              timeout=60, text=True, capture_output=True)
        path = "done" if key in ("worker","immediate") else key
        if path in ("done","direct"):
            assert not proc.returncode, proc.stderr
            out[key] = json.loads(proc.stdout)["result"]
            assert out[key] == out["direct"]
        else:
            error = dict(cancel="cancelled", fail="tile computation failed", reject="tile queue rejected")[key]
            assert proc.returncode and error in proc.stderr, proc.stderr
            out[key] = error
        sequence(log, 60, path, immediate=key=="immediate")
    return out


def patch(client, space, composition, **fields):
    return client.call("patch", space=space, id=composition,
                       patches=[dict(op="replace", path="/"+k, value=v)
                                for k, v in fields.items()])["revision"]


def observe(c, space, composition, request=SAMPLE, **options):
    r = c.call("observe", space=space, id=composition, request=request, **options)
    png = base64.b64decode(r["image"])
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    return digest(png)


def mcp(client, packages, log):
    from client import ToolError
    with client("isolated") as c:
        for pkg in packages:
            c.call("install",path=str(pkg))
        c.call("env.create",environment=SPACE)
        s = c.call("open",environment=SPACE)["space"]
        source = c.call("create",space=s,plugin=TILES, values={"mode":"direct"})["id"]
        relay = c.call("create",space=s,plugin=RELAY,values={"source":source})["id"]
        report = dict(source=source, relay=relay)
        sync = observe(c,s,source,stats=True)
        sequence(log,60,"direct")
        patch(c,s,source,mode="worker")
        image = observe(c,s,relay,stats=True)
        assert image == sync
        trace = events(log,60)
        assert [x[0] for x in trace[2:]] == ["render","start","paint","done","exit","join","release"],trace
        assert trace[3][1] != trace[4][1] and trace[3][1] == trace[-2][1]
        report.update(png_sha256=image, timeline=trace)
        patch(c,s,source,mode="immediate")
        assert observe(c,s,source,stats=True)==image
        assert events(log,60)[-5][1] == events(log,60)[-6][1]
        failures = {}
        for hue, mode, message in [(62,"fail","tile computation failed"),(63,"reject","tile queue rejected")]:
            patch(c,s,source,mode=mode,hue=hue)
            rev = c.call("state",space=s)["revision"]
            try:
                observe(c,s,relay)
            except ToolError as e:
                assert message in str(e), e.payload
                failures[mode] = e.payload
            else:
                raise AssertionError("Failed render published output")
            assert c.call("state",space=s)["revision"] == rev
            sequence(log,hue,mode)
        report["failures"] = failures

        # stats bypass the result cache. Here the relay should share two reads in
        # a call, but the result must not escape the call if the source opted out.
        patch(c,s,source,hue=64,mode="worker",volatile=True,delay=10)
        changed = [observe(c,s,relay) for _ in range(5)]
        assert len(set(changed)) == 1 and changed[0] != sync
        sequence(log,64,repeats=5)
        patch(c,s,source,hue=66,volatile=False,delay=45)
        hot = [observe(c,s,relay) for _ in range(5)]
        assert len(set(hot)) == 1 and hot[0] != changed[0]
        count = sum(x[0] == "render" for x in events(log,66))
        assert 0 < count < 5, events(log,66)
        sequence(log,66,repeats=count)
        report["cache"] = dict(requests=5, reads_per_request=2, ephemeral_callbacks=5,
                               reusable_callbacks=count, free_bytes=events(log,66)[0][2])
        assert report["cache"]["free_bytes"] > 0

        # Check the page-backed buffer path. Force a worker render, then
        # allow a cache hit through the relay and compare to a fresh direct pass.
        checked = []
        for hue, dims in [(73,dict(width=640,height=360)),(74,LARGE)]:
            patch(c,s,source,hue=hue,mode="direct",delay=0)
            reference = observe(c,s,source,request=dims,stats=True)
            patch(c,s,source,mode="worker",delay=45)
            for _ in range(3):
                assert reference == observe(c,s,relay,request=dims)
            trace=events(log,hue)
            assert [x[0] for x in trace][:2] == ["render","release"]
            workers=sum(x[0]=="join" for x in trace)
            assert 1 <= workers <= 3 and sum(x[0]=="release" for x in trace)==workers+1,trace
            size = dims["width"]*dims["height"]*4
            assert [n for event,_,n in trace if event=="paint"] == [size]*workers
            checked.append(dict(**dims,bytes=size,
                                png_sha256=reference,calls=3,workers=workers))
        report["large"] = checked

        # Abort an upstream render through a background action on its consumer.
        patch(c,s,source,hue=67,volatile=True,delay=5000)
        before = c.call("state",space=s)
        job = c.call("job.start",space=s,id=relay,name="sample",args={},request=LARGE)["job"]
        poll(lambda: any(x[0] == "paint" for x in events(log,67)))
        began = time.perf_counter()
        c.call("job.cancel",space=s,job=job)
        poll(lambda: any(x[0] == "release" for x in events(log,67)))
        report["cancel"] = dict(until_release_ms=elapsed(began),events=sequence(log,67,"cancel"),
                                bytes=LARGE["width"]*LARGE["height"]*4)
        assert [n for event,_,n in events(log,67) if event=="paint"] == [report["cancel"]["bytes"]]
        assert c.call("job.status", space=s,job=job)["status"] == "cancelled"
        assert c.call("state",space=s) == before
        assert report["cancel"]["until_release_ms"] < 2500

        # Reuse this connection after cancellation. A source edit during
        # calculation must prevent adoption of the old proposed value.
        patch(c,s,source,hue=68,delay=350)
        job = c.call("job.start",space=s,id=relay,name="sample",args={},request=SAMPLE)["job"]
        poll(lambda: any(x[0] == "paint" for x in events(log,68)))
        patch(c,s,source,hue=69,delay=0)
        def ready():
            state = c.call("job.status",space=s,job=job)
            assert state["status"] in ("queued","running","ready"),state
            return state if state["status"] == "ready" else None
        stale = poll(ready)
        assert stale["stale"], stale
        sequence(log,68)
        try:
            c.call("job.commit",space=s,job=job)
        except ToolError as exc:
            assert "StaleJob" in str(exc), exc.payload
            report["stale"] = stale["staleReason"]
        else:
            raise AssertionError("stale output accepted")
        job = c.call("job.start",space=s,id=relay,name="sample",args={},request=SAMPLE)["job"]
        assert not poll(ready)["stale"]
        c.call("job.commit",space=s,job=job)
        assert c.call("read",space=s,id=relay,path="/level")["value"] == 22+69//3
        sequence(log,69)
        report["fresh_commit"] = True
        patch(c,s,source,hue=72,mode="worker",volatile=False,delay=0)
        report["revision"] = c.call("env.flush",space=s)["savedRevision"]
        return report


def timing(client):
    # Disable lifecycle probes. Isolate the measurement in an unsaved space.
    c = client("isolated")
    c.env.pop("CT_PENDING_TEST_LOG", None)
    with c:
        s = c.call("blank")["space"]
        modes = ("direct","immediate","worker")
        targets = {mode:c.call("create",space=s,plugin=TILES,values=dict(mode=mode))["id"]
                   for mode in modes}
        times = {mode:[] for mode in modes}
        # Same PNG and stats. Rotate the order to avoid privileging one path.
        digests = set()
        for i in range(64):
            for j in range(3):
                mode = modes[(i+j)%3]
                start = time.perf_counter()
                image = observe(c,s,targets[mode],stats=True)
                times[mode].append(elapsed(start))
                digests.add(image)
        assert len(digests) == 1, digests
        return {mode: dict(first=vals[0],n=len(vals)-1,median=statistics.median(vals[1:]),
                           p95=sorted(vals[1:])[59]) for mode,vals in times.items()}


def replace_shared(pool, first, peer, writer, s, slow, fast, log):
    """A third connection replaces the owner of a shared pending stack."""
    from client import ToolError
    relay = writer.call("create", space=s, plugin=RELAY, values=dict(source=slow))["id"]
    upper = writer.call("create", space=s, plugin=RELAY, values=dict(source=relay))["id"]
    left = dict(demand="latest", demandTarget="stage", observer="probe", viewId="first")
    right = dict(demand="latest", demandTarget="stage", observer="probe", viewId="second")
    large = dict(width=3840, height=2160)

    def superseded(c, target, view):
        try:
            observe(c, s, target, request=large, delivery=dict(maxWidth=96), **view)
        except ToolError as exc:
            assert exc.payload["err"] == "Superseded" and "frame" not in exc.payload, exc.payload
            return time.monotonic_ns()
        raise AssertionError("a replaced observation delivered pixels")

    def replace(future, view):
        start = time.monotonic_ns()
        observe(writer, s, fast, **view)
        ns = future.result(timeout=.65) - start
        assert 0 <= ns < 650_000_000, ns
        return ns

    report = {}
    for hue, cancel_all in [(95, False), (96, True)]:
        patch(writer, s, slow, hue=hue, delay=4000 if cancel_all else 1200, volatile=False)
        owner = pool.submit(superseded, first, slow if cancel_all else upper, left)
        poll(lambda: any(e == "paint" for e, _, _ in events(log, hue)))
        waiter = (pool.submit(superseded, peer, upper, right) if cancel_all else
                  pool.submit(peer.call, "observe", space=s, id=slow, request=large,
                              demand="exact", delivery=dict(maxWidth=96)))
        # Public MCP has no registration event. A single paint and the
        # absence of a cancel before the final leave prove shared work.
        time.sleep(.12)
        assert not owner.done() and not waiter.done()
        row = dict(first_superseded_ns=replace(owner, left))
        assert first.call("read", space=s, id=slow, path="/hue")["value"] == hue
        time.sleep(.04)
        assert not waiter.done() and not any(e in ("cancel", "done") for e, _, _ in events(log, hue))
        if cancel_all:
            start = time.monotonic_ns()
            row["last_superseded_ns"] = replace(waiter, right)
            poll(lambda: any(e == "release" for e, _, _ in events(log, hue)), timeout=1)
            row["until_release_ns"] = time.monotonic_ns() - start
            assert row["until_release_ns"] < 1_000_000_000
        else:
            exact = waiter.result(timeout=5)
            assert (exact["sourceWidth"], exact["sourceHeight"]) == (3840, 2160)
            row["exact_preview_png"] = digest(base64.b64decode(exact["image"]))
            first_pixel = writer.call("frame.get", space=s, frame=exact["frame"],
                                      delivery=dict(encoding="rgba", crop=dict(x=0, y=0, width=1, height=1)))
            assert base64.b64decode(first_pixel["rgba"]) == bytes((22+hue//3, 81, 67+(255-hue)//4, 255))
            for image in (first_pixel, exact):
                writer.call("frame.release", space=s, frame=image["frame"])
        row["bytes"] = 3840 * 2160 * 4
        assert [n for e, _, n in events(log, hue) if e == "paint"] == [row["bytes"]]
        row["events"] = sequence(log, hue, "cancel" if cancel_all else "done")
        report["all_left" if cancel_all else "exact_survived"] = row
    return report


def gui(client, host, desktop, env, log, work, proof, r):
    # Actual NanoUI controls. No simulated writes to the underlying environment.
    source = r["source"]
    png = proof/"pending34.png"
    steps = ";".join(["resize:1024x700", f"id:composition/{source}", "id:tab/inspector",
                      "id:field/mode", "id:option/mode/direct",
                      "id:field/mode", "id:option/mode/worker", "id:tab/stage",
                      "live:0.5", f"snap:{png}"])
    cmd = [desktop, "--studio", "--silent", "--environment", SPACE, "--id",str(source),
           "--nanoui-dark", "--nanoui-script="+steps, "--nanoui-snapshot="+str(work/"final.png")]
    result = json.loads(subprocess.check_output(cmd,cwd=work,env=env,timeout=30))
    assert result["id"] == source and result["revision"] == r["revision"]+2, result
    assert not result["message"] and png.stat().st_size>10000, result
    with client("isolated") as c:
        s = c.call("open",environment=SPACE)["space"]
        saved = c.call("read",space=s,id=source)
        assert saved["value"]["mode"] == "worker" and saved["revision"] == result["revision"]
    report = dict(snapshot=digest(png.read_bytes()),revision=result["revision"])
    # Use three MCP clients in this same desktop. Keep the live desktop on
    # a separate composition from the slow request to avoid automatic rerenders.
    cmd = [desktop,"--studio","--silent","--environment",SPACE,"--id",str(source),
           "--nanoui-wait=11","--nanoui-snapshot="+str(work/"parallel.png")]
    app = subprocess.Popen(cmd,cwd=work,env=env,stdout=subprocess.PIPE)
    try:
        def connected():
            assert app.poll() is None,app.returncode
            response = subprocess.run([host,"mcp","--attach"],capture_output=True,env=env,
                                      input=b'{"jsonrpc":"2.0","id":1,"method":"ping"}\n', timeout=4)
            return not response.returncode
        poll(connected)
        with client("attach") as a, client("attach") as b, client("attach") as writer, \
                ThreadPoolExecutor(2) as pool:
            s = a.call("open",environment=SPACE)["space"]
            for c in (b,writer):
                assert c.call("open",environment=SPACE)["space"] == s
            slow = a.call("create",space=s,plugin=TILES,
                          values=dict(hue=86,delay=1300,volatile=False))["id"]
            before = time.perf_counter()
            future = pool.submit(observe,a,s,slow)
            poll(lambda: any(x[0]=="paint" for x in events(log,86)))
            # B requests the same snapshot on this thread. C sends a change
            # after a short offset, before either reader can see a result.
            def edit_during_render():
                time.sleep(.1)
                edit = time.perf_counter()
                revision = patch(writer,s,source,hue=88)
                read = writer.call("read",space=s,id=source,path="/hue")
                edit_ms = elapsed(edit)
                assert read["revision"] == revision and read["value"] == 88
                assert not future.done() and not any(x[0]=="done" for x in events(log,86))
                return revision, edit_ms
            pending_edit = pool.submit(edit_during_render)
            report["peer_png"] = observe(b,s,slow)
            assert pending_edit.done()
            revision, report["edit_read_ms"] = pending_edit.result()
            report["slow_png"] = future.result(timeout=5)
            assert report["peer_png"] == report["slow_png"]
            report["slow_ms"] = elapsed(before)
            traces = events(log,86)
            report["shared_pending"] = dict(connections=2, worker_calls=sum(e=="paint" for e,_,_ in traces),
                                           released=sum(e=="release" for e,_,_ in traces),
                                           writer_revision=revision)
            report["events"] = sequence(log,86)
            assert report["slow_ms"]>=1300
            assert observe(b,s,source) != report["slow_png"]
            # Negative controls. A changed shape needs another calculation.
            # Opting out of reuse must keep two identical requests independent.
            report["parallel_controls"] = {}
            for hue, volatile, second in [(93,False,dict(width=640,height=360)),(94,True,SAMPLE)]:
                patch(writer,s,slow,hue=hue,delay=400,volatile=volatile)
                first = pool.submit(observe,a,s,slow)
                poll(lambda: any(event=="paint" for event,_,_ in events(log,hue)))
                other = observe(b,s,slow,request=second)
                earlier = first.result(timeout=5)
                assert (earlier==other) == volatile
                trace = events(log,hue)
                names = [e for e,_,_ in trace]
                assert names[:names.index("done")].count("paint") == 2, trace
                for event in ["render","start","paint","done","exit","join","release"]:
                    assert names.count(event) == 2, trace
                report["parallel_controls"]["volatile" if volatile else "shape"] = dict(
                    workers=names.count("paint"), sizes=[n for e,_,n in trace if e=="paint"],
                    same_png=(earlier==other),released=names.count("release"))
            report["three_connections"] = replace_shared(pool, a, b, writer, s, slow, source, log)
        app.communicate(timeout=15)
        assert app.returncode == 0
    finally:
        if app.poll() is None:
            app.kill()
            app.wait()
        app.stdout.close()
    return report


def run(args,work):
    from client import Client
    sdk = args.sdk
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    log = work/"trace.log"
    env = dict(os.environ,HOME=str(work),TMPDIR=str(work)+"/",CUTRANS_HOME=str(work/"profile"),
               CT_PENDING_TEST_LOG=str(log),CFFIXED_USER_HOME=str(work))
    env.pop("CUTRANS_PROJECTION_CACHE",None)
    env.pop("CUTRANS_RUNTIME",None)
    if args.runtime:
        env["CUTRANS_RUNTIME"]=str(args.runtime.resolve())
    prepare_services(args.host, work / 'profile', env=env)
    def connect(mode):
        c = Client(args.host,home=work/"profile", mode=mode)
        c.env = env.copy()
        return c
    packages = package(sdk,work,env)
    mock_report = dict(mock=mock(sdk,work,env),sdk_header=digest((sdk/"api/Cutrans.h").read_bytes()),
                       mock_py=digest((sdk/"mock.py").read_bytes()))
    print("mock OK",mock_report, flush=True)
    (proof/"pending34-mock.json").write_text(json.dumps(mock_report,ensure_ascii=False,indent=2)+"\n")
    if args.mock_only:
        return
    result = {}
    result["host"] = digest(args.host.read_bytes())
    result["sdk_header"] = digest((sdk/"api/Cutrans.h").read_bytes())
    result["mcp"] = mcp(connect,packages,log)
    result["mcp"]["uncached_roundtrip_including_stats_png_ms"]=timing(connect)
    print("MCP OK",result["mcp"],flush=True)
    if args.desktop:
        result["desktop"] = digest(args.desktop.read_bytes())
        result["gui"] = gui(connect,args.host,args.desktop,env,log,work,proof,result["mcp"])
        print("GUI OK",result["gui"],flush=True)
    (proof/"pending34.json").write_text(
        json.dumps(result,ensure_ascii=False,indent=2)+"\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release",type=Path)
    parser.add_argument("--host",type=Path)
    parser.add_argument("--desktop",type=Path)
    parser.add_argument("--sdk",type=Path,default=ROOT/"sdk")
    parser.add_argument("--runtime",type=Path)
    parser.add_argument("--mock-only",action="store_true")
    args=parser.parse_args()
    if args.release:
        folder = args.release/APP/"Contents/MacOS"
        args.host, args.desktop, args.sdk = folder/"cutrans-headless", folder/"cutrans", args.release/"SDK"
    if not args.host and not args.mock_only:
        parser.error("Use --release, --host or --mock-only.")
    for field in ("sdk","host","desktop"):
        value = getattr(args,field)
        if value:
            setattr(args,field,value.resolve())
    sys.path.insert(0,str(args.sdk))
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as temp:
        run(args,Path(temp))
