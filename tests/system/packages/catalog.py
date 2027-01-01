"""Exercise local and forwarded public collections with independent C packages."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services
import disk

ROOT = Path(__file__).resolve().parents[3]

# All three clients (render, the local selector and the remote catalog query)
# observe the half-open window [10, 20). Its public column has a different
# name from the producer's private one.
WINDOW = r"""
#include "Cutrans.h"
static CTV window(CT *c, const char *field) {
    CTV q=c->object(c);
    c->put(c,q,"field",c->str(c,field));
    c->put(c,q,"from",c->num(c,10));
    c->put(c,q,"until",c->num(c,20));
    return q;
}
"""

PRODUCER = WINDOW + r"""
CTV ct_render(CT *c, CTV v) {
    CTV out=c->object(c);
    CTV q=window(c,"raw");
    CTV keys=c->get(c->request,"keys");
    if (keys) c->put(c,q,"keys",keys);
    c->put(c,out,"keys",c->selectKeys(c,"/rows",q));
    return out;
}
"""

RELAY = r"""
#include "Cutrans.h"
CTV ct_render(CT *c, CTV v) {
    return c->read(c,c->number(c->get(v,"input")),c->request);
}
"""

CONSUMER = WINDOW + r"""
CTV ct_render(CT *c, CTV v) {
    CTV out=c->object(c);
    uint64_t source=c->number(c->get(v,"source"));
    c->put(c,out,"rows",c->catalogQuery(c,source,"nodes",window(c,"height")));
    c->put(c,out,"full",c->num(c,c->count(c->catalog(c,source,"nodes"))));
    if (c->number(c->get(c->request,"catalogOnly"))) return out;
    CTV req=c->object(c), keys=c->array(c);
    c->append(c,keys,c->str(c,"a"));
    c->put(c,req,"keys",keys);
    c->put(c,out,"sample",c->read(c,source,req));
    size_t n=0;
    const unsigned char *p=c->data(c->asset(c,c->number(c->get(v,"file"))),&n);
    c->put(c,out,"byte",c->num(c,n?p[n-1]:0));
    return out;
}

CTV ct_action(CT *c, const char *name, CTV v, CTV args) {
    CTV out=c->clone(c,v);
    if (!strcmp(name,"catalog") || !strcmp(name,"local")) {
        uint64_t source=c->number(c->get(v,"source"));
        CTV rows=!strcmp(name,"catalog")
            ? c->catalogQuery(c,source,"nodes",window(c,"height"))
            : c->get(c->read(c,source,NULL),"keys");
        c->put(c,out,"same",c->num(c,c->count(rows)));
        return out;
    }
    if (!strcmp(name,"undeclared")) {
        c->asset(c,c->number(c->get(v,"same")));
        return out;
    }
    void *buf;
    CTV bytes=c->buffer(c,4,&buf);
    if (!buf) return NULL;
    memcpy(buf,"BLIP",4);
    uint64_t stored=c->store(c,"sample",bytes);
    c->put(c,out,"file",c->num(c,stored));
    c->put(c,out,"same",c->num(c,stored));
    return out;
}
"""


def obj(**fields):
    return dict(type="object", fields=fields)


def fixtures(tmp, sdk):
    def package(name, source, **manifest):
        directory = tmp / name
        directory.mkdir()
        (directory / "plugin.c").write_text(source)
        (directory / "plugin.json").write_text(json.dumps(dict(abi=49, name=name, title=name, **manifest)))
        archive = tmp / (name + ".cti")
        libs = [arg for dep in manifest.get("requires", []) for arg in ("--lib", tmp / dep)]
        subprocess.run([sys.executable, "-B", sdk / "pack.py", directory, archive, *libs],
                       cwd=tmp, check=True, stdout=subprocess.DEVNULL)
        return str(archive)

    row = obj(title=dict(type="string"), group=dict(type="local", target="/rows"),
              raw=dict(type="number"), secret=dict(type="number"))
    nodes = dict(title="Nodes", hierarchy=True, fields=dict(height=dict(type="number")))
    request = obj(keys=dict(type="array", items=dict(type="string")))
    producer = package("cat.source", PRODUCER, projection="cat.source",
                       formats={"cat.source": dict(present="value", collections=dict(nodes=nodes), request=request)},
                       publish=dict(nodes=dict(path="/rows", parent="group", fields=dict(height="raw"))),
                       schema=obj(rows=dict(type="array", identity=True, label="title", items=row)))
    relay = package("cat.relay", RELAY, projection="cat.source", requires=["cat.source"],
                    publish=dict(nodes=dict(source="/input")),
                    schema=obj(input=dict(type="ref", format="cat.source", required=True)))
    selector = dict(args=obj(), background=True)
    consumer = package("cat.sink", CONSUMER, projection="cat.sink", requires=["cat.source"],
                       formats={"cat.sink": dict(present="value", request=obj(catalogOnly=dict(type="boolean")))},
                       schema=obj(source=dict(type="ref", format="cat.source"), file=dict(type="asset"),
                                  choice=dict(type="member", source="/source", collection="nodes"),
                                  same=dict(type="integer")),
                       actions=dict(write=dict(title="Write", args=obj()),
                                    undeclared=dict(title="Undeclared", args=obj()),
                                    job=dict(title="Job", background=True, args=obj()),
                                    local=dict(title="Local", **selector),
                                    catalog=dict(title="Catalog", **selector)))
    return producer, relay, consumer


def exercise(exe, runtime, tmp):
    sdk = tmp / "sdk"
    sdk.mkdir()
    for directory in ("validator", "tools"):
        shutil.copytree(ROOT / "sdk" / directory, sdk / directory)
    (sdk / "api").mkdir()
    for name in ("client.py", "pack.py", "api/Cutrans.h"):
        (sdk / name).write_bytes((ROOT / "sdk" / name).read_bytes())
    os.environ.update(HOME=str(tmp), TMPDIR=str(tmp) + "/", CUTRANS_RUNTIME=str(runtime))
    sys.path.insert(0, str(sdk))
    from client import Client, ToolError

    archives = fixtures(tmp, sdk)
    home = tmp / "home"
    report = dict(calls=0, binary=hashlib.sha256(exe.read_bytes()).hexdigest(), rejected=[],
                  runtime=hashlib.sha256(runtime.read_bytes()).hexdigest())

    def call(op, **kw):
        report["calls"] += 1
        return client.call(op, space=space, **kw)

    def fail(op, expected, **kw):
        before = call("state")
        call("env.flush")
        kept = disk.files(saved)
        try:
            call(op, **kw)
        except ToolError as error:
            assert error.payload["err"] == expected, error
        else:
            raise AssertionError(("Accepted invalid operation", op, kw))
        assert call("state") == before and disk.files(saved) == kept
        report["rejected"].append(expected)

    def start(name):
        job = call("job.start", id=consumer, name=name, args={})["job"]
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            status = call("job.status", job=job)
            if status["status"] == "ready":
                assert not status["stale"], status
                return job
            assert status["status"] in ("queued", "running"), status
            time.sleep(0.03)
        raise AssertionError(("Job timed out", name))

    def observation():
        return call("observe", id=consumer)["value"]

    def change(path, value):
        call("patch", id=producer, patches=[dict(op="replace", path=path, value=value)])

    prepare_services(exe, home, runtime=runtime)
    with Client(exe, home=home, mode="isolated") as client:
        for file in archives:
            client.call("install", path=file)
        client.call("env.create", environment="check")
        space = client.call("open", environment="check")["space"]
        saved = home / "Environments/check"
        path = tmp / "data.bin"
        data = bytes([0, 255, 19, 170])
        path.write_bytes(data)
        asset = call("asset.import", path=str(path))["id"]
        path.unlink()
        rows = [{"$id": k, "title": k.upper(), "group": "r" if k != "r" else "", "raw": val, "secret": 123}
                for k, val in zip("rbae", [0, 10, 19.5, 20])]
        producer = call("create", plugin="cat.source", values=dict(rows=rows))["id"]
        consumer = call("create", plugin="cat.sink", values=dict(source=producer, file=asset))["id"]
        revision = call("state")["revision"]
        query = {"field": "height", "parent": "r", "keys": ["e", "a", "missing", "b"], "from": 10, "until": 20}
        catalog = call("catalog", id=producer, collection="nodes", revision=revision, query=query)
        report["selected"] = catalog["items"]
        assert catalog["items"] == [{"$id": "b", "parent": "r", "height": 10, "name": "B"},
                                    {"$id": "a", "parent": "r", "height": 19.5, "name": "A"}]
        assert call("observe", id=producer)["value"] == dict(keys=["b", "a"])
        assert observation() == dict(sample=dict(keys=["a"]), byte=170, rows=catalog["items"], full=4)
        fail("catalog", "StaleRevision", id=producer, collection="nodes", revision=revision-1)
        fail("catalog", "InvalidNumericField", id=producer, collection="nodes", query=dict(field="secret"))
        fail("asset.delete", "MissingAsset", id=asset)
        assert "data" not in call("state")["assets"][str(asset)]
        assert "data" not in call("assets")["items"][0]
        call("asset.export", path=str(path), id=asset)
        assert path.read_bytes() == data
        fail("asset.export", "PathAlreadyExists", path=str(path), id=asset)

        def relay(source):
            return call("create", plugin="cat.relay", values=dict(input=source))["id"]

        first, twin = relay(producer), relay(producer)
        second = relay(first)
        call("patch", id=consumer, patches=[dict(op="replace", path="/source", value=second)])
        routed = call("catalog", id=second, collection="nodes", query=query)
        assert routed["items"] == catalog["items"] and routed["id"] == second
        fail("catalog", "InvalidNumericField", id=second, collection="nodes", query=dict(field="secret"))
        probe = call("observe", id=consumer, request=dict(catalogOnly=True), stats=True)
        assert probe["value"] == dict(rows=catalog["items"], full=4)
        assert probe["stats"]["renders"] == 1 and [s["id"] for s in probe["stats"]["samples"]] == [consumer]
        assert observation() == dict(sample=dict(keys=["a"]), byte=170, rows=catalog["items"], full=4)
        candidates = call("candidates", id=consumer, path="/choice")
        assert candidates["kind"] == "member" and candidates["items"][1:] == [
            dict(value=r["$id"], label=r["title"]) for r in rows]
        report["forwarded"] = dict(chain=[second, first, producer], catalogOnlySamples=probe["stats"]["samples"],
                                   candidates=candidates["items"])

        # One background action reads only the ordered selected keys. The
        # second reads the same subset as descriptors, including its labels.
        checks = {"selectKeys": start("local"), "catalogQuery": start("catalog")}
        report["stale"] = {}

        def stale(reason, local=False, catalog=False):
            actual = {key: call("job.status", job=j)["stale"] for key, j in checks.items()}
            assert actual == dict(selectKeys=local, catalogQuery=catalog), (reason, actual)
            report["stale"][reason] = actual

        # Same direct source, same producer, same descriptors. Changing
        # only an intermediate occurrence still invalidates both jobs.
        call("patch", id=second, patches=[dict(op="replace", path="/input", value=twin)])
        assert call("catalog", id=second, collection="nodes", query=query)["items"] == catalog["items"]
        stale("intermediateChanged", local=True, catalog=True)
        call("undo")
        stale("intermediateRestored")
        change("/rows/@b/secret", 17)
        stale("private")
        change("/rows/@e/title", "unselected")
        stale("outside")
        change("/rows/@b/title", "selected")
        stale("rename", catalog=True)
        fail("job.commit", "StaleJob", job=checks["catalogQuery"])
        change("/rows/@b/raw", 20)
        stale("removed", local=True, catalog=True)
        call("undo")
        call("undo")
        now = call("read", id=producer, path="/rows")["value"]
        change("/rows", [now[3], now[1], now[2], now[0]])
        stale("relativeOrderPreserved")
        change("/rows", [now[3], now[2], now[1], now[0]])
        stale("relativeOrderChanged", local=True, catalog=True)
        call("undo")
        stale("restored")
        for key in checks.values():
            call("job.discard", job=key)

        call("patch", id=consumer, patches=[dict(op="replace", path="/choice", value="b")])
        fail("patch", "DanglingMember", id=producer, patches=[dict(op="remove", path="/rows/@b")])
        call("action", id=consumer, name="write", args={})
        assert observation()["byte"] == 80 and len(call("assets")["items"]) == 2
        call("undo")
        assert observation()["byte"] == 170 and len(call("assets")["items"]) == 1
        call("redo")
        assert observation()["byte"] == 80
        job = start("job")
        assert len(call("assets")["items"]) == 2
        collision = call("asset.import", path=str(path))["id"]
        call("job.commit", job=job)
        values = call("read", id=consumer)["value"]
        assert values["same"] == collision and values["file"] == collision+1, (values, collision)
        report["adoption"] = dict(concurrentId=collision, asset=values["file"], integer=values["same"])
        # An existing integer ID grants no access to a different asset.
        fail("action", "UndeclaredAsset", id=consumer, name="undeclared", args={})
        assert observation()["byte"] == 80
        call("asset.delete", id=asset)
        assert len(call("assets")["items"]) == 3
        call("close")

    with Client(exe, home=home, mode="isolated") as client:
        space = client.call("open", environment="check")["space"]
        assert observation()["byte"] == 80
        assert call("read", id=consumer, path="/choice")["value"] == "b"
        assert call("catalog", id=second, collection="nodes", query=query)["items"] == catalog["items"]
        out = tmp / "adopted.bin"
        call("asset.export", path=str(out), id=values["file"])
        assert out.read_bytes() == b"BLIP"
        report["reopened"] = True
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host", type=Path)
    parser.add_argument("runtime", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as work:
        report = exercise(args.host.resolve(), args.runtime.resolve(), Path(work))
    text = json.dumps(report, ensure_ascii=False, indent=2)
    (Path(os.environ["CUTRANS_PROOF_DIR"]) / "catalog-mcp.json").write_text(text + "\n")
    print(text)


if __name__ == "__main__":
    main()
