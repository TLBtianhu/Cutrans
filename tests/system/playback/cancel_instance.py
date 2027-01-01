"""Stop a live producer inside a cooperative instance build or its wait queue."""
import argparse
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from playback import monitoring as m
from playback.audio_meter import check_pcm, now_ns, wait_frames
from freeze import release, save, sha

PROBE = r"""
#include "Cutrans.h"
#include <time.h>
extern int usleep(unsigned int);

static void drop(void *value, CTMemory *mem) {
    mem->free(mem->context, value);
}

static void *build(void *arg, CTMemory *mem) {
    CT *c = arg;
    float *value = mem->alloc(mem->context, 1024, _Alignof(float));
    if (!value) return NULL;
    // Both readers need the same immutable value. Only the initial
    // constructor is slow. A new builder must use its own call context.
    if (c->number(c->get(c->request,"t")) < 0) {
        uint64_t begin = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
        while (clock_gettime_nsec_np(CLOCK_UPTIME_RAW) - begin < 1500000000ull) {
            if (c->cancelled(c)) {
                drop(value,mem);
                return NULL;
            }
            usleep(5000);
        }
    }
    *value = 1.0f/1024;
    return value;
}

CTV ct_render(CT *c, CTV values) {
    void *value, *out;
    uint32_t status;
    void *lease = c->acquireInstance(c,NULL,"signal",NULL,0,CT_SHARED,1024,
                                    c,build,drop,NULL,&value,&status);
    if (!lease) {
        if (status == CT_INSTANCE_CANCELLED && c->cancelled(c)) return NULL;
        return c->fail(c,"unexpected instance refusal");
    }
    float sample = *(float *)value;
    c->releaseInstance(c,lease);
    int frames = c->number(c->get(c->request,"frames"));
    CTV pcm = c->buffer(c,frames*4,&out);
    if (!pcm) return c->fail(c,"no PCM");
    for (int i=0; i<frames; ++i) ((float *)out)[i] = sample;
    CTV result = c->object(c);
    c->put(c,result,"channels",c->num(c,1));
    c->put(c,result,"pcm",pcm);
    c->put(c,result,"latency",c->num(c,0));
    return result;
}
"""


def trial(c, mode):
    def resources():
        r = c.call("runtime.resources", instances="all")
        return {k: r[k] for k in ("requests", "creates", "creating", "waiting", "leases",
                                  "idle", "bytes", "cancelled", "failures", "entries")}

    def until(check):
        deadline = now_ns() + 5_000_000_000
        while True:
            r = resources()
            if check(r):
                return r
            assert now_ns() < deadline, r
            time.sleep(.002)

    space = c.call("blank")["space"]
    ident = c.call("create", space=space, plugin="test.cancel", values={})["id"]
    args = dict(space=space, id=ident, waitReady=False, silent=True)
    fixed = dict(lengthFrames=3073)
    assert resources()["requests"] == 0
    c.call("playback.start", **args, session="builder", t=-1, **({} if mode == "handoff" else fixed))
    entered = until(lambda r: r["creating"] == 1 and r["bytes"] == 1024)
    if mode != "alone":
        c.call("playback.start", **args, session="waiter", t=0, **fixed)
        entered = until(lambda r: r["waiting"] == r["creating"] == 1)
    target = "waiter" if mode == "leave" else "builder"
    waiting = c.call("playback.status", session=target)
    assert waiting["phase"] == "preparing" and waiting["waitingFor"] == "firstBlock"
    sent = now_ns()
    stopped = c.call("playback.stop", session=target)
    returned = now_ns()
    assert stopped["phase"] == "stopped" and stopped["firstBlockNs"] is None
    assert stopped["consumedFrames"] == stopped["callbacks"] == 0 and "error" not in stopped
    settled = until(lambda r: r["waiting"] == 0 and (mode == "leave" or not r["creating"]))
    elapsed = now_ns() - sent
    report = dict(entered=entered, stopped=stopped, stopNs=returned-sent, settled=settled, settledNs=elapsed)
    if mode != "alone":
        other = "builder" if mode == "leave" else "waiter"
        wait_frames(c, other, 3073)
        final = report["other"] = c.call("playback.stop", session=other)
        assert final["phase"] == "completed" and final["consumedFrames"] == final["outputFrames"] == 3073
        assert final["t"] == (-1 if other == "builder" else 0) + 3073 / m.RATE
        check_pcm(final["checksum"], 3073, struct.pack("<f", 1/1024) * 3073)
    assert not c.call("playback.list")["sessions"]
    drained = report["drained"] = until(lambda r: not r["creating"] and not r["leases"])
    count = int(mode != "alone")
    report["passed"] = (elapsed < 1_000_000_000 and settled["cancelled"] == drained["cancelled"] == 1
                        and (mode != "leave" or settled["creating"] == 1)
                        and drained["creates"] == drained["idle"] == count
                        and drained["bytes"] == count * 1024 and drained["failures"] == 0)
    return report


def run(base, work):
    sdk = base / "SDK"
    sys.path.insert(0, str(sdk))
    from client import Client, install_services

    app, = base.glob("*.app")
    host, runtime = app / m.headless, base / "Runtime" / m.compiler
    frozen = json.loads((base / "frozen.json").read_bytes())
    assert sha(host) == frozen["headless"] and sha(runtime) == frozen["compiler"]
    assert sha(sdk / "client.py") == frozen["sdk"]["client.py"]
    subprocess.run(["codesign", "--verify", "--strict", "--deep", app], check=True)
    home = work / "user"
    env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/",
               CUTRANS_HOME=str(home), CUTRANS_RUNTIME=str(runtime), CUTRANS_PROVIDERS="{}")
    install_services(host, home, base / "Plugins", env=env, services=["mcp"])
    src, package = work / "probe", work / "test.cancel.cti"
    src.mkdir()
    (src / "plugin.c").write_text(PROBE)
    save(src / "plugin.json", dict(abi=49, name="test.cancel", title="试听取消", requires=["ct.media"],
                                   projection="ct.audio", schema=dict(type="object", fields={})))
    subprocess.run([sys.executable, "-B", sdk / "pack.py", src, package, "--lib", sdk / "deps/ct.media"],
                   env=env, cwd=work, check=True, stdout=subprocess.DEVNULL)
    report = dict(version=frozen["version"], host=sha(host), script=sha(Path(__file__)),
                  sdk=frozen["archive"], package=sha(package), trials={}, passed=False)
    path = Path(os.environ["CUTRANS_PROOF_DIR"]) / "cancel-instance.json"
    try:
        for mode in ("alone", "handoff", "leave"):
            c = Client(host, mode="isolated")
            c.env.update(env)
            with c:
                if mode == "alone":
                    c.call("install", path=str(base / "Plugins/ct.media.cti"))
                    c.call("install", path=str(package))
                row = report["trials"][mode] = trial(c, mode)
                print(mode, row["passed"], row["stopNs"], row["settledNs"], row["drained"], flush=True)
        assert all(row["passed"] for row in report["trials"].values()), path
        report["passed"] = True
    finally:
        save(path, report)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, default=release)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as temp:
        run(args.release.resolve(strict=True), Path(temp))
