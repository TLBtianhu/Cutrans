"""Exercise run bootstrap, two independently compiled LLVM adapters and hidden GUI attach.

python3 -B tools/dev_task.py run NAME -- python3 -B tests/system/frontends/mcp.py \
    --host /path/to/cutrans-headless --desktop /path/to/cutrans --runtime /path/to/libcutrans-llvm.dylib
"""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import tempfile
import time


ROOT = Path(__file__).resolve().parents[3]
PLUGIN = ROOT / "plugins/src/ct.mcp"
SCRATCH = Path(os.environ["CUTRANS_SCRATCH_DIR"])
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"])

# A second service implements its own methods. Neither the host nor the
# bundled adapter has handlers for these method names.
OTHER = r"""
#include "Cutrans.h"
CTV ct_service(CT *c, CTV input) {
    CTV packet=c->get(input,"packet");
    const char *method=c->text(c->get(packet,"method"));
    CTV route=c->object(c);
    if (method && !strcmp(method,"my.list")) {
        c->put(c,route,"catalog",c->boolean(c,1));
    } else if (method && !strcmp(method,"my.spaces")) {
        c->put(c,route,"op",c->str(c,"env.list"));
        c->put(c,route,"args",c->object(c));
    } else {
        CTV reply=c->object(c);
        c->put(c,reply,"jsonrpc",c->str(c,"2.0"));
        c->put(c,reply,"id",c->get(packet,"id"));
        c->put(c,reply,"result",c->str(c,"standalone"));
        c->put(c,route,"reply",reply);
    }
    return route;
}
"""


def require(condition, info):
    if not condition:
        raise ValueError(str(info)[:1200])


def line(obj):
    return (obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False)) + "\n"


def request(i, method, **params):
    return dict(id=i, jsonrpc="2.0", method=method, params=params)


def command(op, **args):
    return dict(op=op, args=args)


def benchmark(config, work, env):
    # Keep an isolated empty environment list for both binaries. The only
    # difference in the new user directory is the installed adapter.
    old = dict(env, CUTRANS_HOME=str(work / "control"))
    old.pop("CUTRANS_RUNTIME", None)
    plans = [("candidate", config.host, env)]
    if config.baseline:
        plans = ([("control", config.baseline, old), *plans] +
                 [*plans, ("control", config.baseline, old)]) * 2
    score = {}
    for label, exe, profile in plans:
        for kind, packet in (("ping", request(1, "ping")), ("env.list", request(1, "tools/call", name="env.list"))):
            row = score.setdefault(label, {}).setdefault(kind, [])
            proc = subprocess.Popen([exe, "mcp", "--isolated"], cwd=work, env=profile, stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE, text=True)
            try:
                for i in range(215):
                    start = time.perf_counter_ns()
                    proc.stdin.write(line(dict(packet, id=i)))
                    proc.stdin.flush()
                    reply = json.loads(proc.stdout.readline())
                    require(reply["id"] == i and "result" in reply and not reply["result"].get("isError"), reply)
                    if i >= 15:
                        row.append((time.perf_counter_ns() - start) / 1e6)
            finally:
                proc.stdin.close()
                proc.stdout.close()
                require(proc.wait(timeout=10) == 0, "timing process did not exit")
    return {label: {kind: dict(rounds=len(samples), p50=statistics.median(samples),
                               p95=sorted(samples)[len(samples)*95//100-1])
                    for kind, samples in data.items()}
            for label, data in score.items()}


def check(config, work):
    source = work / "author"
    source.mkdir()
    sdk = source / "SDK"
    shutil.copytree(config.sdk, sdk)
    default = source / "ct.mcp"
    shutil.copytree(PLUGIN, default)
    other = source / "zz.other"
    other.mkdir()
    (other / "plugin.json").write_text(json.dumps(dict(abi=46, name="zz.other", title="Independent", services=["mcp"])))
    (other / "plugin.c").write_text(OTHER)
    spec = importlib.util.spec_from_file_location("spec37", sdk / "protocol.py")
    protocol = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(protocol)
    tools = protocol.tools()
    home = work / "empty"
    host = config.host
    env = dict(os.environ, CUTRANS_HOME=str(home), HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work)+"/")
    if config.runtime:
        env["CUTRANS_RUNTIME"] = str(config.runtime)
    env.pop("CUTRANS_PROVIDERS", None)

    def pack(directory):
        archive = source / (directory.name + ".cti")
        subprocess.run([sys.executable, "-B", sdk/"pack.py", directory, archive], cwd=source,
                       check=True, env=env, timeout=90)
        return str(archive)

    base, alt = pack(default), pack(other)
    report = {"host": hashlib.sha256(host.read_bytes()).hexdigest(), "cti": hashlib.sha256(Path(base).read_bytes()).hexdigest()}

    def send(items, mode="mcp", target=None, attach=False):
        cmd = [host, mode, "--attach" if attach else "--isolated"]
        data = "".join(map(line, items))
        result = subprocess.run(cmd, cwd=work, env=dict(env, CUTRANS_PROVIDERS=json.dumps({"mcp": target})) if target else env,
                                input=data, capture_output=True, text=True, timeout=35)
        require(result.returncode == 0, result.stderr)
        return [json.loads(s) for s in result.stdout.splitlines()]

    def run(*items):
        answers = send(items, "run")
        require(len(answers) == len(items) and all("err" not in r for r in answers), answers)
        return answers

    ping = request(1, "ping")
    def missing(target=None):
        answer = send([ping], target=target)[0]
        require(answer["error"]["code"] == -32000 and answer["id"] == 1, answer)
        return answer

    report["missing"] = missing()
    empty, _, loaded = run(command("service.list"), command("install", path=base), command("service.list", service="mcp"))
    require(empty["services"] == [] and loaded["services"] == [{"service": "mcp", "name": "ct.mcp"}], loaded)
    report["warm_roundtrip_ms"] = benchmark(config, work, env)
    if config.baseline:
        report["baseline_sha256"] = hashlib.sha256(config.baseline.read_bytes()).hexdigest()
    inputs = [request(1, "initialize", protocolVersion="2025-03-26"),
              dict(jsonrpc="2.0", method="notifications/initialized"), request("p", "ping"),
              request(2, "tools/list"), request(3, "initialize", protocolVersion="unsupported"),
              request(4, "tools/call", name="env.create", arguments=dict(environment="demo")),
              request(5, "tools/call", name="env.create", arguments=dict(environment="demo"))]
    results = send(inputs)
    require([p["id"] for p in results] == [1, "p", 2, 3, 4, 5] and all(p["jsonrpc"] == "2.0" for p in results), results)
    init, pong, listing, fallback, created, duplicate = [r["result"] for r in results]
    require(init["protocolVersion"] == "2025-03-26" and init["serverInfo"]["version"] == "0.46.0", init)
    require(fallback["protocolVersion"] == "2025-11-25" and pong == {} and listing["tools"] == tools, "tool catalog / negotiation")
    require(not created["isError"] and duplicate["isError"] and json.loads(duplicate["content"][0]["text"])["err"], [created,duplicate])
    report["tools"] = len(tools)
    problems = ["{", [], request(False, "ping"), request(1, "notifications/initialized"),
                request(2, "unknown"), request(3, "tools/call", name="unknown"),
                request(4, "tools/call", name="read", arguments=[]), request(1.5,"ping"), dict(ping,params=[]),
                dict(ping, jsonrpc="1.1"), dict(ping,id=None), request("u", "tools/call", name=True)]
    errors = send([*problems, ping])
    require(errors[-1]["result"] == {}, errors[-1])
    report["faults"] = [r["error"]["code"] for r in errors[:-1]]
    require(report["faults"] == [-32700,-32600,-32600,-32600,-32601,-32602,-32602,-32600,-32602,-32600,-32600,-32602], errors)
    require([r["id"] for r in errors] == [None,None,None,1,2,3,4,None,1,1,None,"u",1], errors)
    large, ok = send(["x" * ((32 << 20)+1), ping])
    require(large["error"]["code"] == -32700 and ok["result"] == {}, (large, ok))
    report["oversize_drained"] = True

    run(command("install", path=alt))
    missing(target="unknown.provider")
    alt_results = send([ping, request("a", "my.list"), request(10, "my.spaces")], target="zz.other")
    require(alt_results[0]["result"] == "standalone" and alt_results[1]["result"]["tools"] == tools, alt_results)
    require(not alt_results[2]["result"]["isError"], alt_results[2])
    toggled, switched = send([request(8, "tools/call", name="plugin.set",
                                      arguments=dict(plugin="ct.mcp", enabled=False)), ping])
    require(not toggled["result"]["isError"] and switched["result"] == "standalone",
            "adapter selection was cached across disablement on the same connection")
    missing(target="ct.mcp")
    run(command("plugin.set", plugin="ct.mcp", enabled=True), command("uninstall", plugin="zz.other"))
    require(send([ping])[0]["result"] == {}, "adapter replacement did not restore ping")
    report["replaced"] = True
    report["same_connection_switch"] = True

    if config.desktop:
        shot = work / "home.png"
        proc = subprocess.Popen([config.desktop, "--silent", "--nanoui-wait=4", "--nanoui-snapshot="+str(shot)],
                                cwd=work, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            start = time.monotonic()
            while True:
                probe = subprocess.run([host,"mcp","--attach"], cwd=work, env=env, input=line(ping), text=True,
                                       capture_output=True, timeout=6)
                if probe.returncode == 0:
                    require(json.loads(probe.stdout)["result"] == {}, probe.stdout)
                    break
                require(proc.poll() is None and time.monotonic() < start + 10, "no desktop socket " + probe.stderr)
                time.sleep(.04)
            attached = send([request("a", "tools/list"), request(3, "tools/call",name="open",arguments=dict(environment="demo"))],
                            target="does.not.exist", attach=True)
            require(attached[0]["result"]["tools"] == tools and not attached[1]["result"]["isError"], "attached tools/open")
            shared = json.loads(attached[1]["result"]["content"][0]["text"])["space"]
            raw, = send([command("env.list")], mode="run", attach=True)
            require(dict(space=shared, environment="demo") in raw["spaces"], raw)
            report["raw_attachment"] = True
            out, err = proc.communicate(timeout=15)
            require(proc.returncode == 0 and shot.stat().st_size > 1000, (out,err))
            report["attached"] = True
            report["desktop"] = hashlib.sha256(config.desktop.read_bytes()).hexdigest()
            report["attached_space"] = shared
            shutil.copyfile(shot, PROOF / "mcp37-home.png")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()
    run(command("uninstall", plugin="ct.mcp"))
    missing()
    report["uninstalled"] = True
    return report


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--sdk", type=Path, default=ROOT/"sdk")
    p.add_argument("--host", type=Path, required=True)
    p.add_argument("--desktop", type=Path)
    p.add_argument("--runtime", type=Path)
    p.add_argument("--baseline", type=Path, help="Signed built-in MCP executable for an interleaved warm comparison")
    config = p.parse_args()
    for name in ("sdk", "host", "desktop", "runtime", "baseline"):
        if getattr(config,name):
            setattr(config,name,getattr(config,name).resolve(strict=True))
    with tempfile.TemporaryDirectory(dir=SCRATCH) as directory:
        data = check(config, Path(directory))
    (PROOF/"mcp37.json").write_text(json.dumps(data, ensure_ascii=False, indent=2))
    print(data)
