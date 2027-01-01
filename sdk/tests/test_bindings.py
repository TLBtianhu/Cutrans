"""Run the public three-package example, switch the backend and exercise ABI errors."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


SDK = Path(__file__).resolve().parents[1]


def run(program, source, *args, error=None):
    cmd = [sys.executable, "-B", SDK / program, source, *args]
    app = subprocess.run(cmd, cwd=source.parent, text=True, capture_output=True, timeout=120)
    if error:
        assert app.returncode == 1 and error in app.stderr, (cmd, app.stderr, app.stdout)
        return
    assert app.returncode == 0, (cmd, app.stderr)
    if program == "mock.py":
        return json.loads(app.stdout)


def replace(work):
    query, lookup, table = [Path(shutil.copytree(SDK / "example" / name, work / name))
                            for name in ("demo.query", "demo.lookup", "demo.table")]
    libs = ["--lib", lookup, "--lib", table]
    before = work / "before.cti"
    after = work / "after.cti"
    run("pack.py", query, before, *libs)
    first = run("mock.py", query, *libs, "--warmup", "{}")
    assert first["instances"] == dict(creates=1, hits=1, destroys=1), first
    assert first["entries"] == [dict(provider="demo.table", kind="squares", pool=None)], first
    assert first["memory"]["peak"]["retainedBytes"] == 1024 and not any(first["memory"]["current"].values())
    private = run("mock.py", query, *libs, "--memory-budget", "0")
    assert not private["entries"] and not private["instances"]["creates"], private

    # Change the library's private dependency to a direct calculation, using
    # dynamic lookup at both edges. The query package stays byte-for-byte intact.
    backend = work / "demo.direct"
    backend.mkdir()
    (backend / "plugin.json").write_text(json.dumps(dict(abi=49, name=backend.name, title="直接计算")))
    (backend / "plugin.zig").write_text("""
const ct = @import("cutrans");
export fn square(raw: *ct.CT, index: u8) ct.Value {
    const c = ct.Call{ .raw = raw };
    const result = c.object() orelse return null;
    if (!c.putNumber(result, "value", @floatFromInt(@as(u32, index) * index))) return null;
    return result;
}
""")
    declaration = json.loads((lookup / "plugin.json").read_text())
    declaration["requires"] = [backend.name]
    del declaration["link"]
    (lookup / "plugin.json").write_text(json.dumps(declaration))
    (lookup / "plugin.zig").write_text("""
const ct = @import("cutrans");
const Square = *const fn (*ct.CT, u8) callconv(.c) ct.Value;
export fn lookup(raw: *ct.CT, index: u8) ct.Value {
    const c = ct.Call{ .raw = raw };
    const backend = c.bind("demo.direct", "square") orelse return null;
    return backend.function(Square)(backend.call.raw, index);
}
""")
    libs = ["--lib", lookup, "--lib", backend]
    run("pack.py", query, after, *libs)
    assert before.read_bytes() == after.read_bytes()
    second = run("mock.py", query, *libs)
    assert first["result"] == private["result"] == second["result"] == dict(value=169), second
    assert "instances" not in second
    return dict(sha256=hashlib.sha256(before.read_bytes()).hexdigest(), first=first, second=second)


ABI = r"""
#include "Cutrans.h"
#include <stdlib.h>
static void *build(void *arg, CTMemory *m) {
    return m->alloc(m->context, 4, 4);
}
static void drop(void *obj, CTMemory *m) {
    m->free(m->context, obj);
}
static int borrow(CT *c, const char *provider) {
    void *obj = c;
    uint32_t status = 123;
    void *lease = c->acquireInstance(c,provider,"shared",NULL,0,CT_SHARED,4,NULL,build,drop,NULL,&obj,&status);
    if (!lease && (obj || status != CT_INSTANCE_INVALID)) abort();
    if (lease && (!obj || status != CT_INSTANCE_OK)) abort();
    return lease != NULL;
}
CTV nested(CT *c, CT *parent) {
    if (c->request != parent->request || c->state != parent->state || c->memory != parent->memory)
        return c->fail(c,"call resources split");
    const char *digest = c->fileDigest(c,NULL,"sample");
    if (!digest || !borrow(c,NULL)) return c->fail(c,"missing owner");
    c->put(c,c->state,"sample",c->str(c,digest));
    return c->state;
}
typedef CTV (*Nested)(CT *, CT *);
CTV ct_render(CT *c, CTV values) {
    CT *bound = c;
    switch ((int)c->number(c->get(values,"mode"))) {
        case 1: borrow(c,"demo.table"); break;
        case 2: c->symbol(c,"demo.table","square",&bound); if (bound) abort(); break;
        case 3: c->linked(c,"demo.lookup"); break;
        case 4: c->file(c,"demo.table","sample"); break;
        case 5: c->symbol(c,"demo.lookup","nested",NULL); break;
        case 6: c->symbol(c,"demo.lookup","bad-name",&bound); if (bound) abort(); break;
        case 7: c->symbol(c,"demo.lookup","missing_entry",&bound); if (bound) abort(); break;
        default: {
            Nested fn = c->symbol(c,"demo.lookup","nested",&bound);
            if (!fn || !bound || !fn(bound,c)) return NULL;
            const char *direct = c->fileDigest(c,"demo.lookup","sample");
            if (!direct || strcmp(direct,c->text(c->get(c->state,"sample")))) return c->fail(c,"wrong file");
            fn = c->symbol(c,"demo.query","nested",&bound);
            if (!fn || !bound || !fn(bound,c)) return NULL;
            if (!strcmp(direct,c->text(c->get(c->state,"sample")))) return c->fail(c,"wrong self");
            if (!borrow(c,"demo.lookup")) return NULL;
        }
    }
    // A dependency violation must fail the invocation even when the caller
    // ignores the error and supplies a syntactically valid fallback.
    return c->object(c);
}
"""


def errors(work):
    query, lookup, table = [work / name for name in ("demo.query", "demo.lookup", "demo.table")]
    for path in (query, lookup):
        path.mkdir()
        (path / "files").mkdir()
        (path / "files/sample").write_text(path.name)
    source = dict(abi=49, name=query.name, title="调用方", requires=[lookup.name],
                  schema=dict(type="object", fields=dict(mode=dict(type="integer", default=0))),
                  formats={"demo.result": dict(present="value")}, projection="demo.result")
    (query / "plugin.json").write_text(json.dumps(source))
    (query / "plugin.c").write_text(ABI)
    (lookup / "plugin.json").write_text(json.dumps(dict(abi=49, name=lookup.name, title="库", requires=[table.name])))
    (lookup / "plugin.c").write_text(ABI.split("typedef CTV (*Nested)")[0])
    shutil.copytree(SDK / "example" / table.name, table)
    libs = ["--lib", lookup, "--lib", table]
    result = run("mock.py", query, *libs, "--warmup", "{}")
    assert result["instances"] == dict(creates=2, hits=4, destroys=2), result
    assert {item["provider"] for item in result["entries"]} == {query.name, lookup.name}
    assert not any(result["memory"]["current"].values())

    editor = work / "demo.preview"
    editor.mkdir()
    panel = dict(target=query.name, title="预览", schema=dict(type="object", fields={}), **{"as": "image"})
    (editor / "plugin.json").write_text(json.dumps(dict(abi=49, name=editor.name, title="编辑器",
                                                      requires=[query.name], editors=dict(main=panel))))
    (editor / "plugin.c").write_text(ABI.split("CTV nested(")[0] + r"""
CTV ct_draw(CT *c, CTV values, CTV view) {
    if (!borrow(c,NULL) || !c->preview(c) || !borrow(c,NULL)) return c->fail(c,"preview scope");
    void *pixels;
    return c->buffer(c,4,&pixels);
}
""")
    preview = run("mock.py", editor, "--lib", query, *libs, "--draw", "--request", '{"width":1,"height":1}')
    assert preview["preview"] and preview["instances"] == dict(creates=3, hits=2, destroys=3), preview
    assert {item["provider"] for item in preview["entries"]} == {editor.name, query.name, lookup.name}
    assert not any(preview["memory"]["current"].values())

    checks = ["UndeclaredDependency"] * 4 + ["MissingBoundCall", "InvalidSymbol", "MissingSymbol"]
    for mode, reason in enumerate(checks, 1):
        run("mock.py", query, *libs, "--values", json.dumps(dict(mode=mode)), error=reason)
    return dict(shared=result, preview=preview, rejected=checks)


if __name__ == "__main__":
    report = {}
    for test in (replace, errors):
        with tempfile.TemporaryDirectory(dir=os.getenv("CUTRANS_SCRATCH_DIR")) as tmp:
            report[test.__name__] = test(Path(tmp).resolve())
    print(json.dumps(report))
