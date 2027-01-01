"""Exercise the synchronous and deferred ABI 49 extensions with just the SDK."""
import ctypes
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

SDK = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SDK))
import mock

MANIFEST = dict(abi=49, name="demo.ticket", title="票据测试",
                formats={"demo.raster": dict(present="image", request=dict(type="object", fields=dict(
                    t=dict(type="number"), width=dict(type="integer", min=1, default=640),
                    height=dict(type="integer", min=1, default=360))))}, projection="demo.raster",
                schema={"type": "object", "fields": {}})

# The worker owns only its job, the ticket and the dedicated output address.
WORKER = """
#include "Cutrans.h"
#include <stdlib.h>
#include <pthread.h>
_Static_assert(sizeof(CT) == %d, "CT");
_Static_assert(sizeof(CT) == 448 && offsetof(CT,linked) == 440, "ABI 49 CT");
_Static_assert(offsetof(CT,outputWrite) == 424 && offsetof(CT,outputReset) == 432, "output");
_Static_assert(sizeof(CTMemory) == %d, "CTMemory");
_Static_assert(sizeof(CTStorage) == %d, "CTStorage");
_Static_assert(offsetof(CTMemory,retain) == 32, "retain");
_Static_assert(offsetof(CTMemory,reportPool) == 40, "reportPool");
_Static_assert(offsetof(CT,memory) == 416, "memory");
_Static_assert(sizeof(CTCompletion) == %d, "CTCompletion");
_Static_assert(offsetof(CT,restore) == 344, "restore");
_Static_assert(offsetof(CT,checkpoint) == 352, "checkpoint");
_Static_assert(offsetof(CT,appearance) == 360, "appearance");

typedef struct {
    pthread_t thread;
    CTCompletion ticket;
    CTMemory *memory;
    uint8_t *pixels;
    int started;
} Job;

static void wait_once(void *p) { ++*(int *)p; }

static void *work(void *opaque) {
    Job *job = opaque;
    CTCompletion t = job->ticket;
    CTMemory *m = job->memory;
    uint8_t *samples = m->alloc(m->context, 4, 16);
    if (!samples) {
        t.finish(t.token, "pending memory missing");
        return NULL;
    }
    if (t.cancelled(t.token)) {
        m->free(m->context, samples);
        t.finish(t.token, "cancel verified");
        return NULL;
    }
    for (int i=0; i<4; i++) samples[i] = i+1;
    memcpy(job->pixels, samples, 4);
    m->free(m->context, samples);
    t.finish(t.token, NULL);
    return NULL;
}

static void start(void *p, CTCompletion t) {
    Job *job = p;
    job->ticket = t;
    if (pthread_create(&job->thread, NULL, work, job)) {
        t.finish(t.token, "spawn failed");
        return;
    }
    job->started = 1;
}

static void join_job(void *p) {
    Job *job = p;
    if (job->started) pthread_join(job->thread, NULL);
    job->memory->free(job->memory->context,job);
}

CTV ct_render(CT *c, CTV v) {
    if (c->abi != CT_ABI_VERSION) return c->fail(c, "bad ABI");
    c->ephemeral(c);
    if (c->cacheAvailable(c) != 0) return c->fail(c, "unexpected mock cache");

    int *waits = calloc(1, sizeof(int));
    if (!waits) return c->fail(c, "allocation failed");
    CTV r = c->resource(c, "device", waits, sizeof(int), free, wait_once);
    if (!r) { free(waits); return NULL; }
    if (c->deviceHandle(c, r, "device") != waits || *waits) return c->fail(c, "device waited");
    c->handle(c, r, "device");
    c->handle(c, r, "device");
    if (*waits != 1) return c->fail(c, "bad waits");

    Job *job = c->memory->alloc(c->memory->context, sizeof(*job), _Alignof(Job));
    if (!job) return c->fail(c, "allocation failed");
    *job = (Job){ .memory = c->memory };
    void *pixels = NULL;
    CTV result = c->buffer(c, 4, &pixels);
    if (!result) { c->memory->free(c->memory->context,job); return NULL; }
    job->pixels = pixels;
    CTV pending = c->pending(c, result, job, start, join_job);
    if (!pending) c->memory->free(c->memory->context,job);
    return pending;
}
""" % (ctypes.sizeof(mock.CT), ctypes.sizeof(mock.CTMemory), ctypes.sizeof(mock.CTStorage),
       ctypes.sizeof(mock.Completion))

# A queue may also finish inline. join still runs after the notification.
INLINE = """
const ct = @import("cutrans");

fn start(job: ?*anyopaque, ticket: ct.Completion) callconv(.c) void {
    if (job != null) {
        ticket.finish.?(ticket.token, "expected null job");
        return;
    }
    if (ticket.cancelled.?(ticket.token) != 0) {
        ticket.finish.?(ticket.token, "cancel verified");
        return;
    }
    ticket.finish.?(ticket.token, null);
}

fn join(_: ?*anyopaque) callconv(.c) void {}

export fn ct_render(raw: *ct.CT, _: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    if (raw.abi != ct.abi_version) return c.fail("bad ABI");
    if (c.appearance() != null) return c.fail("appearance leaked");
    var found: u64 = 0;
    if (c.restore("demo", 0, &found) != null) return c.fail("unexpected snapshot");
    const state = c.buffer(1) orelse return null;
    state.bytes[0] = 42;
    if (!c.checkpoint("demo", 0, state.value)) return c.fail("mock refused snapshot");
    c.ephemeral();
    if (c.cacheAvailable() != 0) return c.fail("unexpected cache");
    const result = c.buffer(4) orelse return null;
    @memcpy(result.bytes, &[_]u8{ 1, 2, 3, 4 });
    return c.pending(result.value, null, start, join);
}

// A single translated header shares the exact CT type with every drawing helper.
export fn ct_draw(raw: *ct.CT, _: ct.Value, _: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    var canvas: ct.abi.CTCanvas = undefined;
    if (ct.abi.ct_canvas(raw, &canvas) == 0) return c.fail("canvas");
    const plot = ct.abi.CTRect{ .x = 0, .y = 0, .w = canvas.w, .h = canvas.h };
    const t = c.number(raw.request, "t");
    const page = ct.abi.ct_time_page(.{ .first = 0, .span = 4 }, t);
    const axis = ct.abi.ct_time_axis(page, plot);
    const x = ct.abi.ct_map(axis, t);
    if (page.first != 12 or x != 0.5 or ct.abi.ct_unmap(axis, x) != t) return c.fail("timeline");
    ct.abi.ct_panel(&canvas, plot, 0, canvas.ink.accent, 1, 0);
    return canvas.image;
}
"""

SNAPSHOT = r"""
#include "Cutrans.h"
CTV ct_render(CT *c, CTV v) {
    if (c->appearance(c)) return c->fail(c, "appearance leaked");
    uint64_t at = (uint64_t)c->number(c->get(c->request,"t"));
    void *p = NULL;
    CTV pixels = c->buffer(c,4,&p);
    if (!pixels) return NULL;
    uint8_t *rgba = p;
    uint64_t found = UINT64_MAX, cursor = 0;
    CTV previous = c->restore(c,"demo/state",at,&found);
    if (previous) {
        size_t n = 0;
        const uint8_t *bytes = c->data(previous,&n);
        if (n!=4 || !bytes || bytes[0]!=found || found>at) return c->fail(c, "bad restore");
        memcpy(rgba,bytes,4);
        cursor = found;
    }
    if (c->restore(c,"other",at,&found)) return c->fail(c,"wrong key");
    while (cursor < at) {
        rgba[0]++;
        rgba[1] += rgba[0];
        ++cursor;
    }
    rgba[3] = 255;
    if (!c->checkpoint(c,"demo/state",at,pixels)) return c->fail(c,"not staged");
    if (at == 6) c->ephemeral(c);
    if (c->restore(c,"demo/state",at,&found) && found==at)
        return c->fail(c,"early publication");
    return pixels;
}
CTV ct_draw(CT *c, CTV v, CTV view) {
    const char *theme = c->text(c->appearance(c));
    if (!theme || !c->preview(c)) return c->fail(c, "expected appearance and preview");
    void *p = NULL;
    CTV pixels = c->buffer(c,4,&p);
    if (!pixels) return NULL;
    memset(p,!strcmp(theme,"dark") ? 10 : 240,3);
    ((uint8_t *)p)[3] = 255;
    return pixels;
}
"""


def snapshot_cases():
    with tempfile.TemporaryDirectory(dir=os.getenv("CUTRANS_SCRATCH_DIR")) as temp:
        source = Path(temp).resolve()
        display = dict(title="状态", target=MANIFEST["name"], schema=MANIFEST["schema"],
                       **{"as": "image"})
        manifest = dict(MANIFEST, editors={"main":display})
        (source / "plugin.c").write_text(SNAPSHOT)
        rejected = [manifest["abi"] - 1, manifest["abi"] + 1]
        for version in rejected:
            (source / "plugin.json").write_text(json.dumps(dict(manifest,abi=version)))
            check = subprocess.run([sys.executable, "-B", SDK / "pack.py", source, "--check"],
                                   capture_output=True, text=True, timeout=120)
            if not check.returncode or "WrongAbi" not in check.stderr:
                raise RuntimeError(check.stderr or "expected WrongAbi")
        (source / "plugin.json").write_text(json.dumps(manifest))
        command = [sys.executable, "-B", SDK / "mock.py", source, "--request", '{"width":1,"height":1,"t":7}']
        def call(args, rgba):
            result = subprocess.run(command + args, capture_output=True, text=True, timeout=120)
            if result.returncode:
                raise RuntimeError(result.stderr)
            data = json.loads(result.stdout)
            if data["result"]["sha256"] != hashlib.sha256(bytes(rgba)).hexdigest():
                raise RuntimeError(data)
            return data
        warm = [arg for t in (0, 5, 9, 6) for arg in ("--warmup", json.dumps({"t": t}))]
        restored = call(warm,[7,28,0,255])
        cold = call([], [7,28,0,255])
        if "restored" in cold or restored.get("restored") != [dict(key="demo/state",at=7,found=5)]*2:
            raise RuntimeError((cold, restored))
        return dict(restore=restored, cold=cold,
                    light=call(["--draw"],[240,240,240,255]),
                    dark=call(["--draw","--appearance","dark"],[10,10,10,255]),
                    rejected=rejected)


def output_cases():
    guide = (SDK / "docs/Output.md").read_text()
    with tempfile.TemporaryDirectory(dir=os.getenv("CUTRANS_SCRATCH_DIR")) as temp:
        source = Path(temp).resolve()
        for language, filename in (("zig", "plugin.zig"), ("json", "plugin.json")):
            (source / filename).write_text(guide.split("```" + language + "\n")[1].split("\n```")[0])
        cmd = [sys.executable, "-B", SDK / "mock.py", source, "--action", "write"]
        exported = json.loads(subprocess.check_output(cmd + ["--output"], text=True, timeout=120))
        stored = json.loads(subprocess.check_output(cmd, text=True, timeout=120))
        files = [dict(name=name, bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
                 for name, data in (("data.bin", b"3abc"), ("note.txt", b"abc"))]
        assert exported["files"] == files and exported["outputResets"] == 3 and "stored" not in exported
        assert exported["result"] == {"file": 0} and "files" not in stored
        assert stored["result"]["file"] == stored["stored"][0]["id"]
        assert stored["stored"][0]["sha256"] == files[0]["sha256"]
        manifest = json.loads((source / "plugin.json").read_text())
        manifest["actions"]["write"]["background"] = False
        (source / "plugin.json").write_text(json.dumps(manifest))
        check = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        assert check.returncode and "OutputRequiresBackground" in check.stderr, check.stderr
        return exported


def exercise():
    expected = hashlib.sha256(bytes([1, 2, 3, 4])).hexdigest()
    report = {}
    for lang, code in (("c", WORKER), ("zig", INLINE)):
        with tempfile.TemporaryDirectory(dir=os.getenv("CUTRANS_SCRATCH_DIR")) as temp:
            source = Path(temp).resolve()
            manifest = MANIFEST
            if lang == "zig":
                display = dict(title="时间轴", target=MANIFEST["name"], schema=MANIFEST["schema"],
                               **{"as": "image"})
                manifest = dict(MANIFEST, editors={"main": display})
            (source / "plugin.json").write_text(json.dumps(manifest))
            (source / ("plugin." + lang)).write_text(code)
            command = [sys.executable, "-B", SDK / "mock.py", source, "--request", '{"width":1,"height":1,"t":14}']
            if lang == "c":
                command.extend(["--memory-budget", "0"])
            for cancel in (False, True):
                args = command + (["--cancel-pending"] if cancel else [])
                result = subprocess.run(args, capture_output=True, text=True, timeout=120)
                if cancel:
                    if result.returncode != 1 or "cancel verified" not in result.stderr:
                        raise RuntimeError(result.stderr or "没有收到取消通知")
                    report[lang + "-cancel"] = json.loads(result.stderr.splitlines()[-1])
                else:
                    if result.returncode != 0:
                        raise RuntimeError(result.stderr)
                    data = json.loads(result.stdout)
                    if not (data["ephemeral"] and data["pending"] and data["result"]["sha256"] == expected):
                        raise RuntimeError(data)
                    if lang == "c":
                        memory = data["memory"]
                        if (memory["allocations"] != 2 or memory["releases"] != 2
                                or memory["peak"]["retainedBytes"] or any(memory["current"].values())):
                            raise RuntimeError(data)
                    report[lang + "-ready"] = data
            if lang == "zig":
                for theme in ("dark", "light"):
                    output = subprocess.check_output(command + ["--draw", "--appearance", theme],
                                                     text=True, timeout=120)
                    report["zig-" + theme] = json.loads(output)["result"]["sha256"]
                if report["zig-dark"] == report["zig-light"]:
                    raise RuntimeError("Zig 画布没有按主题取色")
    return dict(callbacks=ctypes.sizeof(mock.CT), memory=ctypes.sizeof(mock.CTMemory),
                storage=ctypes.sizeof(mock.CTStorage), ticket=ctypes.sizeof(mock.Completion),
                tests=report, snapshots=snapshot_cases(), output=output_cases())


if __name__ == "__main__":
    print(json.dumps(exercise(), indent=2, ensure_ascii=False))
