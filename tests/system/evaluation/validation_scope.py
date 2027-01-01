"""Count validator entries on the far side of the LLVM bridge. Never infer them from timing."""
from collections import Counter
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services


SDK = Path(__file__).resolve().parents[3] / "sdk"
sys.path.insert(0, str(SDK))
from client import Client, ToolError


SOURCE = r"""
#include "Cutrans.h"
extern long write(int, const void *, size_t);
CTV ct_validate(CT *c, CTV v) {
    char trace[] = "validator 0\n";
    trace[10] += (int)c->number(c->get(v, "number"));
    write(2, trace, sizeof(trace)-1);
    int mode = (int)c->number(c->get(v, "mode"));
    if (mode == -1) return c->str(c, "negative");
    if (mode == -2) c->file(c, 0, "sample");
    if (mode == -3) c->progress(c, 1, "checking");
    if (mode == 3 || mode == 4) {
        CTV rows = c->get(v, "items");
        CTV row = mode == 3 ? c->byKey(rows, "b") : c->at(rows, 0);
        if (row && c->number(c->get(row, "value")) < 0)
            return c->str(c, "negative item");
    }
    if (mode == 5 && c->count(c->get(v, "items")) > 2)
        return c->str(c, "too many items");
    return 0;
}
CTV ct_render(CT *c, CTV v) { return v; }
"""


def pack(work):
    rows = [{"$id": "a"}, {"$id": "b"}]
    fields = dict(number=dict(type="integer", min=0, max=9),
                  mode=dict(type="integer"),
                  source=dict(type="ref", format="test.elements"),
                  choice=dict(type="member", source="/source", collection="items"),
                  items=dict(type="array", identity=True, default=rows,
                             items=dict(type="object", fields=dict(value=dict(type="integer")))))
    manifest = dict(abi=49, name="test.validation", title="Validation",
                    schema=dict(type="object", fields=fields),
                    projection="test.elements",
                    formats={"test.elements": dict(present="value", collections={"items": {"title": "items"}})},
                    publish=dict(items={"path": "/items"}))
    folder = work / "test.validation"
    folder.mkdir()
    (folder / "plugin.json").write_text(json.dumps(manifest))
    (folder / "plugin.c").write_text(SOURCE)
    path = work / "test.validation.cti"
    subprocess.run([sys.executable, "-B", SDK / "pack.py", folder, path], check=True, cwd=work)
    return path


def check(host, runtime, work):
    package, trace = pack(work), work / "trace.log"
    prepare_services(host, work / 'profile', runtime=runtime)
    c = Client(host, mode="isolated", home=work / "profile")
    c.env.update(HOME=str(work), TMPDIR=str(work) + "/", CUTRANS_RUNTIME=str(runtime), TRACE=str(trace))
    c.command = ["/bin/sh", "-c", 'exec "$@" 2>"$TRACE"', "mcp", *c.command]
    report = []

    def entries():
        return [int(line.split()[1]) for line in trace.read_text().splitlines()
                if line.startswith("validator ")]

    def run(op, expected=(), error=None, **args):
        args.setdefault("space", s)
        before = len(entries())
        try:
            value = c.call(op, **args)
        except ToolError as exc:
            if not error or error not in str(exc):
                raise
            value = None
        else:
            assert not error, (op, args, value)
        actual = entries()[before:]
        assert Counter(actual) == Counter(expected), (op, args, actual, expected)
        report.append(dict(op=op, validators=actual, error=error))
        return value

    def proposal(target, **changes):
        return dict(id=target, patches=[dict(op="replace", path="/" + k, value=v)
                                        for k, v in changes.items()])

    def create(number, **values):
        return run("create", [number], plugin="test.validation", values=dict(number=number, **values))["id"]

    with c:
        c.call("install", path=str(package))
        c.call("env.create", environment="test")
        s = c.call("open", environment="test")["space"]
        a, b = create(1), create(2)
        d = create(3, source=a, choice="a")
        run("create.plan", [4], plugin="test.validation", values=dict(number=4))
        run("rename", id=b, title="metadata")
        run("patch", **proposal(a, mode=0))
        run("patch", **proposal(a, items=[{"$id": "b"}, {"$id": "a"}]))
        run("patch", error="DanglingMember", **proposal(a, items=[{"$id": "b"}]))
        run("preview", **proposal(d, source=b, choice="a"))
        assert run("read", id=d, path="/source")["value"] == a
        run("patch", **proposal(d, source=b, choice="a"))
        run("delete", error="MissingComposition", id=b)
        run("batch", [1, 2], edits=[proposal(a, source=d), proposal(b, mode=1), proposal(a, mode=2)])
        run("batch", error="ReferenceCycle", edits=[proposal(b, source=a), proposal(d, mode=5)])
        run("patch", [1], error="negative", **proposal(a, mode=-1))
        for mode in (-2, -3):
            run("patch", [1], error="InvalidValidationCallback", **proposal(a, mode=mode))
        assert run("read", id=a, path="/mode")["value"] == 2
        run("delete", id=a)
        # A conditional branch reads a particular row only when mode == 3.
        # Reorder and edits to its sibling keep that proof valid. A missing
        # key also matters, including when the key comes back later.
        k = create(6, mode=3)
        x, y = {"$id": "a", "value": -1}, {"$id": "b", "value": 0}
        bad = dict(y, value=-1)
        run("patch", **proposal(k, items=[x, y]))
        run("patch", **proposal(k, items=[y, x]))
        run("patch", [6], error="negative item", **proposal(k, items=[x, bad]))
        run("patch", [6], **proposal(k, items=[x]))
        run("patch", [6], error="negative item", **proposal(k, items=[x, bad]))
        run("patch", [6], **proposal(k, mode=4, items=[y, x]))
        run("patch", [6], error="negative item", **proposal(k, items=[x, y]))
        run("patch", [6], **proposal(k, mode=5))
        run("patch", **proposal(k, items=[x, y]))
        run("patch", [6], error="too many items", **proposal(k, items=[x, y, {"$id": "z"}]))
        run("delete", id=k)
        other = c.call("blank")["space"]
        run("create", [5], space=other, plugin="test.validation", values=dict(number=5))
        run("env.copy", [2, 3], space=other, **{"from": s, "roots": [d]})
        run("close")
        before = len(entries())
        s = c.call("open", environment="test")["space"]
        assert sorted(entries()[before:]) == [2, 3]
        report.append(dict(op="reopen", validators=entries()[before:]))
        run("patch", **proposal(d, items=[{"$id": "b"}]))
        run("patch", [3], error="negative", **proposal(d, mode=-1))
    return report


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        results = check(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), Path(tmp))
        (Path(os.environ["CUTRANS_PROOF_DIR"]) / "validation-scope.json").write_text(json.dumps(results, indent=2))
        print(f"{len(results)} validation scope checks passed")
