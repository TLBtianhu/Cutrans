"""Use the frozen SDK and a fresh profile. Requires a managed build task."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import pty
import select
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parent
RELEASE = Path(sys.argv[1]).resolve()
SDK = RELEASE / "SDK"
HOST = RELEASE / "Cutrans 0.49.app/Contents/MacOS/cutrans-headless"
sys.path.insert(0, str(SDK))
from client import Client

proof = {"commands": [], "checks": []}


def check(name, condition):
    assert condition, name
    proof["checks"].append(name)


@contextmanager
def child(*args):
    proc = subprocess.Popen([HOST, *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            text=True, encoding="utf-8")
    try:
        yield proc
    finally:
        try:
            proc.stdin.close()
        except BrokenPipeError:
            pass
        try:
            proc.wait(timeout=12)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            raise
        finally:
            proc.stdout.close()
    assert proc.returncode == 0, (args, proc.returncode)


def receive(proc):
    if not select.select([proc.stdout], [], [], 35)[0]:
        raise TimeoutError(proc.args)
    line = proc.stdout.readline()
    if not line:
        raise ConnectionError((proc.args, proc.poll()))
    return json.loads(line)


def host(proc, op, **args):
    print(json.dumps(dict(op=op, args=args), ensure_ascii=False), file=proc.stdin, flush=True)
    result = receive(proc)
    assert "err" not in result, str(result)[:500]
    return result


def panel(proc, text=None, *, expect_error=False):
    if text:
        print(text, file=proc.stdin, flush=True)
    result = receive(proc)
    trace = result.pop("trace")
    assert ("err" in result) == expect_error, str(result)[:1000]
    for entry in trace:
        assert entry["op"] not in ("state", "write")
        if entry["op"] == "read":
            assert entry["path"].endswith(("/level", "/name"))
        assert entry["received"] < 4096, entry
    proof["commands"].append(dict(command=text or "start", error=result.get("err"), wire=trace))
    return result


def terminal(space, number):
    """Check the interactive code path with a real terminal and no --trace."""
    master, slave = pty.openpty()
    try:
        proc = subprocess.Popen([HOST, "frontend", "glance.panel", space, "guest", "side"],
                                stdin=slave, stdout=slave, stderr=slave)
        try:
            os.write(master, f"open {number}\nget /lights/0/level\nseek 34\nquit\n".encode())
            assert proc.wait(timeout=20) == 0
            out = bytearray()
            while select.select([master], [], [], 0.2)[0]:
                out += os.read(master, 8192)
            terminal_text = out.decode("utf-8")
            check("terminal", all(x in terminal_text for x in
                  ("glance ›", "夜景", "可用路径示例", "/lights/@key/level = 25", "34.000 s")))
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
    finally:
        os.close(master)
        os.close(slave)


def totals(commands):
    items = [event for cmd in commands for event in cmd["wire"]]
    return {"requests": len(items), "sent": sum(x["sent"] for x in items),
            "received": sum(x["received"] for x in items)}


def local_reads():
    return [event for cmd in proof["commands"][-2:] for event in cmd["wire"]
            if event["op"] in ("read.meta", "read", "discover")]


def exercise(folder):
    for source in ("panel", "fixture"):
        subprocess.run([sys.executable, "-B", SDK / "pack.py", ROOT / source,
                        folder / (source + ".cti")], check=True, timeout=180)
    name = "灯光测试"
    with child("serve") as owner:
        check("empty", host(owner, "service.list")["services"] == [])
        for file in ("panel.cti", "fixture.cti"):
            host(owner, "install", path=str(folder / file))
        services = host(owner, "service.list")["services"]
        check("frontend only", services == [{"name": "glance.panel", "service": "frontend"}])
        host(owner, "env.create", environment=name)
        space = host(owner, "open", environment=name)["space"]
        lights = [
            {"$id": "key", "name": "主光", "level": 25},
            {"$id": "rim", "name": "轮廓光", "level": 70},
        ]
        args = dict(space=space, plugin="glance.book", title="夜景")
        large = "Z" * (512 * 1024)
        small = host(owner, "create", **args, values=dict(lights=lights, notes=""))
        target = host(owner, "create", **args, values=dict(lights=lights, notes=large))
        number = target["id"]
        proof["unusedNoteBytes"] = len(large)
        key = dict(space=space, observer="author", viewId="desk")
        focus = dict(space=space, id=number)
        path = "/lights/@key/level"
        frontend = ["frontend", "glance.panel", space, "author", "desk", "--trace"]

        terminal(space, number)
        with child(*frontend[:4], "test", "--trace") as probe:
            panel(probe)
            panel(probe, f'open {small["id"]}')
            probe_field = panel(probe, "get /lights/0/level")
            proof["emptyNote"] = totals(proof["commands"][-2:])
            baseline = local_reads()
        with child(*frontend) as a:
            initial = panel(a)
            check("new view isolated", initial["view"]["id"] == 0 and initial["view"]["position"] == {})
            opened = panel(a, f"open {number}")
            check("metadata only", opened["meta"]["title"] == "夜景" and "value" not in opened["meta"])
            large_field = panel(a, "get /lights/0/level")
            field = large_field["field"]
            check("stable key", field["value"] == 25 and field["stablePath"] == path)
            proof["largeNote"] = totals(proof["commands"][-2:])
            # A view generation crossing 9 -> 10 adds one byte to view.update.
            # Compare the data path separately, count all view traffic above.
            proof["localReads"] = local_reads()
            proof["viewGenerations"] = [result["view"]["generation"] for result in (probe_field, large_field)]
            check("same local traffic", proof["localReads"] == baseline)
            check("three local requests", [x["op"] for x in baseline] == ["read.meta", "discover", "read"])
            panel(a, "seek 12.5")
            check("view edits did not write", host(owner, "env.status", space=space)["revision"] == target["revision"])
            panel(a, "put 40")
            proof["firstWrite"] = totals(proof["commands"][-1:])
            proof["patch"] = proof["commands"][-1]["wire"][-1]
            check("no MCP write", host(owner, "read", **focus, path=path)["value"] == 40)
            check("array refused", panel(a, "get /lights", expect_error=True)["err"] == "Glance")
            check("empty path refused", panel(a, "get /", expect_error=True)["err"] == "Glance")
            check("no write without read", panel(a, "put 22", expect_error=True)["err"] == "Glance")
            host(owner, "install", path=str(RELEASE / "Plugins/ct.mcp.cti"))
            check("no GUI", {x["service"] for x in host(owner, "service.list")["services"]} == {"frontend", "mcp"})
            with Client(HOST, home=os.environ["CUTRANS_HOME"], mode="attach") as mcp:
                proof["mcp"] = mcp.server["serverInfo"]
                view = mcp.call("view.attach", **key)
                check("MCP shares view", view["connections"] == 2 and view["position"]["t"] == 12.5)
                check("MCP reads frontend", mcp.call("read", **focus, path=path)["value"] == 40)
                with child(*frontend) as b:
                    second = panel(b)
                    check("two clients + MCP", second["view"]["connections"] == 3 and second["field"]["value"] == 40)
                    older = panel(a, "sync")["field"]
                    mcp.call("view.update", **key, generation=view["generation"], position={"t": 18})
                    check("stale view", panel(a, "seek 9", expect_error=True)["err"] == "StaleView")
                    moved = [lights[1], dict(lights[0], level=40)]
                    mcp.call("patch", **focus, revision=older["revision"],
                             patches=[dict(op="replace", path="/lights", value=moved)])
                    panel(a, "put 45")
                    check("edit follows reordered row", mcp.call("read", **focus, path="/lights/1/level")["value"] == 45)
                    check("neighbor intact", mcp.call("read", **focus, path="/lights/0/level")["value"] == 70)
                    conflict = panel(b, "put 48", expect_error=True)
                    check("draft retained", conflict["draft"] == 48)
                    check("sync on conflict", panel(b, "sync")["field"]["value"] == 45)
                    panel(b, "retry")
                    refreshed = panel(a, "sync")["field"]
                    check("explicit retry", refreshed["value"] == 48)
                    mcp.call("patch", **focus, revision=refreshed["revision"],
                             patches=[dict(op="replace", path=path, value=52)])
                    check("MCP write visible", panel(a, "sync")["field"]["value"] == 52)
                    check("schema rejection", panel(a, "put 101", expect_error=True)["err"] == "AboveMaximum")
                    panel(b, "sync")
                    panel(b, "get /lights/@rim/name")
                    check("changed focus blocks write", panel(a, "put 13", expect_error=True)["err"] == "Glance")
                    check("wrong field blocks retry", panel(a, "sync")["field"]["value"] == "轮廓光"
                          and panel(a, "retry", expect_error=True)["err"] == "Glance")
                    panel(b, 'put "侧光"')
                    check("unicode", mcp.call("read", **focus, path="/lights/@rim/name")["value"] == "侧光")
                    panel(b, "get " + path)
                check("projection", mcp.call("observe", **focus)["value"]["level"] == 52)
                side = mcp.call("view.list", space=space, observer="guest", viewId="side")["views"][0]
                check("other observer retains own time", side["position"]["t"] == 34)
                mcp.call("view.detach", **key)
        view = host(owner, "view.list", **key)["views"][0]
        check("no remaining attachments", view["connections"] == 0)
        with child(*frontend) as c:
            final = panel(c)
            check("resume", final["view"]["position"]["t"] == 18 and final["field"]["stablePath"] == path
                  and final["field"]["value"] == 52)
            proof["resume"] = dict(t=final["view"]["position"]["t"], path=path, value=52)
        status = host(owner, "env.flush", space=space)
        check("saved", status["revision"] == status["savedRevision"])
        proof["savedRevision"] = status["savedRevision"]

    with child("serve") as owner:
        space = host(owner, "open", environment=name)["space"]
        check("reopen saved logic", host(owner, "read", space=space, id=number, path=path)["value"] == 52)
        check("view is runtime-only", host(owner, "view.list", space=space)["views"] == [])

    absent = subprocess.run([HOST, *frontend], input="", text=True, capture_output=True, timeout=20)
    check("no owner, no fallback", absent.returncode != 0)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        os.environ.update(CUTRANS_HOME=str(Path(tmp) / "home"), CUTRANS_SCRATCH_DIR=tmp, TMPDIR=tmp)
        exercise(Path(tmp))
    report = Path(os.environ["CUTRANS_PROOF_DIR"]) / "glance.json"
    print({key: value for key, value in proof.items() if key not in ("commands", "checks")})
    report.write_text(json.dumps(proof, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(report, len(proof["checks"]), "checks")
