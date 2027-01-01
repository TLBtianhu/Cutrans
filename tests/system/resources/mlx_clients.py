"""Two independent SDK clients share the installed MLX library without models.

Build both consumers in a directory containing only their sources and a compiled
provider CTI. The owner process receives the entire provider package. A socket
handshake makes the first borrow overlap another consumer and all trim modes.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from frontends.runtime import Peer


SOURCE = r"""
#include "Cutrans.h"
#include <stdlib.h>
#include <poll.h>
#include <unistd.h>
void *ct_mlx_borrow(CT *);
void ct_mlx_release(CT *, void *);
int ct_mlx_memory(void *, size_t *, size_t *);
int ct_mlx_dot_f32(void *, const float *, const float *, size_t, float *);

CTV ct_render(CT *c, CTV input) {
    c->ephemeral(c);
    CT *device = c->linked(c, "ct.mlx");
    if (!device) return c->fail(c, "missing ct.mlx");
    void *ticket = ct_mlx_borrow(device);
    if (!ticket) return c->fail(c, "ct.mlx borrow failed");
    float a[16384], b[16384], result;
    for (int i=0; i<16384; ++i) { a[i] = i % 5; b[i] = FACTOR; }
    size_t active, before, after;
    int ok = ct_mlx_memory(ticket, &active, &before)
        && ct_mlx_dot_f32(ticket, a, b, 16384, &result)
        && ct_mlx_memory(ticket, &active, &after);
    // The numeric result may precede device-side release of its inputs.
    // Wait for idle buffers only in this diagnostic client, never in MLX.
    for (int i=0; ok && !after && i<1000; ++i) {
        usleep(1000);
        ok = ct_mlx_memory(ticket, &active, &after);
    }
    if (ok && c->number(c->get(c->request, "wait")) > 0) {
        struct pollfd p = {atoi(getenv("MLX_BARRIER")), POLLIN, 0};
        char ch;
        ok = write(p.fd,"Y",1)==1 && poll(&p,1,10000)==1 &&
             read(p.fd,&ch,1)==1 && ch=='R' &&
             ct_mlx_dot_f32(ticket,a,b,16384,&result);
    }
    ct_mlx_release(device, ticket);
    if (!ok) return c->fail(c, "ct.mlx operation failed");
    CTV out = c->object(c);
    c->put(c, out, "value", c->num(c, result));
    c->put(c, out, "before", c->num(c, before));
    c->put(c, out, "after", c->num(c, after));
    return out;
}
"""


def compile_clients(sdk, provider, work):
    archive = work / "ct.mlx.cti"
    shutil.copyfile(provider / archive.name, archive)
    names = {}
    for factor in (3, 7):
        name = f"probe.mlx{factor}"
        output = work / (name + ".cti")
        folder = work / name
        folder.mkdir()
        fmt = name + ".result"
        request = dict(type="object", fields=dict(wait=dict(type="number", default=0)))
        spec = dict(name=name, title=name, abi=49, requires=["ct.mlx"], link=["ct.mlx"],
                    formats={fmt: dict(present="value", request=request)}, projection=fmt,
                    schema=dict(type="object", fields={}))
        (folder / "plugin.json").write_text(json.dumps(spec))
        (folder / "plugin.c").write_text(f"#define FACTOR {factor}\n" + SOURCE)
        subprocess.run([sys.executable, "-B", sdk / "pack.py", folder, output, "--lib", archive],
                       cwd=work, check=True)
        names[name] = factor
    return names


def exercise(host, provider, sdk, work, runtime):
    users = compile_clients(sdk, provider, work)
    env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work),
               CUTRANS_HOME=str(work / "home"), TMPDIR=str(work) + "/")
    env.pop("CUTRANS_RUNTIME", None)
    env.pop("CUTRANS_INSTANCE_BYTES", None)
    if runtime:
        env["CUTRANS_RUNTIME"] = str(runtime)
    launch = dict(exe=host, settings=dict(cwd=work, env=env))
    report = dict(host=sha256(host.read_bytes()).hexdigest(),
                  provider=json.loads((provider / "package.json").read_bytes())["digest"],
                  consumers={k: sha256((work / (k + ".cti")).read_bytes()).hexdigest() for k in users})

    def compute(peer, key, hold=False):
        result = peer.call("observe", space=space, id=ids[key], request=dict(wait=int(hold)))["value"]
        assert result["value"] == sum(i % 5 for i in range(16384)) * users[key], result
        return result

    with ThreadPoolExecutor(1) as worker:
        channel, child = socket.socketpair()
        with channel, child:
            channel.settimeout(12)
            env["MLX_BARRIER"] = str(child.fileno())
            settings = dict(launch["settings"], pass_fds=(child.fileno(),))
            with Peer(dict(launch, settings=settings), "serve") as owner:
                child.close()
                owner.call("install", path=str(provider))
                for name in users:
                    owner.call("install", path=str(work / (name + ".cti")))
                space = owner.call("blank")["space"]
                ids = {k: owner.call("create", space=space, plugin=k, values={})["id"] for k in users}
                first, second = users
                with Peer(launch, "run", "--attach") as peer:
                    # Compile both consumers before parking the first request.
                    for k in users:
                        compute(peer, k)
                    before = report["before"] = owner.call("runtime.resources", instances="all")
                    assert len(before["entries"]) == before["creates"] == before["hits"] == 1
                    assert before["entries"][0]["provider"] == "ct.mlx"
                    assert before["entries"][0]["kind"] == "allocator/1"
                    initial = before["entries"][0]["pool"]
                    assert initial["reports"] == 3 and initial["idleDelayMs"] == 5000
                    assert initial["idleBytes"] == initial["reclaimableBytes"] > 0
                    pending = worker.submit(compute, peer, first, True)
                    try:
                        assert channel.recv(1) == b"Y"
                        report["second"] = compute(owner, second)
                        assert report["second"]["before"] > 0
                        for level in ("warning", "critical", None):
                            state = report[str(level)] = owner.call("runtime.trim", **({"level": level} if level else {}))
                            assert state["active"] == state["leases"] == 1
                            assert state["trimmed"] == state["shrunk"] == 0
                    finally:
                        channel.sendall(b"R")
                    report["first"] = pending.result(timeout=15)
                idle = report["idle"] = owner.call("runtime.trim", level="warning", instances="all")
                assert idle["shrunk"] == 1 and idle["idle"] == 1 and idle["hits"] == 3
                assert idle["entries"][0]["pool"]["idleBytes"] == 0
                again = report["afterWarning"] = compute(owner, second)
                assert again["before"] == 0 < again["after"], (again, report["first"], report["second"], idle)
                resumed = report["resumed"] = owner.call("runtime.resources", instances="all")
                assert resumed["entries"][0]["pool"]["reclaimableBytes"] > 0
                # No explicit trim. A new borrower restarts the inactivity timer.
                time.sleep(3)
                assert compute(owner, second)["before"] > 0
                start = time.monotonic()
                while True:
                    quiet = owner.call("runtime.resources", instances="all")
                    if quiet["entries"][0]["pool"]["idleBytes"] == 0:
                        break
                    assert time.monotonic() - start < 12, quiet
                    time.sleep(.05)
                report["autoShrink"] = quiet
                report["quietSeconds"] = time.monotonic() - start
                assert report["quietSeconds"] >= 4.9 and quiet["creates"] == 1
                assert compute(owner, first)["before"] == 0
                gone = report["gone"] = owner.call("runtime.trim", level="critical", instances="all")
                assert gone["trimmed"] == 1 and not gone["entries"] and not gone["bytes"]
                report["rebuilt"] = compute(owner, first)
                final = report["final"] = owner.call("runtime.trim", instances="all")
                assert final["creates"] == final["destroys"] == 2 and not final["entries"]
    env.pop("MLX_BARRIER")
    env["CUTRANS_INSTANCE_BYTES"] = "0"
    with Peer(launch, "run", "--isolated") as owner:
        space = owner.call("blank")["space"]
        ids = {k: owner.call("create", space=space, plugin=k, values={})["id"] for k in users}
        for key in users:
            compute(owner, key)
        direct = report["direct"] = owner.call("runtime.resources", instances="all")
        assert direct["rejected"] >= 2 and not direct["entries"]
        assert not direct["scratch"]["bytes"] and not direct["scratch"]["unknownCount"]
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, required=True)
    parser.add_argument("--host", type=Path)
    parser.add_argument("--runtime", type=Path)
    args = parser.parse_args()
    release = args.release.resolve()
    provider, = (release / "Packages/ct.mlx").glob("*/package.json")
    if args.host:
        host = args.host.resolve()
    else:
        host, = release.glob("*.app/Contents/MacOS/cutrans-headless")
        assert sha256(host.read_bytes()).hexdigest() == json.loads((release / "frozen.json").read_bytes())["headless"]
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as scratch:
        report = exercise(host, provider.parent, release / "SDK", Path(scratch),
                          args.runtime.resolve() if args.runtime else None)
    name = ("dev-" if args.host else "") + "mlx-clients.json"
    proof = Path(os.environ["CUTRANS_PROOF_DIR"]) / name
    proof.write_text(json.dumps(report, indent=2) + "\n")
    print(proof, report["first"], report["second"], report["afterWarning"], report["rebuilt"])
