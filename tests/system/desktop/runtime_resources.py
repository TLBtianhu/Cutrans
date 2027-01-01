"""Check instance reuse and retirement through three MCP peers and the task panel."""
import argparse
from base64 import b64decode
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tests/system"))
sys.path.insert(0, str(ROOT / "tools"))
import disk
from freeze import app, binary, headless, release, save, sha
from frontends.runtime import Peer
from service_fixture import prepare_services


# The event file belongs to this test. The destructor can be held at an
# explicit barrier so that a second peer must finish before it returns.
SOURCE = r"""
#include "Cutrans.h"
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>
static void mark(int event) {
    FILE *f = fopen(getenv("CT_TEST_EVENTS"), "a");
    if (f) { fputc(event, f); fclose(f); }
}
static void wait_at(const char *variable) {
    const char *path = getenv(variable);
    for (int n = 0; n < 5000 && !access(path, F_OK); n++) usleep(1000);
}

typedef struct {
    CTMemory *owner;
    uint32_t *known;
    void *estimate, *opaque;
    void *charges[3];
    unsigned char factor, busy;
} Table;

// Recreate a disposable lookup table on demand. A concurrent shared reader
// or a failed expansion can always use the same arithmetic directly.
static int populate(Table *p) {
    if (p->known) return 1;
    CTMemory *m = p->owner;
    p->known = malloc(384);
    if (!p->known) return 0;
    p->charges[0] = m->external(m->context, 384, CT_EXTERNAL_KNOWN);
    if (!p->charges[0]) {
        free(p->known);
        p->known = NULL;
        return 0;
    }
    for (int i = 0; i < 96; i++) p->known[i] = i * p->factor;
    // This pool observes two buffers that already have accounting tickets.
    // Neither the overlapping observation nor a malformed update can charge.
    m->reportPool(m, 640, 384, 384, 0);
    m->reportPool(m, 4, 0, 1, 0);
    return 1;
}
static double lookup(Table *p, double input, unsigned char factor) {
    double result = input * factor;
    if (__atomic_test_and_set(&p->busy, __ATOMIC_ACQUIRE)) return result;
    if (input >= 0 && input < 96 && input == (int)input && populate(p))
        result = p->known[(int)input];
    __atomic_clear(&p->busy, __ATOMIC_RELEASE);
    return result;
}
static void shrink(void *object, CTMemory *m) {
    Table *p = object;
    if (!p->known) return;
    wait_at("CT_TEST_SHRINK");
    free(p->known);
    p->known = NULL;
    m->free(m->context, p->charges[0]);
    p->charges[0] = NULL;
    m->reportPool(m, 640, 0, 0, 0);
}
static void release(Table *p, CTMemory *m) {
    free(p->known);
    free(p->estimate);
    free(p->opaque);
    for (int i = 0; i < 3; i++) if (p->charges[i]) m->free(m->context, p->charges[i]);
    m->free(m->context, p);
}
static void *build(void *arg, CTMemory *m) {
    Table *p = m->alloc(m->context, 1024, 16);
    if (!p) return NULL;
    *p = (Table){ .owner=m, .estimate=malloc(640),
                  .opaque=malloc(37), .factor=3 };
    p->charges[1] = m->external(m->context, 640, CT_EXTERNAL_ESTIMATE);
    p->charges[2] = m->external(m->context, 0, CT_EXTERNAL_UNKNOWN);
    if (!populate(p) || !p->estimate || !p->opaque || !p->charges[1] || !p->charges[2]) {
        release(p, m);
        return NULL;
    }
    mark('+');
    wait_at("CT_TEST_CREATE");
    return p;
}
static void drop(void *object, CTMemory *m) {
    mark('>');
    wait_at("CT_TEST_WAIT");
    release(object, m);
    mark('-');
}
CTV ct_render(CT *c, CTV values) {
    int extra = c->number(c->get(c->request, "extra"));
    for (int i = 0; i < extra; i++) {
        void *item = NULL;
        void *held = c->acquireInstance(c, NULL, "extra/1", &i, sizeof(i),
                                        CT_SHARED, 8192, NULL, build, drop, shrink, &item, NULL);
        if (!held) return c->fail(c, "extra table failed");
        c->releaseInstance(c, held);
    }
    void *p = NULL;
    uint32_t status = CT_INSTANCE_UNAVAILABLE;
    void *lease = c->acquireInstance(c, NULL, "lookup/1", "private-key", 11,
                                    CT_SHARED, 8192, NULL, build, drop, shrink, &p, &status);
    if (!lease || status != CT_INSTANCE_OK) return c->fail(c, "lookup failed");
    CTMemory *m = c->memory;
    m->reportPool(m, 2048, 2048, 2048, 1);
    // Multiple readers keep one allocation alive after its owner returns it.
    unsigned char *page = m->alloc(m->context, 96, 8);
    if (!page) {
        c->releaseInstance(c, lease);
        return c->fail(c, "no page");
    }
    page[0] = ((Table *)p)->factor;
    CTStorage *first = m->retain(m->context, page);
    CTStorage *last = m->retain(m->context, page);
    m->free(m->context, page);
    if (!first || !last) {
        if (first) first->release(first->context);
        if (last) last->release(last->context);
        c->releaseInstance(c, lease);
        return c->fail(c, "cannot retain page");
    }
    unsigned char *scratch = m->alloc(m->context, 256, 8);
    if (!scratch) {
        first->release(first->context);
        last->release(last->context);
        c->releaseInstance(c, lease);
        return c->fail(c, "no scratch");
    }
    wait_at("CT_TEST_HOLD");
    first->release(first->context);
    scratch[0] = page[0];
    last->release(last->context);
    double result = lookup(p, c->number(c->get(values, "level")), scratch[0]);
    m->free(m->context, scratch);
    c->releaseInstance(c, lease);
    CTV value = c->object(c);
    c->put(c, value, "reading", c->num(c, result));
    return value;
}
CTV ct_service(CT *c, CTV input) {
    for (int i = 0; i < 2; i++) {
        void *p = NULL;
        void *lease = c->acquireInstance(c, NULL, "lookup/1", NULL, 0,
                                        CT_SHARED, 0, NULL, build, drop, shrink, &p, NULL);
        if (!lease) return c->fail(c, "unavailable in frontend");
        c->releaseInstance(c, lease);
    }
    return c->object(c);
}
"""


def packages(work, sdk, dev, settings):
    def pack(source, *options):
        out = work / (source.name + ".cti")
        subprocess.run([sys.executable, "-B", sdk / "pack.py", source, out, *options],
                       check=True, timeout=100, stdout=subprocess.DEVNULL, **settings)
        return out

    if dev:
        for name in ("ct.timeline", "ct.ui.schema", "ct.ui.canvas", "ct.mcp", "ct.gui"):
            source = shutil.copytree(ROOT / "plugins/src" / name, work / name)
            yield pack(source, *(["--lib", work / "ct.timeline"] if name == "ct.gui" else []))
    for name in ("test.alpha", "test.beta"):
        source = work / name
        source.mkdir()
        fmt = name + ".reading"
        manifest = dict(name=name, title="读数", abi=49, projection=fmt, services=["frontend"],
                        formats={fmt: dict(present="value", request=dict(type="object", fields={
                            "extra": dict(type="integer", min=0, max=256, default=0)}))},
                        schema=dict(type="object", fields=dict(level=dict(type="number", default=7))))
        save(source / "plugin.json", manifest)
        (source / "plugin.c").write_text(SOURCE)
        yield pack(source)
    source = work / "test.pixels"
    source.mkdir()
    side = dict(type="integer", min=1, max=64, default=64)
    request = dict(type="object", fields=dict(width=side, height=side))
    save(source / "plugin.json", dict(
        name="test.pixels", title="纯色画面", abi=49, projection="test.pixels.rgba",
        formats={"test.pixels.rgba": dict(present="image", request=request)},
        schema=dict(type="object", fields={})))
    (source / "plugin.c").write_text(r"""
#include "Cutrans.h"
CTV ct_render(CT *c, CTV values) {
    int w = c->number(c->get(c->request, "width"));
    int h = c->number(c->get(c->request, "height"));
    void *pixels = NULL;
    CTV result = c->buffer(c, 4*w*h, &pixels);
    if (!pixels) return c->fail(c, "pixels unavailable");
    unsigned char *p = pixels;
    for (int i = 0; i < w*h; i++) {
        *p++ = 3; *p++ = 17; *p++ = 99; *p++ = 255;
    }
    return result;
}
""")
    yield pack(source)


def sample(peer, space, extra=0):
    result = peer.call("observe", space=space, id=1, stats=True, request={"extra": extra})
    assert result["value"] == {"reading": 21}, result


def wait_for(condition, timeout=10):
    until = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < until, "waiting for the test barrier"
        time.sleep(.005)


def check_memory(report, status, count, *, reduced=False):
    # A large admission hint, a second borrower and a temporary allocation
    # must not add to the instance budget. Unknown sizes remain counts.
    known = 0 if reduced else 384
    size = 1024 + 640 + known

    def sources(record, n):
        assert record["managedBytes"] == 1024 * n and record["knownBytes"] == known * n, record
        assert record["estimatedBytes"] == 640 * n and record["unknownCount"] == n, record
        assert record["bytes"] == size * n, record
    sources(report, count)
    assert len(report["entries"]) == count
    states = [status] * count if isinstance(status, str) else status
    assert sorted(entry["status"] for entry in report["entries"]) == sorted(states)
    for entry in report["entries"]:
        sources(entry, 1)
        snapshot = entry["pool"]
        assert snapshot == dict(activeBytes=640, idleBytes=known, reclaimableBytes=known,
                                idleDelayMs=0, reports=snapshot["reports"]) and snapshot["reports"] >= 1
    for state in ("creating", "active", "idle", "shrinking", "destroying"):
        expected = states.count(state)
        assert report[state] == expected and report[state + "Bytes"] == size * expected, report
    assert report["peakBytes"] >= report["bytes"] and report["budgetBytes"] >= report["bytes"]
    assert report["scratch"]["leaks"] == 0
    retained = 96 * report["leases"]
    assert report["detached"]["bytes"] == report["detached"]["managedBytes"] == retained, report
    cache = report["cache"]
    assert cache["currentBytes"] == cache["tableBytes"] + cache["inFlightBytes"]
    assert cache["sharedBytes"] <= min(cache["outputBytes"], cache["currentBytes"])
    assert cache["uniqueBytes"] == cache["currentBytes"] + cache["outputBytes"] - cache["sharedBytes"]


def check_shrink(report, n):
    check_memory(report, "idle", n, reduced=True)
    assert report["shrinks"] == n and report["shrinkBytes"] == n * 384
    assert report["pressure"]["lastLevel"] == "warning"
    assert report["pressure"]["level"] in {"normal", "warning", "critical"}
    assert report["pressure"]["processBytes"] > 0
    assert all(r["shrinks"] == 1 and r["shrinkBytes"] == 384 for r in report["entries"])
    assert all(r["pool"]["reports"] == 2 for r in report["entries"])


def check_queries(c, full):
    from client import ToolError
    first, second = full["entries"]
    assert first["provider"] == "test.alpha" and first["instance"] < second["instance"]
    assert full["entryPage"] == dict(total=2, offset=0, nextAfter=None)
    summary = c.call("runtime.resources")
    assert not {"entries", "entryPage"} & summary.keys()
    fixed = {k: v for k, v in full.items() if k not in ("pressure", "entries", "entryPage")}
    assert {k: v for k, v in summary.items() if k != "pressure"} == fixed
    reports = []
    for query, rows, total, offset, after in (
            ({}, [first, second], 2, 0, None),
            (dict(limit=1), [first], 2, 0, first["instance"]),
            (dict(limit=1, after=first["instance"]), [second], 2, 1, None),
            (dict(after=second["instance"]), [], 2, 2, None),
            (dict(provider="test.alpha"), [first], 1, 0, None),
            (dict(instance=second["instance"]), [second], 1, 0, None),
            (dict(provider="test.beta", instance=first["instance"]), [], 0, 0, None),
            (dict(provider="test.beta", instance=second["instance"]), [second], 1, 0, None),
            (dict(provider="test"), [], 0, 0, None)):
        report = c.call("runtime.resources", instances=query)
        assert report["entries"] == rows and report["entryPage"] == dict(total=total, offset=offset, nextAfter=after)
        assert {k: report[k] for k in fixed} == fixed
        reports.append(dict(query=query, page=report["entryPage"], instances=[r["instance"] for r in rows]))
    invalid = [None, False, "alll", [], {"unknown": 1}, dict(limit=0), dict(limit=257), dict(limit=1.5),
               dict(instance=0), dict(instance=True), dict(after=-1), dict(after=2**53),
               dict(provider=""), dict(provider="abc/xyz")]
    for op in ("runtime.resources", "runtime.trim"):
        for query in invalid + ([{}, {"provider": "test.alpha"}] if op == "runtime.trim" else []):
            try:
                c.call(op, instances=query)
            except ToolError as exc:
                assert exc.payload["err"] == "InvalidInstanceQuery", exc
            else:
                raise AssertionError((op, query))
    assert c.call("runtime.resources", instances="all")["entries"] == full["entries"]
    return dict(summary=summary, pages=reports, rejected=2 * len(invalid) + 2)


def runtime(cli, settings, packets, client):
    events, barrier, hold = [Path(settings["env"][name])
                             for name in ("CT_TEST_EVENTS", "CT_TEST_WAIT", "CT_TEST_HOLD")]
    with Peer(dict(exe=cli, settings=settings), "serve") as owner:
        initial = owner.call("runtime.resources")
        assert "entries" not in initial and "entryPage" not in initial and initial["device"]["state"] == "closed"
        for packet in packets:
            owner.call("install", path=str(packet))
        # The separate frontend process has no editing session of its own.
        trace = settings["cwd"] / "frontend.txt"
        subprocess.run([cli, "frontend", "test.alpha"], check=True, timeout=15,
                       cwd=settings["cwd"], env=dict(settings["env"], CT_TEST_EVENTS=str(trace)))
        assert trace.read_text() == "+>-" and not owner.call("runtime.resources", instances="all")["entries"]
        with client() as a, client() as b, client() as extra:
            assert {"runtime.resources", "runtime.trim"} <= {tool["name"] for tool in a.tools()}
            a.call("env.create", environment="读数")
            main = a.call("open", environment="读数")["space"]
            other = b.call("blank")["space"]
            for space, name in ((main, "test.alpha"), (other, "test.beta")):
                a.call("create", space=space, plugin=name)
            key = dict(space=main, observer="one", viewId="desk")
            a.call("view.create", **key, id=1)
            view = a.call("view.read", **key)
            state = a.call("state", space=main)
            building = Path(settings["env"]["CT_TEST_CREATE"])
            with ThreadPoolExecutor(1) as pool:
                building.touch()
                pending = pool.submit(sample, a, main)
                try:
                    wait_for(lambda: events.exists() and events.read_text() == "+")
                    creating = b.call("runtime.trim", instances="all")
                    check_memory(creating, "creating", 1)
                    assert creating["trimmed"] == 0 and not pending.done()
                finally:
                    building.unlink()
                pending.result(timeout=5)
            twin = extra.call("blank")["space"]
            extra.call("create", space=twin, plugin="test.alpha")
            with ThreadPoolExecutor(2) as pool:
                hold.touch()
                held = pool.submit(sample, b, main)
                shared = pool.submit(sample, extra, twin)
                try:
                    wait_for(lambda: a.call("runtime.resources")["scratch"]["bytes"] == 512)
                    protected = a.call("runtime.trim", instances="all")
                    assert (protected["trimmed"], protected["leases"], protected["active"]) == (0, 2, 1)
                    check_memory(protected, "active", 1)
                    assert protected["scratch"]["managedBytes"] == 512
                    warning = a.call("runtime.trim", instances="all", level="warning")
                    assert not warning["shrunk"] and not warning["shrunkBytes"]
                    check_memory(warning, "active", 1)
                    assert not held.done() and not shared.done()
                finally:
                    hold.unlink()
                held.result(timeout=5)
                shared.result(timeout=5)
            extra.call("close", space=twin)
            sample(b, other)
            before = b.call("runtime.resources", instances="all")
            assert (before["creates"], before["hits"]) == (2, 2), before
            check_memory(before, "idle", 2)
            assert before["scratch"]["bytes"] == 0 and before["scratch"]["peakBytes"] == 512
            assert before["scratch"]["allocations"] == before["scratch"]["releases"]
            assert before["detached"]["peakBytes"] == 192 and before["detached"]["bytes"] == 0
            assert {e["provider"] for e in before["entries"]} == {"test.alpha", "test.beta"}
            assert "private-key" not in json.dumps(before) and events.read_text() == "++"
            queries = check_queries(extra, before)
            reduced = a.call("runtime.trim", instances="all", level="warning")
            assert reduced["shrunk"] == 2 and reduced["shrunkBytes"] == 768
            check_shrink(reduced, 2)
            # A second pass reports its own zero delta. Both borrowed objects
            # must still be valid and rebuild the table on the next use.
            again = a.call("runtime.trim", level="warning")
            assert again["shrunk"] == 2 and again["shrunkBytes"] == 0
            assert "entries" not in again and "entryPage" not in again
            sample(a, main)
            sample(b, other)
            reused = b.call("runtime.resources", instances="all")
            assert reused["creates"] == before["creates"] and reused["hits"] == before["hits"] + 2
            check_memory(reused, "idle", 2)
            assert all(r["pool"]["reports"] == 3 for r in reused["entries"])
            with ThreadPoolExecutor(1) as pool:
                barrier.touch()
                pending = pool.submit(a.call, "runtime.trim", instances="all")
                try:
                    wait_for(lambda: events.read_text() == "++>")
                    live = b.call("runtime.resources", instances="all")
                    check_memory(live, ("destroying", "idle"), 2)
                    assert {r["provider"]: r["status"] for r in live["entries"]} == {
                        "test.alpha": "idle", "test.beta": "destroying"}
                    # The second destructor is paused. A fresh borrow of
                    # the first object must cancel its pending trim mark.
                    sample(extra, main)
                    rescue = extra.call("runtime.resources", instances="all")
                    check_memory(rescue, ("destroying", "idle"), 2)
                    assert rescue["creates"] == live["creates"] and rescue["hits"] == live["hits"] + 1
                    b.call("patch", space=other, id=1, revision=1,
                           patches=[dict(op="replace", path="/level", value=8)])
                    read = owner.call("read", space=other, id=1, path="/level")
                    assert read["value"] == 8 and read["revision"] == 2
                    assert not pending.done() and events.read_text() == "++>"
                finally:
                    barrier.unlink()
                partial = pending.result(timeout=5)
            check_memory(partial, "idle", 1)
            assert partial["trimmed"] == 1 and partial["entries"][0]["provider"] == "test.alpha"
            assert events.read_text() == "++>-"
            trimmed = a.call("runtime.trim", instances="all")
            assert trimmed["trimmed"] == 1 and not trimmed["entries"]
            check_memory(trimmed, "idle", 0)
            assert not trimmed["deviceTrimRequested"] and events.read_text() == "++>->-"
            assert view == a.call("view.read", **key) and state == a.call("state", space=main)
            sample(a, main)
            b.call("undo", space=other, revision=2)
            sample(b, other)
            b.call("close", space=other)
            assert b.call("runtime.resources")["idle"] == 2
            b.call("uninstall", plugin="test.beta")
            remaining = a.call("runtime.resources", instances="all")
            assert [row["provider"] for row in remaining["entries"]] == ["test.alpha"]
            assert remaining["destroys"] == 3 and events.read_text() == "++>->-++>-"
            assert remaining["entries"][0]["instance"] > before["entries"][-1]["instance"]
            assert not a.call("runtime.resources", instances=dict(instance=before["entries"][0]["instance"]))["entries"]
    assert events.read_text() == "++>->-++>->-", "last destructor must finish before serve exits"
    return dict(creating=creating, borrowed=protected, before=before, during=live, trimmed=trimmed,
                rescue=rescue, partial=partial, queries=queries,
                reduced=reduced, reused=reused, afterUninstall=remaining,
                destructorEvents=events.read_text(), frontendEvents=trace.read_text(),
                editedAndReadDuringDrop=True, viewAndWorkUnchanged=True)


def desktop(gui, settings, client, proof, dark):
    work = settings["cwd"]
    style = "dark" if dark else "light"
    ready, held, held_memory, before, detail, memory, during, after = [
        work / f"{style}-{tag}.json" for tag in ("ready", "held", "held-memory", "before", "detail", "memory", "during", "after")]
    shrinking, shrunken = (work / f"{style}-{tag}.json" for tag in ("shrinking", "shrunken"))
    pages = {tag: work / f"{style}-{tag}.json" for tag in ("first", "second", "one", "provider", "reset", "previous")}
    reducing = Path(settings["env"]["CT_TEST_SHRINK"])
    hold, barrier = [Path(settings["env"][name]) for name in ("CT_TEST_HOLD", "CT_TEST_WAIT")]
    script = ";".join(["resize:720x650" if dark else "resize:980x650", "id:tab/tasks", "id:runtime/resources", f"targets:{ready}",
                       "live:2", "id:runtime/shrink", "live:0.8", f"targets:{shrinking}",
                       "live:0.9", f"targets:{shrunken}", f"snap:{proof}/shrunk-{style}.png",
                       "live:2.4", f"targets:{held}", "id:runtime/memory",
                       f"snap:{proof}/retained-{style}.png", f"targets:{held_memory}",
                       "id:runtime/overview", "live:0.9", f"targets:{before}",
                       f"snap:{proof}/resources-{style}.png", "id:runtime/instances", "live:0.2", f"targets:{detail}",
                       f"snap:{proof}/instances-{style}.png", "id:runtime/memory", "live:0.2", f"targets:{memory}",
                       f"snap:{proof}/cache-{style}.png", "id:runtime/overview", "id:runtime/trim",
                       "live:0.8", f"snap:{proof}/destroying-{style}.png", f"targets:{during}",
                       "live:1", f"targets:{after}",
                       "live:1.2", "id:runtime/instances", "live:0.2", f"targets:{pages['first']}",
                       "id:runtime/next", "live:0.2", f"targets:{pages['second']}",
                       "id:runtime/only/18", "live:0.2", f"targets:{pages['one']}",
                       f"snap:{proof}/filtered-{style}.png",
                       "id:runtime/provider/18", "live:0.2", f"targets:{pages['provider']}",
                       "id:runtime/reset", "live:0.2", f"targets:{pages['reset']}",
                       "id:runtime/next", "live:0.2", "id:runtime/previous", "live:0.2", f"targets:{pages['previous']}",
                       "id:runtime/back"])
    cmd = [gui, "--studio", "--environment", "读数", "--id", "1", "--silent",
           f"--nanoui-snapshot={work}/tasks.png", f"--nanoui-script={script}"]
    if dark:
        cmd.append("--nanoui-dark")
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, **settings) as proc:
        try:
            wait_for(lambda: ready.exists() or proc.poll() is not None, timeout=25)
            assert proc.poll() is None
            with client() as peer:
                space = peer.call("open", environment="读数")["space"]
                reducing.touch()
                try:
                    sample(peer, space)
                    wait_for(lambda: shrinking.exists() or proc.poll() is not None)
                    resizing = peer.call("runtime.resources", instances="all")
                    check_memory(resizing, "shrinking", 1)
                finally:
                    reducing.unlink()
                wait_for(lambda: shrunken.exists() or proc.poll() is not None)
                reduced = peer.call("runtime.resources", instances="all")
                check_shrink(reduced, 1)
                sample(peer, space)
                expanded = peer.call("runtime.resources", instances="all")
                check_memory(expanded, "idle", 1)
                assert expanded["creates"] == reduced["creates"] and expanded["hits"] > reduced["hits"]
                # Two observation IDs point at one image already charged to the
                # projection cache. Trimming idle instances must keep it usable.
                images = peer.call("blank")["space"]
                peer.call("create", space=images, plugin="test.pixels")
                frame = peer.call("observe", space=images, id=1, delivery=dict(encoding="rgba"))
                pixels = bytes((3, 17, 99, 255)) * 4096
                assert b64decode(frame["rgba"], validate=True) == pixels
                copy = peer.call("frame.get", space=images, frame=frame["frame"], delivery=dict(encoding="none"))
                assert copy["frame"] != frame["frame"]
                with ThreadPoolExecutor(1) as pool:
                    hold.touch()
                    future = pool.submit(sample, peer, space)
                    try:
                        with client() as second:
                            wait_for(lambda: second.call("runtime.resources")["scratch"]["bytes"] == 256)
                            borrowed = second.call("runtime.resources", instances="all")
                            check_memory(borrowed, "active", 1)
                            wait_for(lambda: held_memory.exists() or proc.poll() is not None)
                            assert not future.done()
                    finally:
                        hold.unlink()
                    future.result(timeout=5)
                idle = peer.call("runtime.resources", instances="all")
                check_memory(idle, "idle", 1)
                assert idle["hits"] >= 1 and idle["scratch"]["bytes"] == 0, idle
                barrier.touch()
                try:
                    wait_for(lambda: during.exists() or proc.poll() is not None)
                    retiring = peer.call("runtime.resources", instances="all")
                    check_memory(retiring, "destroying", 1)
                finally:
                    barrier.unlink()
                wait_for(lambda: after.exists() or proc.poll() is not None)
                cleaned = peer.call("runtime.resources", instances="all")
                check_memory(cleaned, "idle", 0)
                assert cleaned["destroys"] == 1, cleaned
                assert cleaned["cache"]["outputBytes"] == cleaned["cache"]["sharedBytes"] == len(pixels)
                replay = peer.call("frame.get", space=images, frame=copy["frame"], delivery=dict(encoding="rgba"))
                assert b64decode(replay["rgba"], validate=True) == pixels
                peer.call("close", space=images)
                sample(peer, space, extra=16)
                paged = peer.call("runtime.resources", instances="all")
                check_memory(paged, "idle", 17)
                assert [e["instance"] for e in paged["entries"]] == list(range(2, 19))
            out, _ = proc.communicate(timeout=12)
            assert proc.returncode == 0, {
                name: {r["id"]: [r["enabled"], r["available"], r["label"]]
                       for r in json.loads(path.read_bytes()) if r["scope"] == "runtime"}
                for name, path in pages.items() if path.exists()}
        finally:
            if proc.poll() is None:
                proc.kill()
    result = json.loads(out)
    assert result["revision"] == 1 and result["route"] == "tasks" and not result["message"], result

    def targets(path):
        return {row["id"]: row for row in json.loads(path.read_bytes()) if row["scope"] == "runtime"}

    snapshots = [targets(path) for path in (held, before, during, after)]
    in_progress = targets(shrinking)
    assert "收缩中 1 2.0KiB" in in_progress["runtime/summary"]["value"]
    assert not in_progress["runtime/trim"]["enabled"] and not in_progress["runtime/shrink"]["enabled"]
    done = targets(shrunken)
    assert "闲置 1 1.6KiB" in done["runtime/summary"]["value"]
    assert "占用减少 384B" in done["runtime/result"]["label"]
    assert "系统内存压力" in done["runtime/pressure"]["value"] and "进程内存占用" in done["runtime/pressure"]["value"]
    assert "累计收缩 1 次" in done["runtime/pressure"]["value"]
    for data, state in zip(snapshots, ("使用中 1", "闲置 1", "销毁中 1", "闲置 0")):
        assert data["runtime/trim"]["enabled"] == (state != "销毁中 1") and data["runtime/back"]["available"]
        assert data["runtime/shrink"]["enabled"] == (state != "销毁中 1")
        amount = "0B" if state == "闲置 0" else "2.0KiB"
        assert state + " " + amount in data["runtime/summary"]["value"], data["runtime/summary"]
        assert "实例 " + amount in data["runtime/usage"]["value"]
        assert "预算 8.0MiB" in data["runtime/usage"]["value"] and data["runtime/device"]["value"]
        if state != "闲置 0":
            assert data["runtime/sources"]["value"] == "分配器 1.0KiB · 外部已知 384B · 外部估计 640B · 未知 1 项"
    assert "释放了 1 个实例" in snapshots[-1]["runtime/result"]["label"]
    row = targets(detail)["runtime/instance/0"]
    assert all(part in row["label"] for part in ("test.alpha", "lookup/1", idle["entries"][0]["digest"]))
    assert "共享" in row["value"] and snapshots[1]["runtime/sources"]["value"] in row["value"]
    assert "池内在用 640B · 空闲 384B · 可收缩 384B" in row["value"]
    retained = targets(held_memory)
    assert "当前 256B" in retained["runtime/scratch"]["value"]
    assert "当前 96B" in retained["runtime/detached"]["value"]
    pools = targets(memory)
    # The process peak includes requests during studio startup. Only the
    # deliberately held request is known to be the sole reader at that instant.
    for owner, size in (("scratch", 256), ("detached", 96)):
        peak = idle[owner]["peakBytes"]
        assert peak >= size and idle[owner]["bytes"] == 0
        shown = f"{peak}B" if peak < 1024 else f"{peak / 1024:.1f}KiB"
        assert f"当前 0B   ·   峰值 {shown}" in pools["runtime/" + owner]["value"], pools
    assert "预算" in pools["runtime/cache"]["value"] and "16.0KiB 与投影缓存共用" in pools["runtime/output"]["value"]
    assert idle["cache"]["currentBytes"] == cleaned["cache"]["currentBytes"] > 0
    assert idle["cache"]["uniqueBytes"] == idle["cache"]["currentBytes"]
    assert f'合并后 {idle["cache"]["uniqueBytes"] / 1024:.1f}KiB' in pools["runtime/output"]["value"]
    page_targets = {name: targets(path) for name, path in pages.items()}
    for name, expected in dict(first=2, second=18, one=18, provider=2, reset=2, previous=2).items():
        assert page_targets[name]["runtime/instance/0"]["label"].startswith(f"#{expected} ")
    ranges = {k: v["runtime/range"]["value"].strip() for k, v in page_targets.items()}
    assert ranges == dict(first="1–16 / 17", second="17–17 / 17", one="#18 1–1 / 1",
                          provider="test.alpha 1–16 / 17", reset="1–16 / 17", previous="1–16 / 17"), ranges
    return dict(revision=result["revision"], pages=ranges, borrowed=borrowed, before=idle, retiring=retiring, after=cleaned,
                shrinking=resizing, reduced=reduced, expanded=expanded, pressure=done["runtime/pressure"]["value"],
                shrinkResult=done["runtime/result"]["label"],
                visible=[data["runtime/summary"]["value"] for data in snapshots],
                entry=row, retained=retained["runtime/detached"]["value"],
                memory={k: v["value"] for k, v in pools.items() if v["value"]})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--release", type=Path, default=release)
    source.add_argument("--bin", type=Path, help="development binaries, with CUTRANS_RUNTIME set")
    args = parser.parse_args()
    base = args.release.resolve()
    gui, cli = ((args.bin.resolve() / "cutrans", args.bin.resolve() / "cutrans-headless") if args.bin else
                (base / app / binary, base / app / headless))
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        work, home = Path(tmp), Path(tmp) / "user"
        sdk = shutil.copytree(ROOT / "sdk" if args.bin else base / "SDK", work / "SDK")
        sys.path.insert(0, str(sdk))
        from client import Client
        env = dict(os.environ, CUTRANS_HOME=str(home), HOME=tmp, CFFIXED_USER_HOME=tmp, TMPDIR=tmp + "/",
                   CT_TEST_EVENTS=str(work / "events.txt"), CT_TEST_WAIT=str(work / "wait"),
                   CT_TEST_HOLD=str(work / "hold"), CT_TEST_CREATE=str(work / "build"),
                   CT_TEST_SHRINK=str(work / "shrink"))
        env.pop("CUTRANS_PROVIDERS", None)
        env["CUTRANS_INSTANCE_BYTES"] = str(8 * 1024 * 1024)
        settings = dict(cwd=work, env=env)
        if not args.bin:
            env.pop("CUTRANS_RUNTIME", None)
            prepare_services(cli, home, env=env, services=["gui", "mcp"])

        def client():
            c = Client(cli, home=home, mode="attach")
            c.env = env
            return c

        packets = list(packages(work, sdk, bool(args.bin), settings))
        report = dict(desktop=sha(gui), host=sha(cli), dev=bool(args.bin),
                      runtime=runtime(cli, settings, packets, client))
        folder = home / "Environments/读数"
        persisted = disk.stamp(folder)
        for dark in (False, True):
            report["dark" if dark else "light"] = desktop(gui, settings, client, proof, dark)
            assert persisted == disk.stamp(folder)
        save(proof / "runtime-resources.json", report)
        print("PASS runtime resources, three MCP peers, concurrent edit, retained pages, cached pixels, exit and GUI")


if __name__ == "__main__":
    main()
