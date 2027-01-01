"""The same MCP edits with and without reusable projection samples.

The test-only C package reports entry markers on stderr, never in a projection.
An independent expected value catches a shared bug in both paths. The markers
distinguish a cache hit from an unnecessary recomputation with the same answer.
"""
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services

ROOT = Path(__file__).resolve().parents[3]
PACKAGE = "trace.rows"
SOURCE = r'''
#include "Cutrans.h"
extern long write(int, const void *, size_t);
#define NOTE(s) write(2, "trace:" s "\n", sizeof("trace:" s "\n") - 1)

CTV ct_render(CT *c, CTV v) {
    if (c->get(c->request,"demand")) return c->fail(c,"demand reached projection");
    if (c->number(c->get(v,"source"))) {
        NOTE("parent");
        CTV part = c->read(c,c->number(c->get(v,"source")),NULL);
        if (!part) return NULL;
        CTV result = c->object(c);
        c->put(c,result,"n",c->num(c,2*c->number(c->get(part,"n"))));
        return result;
    }
    if (c->number(c->get(v,"keep"))) {
        CTV n = c->get(c->state,"kept"), result = c->object(c);
        if (!n) {
            NOTE("cold");
            CTV row = c->byKey(c->get(v,"rows"),"a");
            n = c->num(c,c->number(c->get(row,"n")));
            c->put(c,c->state,"kept",n);
        } else {
            NOTE("warm");
        }
        c->put(c,result,"n",n);
        return result;
    }
    NOTE("leaf");
    int t = (int)c->number(c->get(c->request,"t"));
    if (t==1) return c->clone(c,v);
    CTV rows = c->get(v,"rows"), result = c->object(c);
    if (t==4) return c->clone(c,c->byKey(rows,"a"));
    if (t==5) {
        c->put(c,result,"n",c->num(c,c->count(rows)));
        return result;
    }
    CTV row = t==2 ? c->at(rows,0) : c->byKey(rows,t==3?"missing":"a");
    // Forward a borrowed leaf without decoding the number.
    c->put(c,result,"n",row ? c->get(row,"n") : c->num(c,-1));
    return result;
}
'''


def build(work, sdk):
    src = work / "plugin"
    src.mkdir()
    row = dict(type="object", fields=dict(n=dict(type="integer"), name=dict(type="string")))
    spec = dict(name=PACKAGE, abi=46, title="读取依赖探针", projection="trace.value",
                formats={"trace.value": dict(present="value", request=dict(type="object", fields={"t":dict(type="number")}))},
                schema=dict(type="object", fields=dict(
                    source=dict(type="ref", format="trace.value"),
                    keep=dict(type="boolean"), note=dict(type="string"),
                    rows=dict(type="array", identity=True, items=row))))
    (src/"plugin.json").write_text(json.dumps(spec))
    (src/"plugin.c").write_text(SOURCE)
    path = work / "plugin.cti"
    subprocess.run([sys.executable, "-B", sdk/"pack.py", src, path], check=True, cwd=work)
    return path


def exercise(work, host, runtime, archive, enabled):
    from client import Client
    profile = work/("on" if enabled else "off")
    profile.mkdir()
    log = profile/"events.txt"
    prepare_services(host, profile / 'home', runtime=runtime)
    client = Client(host, home=profile/"home", mode="isolated")
    client.env.update(HOME=str(profile), CFFIXED_USER_HOME=str(profile), TMPDIR=str(profile)+"/",
                      CUTRANS_PROJECTION_CACHE=str(int(enabled)), CUTRANS_LOG=str(log),
                      CUTRANS_RUNTIME=str(runtime))
    client.command = ["/bin/sh", "-c", 'exec "$@" 2>"$CUTRANS_LOG"', "mcp", *client.command]

    def events():
        return [s[6:] for s in log.read_text().splitlines() if s.startswith("trace:")]

    records = {}
    with client as c:
        c.call("install", path=str(archive))
        space = c.call("blank")["space"]

        def call(op, **args):
            return c.call(op, space=space, **args)

        def create(**values):
            return call("create", plugin=PACKAGE, values=values)["id"]

        def replace(path, value, target=None):
            call("patch", id=target or leaf, patches=[dict(op="replace", path=path, value=value)])

        def sample(case, target, t, expected, markers, observer="one", demand="exact"):
            n = len(events())
            result = call("observe", id=target, observer=observer, viewId="sample",
                          request=dict(t=t), demand=demand)["value"]
            assert result == expected, (case, enabled, result, expected)
            delta = events()[n:]
            if enabled:
                assert delta == markers, (case, delta, markers)
            else:
                assert delta and (target != parent or delta == ["parent", "leaf"]), (case, delta)
            records[case] = dict(value=result, callbacks=delta, demand=demand)

        rows = [{"$id":"a","n":7,"name":"A"}, {"$id":"b","n":9,"name":"B"}]
        leaf = create(rows=rows)
        parent = create(source=leaf)
        kept = create(rows=rows, keep=True)
        sample("leaf", leaf, 0, {"n":7}, ["leaf"])
        sample("another observer", leaf, 0, {"n":7}, [], "two")
        # Demand governs who waits. Changing it must not change the value or cache key.
        sample("latest reuses exact", leaf, 0, {"n":7}, [], "two", demand="latest")
        sample("latest cold", leaf, 6, {"n":7}, ["leaf"], demand="latest")
        sample("exact reuses latest", leaf, 6, {"n":7}, [], "two")
        sample("parent built on cached leaf", parent, 0, {"n":14}, ["parent"])
        sample("first position", leaf, 2, {"n":7}, ["leaf"])
        sample("missing", leaf, 3, {"n":-1}, ["leaf"])
        sample("row", leaf, 4, rows[0], ["leaf"])
        sample("count", leaf, 5, {"n":2}, ["leaf"])
        replace("/rows", rows[::-1])
        sample("parent after reorder", parent, 0, {"n":14}, [])
        sample("first after reorder", leaf, 2, {"n":9}, ["leaf"])
        sample("count after reorder", leaf, 5, {"n":2}, [])
        replace("/rows/@a/n", 8)
        sample("changed lower input", parent, 0, {"n":16}, ["parent", "leaf"])
        sample("changed row", leaf, 4, dict(rows[0], n=8), ["leaf"])
        call("undo")
        sample("undo", parent, 0, {"n":14}, [])
        call("redo")
        sample("redo", parent, 0, {"n":16}, [])
        replace("/rows/@a/n", 7)
        sample("manual restore", parent, 0, {"n":14}, [])
        replace("/rows/@a/name", "edited")
        sample("selected row metadata", parent, 0, {"n":14}, [])
        sample("cloned row metadata", leaf, 4, dict(rows[0], name="edited"), ["leaf"])
        replace("/rows", [*rows, {"$id":"missing","n":12,"name":"C"}])
        sample("appeared", leaf, 3, {"n":12}, ["leaf"])
        sample("new count", leaf, 5, {"n":3}, ["leaf"])
        original = call("read", id=leaf)["value"]
        sample("full clone", leaf, 1, original, ["leaf"])
        replace("/note", "changed")
        sample("full clone after edit", leaf, 1, dict(original,note="changed"), ["leaf"])
        # The first value after retargeting is identical. Only subsequent edits
        # can show which of the two compositions the parent depends on now.
        alternate = create(rows=rows)
        replace("/source", alternate, parent)
        sample("same value from another source", parent, 0, {"n":14}, ["parent", "leaf"])
        replace("/rows/@a/n", 31)
        sample("detached source edited", parent, 0, {"n":14}, [])
        replace("/rows/@a/n", 13, alternate)
        sample("replacement source edited", parent, 0, {"n":26}, ["parent", "leaf"])
        replace("/source", leaf, parent)
        sample("return to changed original", parent, 0, {"n":62}, ["parent", "leaf"])
        replace("/rows/@a/n", 7)
        sample("restore original source and input", parent, 0, {"n":14}, [])
        sample("state first", kept, 0, {"n":7}, ["cold"])
        sample("state next", kept, 1, {"n":7}, ["warm"])
        replace("/rows/@a/n", 8, kept)
        sample("state history invalidated", kept, 1, {"n":8}, ["cold"])
        call("undo")
        sample("undo state", kept, 1, {"n":7}, [])
        other_space = c.call("blank")["space"]
        space = other_space
        same = create(rows=[dict(rows[0],n=25)])
        assert same == leaf
        sample("same id in new space", same, 0, {"n":25}, ["leaf"])
    return dict(callbacks=len(events()), records=records)


if __name__ == "__main__":
    host, runtime = (Path(i).resolve() for i in sys.argv[1:3])
    sdk = Path(sys.argv[3]).resolve() if len(sys.argv)>3 else ROOT/"sdk"
    sys.path.insert(0, str(sdk))
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as directory:
        work = Path(directory)
        package = build(work, sdk)
        evidence = dict(host=sha256(host.read_bytes()).hexdigest(),
                        package=sha256(package.read_bytes()).hexdigest(),
                        enabled=exercise(work,host,runtime,package,True),
                        disabled=exercise(work,host,runtime,package,False))
        def values(run):
            return {k:v["value"] for k,v in evidence[run]["records"].items()}
        assert values("enabled") == values("disabled")
        evidence["cases"] = len(values("enabled"))
        assert evidence["enabled"]["callbacks"] < evidence["disabled"]["callbacks"]
        (Path(os.environ["CUTRANS_PROOF_DIR"])/"auto-reads.json").write_text(
            json.dumps(evidence, ensure_ascii=False, indent=2)+"\n")
        print("PASS", evidence["cases"], "requests, callbacks",
              evidence["disabled"]["callbacks"], "uncached,", evidence["enabled"]["callbacks"], "cached")
