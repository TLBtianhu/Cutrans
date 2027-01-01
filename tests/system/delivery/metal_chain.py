"""Trace a real private-texture chain. Run in dev_task.py with a signed app and its SDK."""
from argparse import ArgumentParser
from base64 import b64decode
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import ctypes
import json
import os
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services
from frontends.runtime import Peer


ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools"))
from plugins.factory import compiler_environment

EXAMPLES = ROOT / "examples/metal"
ENV = "晚霞与海面"
DEFAULT = (337, 193)
MONITOR = "atelier.monitor"
REPS = 25


def reference(size, sun, amounts):
    """Integer CPU oracle, computed independently of the shaders and the bridge."""
    w, h = size
    buf = bytearray()
    for j in range(h):
        y = j * 540 // h
        t = min(y, 300)
        for i in range(w):
            x = i * 960 // w
            r, g, b = 42 + t * 198 // 300, 42 + t * 83 // 300, 97 + t * 21 // 300
            dx = x - 960 * sun // 100
            if (abs(i-w*sun//100)*540//h)**2 + (y-238)**2 < 108**2:
                r, g, b = 255, 232, 164
            if y >= min(165 + abs(x - 127)*3//5, 223 + abs(x - 811)//3):
                r, g, b = 140, 63, 105
            if y >= min(225 + x//3, 235 + (960-x)//4):
                r, g, b = 70, 42, 84
            if y >= 330:
                a = y - 330
                r, g, b = 193 - 164*a//210, 89 - 55*a//210, 114 - 48*a//210
                if y % 6 < 3 and abs(dx + y//6*67 % 71 - 35) < 96 - a//3:
                    r, g, b = 254, 185, 112
            if y >= min(337 + x//2, 355 + (960-x)//2):
                r, g, b = 25, 25, 56
            for amount in amounts:
                r, b = ((r*(100-amount) + b*amount + 50)//100,
                        (b*(100-amount) + r*amount + 50)//100)
            buf.extend((r, g, b, 255))
    return buf


def check(actual, expected):
    if actual != expected:
        pos = next((k for k, (a,b) in enumerate(zip(actual, expected)) if a != b),
                   min(len(actual), len(expected)))
        raise ValueError(f"byte {pos} differs: {actual[pos:pos+8]!r} vs. {expected[pos:pos+8]!r}")
    return sha256(actual).hexdigest()


def timings(ms):
    return dict(n=len(ms),median=statistics.median(ms),p95=sorted(ms)[(len(ms)*95+99)//100-1],samples=ms)


def native(work, sdk):
    exe = work / "native"
    subprocess.run(["xcrun","clang","-O2","-fobjc-arc","-fblocks","-fno-modules","-I",sdk / "api",
                    ROOT/"tests/system/delivery/metal_chain.m","-framework","Foundation","-framework","Metal","-o",exe],
                   cwd=work, check=True)
    raw = work / "result"
    info = json.loads(subprocess.check_output([exe,raw,str(REPS)], cwd=work, timeout=30))
    for key in ("nativeElapsedMs", "privateElapsedMs"):
        info[key] = timings(info[key])
    info["sha256"] = check(raw.read_bytes(), reference(DEFAULT, 63, [75]))
    return info


def pack(work, sdk, examples=EXAMPLES):
    packages = []
    if examples == EXAMPLES:
        examples = shutil.copytree(EXAMPLES, work / "author")
    for name in ("sunset", "duotone", "monitor"):
        out = work/(name + ".cti")
        deps = [] if name == "sunset" else ["--lib", examples/"sunset"]
        subprocess.run([sys.executable,"-B",sdk/"pack.py",examples/name,out,*deps],
                       cwd=work,env=compiler_environment(),check=True)
        packages.append(out)
    return packages


def instrument(work, sdk, host, env):
    from client import Client
    from delivery.video_region import pixels
    area = work/"trace"
    src = area/"source"
    shutil.copytree(EXAMPLES, src)
    shutil.copy(Path(__file__).with_name("metal_trace.h"),src)
    for unit in src.glob("*/platform/apple.m"):
        unit.write_text('#import "../../metal_trace.h"\n'+unit.read_text())
    packages = pack(area, sdk, src)
    log = area/"calls.log"
    prepare_services(host, area / "profile", env=env)
    client = Client(host, mode="isolated")
    client.env = dict(env,CUTRANS_HOME=str(area/"profile"),CUTRANS_LOG=str(log))
    client.command = ["/bin/sh","-c",'exec "$@" 2>"$CUTRANS_LOG"',"mcp",*client.command]
    with client as c:
        for package in packages:
            c.call("install",path=str(package))
        space = c.call("blank")["space"]
        key = c.call("create",space=space,plugin="atelier.sunset")["id"]
        for n in [30,60]:
            key = c.call("create",space=space,plugin="atelier.duotone",
                         values={"source":key,"strength":n})["id"]
        r = c.call("observe",space=space,id=key,player=MONITOR,stats=True,request=dict(width=337,height=193))
        check(pixels(r),reference(DEFAULT,63,[30,60]))
    events = [line.split(" ",1)[1] for line in log.read_text().splitlines() if line.startswith("ctmetal ")]
    expected = [entry for k in (1,2,3) for entry in (f"publish {k} private",f"borrow {k} private")]
    expected += ["publish 4 shared","cpu 4 shared","drop 4 shared"] + [f"drop {k} private" for k in (3,2,1)]
    assert events == expected, events
    return events


def simultaneous(work, sdk, host, env):
    """Stop two filters after acquiring the same pipeline and before encoding."""
    from client import Client
    from delivery.video_region import pixels
    area = work / "simultaneous"
    src = shutil.copytree(EXAMPLES, area / "source")
    pipeline = src / "Pipeline.h"
    body = pipeline.read_text()
    marker = "if (!setup(c, shader, &kit)) return NULL;"
    assert body.count(marker) == 1
    barrier = """
    if (frame) {
        const char *hold = getenv("ATELIER_HOLD");
        for (int i = 0; hold && !access(hold, F_OK); ++i) {
            if (i == 15000) return c->fail(c, "Metal overlap test timed out");
            usleep(1000);
        }
    }"""
    # Keep both upstream commands in flight while their common idle
    # provider is trimmed. Signal each GPU event only after the host probe.
    submit = "return publishPass(c, &kit, &pass, output);"
    assert body.count(submit) == 1
    gpu_gate = """
    if (!frame) {
        id<MTLSharedEvent> gate = [kit.queue.device newSharedEvent];
        if (!gate) return c->fail(c, "Metal overlap event unavailable");
        [pass.commands encodeWaitForEvent:gate value:1];
        // A scheduled handler can itself be delayed until the GPU wait
        // resolves. Signal independently and join before module teardown.
        dispatch_group_t worker = dispatch_group_create();
        dispatch_group_async(worker, dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
            const char *hold = getenv("ATELIER_HOLD");
            for (int i = 0; i < 2000 && hold && !access(hold, F_OK); ++i) usleep(1000);
            gate.signaledValue = 1;
        });
        [pass.commands addCompletedHandler:^(id<MTLCommandBuffer> command) {
            dispatch_group_wait(worker, DISPATCH_TIME_FOREVER);
        }];
        CTV result = publishPass(c, &kit, &pass, output);
        if (!result) dispatch_group_wait(worker, DISPATCH_TIME_FOREVER);
        return result;
    }
    """
    body = body.replace(marker, marker+barrier).replace(submit, gpu_gate+submit)
    pipeline.write_text("#include <unistd.h>\n#include <stdlib.h>\n" + body)
    packages = pack(area, sdk, src)
    gate = area / "hold"
    home = area / "profile"
    prepare_services(host, home, env=env)
    context = dict(env, CUTRANS_HOME=str(home), ATELIER_HOLD=str(gate))
    settings = dict(cwd=area, env=context)

    def attach():
        client = Client(host, mode="attach")
        client.env = context.copy()
        return client

    def setup(client, sun, strength, size):
        space = client.call("blank")["space"]
        sky = client.call("create",space=space,plugin="atelier.sunset",values=dict(sun=sun))["id"]
        tone = client.call("create",space=space,plugin="atelier.duotone",
                           values=dict(source=sky, strength=strength))["id"]
        request = dict(width=size[0], height=size[1])
        return dict(space=space,id=tone,player=MONITOR,request=request,stats=True), reference(size,sun,[strength])

    with Peer(dict(exe=host,settings=settings),"serve") as owner:
        for package in packages:
            owner.call("install",path=str(package))
        with attach() as a, attach() as b, ThreadPoolExecutor(2) as pool:
            inputs = [setup(a,24,77,DEFAULT), setup(b,85,17,(279,141))]
            assert inputs[0][0]["space"] != inputs[1][0]["space"]
            gate.touch()
            try:
                futures = [pool.submit(client.call,"observe",**args) for client,(args,_) in zip((a,b),inputs)]
                deadline = time.monotonic() + 10
                while True:
                    state = owner.call("runtime.resources", instances="all")
                    if any(e["provider"] == "atelier.duotone" and e["leases"] == 2 for e in state["entries"]):
                        break
                    assert time.monotonic() < deadline and not any(f.done() for f in futures), state
                    time.sleep(.005)
                assert state["unknownCount"] == 4 and state["detached"]["unknownCount"] == 0, state
                protected = owner.call("runtime.trim", instances="all")
                assert protected["trimmed"] == 1 and protected["leases"] == 2
                assert protected["active"] == 1
                verify_instances(protected, {"atelier.duotone": 2}, leases=2, detached=2)
            finally:
                gate.unlink()
            digests = [check(pixels(f.result(timeout=15)),expected) for f,(_,expected) in zip(futures,inputs)]
            assert digests[0] != digests[1]
            final = owner.call("runtime.trim", instances="all")
            assert final["trimmed"] == 2 and not final["leases"] and not final["entries"]
            verify_instances(final, {})
            assert final["creates"] == final["destroys"] == 3 and final["hits"] == 3
    return dict(beforeTrim=state, protected=protected, released=final, hashes=digests)


def timed_chain(work, sdk, host, env):
    # Only the two marks in the temporary source copies are additional work.
    # These bound producer entry to player return, before PNG and transport.
    from client import Client
    from delivery.video_region import pixels
    area = work/"timing"
    src = area/"source"
    shutil.copytree(EXAMPLES,src)
    for name, signature, arg_type, when in [
        ("sunset", "atelierSky", "uint32_t", "begin"),
        ("monitor", "atelierMonitor", "CTV", "end"),
    ]:
        unit = src/name/"platform/apple.m"
        mark = 'fprintf(stderr, "frame '+when+' %llu\\n", clock_gettime_nsec_np(CLOCK_MONOTONIC_RAW));'
        code = unit.read_text().replace("CTV "+signature+"(","static CTV timed(")
        test = "CTV "+signature+"(CT *c,"+arg_type+" v) {"
        test += (mark if when=="begin" else "") + "CTV frame=timed(c,v);"
        test += (mark if when=="end" else "") + "return frame;}"
        unit.write_text("#include <stdio.h>\n#include <time.h>\n"+code+"\n"+test+"\n")
    packages = pack(area, sdk, src)
    log = area/"calls.log"
    prepare_services(host, area / "profile", env=env)
    client = Client(host, mode="isolated")
    client.env = dict(env,CUTRANS_HOME=str(area/"profile"),CUTRANS_LOG=str(log))
    client.command = ["/bin/sh","-c",'exec "$@" 2>"$CUTRANS_LOG"',"mcp",*client.command]
    baseline = reference(DEFAULT,63,[75])
    with client as c:
        for package in packages:
            c.call("install",path=str(package))
        space = c.call("blank")["space"]
        source = c.call("create",space=space,plugin="atelier.sunset")["id"]
        tone = c.call("create",space=space,plugin="atelier.duotone",values={"source":source})["id"]
        begin = c.call("runtime.resources")
        for _ in range(REPS+1):
            c.call("runtime.trim")
            for _ in range(2):  # rebuild, then immediate reuse with the same input
                r = c.call("observe", space=space, id=tone, player=MONITOR, stats=True,
                           request=dict(width=337,height=193))
                assert r["stats"]["renders"] == 2
                check(pixels(r), baseline)
                c.call("frame.release",space=space,frame=r["frame"])
        end = c.call("runtime.resources")
        assert end["hits"] - begin["hits"] == end["creates"] - begin["creates"] == 3*(REPS+1)
    bounds = [line.split() for line in log.read_text().splitlines() if line.startswith("frame ")]
    assert [line[1] for line in bounds]==["begin","end"]*2*(REPS+1),bounds
    ms = [(int(b[2])-int(a[2]))/1e6 for a,b in zip(bounds[4::2],bounds[5::2])]
    return dict(rebuild=timings(ms[::2]), reused=timings(ms[1::2]))


# AtelierState owns a CTMemory pointer, two retained objects and their tickets.
STATE_BYTES = 5 * ctypes.sizeof(ctypes.c_void_p)


def verify_instances(snapshot, unknown, leases=0, detached=0):
    """Compare each instance and its owner's aggregate. Textures use resource, never these tickets."""
    entries = snapshot["entries"]
    assert len(entries) == len(unknown) and {e["provider"] for e in entries} == unknown.keys(), snapshot
    for item in entries:
        assert item["kind"] == "atelier.metal/1" and item["mode"] == "shared"
        assert item["status"] == ("active" if leases else "idle") and item["leases"] == leases, item
        assert item["bytes"] == item["managedBytes"] == STATE_BYTES, item
        assert item["knownBytes"] == item["estimatedBytes"] == 0, item
        assert item["unknownCount"] == unknown[item["provider"]], item
    assert snapshot["bytes"] == snapshot["managedBytes"] == len(entries) * STATE_BYTES, snapshot
    assert snapshot["estimatedBytes"] == snapshot["knownBytes"] == 0, snapshot
    assert snapshot["unknownCount"] == sum(unknown.values()), snapshot
    pending = snapshot["detached"]
    assert not pending["leaks"] and not snapshot["scratch"]["leaks"], snapshot
    assert pending["bytes"] == 0 and pending["unknownCount"] == detached, pending
    assert pending["allocations"] - pending["releases"] == detached, pending
    assert snapshot["leases"] == leases * len(entries)
    assert snapshot["activeBytes"] == (snapshot["bytes"] if leases else 0)
    assert snapshot["idleBytes"] == (0 if leases else snapshot["bytes"])


def resources(c, space, *, empty=False, trim=False):
    """Check the public ledger. Sample the process separately from allocated storage."""
    snapshot = c.call("runtime.trim" if trim else "runtime.resources", instances="all")
    verify_instances(snapshot, {} if empty else {"atelier.sunset": 2, "atelier.duotone": 2, MONITOR: 1})
    assert snapshot["leases"] == snapshot["active"] == snapshot["failures"] == 0, snapshot
    if trim:
        assert snapshot["trimmed"] == 3 and snapshot["destroys"] == snapshot["creates"]
    # macOS rusage_info_v4. RSS includes shared mappings, physical footprint
    # is the OS charge. Neither number is the cost of a single Metal object.
    usage = (ctypes.c_uint64 * 37)()
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.proc_pid_rusage(c.process.pid, 4, ctypes.byref(usage)):
        raise OSError(ctypes.get_errno(), "proc_pid_rusage")
    return dict(snapshot, rssBytes=usage[8], footprintBytes=usage[9],
                frames=c.call("frame.stats", space=space)["process"])


def zero_budget(work, host, env, packages):
    """The same three providers must complete when retaining instances is disabled."""
    from client import Client
    from delivery.video_region import pixels
    home = work / "zero-profile"
    context = dict(env, CUTRANS_INSTANCE_BYTES="0", CUTRANS_HOME=str(home))
    prepare_services(host, home, env=context)
    client = Client(host, mode="isolated")
    client.env = context
    with client as c:
        for package in packages:
            c.call("install", path=str(package))
        space = c.call("blank")["space"]
        sky = c.call("create", space=space, plugin="atelier.sunset")["id"]
        tone = c.call("create", space=space, plugin="atelier.duotone", values={"source": sky})["id"]
        before = c.call("runtime.resources")
        hashes = []
        for size in (DEFAULT, (279, 141)):
            r = c.call("observe", space=space, id=tone, player=MONITOR, stats=True,
                       request=dict(width=size[0], height=size[1]))
            assert r["stats"]["renders"] == 2
            hashes.append(check(pixels(r), reference(size, 63, [75])))
            assert c.call("frame.release", space=space, frame=r["frame"])["released"]
        after = c.call("runtime.trim", instances="all")
        verify_instances(after, {})
        assert after["scratch"]["peakBytes"] >= STATE_BYTES, after
        assert after["scratch"]["bytes"] == after["scratch"]["unknownCount"] == 0, after
        assert after["budgetBytes"] == after["creates"] == after["trimmed"] == 0, after
        assert after["requests"] - before["requests"] == after["rejected"] - before["rejected"] == 6, after
        return dict(hashes=hashes, released=after)


def studio(work, proof, args, report):
    from client import Client
    from delivery.video_region import pixels
    home = work/"profile"
    env = dict(HOME=str(work), TMPDIR=str(work)+"/", CFFIXED_USER_HOME=str(work),
               CUTRANS_HOME=str(home), PATH="/no-tools")
    if args.runtime:
        env["CUTRANS_RUNTIME"] = str(args.runtime.resolve())
    report["mcpTrace"] = instrument(work,args.sdk,args.host,env)
    report["simultaneous"] = simultaneous(work,args.sdk,args.host,env)
    report["pluginElapsedMs"] = timed_chain(work,args.sdk,args.host,env)
    packages = pack(work, args.sdk)
    report["zeroBudget"] = zero_budget(work, args.host, env, packages)
    assert report["zeroBudget"]["hashes"][0] == report["native"]["sha256"]
    report.update(packages={p.stem:sha256(p.read_bytes()).hexdigest() for p in packages},
                  host=sha256(args.host.read_bytes()).hexdigest(),
                  desktop=sha256(args.desktop.read_bytes()).hexdigest(),mcp={})
    prepare_services(args.host, home, env=env)
    def connect():
        client = Client(args.host, home=home, mode="isolated")
        client.env = env.copy()
        return client

    def sample(tag, key, sun, effects, size=DEFAULT):
        w, h = size
        start = time.perf_counter_ns()
        answer = c.call("observe",space=space,id=key,player=MONITOR,
                        request=dict(width=w,height=h),stats=True)
        ms = (time.perf_counter_ns()-start)/1e6
        assert answer["player"] == MONITOR and answer["transport"] == "image"
        assert answer["stats"]["renders"]==len(effects)+1
        digest = check(pixels(answer),reference(size,sun,effects))
        report["mcp"][tag] = dict(size=size,hash=digest,elapsedMs=ms,
                                  renders=answer["stats"]["renders"])
        if tag=="first":
            assert digest==report["native"]["sha256"]
        if tag=="afterGUI":
            (proof/"metal-output.png").write_bytes(b64decode(answer["image"]))
        return answer["frame"]

    with connect() as c:
        for package in packages:
            c.call("install",path=str(package))
        c.call("env.create",environment=ENV)
        space = c.call("open",environment=ENV)["space"]
        make = lambda name, **v: c.call("create",space=space,plugin="atelier."+name,values=v)["id"]
        sky = make("sunset",sun=63)
        tone = make("duotone",source=sky,strength=75)
        nxt = make("duotone",source=tone,strength=29)
        usage = report["resources"] = dict(initial=resources(c, space, empty=True))
        before = c.call("read",space=space,id=tone)
        sample("first",tone,63,[75])
        usage["first"] = resources(c, space)
        assert usage["first"]["creates"] == 3 and usage["first"]["hits"] == 0

        elapsed = []
        baseline = reference(DEFAULT,63,[75])
        for _ in range(REPS):
            start = time.perf_counter_ns()
            frame = c.call("observe",space=space,id=tone,player=MONITOR,stats=True,
                           request=dict(width=DEFAULT[0],height=DEFAULT[1]))
            elapsed.append((time.perf_counter_ns()-start)/1e6)
            assert frame["stats"]["renders"]==2
            check(pixels(frame),baseline)
            c.call("frame.release",space=space,frame=frame["frame"])
        report["mcpRoundTripMs"] = timings(elapsed)
        sample("source",sky,63,[])
        sample("nested",nxt,63,[75,29])
        held = sample("singlePixel",nxt,63,[75,29],(1,1))
        usage["reused"] = resources(c, space)
        assert usage["reused"]["creates"] == 3 and usage["reused"]["hits"] == REPS*3 + 2 + 4 + 4
        usage["trimmed"] = resources(c, space, empty=True, trim=True)
        retained = c.call("frame.get",space=space,frame=held)
        check(pixels(retained),reference((1,1),63,[75,29]))
        assert c.call("runtime.resources")["creates"] == 3
        sample("rebuilt",tone,63,[75])
        usage["rebuilt"] = resources(c, space)
        assert usage["rebuilt"]["creates"] == 6
        assert report["mcp"]["first"]["hash"] == report["mcp"]["rebuilt"]["hash"]
        assert c.call("read",space=space,id=tone) == before
        c.call("patch",space=space,id=sky,patches=[dict(op="replace",path="/sun",value=52)])
        sample("editUpstream",nxt,52,[75,29])
        c.call("patch",space=space,id=tone,patches=[dict(op="replace",path="/strength",value=10)])
        sample("editFilter",tone,52,[10],(960,540))
        usage["edited"] = resources(c, space)
        assert usage["edited"]["creates"] == 6 and usage["edited"]["hits"] == usage["rebuilt"]["hits"] + 7
        c.call("env.flush",space=space)
    values = json.dumps(dict(source=sky,strength=90),separators=(",",":"))
    before, after = proof/"metal-warm.png",proof/"metal-cool.png"
    script = (f"live:0.7;snap:{before};id:tab/cut;id:cut/text;chord:cmd+a;type:{values};"
              "id:cut/commit;id:tab/stage;live:0.7")
    desktop = subprocess.run([args.desktop,"--studio","--silent","--environment",ENV,"--id",str(tone),
                             "--nanoui-dark",f"--nanoui-script={script}",f"--nanoui-snapshot={after}"],
                             env=env,cwd=work,capture_output=True,text=True,timeout=60)
    assert not desktop.returncode, (desktop.stderr[-1500:],desktop.stdout[-1500:])
    gui = json.loads(desktop.stdout)
    assert gui["id"]==tone and before.read_bytes()!=after.read_bytes(),gui
    report["gui"] = dict(id=tone, revision=gui["revision"], edit=[10,90])
    with connect() as c:
        space = c.call("open",environment=ENV)["space"]
        edited = c.call("read",space=space,id=tone)["value"]
        assert edited==dict(source=sky,strength=90),edited
        usage["reopened"] = resources(c, space, empty=True)
        sample("afterGUI",tone,52,[90],(960,540))
        sample("nestedAfterGUI",nxt,52,[90,29])
        usage["final"] = resources(c, space, empty=True, trim=True)


def main():
    parser=ArgumentParser()
    parser.add_argument("--sdk",type=Path,default=ROOT/"sdk")
    parser.add_argument("--app",type=Path)
    parser.add_argument("--desktop",type=Path)
    parser.add_argument("--host",type=Path)
    parser.add_argument("--runtime",type=Path)
    parser.add_argument("--native-only",action="store_true")
    args=parser.parse_args()
    if args.app:
        args.desktop=args.app/"Contents/MacOS/cutrans"
        args.host=args.desktop.with_name("cutrans-headless")
    if not args.native_only:
        if not (args.desktop and args.host):
            parser.error("Specify --app, or --desktop and --host")
        args.desktop,args.host=args.desktop.resolve(),args.host.resolve()
    args.sdk=args.sdk.resolve()
    sys.path.insert(0,str(args.sdk))
    proof=Path(os.environ["CUTRANS_PROOF_DIR"])
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        report={"native":native(Path(tmp),args.sdk)}
        if not args.native_only:
            studio(Path(tmp),proof,args,report)
        (proof/"metal-native.json").write_text(json.dumps(report["native"],indent=2)+"\n")
        if not args.native_only:
            (proof/"metal-chain.json").write_text(json.dumps(report,indent=2,ensure_ascii=False)+"\n")
        print(json.dumps({key:value for key,value in report.items() if key not in ("resources", "simultaneous", "zeroBudget")},ensure_ascii=False))


if __name__=="__main__":
    main()
