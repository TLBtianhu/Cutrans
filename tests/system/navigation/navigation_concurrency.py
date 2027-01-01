"""Exercise detached navigation on the real desktop, with two attached clients.

The worker writes a start marker before stalling in ct_locate. While it is
stalled we change a row through another connection, then read the change back.
The callback cannot see the other composition's private logic.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services

PACKAGE = "test.navigator"
SOURCE = r'''
#include "Cutrans.h"
extern int usleep(unsigned int);
extern long write(int, const void *, size_t);

CTV ct_render(CT *c, CTV values) {
    CTV value = c->object(c);
    c->put(c,value,"offset",c->get(values,"offset"));
    return value;
}
CTV ct_locate(CT *c, CTV values) {
    CTV positions=c->array(c), point=c->object(c), hit=ct_location_hit(c,point);
    const char *path=c->text(c->get(c->request,"path"));
    double offset=c->number(c->get(c->get(c->request,"position"),"t"));
    if (strcmp(path,"/fixed")) {
        offset=c->number(c->get(values,"offset"));
        if (offset!=0) {
            offset*=c->number(c->get(values,"scale"));
        }
        CTV rows=c->get(values,"entries");
        if (!strcmp(path,"/keyed")) {
            CTV found=c->byKey(rows,"extra");
            if (found) offset+=c->number(c->get(found,"level"));
        } else if (!strcmp(path,"/size")) {
            offset+=c->count(rows);
        } else {
            CTV first=c->at(rows,0);
            if (first) c->put(c,hit,"label",c->get(first,"$id"));
        }
    }
    write(2,"locate started\n",15);
    int intervals=c->number(c->get(c->get(c->request,"position"),"t"))==0 ? 4 : 1;
    while (intervals--) if (usleep(450000)) return c->fail(c,"interrupted");
    c->put(c,point,"t",c->num(c,offset));
    c->put(c,hit,"member",ct_location_member(c,"rows",c->str(c,"item")));
    c->append(c,positions,hit);
    write(2,"locate finished\n",16);
    return positions;
}
'''


def install(sdk, client, work):
    folder = work / PACKAGE
    folder.mkdir()
    fmt = "test.steps"
    row = dict(type="object", fields=dict(level=dict(type="number")))
    manifest = dict(name=PACKAGE, title="Slow navigation", abi=46,
                    projection=fmt, publish=dict(rows=dict(path="/entries")),
                    formats={fmt: dict(present="value", request=dict(type="object", fields=dict(t=dict(type="number"))), collections=dict(rows=dict(title="Rows")))},
                    schema=dict(type="object", fields=dict(
                        source=dict(type="ref", format=fmt, locate="custom"),
                        fixed=dict(type="ref", format=fmt, locate="custom"),
                        keyed=dict(type="ref", format=fmt, locate="custom"),
                        size=dict(type="ref", format=fmt, locate="custom"),
                        offset=dict(type="number"),
                        scale=dict(type="number", default=1),
                        entries=dict(type="array", identity=True, items=row))))
    (folder / "plugin.json").write_text(json.dumps(manifest))
    (folder / "plugin.c").write_text(SOURCE)
    archive = work / (PACKAGE + ".cti")
    subprocess.run([sys.executable, "-B", sdk/"pack.py", folder, archive], check=True, cwd=work)
    client.call("install", path=str(archive))


def exercise(work, desktop, host, runtime, sdk):
    sys.path.insert(0, str(sdk))
    from client import Client, ToolError

    name = "定位隔离"
    gui = "桌面定位"
    env = dict(os.environ, CUTRANS_HOME=str(work/"profile"), CUTRANS_RUNTIME=str(runtime),
               HOME=str(work), TMPDIR=str(work)+"/", CFFIXED_USER_HOME=str(work))

    prepare_services(host, env['CUTRANS_HOME'], env=env)
    def client(mode="attach"):
        item = Client(host, mode=mode)
        item.env = env
        return item

    entries = [{"$id":"item","level":0},{"$id":"second","level":2}]
    with client("isolated") as c:
        install(sdk, c, work)
        c.call("env.create",environment=name)
        space = c.call("open",environment=name)["space"]
        child = c.call("create",space=space,plugin=PACKAGE,values=dict(entries=entries))["id"]
        other = c.call("create",space=space,plugin=PACKAGE,values=dict(entries=entries))["id"]
        parent = c.call("create",space=space,plugin=PACKAGE,values=dict(
            source=child, fixed=child, keyed=child, size=child, offset=1, entries=entries))["id"]
        c.call("env.flush",space=space)
        c.call("env.create",environment=gui)
        space = c.call("open",environment=gui)["space"]
        leaf = c.call("create",space=space,plugin=PACKAGE,values=dict(entries=entries))["id"]
        caller = c.call("create",space=space,plugin=PACKAGE,
                        values=dict(entries=entries,source=leaf,offset=1))["id"]
        third = c.call("create",space=space,plugin=PACKAGE,values=dict(entries=entries,offset=1))["id"]
        c.call("env.flush",space=space)

    report = {}

    def stage(label, script, *, target=caller, depth=0, changes=0, windows=1, count=1):
        pending = work / (label+".json")
        start = f"id:tab/inspector;id:source/source;targets:{pending}"
        cmd = [desktop,"--studio","--silent","--environment",gui,"--id",str(caller),
               f"--nanoui-snapshot={work}/{label}.png",f"--nanoui-script={start}{script}"]
        with subprocess.Popen(cmd,env=env,cwd=work,stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE,bufsize=0) as proc:
            markers = []
            diagnostics = []
            try:
                while select.select([proc.stderr], [], [], 10)[0]:
                    line = proc.stderr.readline()
                    if not line:
                        break
                    if line.startswith(b"locate "):
                        markers.append(line.strip().decode())
                        if line == b"locate started\n":
                            started = time.time_ns()
                        if changes and line == b"locate finished\n":
                            # New target selected and changed on the main thread
                            # before the now unwanted navigation has returned.
                            edited = (work/"edited.json").stat().st_mtime_ns
                            finished = time.time_ns()
                            assert started < edited < finished, (started,edited,finished)
                            report["switchTiming"] = dict(
                                editedMs=(edited-started)/1e6,slowMs=(finished-started)/1e6)
                    else:
                        diagnostics.append(line.decode())
                assert proc.wait(timeout=10) == 0, diagnostics[-6:]
                state = json.load(proc.stdout)
            finally:
                if proc.poll() is None:
                    proc.kill()
        assert markers == ["locate started","locate finished"]*count, (label, markers)
        assert "navigation/cancel" in {r["id"] for r in json.loads(pending.read_text())}
        assert (state["id"],state["depth"],state["windows"],state["revision"]) == (
            target,depth,windows,3+changes), (label,state)
        assert not state["message"], (label,state)
        if label == "roundtrip":
            assert state["time"] == 1, state
        report[label] = state

    stage("roundtrip",";live:2.2;id:stage/syncBack;live:0.8",count=2)
    stage("cancel",";id:navigation/cancel;live:2")
    stage("close","")
    stage("switch", f";id:studio/newWindow;id:composition/{third};id:tab/inspector;"
          f"id:field/offset;type:5;key:enter;targets:{work}/edited.json;live:2",
          target=third,windows=2,changes=1)
    with client("isolated") as c:
        space = c.call("open",environment=gui)["space"]
        assert c.call("read",space=space,id=third,path="/offset")["value"] == 5
        assert c.call("read",space=space,id=caller,path="/offset")["value"] == 1

    app = subprocess.Popen([desktop, "--studio", "--silent", "--environment", name,
                            "--id", str(parent), "--nanoui-wait=11",
                            f"--nanoui-snapshot={work}/navigation.png"], env=env, cwd=work,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
    try:
        deadline = time.monotonic() + 15
        while True:
            proxy = subprocess.run([host,"mcp","--attach"], input=b'{"jsonrpc":"2.0","id":1,"method":"ping"}\n',
                                   env=env, capture_output=True, timeout=5)
            if proxy.returncode == 0:
                break
            assert app.poll() is None and time.monotonic() < deadline, proxy.stderr
            time.sleep(.05)

        with client() as a, client() as b, ThreadPoolExecutor(1) as pool:
            space = a.call("open", environment=name)["space"]
            assert b.call("open", environment=name)["space"] == space
            slot = dict(space=space, observer="author",viewId="detail")

            def marker(what):
                while select.select([app.stderr], [], [], 3)[0]:
                    line = app.stderr.readline()
                    if not line:
                        break
                    if line.strip() == what:
                        return time.monotonic()
                raise AssertionError(f"missing marker {what}")

            def race(case, operation, item, path, value, stale=False, ref="/source"):
                future = pool.submit(a.call, operation, id=parent, path=ref, request=dict(position=dict(t=1)), **slot)
                start = marker(b"locate started")
                patch = b.call("patch", space=space, id=item, patches=[dict(op="replace", path=path, value=value)])
                after = b.call("read", space=space, id=item, path=path)
                assert after["value"] == value and after["revision"] == patch["revision"], after
                elapsed = time.monotonic()-start
                # The plugin is still inside its delay when the result arrives.
                assert elapsed < .45 and not future.done(), (case, elapsed)
                end = marker(b"locate finished")
                assert b.call("nav.state", **slot)["depth"] == 0
                try:
                    result = future.result(timeout=2)
                except ToolError as exc:
                    assert stale and exc.payload["err"] == "StaleInput", exc
                    assert a.call("nav.state",**slot)["depth"] == 0
                else:
                    assert not stale, result
                    assert result["selectionPath"] == "/entries/@item" and result["id"] == child
                    assert a.call("nav.state", **slot)["depth"] == 1
                    assert a.call("nav.back", **slot)["id"] == parent
                report[case] = dict(editReadMs=elapsed*1000, slowMs=(end-start)*1000, stale=stale)

            race("changeValue", "nav.enter", child, "/entries/@item/level", 1)
            race("reorder", "nav.enter", child, "/entries", entries[::-1])
            race("callerUnrelated", "nav.enter", parent, "/entries/@item/level", 2)
            race("callerBranch", "nav.enter", parent, "/scale", 2, stale=True)
            race("callerPosition", "nav.enter", parent, "/entries", entries[::-1], stale=True)
            extended = [*entries, {"$id": "extra", "level": 4}]
            race("countIgnoresOrder", "nav.enter", parent, "/entries", entries, ref="/size")
            race("countChanges", "nav.enter", parent, "/entries", extended, stale=True, ref="/size")
            race("keyIgnoresOrder", "nav.enter", parent, "/entries", extended[::-1], ref="/keyed")
            race("keyUnrelatedField", "nav.enter", parent, "/entries/@item/level", 3, ref="/keyed")
            race("keyRemoved", "nav.enter", parent, "/entries", entries, stale=True, ref="/keyed")
            race("keyMissing", "nav.enter", parent, "/entries", entries[::-1], ref="/keyed")
            race("keyAppears", "nav.enter", parent, "/entries", extended, stale=True, ref="/keyed")
            race("changeMapping", "locate", parent, "/offset", 2, stale=True)
            race("callerFixed", "nav.enter", parent, "/offset", 0, ref="/fixed")
            race("unusedDynamic", "nav.enter", parent, "/scale", 3)
            race("fixedRetarget", "nav.enter", parent, "/fixed", other, stale=True, ref="/fixed")
            race("removeMember", "nav.enter", child, "/entries", entries[1:], stale=True)
        assert app.wait(timeout=20) == 0, app.stderr.read()
        window = json.load(app.stdout)
        assert window["id"] == parent and window["revision"] == 20 and not window["message"], window
        report["window"] = window
        report["desktopHash"] = hashlib.sha256(desktop.read_bytes()).hexdigest()
        report["hostHash"] = hashlib.sha256(host.read_bytes()).hexdigest()
        report["runtimeHash"] = hashlib.sha256(runtime.read_bytes()).hexdigest()
        (Path(os.environ["CUTRANS_PROOF_DIR"])/"navigation-concurrency.json").write_text(
            json.dumps(report, indent=2, ensure_ascii=False)+"\n")
        print("PASS GUI", report["switchTiming"])
        print("PASS MCP", {name: r for name,r in report.items() if "editReadMs" in r})
    finally:
        if app.poll() is None:
            app.kill()
            app.wait()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for name in ("desktop", "host", "runtime", "sdk"):
        parser.add_argument("--" + name,type=lambda p: Path(p).resolve(),required=True)
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as folder:
        exercise(Path(folder), **vars(parser.parse_args()))
