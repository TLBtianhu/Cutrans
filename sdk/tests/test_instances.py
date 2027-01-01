"""Build the public instance example and check lease boundaries without a host."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


SDK = Path(__file__).resolve().parents[1]
MANIFEST = dict(abi=49, name="demo.instances", title="实例",
                formats={"demo.value": dict(present="value", request=dict(type="object", fields={
                    "t": dict(type="number", default=0)}))},
                projection="demo.value", schema=dict(type="object", fields={}))


def run(work, program, *args):
    command = [sys.executable, "-B", SDK / program, work, *args]
    return subprocess.check_output(command, cwd=work, text=True, timeout=120)


def square(work):
    code = (SDK / "docs/Instances.md").read_text().split("```zig\n")[1].split("\n```")[0]
    source = code + r"""

export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    if (c.cancelled()) return c.fail("unexpected cancellation");
    const asset = c.assetDigest(@intFromFloat(c.number(values, "input"))) orelse return null;
    const file = c.fileDigest(null, "a.bin") orelse return null;
    const sibling = c.fileDigest("demo.instances", "z.bin") orelse return null;
    if (!ct.equal(file, std.mem.span(sibling))) return c.fail("digest varies by path");
    if (c.fileDigest(null, "missing") != null) return c.fail("missing file");
    const result = c.object() orelse return null;
    if (!c.putNumber(result, "square", @floatFromInt(square(c, 13) orelse return c.fail("table unavailable"))) or
        !c.putText(result, "asset", asset) or !c.putText(result, "package", file)) return null;
    return result;
}
"""
    manifest = dict(MANIFEST, schema=dict(type="object", fields={"input": dict(type="asset")}))
    (work / "plugin.json").write_text(json.dumps(manifest))
    (work / "plugin.zig").write_text(source)
    files = work / "files"
    files.mkdir()
    (files / "z.bin").write_bytes(b"z")
    (files / "a.bin").write_bytes(b"a")
    asset = work / "input.bin"
    asset.write_bytes(b"input\0")
    args = ["--asset", "7=" + str(asset), "--values", '{"input":7}']
    cold = json.loads(run(work, "mock.py", *args))
    warm = json.loads(run(work, "mock.py", *args, "--warmup", '{"t":0}', "--warmup", '{"t":1}'))
    private = json.loads(run(work, "mock.py", *args, "--memory-budget", "0"))
    run(work, "pack.py", work / "bundle", "--files", files)
    receipt = json.loads((work / "bundle/package.json").read_text())
    body = json.loads((work / "bundle/demo.instances.cti").read_text())["sha256"]
    expected = body + hashlib.sha256(b"a").hexdigest() + hashlib.sha256(b"z").hexdigest()
    assert receipt["digest"] == hashlib.sha256(expected.encode()).hexdigest()
    assert cold["result"] == warm["result"] == private["result"] == dict(
        square=169, asset=hashlib.sha256(asset.read_bytes()).hexdigest(), package=receipt["digest"])
    assert cold["instances"] == dict(creates=1, hits=0, destroys=1)
    assert warm["instances"] == dict(creates=1, hits=2, destroys=1)
    assert private["instances"] == dict(creates=0, hits=0, destroys=0)
    for trial in (cold, warm):
        memory = trial["memory"]
        assert memory["budgetBytes"] == 128 << 20
        assert memory["allocations"] == memory["releases"] == 1
        assert memory["peak"]["retainedBytes"] == memory["peak"]["managedBytes"] == 1024
        assert not any(memory["current"].values())
    assert private["memory"]["denied"] == 1 and private["memory"]["allocations"] == 0
    (files / "z.bin").write_bytes(b"changed")
    changed = json.loads(run(work, "mock.py", *args))
    assert changed["result"]["package"] != cold["result"]["package"]
    assert changed["result"]["asset"] == cold["result"]["asset"]
    return dict(cold=cold, warm=warm, private=private, changed=changed)


LEASES = r"""
#include "Cutrans.h"
#include <stdlib.h>
_Static_assert(offsetof(CT,acquireInstance) == 376, "acquireInstance");
_Static_assert(offsetof(CT,releaseInstance) == 384, "releaseInstance");
_Static_assert(offsetof(CT,assetDigest) == 392, "assetDigest");
_Static_assert(offsetof(CT,fileDigest) == 400, "fileDigest");
_Static_assert(offsetof(CT,cancelled) == 408, "cancelled");
_Static_assert(offsetof(CT,memory) == 416, "memory");
_Static_assert(sizeof(CT) == 448 && sizeof(CTMemory) == 48 && sizeof(CTStorage) == 16, "ABI 49");

static void *create(void *arg, CTMemory *m) {
    int *item = m->alloc(m->context,sizeof(int),_Alignof(int));
    if (!arg) return NULL; // the failed construction must release this allocation
    if (item) *item = *(int *)arg;
    return item;
}
static void drop(void *obj, CTMemory *m) {
    m->free(m->context,obj);
}
static void *borrow(CT *c, const char *provider, uint32_t mode, const char *key, void **item) {
    int arg = 13;
    return c->acquireInstance(c,provider,"table",key,2,mode,sizeof(int),&arg,create,drop,NULL,item,NULL);
}
CTV ct_render(CT *c, CTV values) {
    int arg = 1;
    void *a, *b, *x, *bad = &arg;
    uint32_t status;
    if (c->acquireInstance(c,NULL,"table","\0A",2,CT_SHARED,0,NULL,create,drop,NULL,&bad,&status)
        || bad || status != CT_INSTANCE_FAILED)
        return c->fail(c,"creation failure");
    void *first = borrow(c,NULL,CT_SHARED,"\0A",&a);
    void *second = borrow(c,"demo.instances",CT_SHARED,"\0A",&b);
    if (!first || !second || first == second || a != b || *(int*)a != 13) return c->fail(c,"shared");
    void *alias = c->acquireInstance(c,NULL,"table","\0A",2,CT_SHARED,9,&arg,create,drop,NULL,&bad,&status);
    if (!alias || bad != a || status != CT_INSTANCE_OK) return c->fail(c,"hint changed identity");
    if (!borrow(c,NULL,CT_SHARED,"\0B",&x) || x == a) return c->fail(c,"binary key");
    if (!borrow(c,NULL,CT_EXCLUSIVE,"\0A",&x) || x == a) return c->fail(c,"mode");
    c->releaseInstance(c,second);
    c->releaseInstance(c,first);
    // Leave the two remaining leases to the call's cleanup.
    return c->object(c);
}
CTV ct_draw(CT *c, CTV values, CTV view) {
    CTMemory *outer = c->memory;
    int *scratch = outer->alloc(outer->context,sizeof(int),64);
    if (!scratch || (uintptr_t)scratch % 64) return c->fail(c,"alignment");
    *scratch = 27;
    void *a, *b, *other;
    void *first = borrow(c,NULL,CT_EXCLUSIVE,"\0A",&a);
    if (!first || !c->preview(c)) return c->fail(c,"preview");
    if (c->memory != outer || *scratch != 27) return c->fail(c,"outer allocation lost");
    void *second = borrow(c,NULL,CT_EXCLUSIVE,"\0A",&b);
    if (!second || a == b) return c->fail(c,"outer lease lost");
    c->releaseInstance(c,first);
    if (!borrow(c,NULL,CT_EXCLUSIVE,"\0A",&other) || other != a)
        return c->fail(c,"returned object not reused");
    void *pixels;
    return c->buffer(c,4,&pixels);
}
"""


def preview(work):
    display = dict(title="实例", target=MANIFEST["name"], schema=MANIFEST["schema"], **{"as": "image"})
    (work / "plugin.json").write_text(json.dumps(dict(MANIFEST, editors={"main": display})))
    (work / "plugin.c").write_text(LEASES)
    result = json.loads(run(work, "mock.py", "--draw", "--request", '{"width":1,"height":1}'))
    assert result["preview"] and result["instances"] == dict(creates=4, hits=4, destroys=4, failures=1), result
    memory = result["memory"]
    assert memory["peak"]["retainedBytes"] == 16 and memory["peak"]["bytes"] == 20
    assert memory["allocations"] == memory["releases"] == 6
    assert not any(memory["current"].values())
    return result


ACCOUNTING = r"""
#include "Cutrans.h"
#include <stdlib.h>

typedef struct {
    CTMemory *owner;
    void *known, *estimate, *unknown;
} Pool;
_Static_assert(sizeof(Pool) == 32, "test budget");

static void *create(void *arg, CTMemory *m) {
    Pool *p = m->alloc(m->context, sizeof(Pool), 256);
    if (!p || (uintptr_t)p % 256) return NULL;
    p->owner = m;
    p->known = m->external(m->context, 16, CT_EXTERNAL_KNOWN);
    p->estimate = m->external(m->context, 12, CT_EXTERNAL_ESTIMATE);
    p->unknown = m->external(m->context, 0, CT_EXTERNAL_UNKNOWN);
    if (!p->known || !p->estimate || !p->unknown) return NULL;
    // Exercise rollback of both pointers and tickets in a partial construction.
    void *optional = m->alloc(m->context, 5, 1);
    return arg ? p : optional;
}

static void *unrelated(void *arg, CTMemory *m) {
    CTMemory *other = arg;
    if (other->alloc(other->context, 65, 1) || m->alloc(m->context, 4, 3)) abort();
    return NULL;
}

static void drop(void *obj, CTMemory *m) {
    Pool *p = obj;
    if (p->owner != m) abort();
    m->free(m->context, p->unknown);
    m->free(m->context, p->estimate);
    m->free(m->context, p->known);
    m->free(m->context, p);
}

static void *acquire(CT *c, void *arg, size_t hint, void **out) {
    uint32_t status;
    void *token = c->acquireInstance(c,NULL,"pool",NULL,0,CT_SHARED,hint,arg,create,drop,NULL,out,&status);
    if (status != (hint > 64 || !arg ? CT_INSTANCE_BUDGET : CT_INSTANCE_OK)) abort();
    return token;
}

CTV ct_render(CT *c, CTV values) {
    CTMemory *scratch = c->memory;
    scratch->reportPool(scratch,100,200,50,0);
    void *ctx = scratch->context;
    if (scratch->alloc(ctx,0,1) || scratch->alloc(ctx,4,3) || scratch->alloc(ctx,4,1<<21) ||
        scratch->external(ctx,SIZE_MAX,CT_EXTERNAL_KNOWN) ||
        scratch->external(ctx,1,99) || scratch->external(ctx,1,CT_EXTERNAL_UNKNOWN) ||
        scratch->external(ctx,0,CT_EXTERNAL_KNOWN) || scratch->external(ctx,0,CT_EXTERNAL_ESTIMATE))
        return c->fail(c,"invalid request");
    // A temporary allocation can exceed the retention budget. The caller
    // intentionally leaves it for automatic cleanup at the end of each call.
    int *result = scratch->alloc(ctx,80,1<<20);
    if (!result || (uintptr_t)result % (1<<20)) return c->fail(c,"call memory");
    if (scratch->external(ctx,INT64_MAX,CT_EXTERNAL_ESTIMATE)) return c->fail(c,"total overflow");
    void *obj, *other;
    if (!c->number(c->get(c->request,"t"))) {
        if (acquire(c,result,65,&obj) || obj) return c->fail(c,"hint preflight");
        if (acquire(c,NULL,0,&obj) || obj) return c->fail(c,"construction should fail");
    }
    void *a = acquire(c,result,1,&obj);
    void *b = acquire(c,result,64,&other);
    if (!a || !b || a == b || obj != other) return c->fail(c,"shared pool");
    Pool *p = obj;
    CTMemory *m = p->owner;
    if (!c->number(c->get(c->request,"t"))) {
        uint32_t status;
        if (c->acquireInstance(c,NULL,"other",NULL,0,CT_SHARED,0,m,unrelated,drop,NULL,&other,&status)
            || other || status != CT_INSTANCE_FAILED) return c->fail(c,"another pool denied");
    }
    m->reportPool(m,1,2,0,0);
    m->reportPool(m,16,20,8,1250);
    m->reportPool(m,1,2,3,0);
    m->reportPool(m,UINT64_MAX,0,0,0);
    if (m == scratch || m->external(m->context,5,CT_EXTERNAL_ESTIMATE))
        return c->fail(c,"over budget");
    m->free(m->context,p->estimate);
    // Two consumers split a 16-byte page. Charge the backing page only.
    int *page = m->alloc(m->context,16,16);
    if (!page || m->alloc(m->context,1,1)) return c->fail(c,"growth");
    int *left = page, *right = page+2;
    left[1] = 23;
    right[0] = 19;
    *result = left[1]+right[0];
    m->free(m->context,page);
    p->estimate = m->external(m->context,12,CT_EXTERNAL_ESTIMATE);
    if (!p->estimate) return c->fail(c,"ticket not restored");
    c->releaseInstance(c,a);
    c->releaseInstance(c,b);
    CTV reply = c->object(c);
    c->put(c, reply, "sum", c->num(c,*result));
    return reply;
}
"""


def accounting(work):
    (work / "plugin.json").write_text(json.dumps(MANIFEST))
    (work / "plugin.c").write_text(ACCOUNTING)
    trial = json.loads(run(work, "mock.py", "--memory-budget", "64", "--warmup", '{"t":0}', "--request", '{"t":1}'))
    assert trial["result"] == dict(sum=42)
    assert trial["instances"] == dict(creates=1, hits=3, destroys=1, allocationDenied=7, failures=2)
    assert trial["entries"] == [dict(provider=MANIFEST["name"], kind="pool", pool=dict(
        activeBytes=16, idleBytes=20, reclaimableBytes=8, idleDelayMs=1250, reports=4))], trial
    memory = trial["memory"]
    assert memory["budgetBytes"] == 64
    assert memory["peak"] == dict(managedBytes=128, knownBytes=16, estimatedBytes=12,
                                  unknownCount=1, bytes=144, retainedBytes=64,
                                  detachedBytes=0, detachedCount=0), memory
    assert not any(memory["current"].values())
    assert memory["allocations"] == memory["releases"] == 14 and memory["denied"] == 10, memory
    return trial


STORAGE = r"""
#include "Cutrans.h"
#include <stdlib.h>

typedef struct {
    CTStorage *page, *scratch, *ticket, *unknown;
    const uint32_t *first, *second;
} Output;

static void *create(void *arg, CTMemory *m) {
    *(CTMemory **)arg = m;
    return m->alloc(m->context,16,16);
}
static void drop(void *obj, CTMemory *m) {
    m->free(m->context,obj);
}
static void *borrow(CT *c, const char *key, CTMemory **owner, void **out) {
    return c->acquireInstance(c,NULL,"page",key,1,CT_EXCLUSIVE,16,owner,create,drop,NULL,out,NULL);
}
static void finish(void *ptr) {
    Output *output = ptr;
    // Invoked after both the first instance and the call have ended.
    if (*output->first != 23 || *output->second != 19) abort();
    output->page->release(output->page->context);
    output->scratch->release(output->scratch->context);
    output->ticket->release(output->ticket->context);
    output->unknown->release(output->unknown->context);
    free(output);
}

CTV ct_render(CT *c, CTV values) {
    CTMemory *m, *s = c->memory;
    void *page, *replacement;
    void *a = borrow(c,"A",&m,&page);
    if (!a) return c->fail(c,"first page");
    uint32_t *first = page;
    *first = 23;
    if (m->retain(m->context,first+1) || s->retain(s->context,first))
        return c->fail(c,"wrong token or owner");
    CTStorage *early = m->retain(m->context,first);
    CTStorage *one = m->retain(m->context,first);
    CTStorage *two = m->retain(m->context,first);
    if (!early || !one || !two) return c->fail(c,"retain failed");
    early->release(early->context);
    c->releaseInstance(c,a);
    // A 16-byte budget forces eviction of A before allocating B.
    void *b = borrow(c,"B",&m,&replacement);
    if (!b || replacement == page) return c->fail(c,"retained page reused");
    memset(replacement,0,16);
    one->release(one->context);
    if (*first != 23) return c->fail(c,"released too early");
    uint32_t *second = s->alloc(s->context,sizeof(*second),4);
    void *ticket = s->external(s->context,12,CT_EXTERNAL_KNOWN);
    void *unknown = s->external(s->context,0,CT_EXTERNAL_UNKNOWN);
    if (!second || !ticket || !unknown) return c->fail(c,"call allocations");
    *second = 19;
    Output *output = malloc(sizeof(*output));
    if (!output) return c->fail(c,"metadata");
    *output = (Output){two,s->retain(s->context,second),s->retain(s->context,ticket),
                       s->retain(s->context,unknown),first,second};
    if (!output->scratch || !output->ticket || !output->unknown) return c->fail(c,"storage");
    s->free(s->context,ticket);
    if (s->retain(s->context,ticket)) return c->fail(c,"ticket already returned");
    // The last two call allocations are detached automatically on return.
    CTV reply = c->object(c);
    c->put(c,reply,"sum",c->num(c,*first + *second));
    CTV resource = c->resource(c,"demo.held",output,sizeof(*output),finish,NULL);
    if (!resource) { finish(output); return NULL; }
    c->put(c,reply,"output",resource);
    return reply;
}
"""


def storage(work):
    manifest = dict(MANIFEST, formats={"demo.held": dict(present="opaque")}, projection="demo.held")
    (work / "plugin.json").write_text(json.dumps(manifest))
    (work / "plugin.c").write_text(STORAGE)
    trial = json.loads(run(work, "mock.py", "--memory-budget", "16"))
    assert trial["result"] == dict(sum=42, output=dict(resource="demo.held", cost=48))
    assert trial["instances"] == dict(creates=2, hits=0, destroys=2)
    memory = trial["memory"]
    assert memory["peak"] == dict(managedBytes=36, knownBytes=12, estimatedBytes=0,
                                  unknownCount=1, bytes=48, retainedBytes=16,
                                  detachedBytes=32, detachedCount=4), memory
    assert memory["allocations"] == memory["releases"] == 5 and not memory["denied"], memory
    assert not any(memory["current"].values())
    return trial


def shrink(work):
    # A preparation step is a request. This format has no time axis.
    request = dict(type="object", fields={"last": dict(type="integer", default=8)})
    manifest = dict(MANIFEST, formats={"demo.value": dict(present="value", request=request)})
    (work / "plugin.json").write_text(json.dumps(manifest))
    (work / "plugin.zig").write_text(r"""
const ct = @import("cutrans");
const Table = struct {
    memory: *ct.Memory, bytes: ?[]u8,
    pub fn init(m: *ct.Memory, _: void) !Table {
        return .{ .memory=m, .bytes = try m.allocator().alloc(u8, 8192) };
    }
    pub fn shrink(self: *Table, m: *ct.Memory) void {
        if (self.bytes) |b| m.allocator().free(b);
        self.bytes = null;
    }
    pub fn deinit(self: *Table, m: *ct.Memory) void { self.shrink(m); }
};
export fn ct_render(raw: *ct.CT, _: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const b = ct.Pool(Table, void).borrow(c, .{.kind="table", .key=""}, {}) orelse return c.fail("borrow");
    defer b.release();
    if (b.item.bytes == null) b.item.bytes = b.item.memory.allocator().alloc(u8, 8192) catch return c.fail("rebuild");
    b.item.bytes.?[0] = 19;
    const result = c.object() orelse return null;
    if (!c.putNumber(result, "answer", @floatFromInt(b.item.bytes.?[0]))) return null;
    return result;
}
""")
    trial = json.loads(run(work, "mock.py", "--warmup", '{"last":4}', "--request", '{"last":7}', "--shrink"))
    assert trial["result"] == {"answer": 19} and trial["shrunk"] == 1 and trial["shrunkBytes"] == 8192
    assert trial["instances"] == dict(creates=1, hits=1, destroys=1)
    assert not any(trial["memory"]["current"].values())
    return trial


if __name__ == "__main__":
    report = {}
    for test in (square, preview, accounting, storage, shrink):
        with tempfile.TemporaryDirectory(dir=os.getenv("CUTRANS_SCRATCH_DIR")) as temp:
            report[test.__name__] = test(Path(temp).resolve())
    print(json.dumps(report, indent=2, ensure_ascii=False))
