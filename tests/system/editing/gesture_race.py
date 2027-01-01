"""Race real desktop MCP observers against delayed read-only draws and pointer releases."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services


SOURCE = r'''
#include "Cutrans.h"
extern int usleep(unsigned int);
extern long write(int, const void *, size_t);
#define MARK(s) write(2, s "\n", sizeof(s "\n") - 1)
static void wait_for_peer(void) {
    MARK("ct-gesture-begin");
    usleep(500000);
    MARK("ct-gesture-end");
}
CTV ct_draw(CT *c, CTV values, CTV view) {
    size_t w = c->number(c->get(c->request,"width"));
    size_t h = c->number(c->get(c->request,"height"));
    void *pixels;
    CTV out = c->buffer(c,4*w*h,&pixels);
    if (!out) return NULL;
    memset(pixels, (int)(c->number(c->get(values,"factor"))*255), 4*w*h);
    if (strcmp(c->editor,"test.race/pen")) wait_for_peer();
    return out;
}
CTV ct_interact(CT *c, CTV values, CTV view, CTV event, CTV gesture) {
    CTV output = c->object(c);
    if (strcmp(c->text(c->get(event,"phase")),"up")) return output;
    CTV rows = c->get(values,"rows");
    CTV found = c->byKey(rows,"a");
    if (!found) return c->fail(c,"Missing row");
    CTV next = c->clone(c,values), list = c->clone(c,rows), row = c->clone(c,found);
    double amount = c->number(c->get(values,"factor"))*c->number(c->get(event,"pressure"));
    wait_for_peer();
    c->put(c,row,"level",c->num(c,amount));
    c->setByKey(c,list,"a",row);
    c->put(c,next,"rows",list);
    c->put(c,output,"values",next);
    return output;
}
'''


def packages(work, sdk, env):
    rows = Path(__file__).resolve().parents[1] / "fixtures/demo.rows"
    source = work / "test.race"
    source.mkdir()
    ed = {"target": "demo.rows", "title": "延迟测试", "as": "image",
          "schema": {"type": "object", "fields": {"guide": {"type": "boolean"}}}}
    pen = dict(ed, pointer=True)
    manifest = dict(name=source.name, abi=46, title="延迟测试", requires=["demo.rows"],
                    editors=dict(readonly=ed, pen=pen, delayed=pen))
    (source / "plugin.json").write_text(json.dumps(manifest))
    (source / "plugin.c").write_text(SOURCE)
    for folder in (rows, source):
        packet = work / (folder.name + ".cti")
        libs = ["--lib", rows] if folder == source else []
        subprocess.run([sys.executable, "-B", sdk / "pack.py", folder, packet, *libs],
                       env=env, cwd=work, check=True, stdout=subprocess.DEVNULL)
        yield packet


def run(work, desktop, host, sdk, runtime):
    sys.path.insert(0, str(sdk))
    from client import Client, ToolError
    home = work / "home"
    env = dict(os.environ, CUTRANS_RUNTIME=str(runtime), CUTRANS_HOME=str(home),
               HOME=str(work), TMPDIR=str(work) + "/")

    prepare_services(host, home, env=env)
    def client(mode="attach"):
        c = Client(host, home=home, mode=mode)
        c.env.update(env)
        return c

    with client("isolated") as c:
        for packet in packages(work, sdk, env):
            c.call("install", path=str(packet))
        c.call("env.create", environment="计量台")
        s = c.call("open", environment="计量台")["space"]
        first, second = [c.call("create", space=s, plugin="demo.rows")["id"] for _ in range(2)]

    log = work / "events.txt"
    snapshot = work / "stage.png"
    records = []
    with log.open("wb") as stderr:
        app = subprocess.Popen([desktop, "--studio", "--silent", "--nanoui-wait=7",
                                f"--nanoui-snapshot={snapshot}"], env=env, cwd=work,
                               stderr=stderr, stdout=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 15
        while subprocess.run([host, "mcp", "--attach"], input=b'{"id":1,"jsonrpc":"2.0","method":"ping"}\n',
                             capture_output=True, env=env, timeout=4).returncode:
            assert app.poll() is None and time.monotonic() < deadline, log.read_text()
            time.sleep(.04)
        with client() as pen, client() as peer, ThreadPoolExecutor(max_workers=1) as pool:
            space = pen.call("open", environment="计量台")["space"]
            slot = dict(space=space, observer="same", viewId="same")
            target = dict(slot, id=first)
            request = dict(width=32, height=16, t=1.25)

            def edit(i, path, value):
                after = peer.call("patch", **slot, id=i,
                                  patches=[dict(op="replace", path=path, value=value)])
                actual = peer.call("read", **slot, id=i, path=path)
                assert actual["value"] == value and actual["revision"] == after["revision"]
                return after

            def race(label, slow, quick, errors=()):
                worker = pool.submit(slow)
                expected = len(records) + 1
                until = time.monotonic() + 5
                while log.read_bytes().count(b"ct-gesture-begin") != expected:
                    if worker.done():
                        raise AssertionError(worker.result())
                    assert time.monotonic() < until, log.read_text()
                    time.sleep(.003)
                stamp = time.monotonic()
                other = quick()
                elapsed = (time.monotonic() - stamp) * 1000
                assert log.read_bytes().count(b"ct-gesture-end") == expected - 1, (label, elapsed)
                try:
                    result = worker.result(timeout=5)
                except ToolError as e:
                    assert e.payload["err"] in errors, e.payload
                    result = e.payload
                else:
                    assert not errors, (label, errors)
                assert log.read_bytes().count(b"ct-gesture-end") == expected
                records.append(dict(case=label, peer_ms=elapsed, peer=other,
                                    result=result.get("err", "ok"), revision=result.get("revision")))
                return result

            def slow_draw():
                return pen.call("observe", **target, request=request, editor="test.race/readonly")

            def stroke(pressure=.5):
                image = pen.call("observe", **target, request=request, editor="test.race/pen")
                point = dict(slot, observation=image["observation"], x=8, y=3)
                pen.call("pointer", **point, phase="down")
                preview = pen.call("observe", **target, request=dict(request, width=16), editor="test.race/pen")
                assert preview["preview"] and preview["observation"] == image["observation"]
                return lambda: pen.call("pointer", **point, phase="up", pressure=pressure)

            race("readonly target changed", slow_draw, lambda: edit(first, "/factor", .8), ("StaleInput",))
            still_current = race("readonly unaffected", slow_draw, lambda: edit(second, "/factor", .6))
            assert still_current["image"] and not still_current["pointer"]
            same = race("readonly unrelated field on same target", slow_draw,
                        lambda: edit(first, "/rows/@b/level", .65))
            assert same["image"] == still_current["image"] and not same["pointer"]
            def advance():
                for step in range(66):
                    result = edit(second, "/factor", .6 if step % 2 else .75)
                return result
            late = race("first frame arrives after history eviction",
                        lambda: pen.call("observe", **target, request=request, editor="test.race/delayed"),
                        advance)
            assert records[-1]["peer"]["revision"] - late["revision"] == 66
            point = dict(slot, observation=late["observation"], revision=late["revision"])
            pen.call("pointer", **point, phase="down", x=1, y=3)
            assert pen.call("pointer", **point, phase="cancel")["cancelled"]
            release = stroke()
            # Keep the gesture baseline at the oldest position still reachable
            # at dispatch. Both the private and the live commit will evict it.
            initial = peer.call("read", **target)["revision"]
            for step in range(64):
                edit(second, "/factor", .6 if step % 2 else .75)
            assert peer.call("read", **target)["revision"] == initial + 64
            race("up keeps peer edit across history eviction", release, lambda: edit(first, "/rows/@b/level", .7))
            values = peer.call("read", **target)["value"]
            assert [row["level"] for row in values["rows"]] == [.4, .7], values
            race("up dependency changed", stroke(.75), lambda: edit(first, "/factor", .2), ("StaleInput",))
            assert not pen.call("observe", **target, preview=True)["preview"]
            assert peer.call("read", **target, path="/rows/@a/level")["value"] == .4
            race("up field conflict", stroke(), lambda: edit(first, "/rows/@a/level", .3), ("Conflict",))
            assert not pen.call("observe", **target, preview=True)["preview"]
            assert peer.call("read", **target, path="/rows/@a/level")["value"] == .3
            values["rows"][0]["level"] = .3
            # The pen targets a by key. Reversing the table while it is
            # computing must not retarget the edit to the new first row.
            race("up follows object across reorder", stroke(),
                 lambda: edit(first, "/rows", values["rows"][::-1]))
            values["rows"].reverse()
            values["rows"][1]["level"] = .1
            assert peer.call("read", **target, path="/rows")["value"] == values["rows"]
            race("space closed", slow_draw, lambda: peer.call("close", space=space),
                 ("StaleInput", "MissingSpace"))
            space = pen.call("open", environment="计量台")["space"]
            reopened = peer.call("read", space=space, id=first)["value"]
            assert reopened == dict(values, factor=.2), reopened
        assert app.wait(timeout=15) == 0 and snapshot.is_file(), log.read_text()
        return dict(records=records, reopened=reopened)
    finally:
        if app.poll() is None:
            app.kill()
            app.wait()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("desktop", "host", "sdk", "runtime"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        result = run(Path(tmp), **{k: v.resolve() for k, v in vars(args).items()})
        result.update({key: hashlib.sha256(path.read_bytes()).hexdigest()
                       for key, path in vars(args).items() if key != "sdk"})
        report = json.dumps(result, ensure_ascii=False, indent=2)
        (Path(os.environ["CUTRANS_PROOF_DIR"]) / "gesture-race.json").write_text(report + "\n")
        print(report)
