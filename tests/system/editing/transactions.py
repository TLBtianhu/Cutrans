"""Check structural transactions with a public SDK author and two MCP connections.

Run in a managed task with --release DIR, or pass --host, --sdk, --runtime
and --mcp (a service CTI) together for an in-progress development build.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "tests/system"))
import freeze
from frontends.runtime import Peer

PLUGIN = "lab.board"
FORMAT = "lab.total"
FORWARD = "lab.offset"
ENVIRONMENT = "结构事务"

# Each row can reference another board and select a key on that board.
# Return an independently verifiable number through the whole graph.
SOURCE = r"""
#include "Cutrans.h"
#include <unistd.h>
#include <stdlib.h>
#include <poll.h>
#include <fcntl.h>

CTV ct_validate(CT *c, CTV v) {
    const char *fd = getenv("BOARD_PROBE");
    if (fd && c->number(c->get(v, "amount")) == 88) {
        int once = open("probe.once", O_EXCL | O_CREAT | O_WRONLY, 0600);
        if (once >= 0) {
            close(once);
            struct pollfd p = {atoi(fd), POLLIN, 0};
            char reply;
            write(p.fd, "V", 1);
            if (poll(&p, 1, 6000) <= 0 || read(p.fd, &reply, 1) != 1)
                return c->str(c, "probe timeout");
        }
    }
    return NULL;
}
CTV ct_render(CT *c, CTV v) {
    double total = c->number(c->get(v, "amount"));
    const char *fd = getenv("BOARD_PROBE");
    if (fd && total == 89) {
        struct pollfd p = {atoi(fd), POLLIN, 0};
        char reply;
        write(p.fd, "R", 1);
        if (poll(&p, 1, 6000) <= 0 || read(p.fd, &reply, 1) != 1) return NULL;
    }
    CTV rows = c->get(v, "rows");
    for (size_t i = 0; i < c->count(rows); ++i) {
        uint64_t src = c->number(c->get(c->at(rows, i), "input"));
        if (src) total += c->number(c->get(c->read(c, src, NULL), "sum"));
    }
    CTV out = c->object(c);
    c->put(c, out, "sum", c->num(c, total));
    return out;
}
"""
OFFSET = r"""
#include "Cutrans.h"
CTV ct_render(CT *c, CTV v) {
    uint64_t src = c->number(c->get(v, "input"));
    double total = c->number(c->get(c->read(c, src, NULL), "sum"));
    CTV out = c->object(c);
    c->put(c, out, "sum", c->num(c, total + c->number(c->get(v, "amount"))));
    return out;
}
"""


def packages(sdk, tmp, *, probe_default=False):
    def obj(**fields):
        return dict(type="object", fields=fields)

    amount = dict(type="integer", min=0, max=100)
    row = obj(name=dict(type="string"), input=dict(type="ref", format=FORMAT),
              pick=dict(type="member", source="input", collection="stations"))
    selection = dict(type="member", source="/input", collection="stations", required=True)
    board = dict(abi=49, name=PLUGIN, title="测点表", projection=FORMAT,
                 formats={FORMAT: dict(present="value", collections=dict(stations=dict(title="测点")))},
                 publish=dict(stations=dict(path="/rows")),
                 schema=obj(rows=dict(type="array", identity=True, label="name", items=row), amount=amount))
    offset = dict(abi=49, name=FORWARD, title="校准", projection=FORMAT, requires=[PLUGIN],
                  publish=dict(stations=dict(source="/input")),
                  schema=obj(input=dict(type="ref", format=FORMAT, required=True),
                             pick=selection, amount=amount))
    if probe_default:
        offset["schema"]["fields"]["input"]["default"] = 5
    for spec, source in ((board, SOURCE), (offset, OFFSET)):
        folder = tmp / spec["name"]
        folder.mkdir()
        (folder / "plugin.json").write_text(json.dumps(spec))
        (folder / "plugin.c").write_text(source)
        archive = tmp / (folder.name + ".cti")
        libs = ["--lib", tmp / PLUGIN] if spec is offset else []
        subprocess.run([sys.executable, "-B", sdk / "pack.py", folder, archive, *libs],
                       check=True, cwd=tmp, stdout=subprocess.DEVNULL)
        yield archive


def patch(target, path, value):
    return dict(op="patch", id=target, patches=[dict(op="replace", path=path, value=value)])


def bind(target, path, old, new):
    return {"op": "rebind", "id": target, "path": path, "from": old, "to": new}


def row(key, source=0, pick=""):
    return {"$id": key, "name": "同名", "input": source, "pick": pick}


def make(name, plugin=PLUGIN, **values):
    return {"op": "create", "as": name, "plugin": plugin, "values": values}


def verify(c, other, probe, home):
    from client import ToolError

    c.call("env.create", environment=ENVIRONMENT)
    s = c.call("open", environment=ENVIRONMENT)["space"]
    assert other.call("open", environment=ENVIRONMENT)["space"] == s

    def state():
        return c.call("state", space=s)

    def sample():
        return other.call("observe", space=s, id=4)["value"]["sum"]

    def submit(steps, rev=None, preview=False):
        return c.call("transaction", space=s, revision=state()["revision"] if rev is None else rev,
                      steps=steps, preview=preview)

    report = dict(rejected=[])
    ledger = home / "Environments" / ENVIRONMENT / "next"

    def reject(steps, reason, rev=None, path=""):
        original = state()
        before = ledger.read_bytes()
        for preview in (True, False):
            try:
                submit(steps, rev, preview)
            except ToolError as exc:
                assert exc.payload["err"] == reason and path in exc.payload["message"], exc
            else:
                raise AssertionError((reason, steps))
            assert original == state() and before == ledger.read_bytes()
        report["rejected"].append(reason)

    for n, (amount, rows) in enumerate([
        (5, [row("a"), row("b")]), (9, [row("a"), row("b")]),
        (2, [row("L", 1, "a"), row("R", 1, "a")]),
        (0, [row("intro", 3), row("end", 3)]),
    ], 1):
        assert c.call("create", space=s, plugin=PLUGIN, values=dict(amount=amount, rows=rows))["id"] == n
    c.call("env.flush", space=s)
    initial = state()
    before = ledger.read_bytes()
    assert sample() == 24
    edge = "/rows/@intro/input"
    fork = {"op": "copy", "as": "fork", "from": 3}
    shift = make("shift", FORWARD, input=1, amount=6, pick="a")
    nested = make("next", FORWARD, input={"$ref": "shift"}, amount=1, pick="a")
    left = bind("fork", "/rows/@L/input", 1, "next")
    confirm = patch("fork", "/rows/@L/pick", "a")
    route = bind(4, edge, 3, "fork")
    steps = [shift, nested, fork, left, confirm, patch("next", "/amount", 2), route]
    reject([*steps, patch("next", "/amount", 101)], "AboveMaximum", path="/amount")
    reject([shift, shift], "DuplicateAlias")
    reject([nested], "UnknownAlias")
    reject([make("new", amount={"$ref": "new"})], "ExpectedInteger")
    reject([make("new", rows=[row("a", initial["next"])])], "MissingComposition")
    # Neither edit targets nor implicit defaults may claim a fresh number.
    fresh = make("fresh", rows=[row("a")])
    reject([fresh, patch(initial["next"], "/amount", 2)], "MissingComposition")
    reject([fresh, patch(4, edge, initial["next"])], "MissingComposition")
    reject([fresh, bind(4, edge, 3, initial["next"])], "MissingComposition")
    reject([fresh, make("implicit", FORWARD, pick="a")], "MissingComposition")
    repeated = submit([bind(4, edge, 3, 2), bind(4, edge, 2, 1)], preview=True)
    assert repeated["edits"][0]["values"]["rows"][0]["input"] == 1
    reject([make("new", rows=[row("a", {"$ref": "new"})])], "ReferenceCycle")
    reject([shift, nested, fork, left], "RebindRequired", path="/rows/@L/pick")
    reject([*steps, bind("fork", "/rows/@R/input", 1, "next")], "RebindRequired", path="/rows/@R/pick")
    reject([bind(4, "/rows/0/input", 3, 2)], "UnstablePath")
    reject([bind(4, "/amount", 1, 2)], "NotReference")
    reject([bind(4, edge, 2, 1)], "StaleReference")
    reject([shift, patch("shift", "/pick", "missing")], "DanglingMember")
    preview = submit(steps, preview=True)
    assert preview["preview"] and preview["revision"] == initial["revision"]
    assert len(preview["edits"]) == 4 and preview["ids"]["shift"] == initial["next"]
    assert state() == initial and ledger.read_bytes() == before and sample() == 24
    # Another writer occupies the first number, reorders the two occurrences,
    # and edits an unrelated field on the very target being redirected.
    busy = other.call("create", space=s, plugin=PLUGIN, values=dict(amount=1))
    assert busy["id"] == preview["ids"]["shift"]
    original = initial["comps"]["4"]["values"]["rows"]
    other.call("write", space=s, id=4, values=dict(amount=3, rows=original[::-1]))
    current = state()
    assert sample() == 27
    commit = submit(steps, initial["revision"])
    ids = commit["ids"]
    assert not commit["preview"] and commit["revision"] == current["revision"] + 1
    assert ids["shift"] == busy["id"] + 1 and sample() == 35
    post = state()
    for comp in commit["edits"]:
        assert post["comps"][str(comp["id"])] == comp
    assert post["comps"]["4"]["values"] == dict(amount=3, rows=[row("end", 3), row("intro", ids["fork"])])
    assert post["comps"]["3"] == initial["comps"]["3"]
    assert post["comps"][str(ids["fork"])]["values"]["rows"] == [row("L", ids["next"], "a"), row("R", 1, "a")]
    report.update(trial=preview["ids"], committed=ids, totals=[24, 27, 35])
    c.call("undo", space=s, revision=commit["revision"])
    undone = state()
    assert undone["comps"] == current["comps"] and undone["next"] == post["next"] and sample() == 27
    c.call("redo", space=s, revision=undone["revision"])
    assert state()["comps"] == post["comps"] and sample() == 35
    reject(steps, "StaleReference", initial["revision"])
    reject([patch(4, "/amount", 8)], "Conflict", initial["revision"])
    # A forwarded collection changes under an untouched member. Confirm
    # the whole chain one leaf at a time, never all matching names together.
    onward = [bind(ids["shift"], "/input", 1, 2), patch(ids["shift"], "/pick", "a")]
    reject(onward, "RebindRequired", path="/pick")
    onward.append(patch(ids["next"], "/pick", "a"))
    reject(onward, "RebindRequired", path="/rows/@L/pick")
    onward.append(patch(ids["fork"], "/rows/@L/pick", "a"))
    earlier = state()["revision"]
    submit(onward)
    assert sample() == 39
    reject([patch(ids["fork"], "/rows/@L/pick", "b")], "Conflict", earlier)
    reject([make("new", FORWARD, input=ids["next"], pick="a")], "Conflict", earlier)
    reject([{"op": "copy", "as": "copy", "from": ids["fork"]}], "Conflict", earlier)
    rev = state()["revision"]
    other.call("patch", space=s, id=3, patches=[dict(op="replace", path="/amount", value=5)])
    reject([fork], "StaleInput", rev)
    assert sample() == 42
    # Freeze the draft's second observation after the baseline was read.
    # The result belongs to neither the new revision nor an implicit retry.
    start = state()
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(c.call, "transaction", space=s, revision=start["revision"],
                              steps=[patch(4, "/amount", 89)], preview=True, includeBefore=True, target=4)
        assert probe.recv(1) == b"R"
        try:
            changed = other.call("rename", space=s, id=4, revision=start["revision"], title="新修订")
            assert changed["revision"] == start["revision"] + 1
        finally:
            probe.sendall(b"Y")
        try:
            pending.result(timeout=10)
        except ToolError as exc:
            assert exc.payload["err"] == "StaleRevision", exc.payload
            report["staleSample"] = exc.payload["err"]
        else:
            raise AssertionError("stale content delivered")
    assert sample() == 42 and state()["next"] == start["next"]
    # Stop inside ct_validate after number assignment, make a second client
    # commit and read back its edit, then let the original writer publish.
    start = state()
    concurrent = [make("blocked", amount=88), make("upper", rows=[row("a", {"$ref": "blocked"})]),
                  patch(4, edge, {"$ref": "upper"})]
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(submit, concurrent, start["revision"])
        assert probe.recv(1) == b"V"
        winner = other.call("create", space=s, plugin=PLUGIN, values=dict(amount=55))
        assert other.call("read", space=s, id=winner["id"])["value"]["amount"] == 55
        probe.sendall(b"Y")
        result = pending.result(timeout=10)
    assert winner["id"] == start["next"] and result["ids"]["blocked"] == winner["id"] + 1
    assert result["revision"] == start["revision"] + 2 and sample() == 106
    report.update(concurrent=dict(winner=winner["id"], ids=result["ids"]), final=sample())
    c.call("env.flush", space=s)
    return report, state()


def run(args, tmp):
    sys.path.insert(0, str(args.sdk))
    from client import Client

    home = tmp / "profile"
    env = dict(os.environ, CUTRANS_HOME=str(home), CUTRANS_RUNTIME=str(args.runtime),
               HOME=str(tmp), CFFIXED_USER_HOME=str(tmp), TMPDIR=str(tmp) + "/")
    archives = list(packages(args.sdk, tmp, probe_default=True))
    first, second = socket.socketpair()
    with first, second:
        first.settimeout(10)
        settings = dict(cwd=tmp, env=dict(env, BOARD_PROBE=str(second.fileno())), pass_fds=(second.fileno(),))
        with Peer(dict(settings=settings, exe=args.host), "serve") as owner:
            for path in [args.mcp, *archives]:
                owner.call("install", path=str(path))

            def client():
                c = Client(args.host, home=home, mode="attach")
                c.env.update(env)
                return c

            with client() as a, client() as b:
                assert any(x["name"] == "transaction" for x in a.tools())
                report, saved = verify(a, b, first, home)
    reopen = Client(args.host, home=home, mode="isolated")
    reopen.env.update(env)
    with reopen as c:
        s = c.call("open", environment=ENVIRONMENT)["space"]
        state = c.call("state", space=s)
        for key in ("revision", "next", "comps", "packages"):
            assert state[key] == saved[key], key
        assert c.call("observe", space=s, id=4)["value"]["sum"] == report["final"]
        report.update(reopened=state["revision"], host=freeze.sha(args.host))
    freeze.save(Path(os.environ["CUTRANS_PROOF_DIR"]) / "transactions.json", report)
    print("Structural transactions passed", report)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, default=freeze.release)
    for option in ("host", "sdk", "runtime", "mcp"):
        parser.add_argument("--" + option, type=lambda path: Path(path).resolve(strict=True))
    params = parser.parse_args()
    if not params.host:
        d = params.release.resolve(strict=True)
        params.host = d / freeze.app / freeze.headless
        params.runtime = d / freeze.embedded / freeze.compiler
        params.mcp = d / "Plugins/ct.mcp.cti"
        params.sdk = d / "SDK"
    elif not (params.runtime and params.sdk and params.mcp):
        parser.error("Pass --host, --sdk, --runtime and --mcp together")
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as scratch:
        run(params, Path(scratch))
