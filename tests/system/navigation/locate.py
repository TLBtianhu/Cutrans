"""Reference resolution through MCP, using a package with no usable renderer."""
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services


OFFSET = r"""
#include "Cutrans.h"
double probe_shift(CT *c, double t) {
    if (t < 0) c->progress(c,.5,"not allowed in a location helper");
    return t + 3;
}
"""

PLUGIN = r"""
#include "media/Location.h"
extern double probe_shift(CT *, double);
CTV ct_render(CT *c, CTV values) {
    return c->fail(c, "unexpected render");
}
CTV ct_locate(CT *c, CTV values) {
    CTV q=c->request, list=c->array(c), point=c->object(c), p=ct_location_hit(c,point);
    CTV input=ct_media_position(c);
    if (!input) return c->fail(c,"invalid media parameters");
    const char *path=c->text(c->get(q,"path"));
    const char *branch=c->text(c->get(q,"branch"));
    const char *signal=c->text(c->get(input,"signal"));
    if (!signal) signal="image";
    if (c->state || !path || !c->get(q,"reverse") || !c->get(q,"position") || c->get(q,"t"))
        return c->fail(c,"state leak or missing defaults");
    if (branch && strcmp(branch,"left") && strcmp(branch,"right")) return list;
    int right=!strcmp(path,"/tracks/@b/source");
    double t=c->number(c->get(input,"t")), rate=c->number(c->get(input,"rate"));
    if (!rate) rate=48000;
    if (t==-1) c->read(c,1,NULL);
    if (t==-2) c->store(c,"invalid",NULL);
    if (t==-3) return p;
    if (t==-4) c->put(c,p,"source",c->num(c,1));
    if (t==-5) c->put(c,p,"position",c->num(c,-100));
    if (t==-6) c->put(c,p,"confirm",c->num(c,2));
    if (t==-7) c->put(c,p,"member",c->str(c,"@invalid"));
    if (t==-8) c->put(c,p,"branch",c->str(c,""));
    if (t==-9) c->put(c,p,"branch",c->str(c,"right"));
    if (t==-10) c->put(c,values,"bad",c->num(c,99));
    if (t==-11) c->asset(c,1);
    if (t==-12) c->preview(c);
    if (t==-13) c->catalog(c,1,"rows");
    if (t==-14) c->put(c,q,"t",c->num(c,99));
    if (t==-15) c->put(c,p,"member",ct_location_member(c,"rows",c->str(c,"")));
    if (t==-16) return c->fail(c,"bad map");
    if (t==-17) c->file(c,NULL,"query.bin");
    if (t==-18 || t==9) {
        CT *bound = NULL;
        double (*shift)(CT *, double) = c->symbol(c,"probe.offset","probe_shift",&bound);
        if (!shift || !bound) return c->fail(c,"no dynamic helper");
        t = shift(bound, t);
    }
    if (t==-30 || t==10) {
        CT *bound = c->linked(c,"probe.offset");
        if (!bound) return c->fail(c,"no linked helper");
        t = probe_shift(bound, t);
    }
    if (t==-19) {
        void *bytes;
        c->put(c,point,"binary",c->buffer(c,4,&bytes));
    }
    if (t==-20) c->put(c,p,"member",ct_location_member(c,"rows",c->str(c,"a")));
    if (t==-21) c->put(c,p,"member",ct_location_member(c,"other",c->str(c,"abc")));
    if (t==-22) c->put(c,p,"label",c->str(c,"   "));
    if (t==-23) c->put(c,p,"label",c->num(c,1));
    if (t==-24) c->put(c,p,"member",ct_location_member(c,"bad.name",c->str(c,"abc")));
    if (t==-25) c->put(c,p,"branch",c->num(c,1));
    if (t==-26) c->put(c,p,"member",c->object(c));
    if (t==-27) c->progress(c,.5,"not allowed");
    if (t==-28) c->resource(c,"no_handles",(void*)values,1,NULL,NULL);
    if (t==-29) c->selectKeys(c,"/tracks",NULL);
    if (t==7) {
        CTV rows=c->get(values,"tracks");
        if (!c->byKey(rows,"a") || c->byKey(rows,"absent")) return c->fail(c,"key lookup");
        c->put(c,p,"label",c->get(c->at(rows,0),"$id"));
    }
    if (t==8) c->put(c,p,"label",c->str(c,"Anonymous branch"));
    double delta=right ? 5 : c->number(c->get(values,"offset"));
    if (!strcmp(signal,"audio")) delta+=48000/rate;
    else if (rate!=48000) return c->fail(c,"missing rate default");
    if (c->number(c->get(q,"reverse"))) {
        CTV anchor=c->get(c->get(q,"anchor"),"t");
        for (int i=0;i<2;i++) {
            const char *side=i ? "right" : "left";
            if (branch && strcmp(side,branch)) continue;
            point=c->object(c);
            p=ct_location_hit(c,point);
            c->put(c,p,"branch",c->str(c,side));
            c->put(c,point,"t",c->num(c,t+delta+i*10));
            if (anchor) c->put(c,point,"until",anchor);
            c->append(c,list,p);
        }
        return list;
    }
    if (c->get(input,"x")) {
        c->put(c,point,"x",c->get(input,"y"));
        c->put(c,point,"y",c->get(input,"x"));
        const char *member=c->text(ct_location_key(c,q,"rows"));
        if (member && !strcmp(member,"a"))
            c->put(c,p,"member",ct_location_member(c,"rows",c->str(c,"abc")));
    }
    c->put(c,point,"t",c->num(c,t-delta));
    c->append(c,list,p);
    return list;
}
"""


def check(host, runtime, work):
    sdk = shutil.copytree(Path(__file__).resolve().parents[3] / "sdk", work / "SDK")
    sys.path.insert(0, str(sdk))
    from client import Client, ToolError
    name, fmt = "probe.locate", "probe.location"
    library = work / "probe.offset"
    library.mkdir()
    (library / "plugin.json").write_text(json.dumps(dict(name=library.name, title=library.name, abi=49)))
    (library / "plugin.c").write_text(OFFSET)
    helper = work / "probe.offset.cti"
    subprocess.run([sys.executable, "-B", sdk / "pack.py", library, helper], cwd=work, check=True)
    src = work / name
    src.mkdir()
    ref = dict(type="ref", format=fmt)
    item = dict(type="object", fields=dict(source=dict(ref, locate="custom")))
    fields = dict(same=dict(ref, locate="identity"), still=dict(ref, locate="origin"),
                  unknown=ref, offset=dict(type="number", default=2),
                  tracks=dict(type="array", identity=True, items=item))
    manifest = dict(name=name, title=name, abi=49, requires=[library.name], link=[library.name],
                    schema=dict(type="object", fields=fields),
                    formats={fmt: dict(present="opaque", collections=dict(rows=dict(title="Rows")))},
                    publish=dict(rows=dict(path="/tracks")), projection=fmt)
    (src / "plugin.json").write_text(json.dumps(manifest))
    (src / "plugin.c").write_text(PLUGIN)
    package = work / (name + ".cti")
    pack = [sys.executable, "-B", sdk / "pack.py", "--lib", library, src]
    source = item["fields"]["source"]
    # Reject removed manual dependencies even when nested in a reference.
    invalids = [dict(source, locate=mode, reads=declaration)
                for mode in ("origin", "identity", "custom")
                for declaration in ([], ["/offset"])]
    invalids.append(dict(ref, time="custom"))  # Removed declaration must stay rejected.
    for invalid in invalids:
        reason = "UnknownSchemaProperty"
        item["fields"]["source"] = invalid
        (src / "plugin.json").write_text(json.dumps(manifest))
        result = subprocess.run([*pack, "--check"], cwd=work, capture_output=True, text=True)
        assert result.returncode and reason in result.stderr, result
    item["fields"]["source"] = source
    (src / "plugin.json").write_text(json.dumps(manifest))
    subprocess.run([*pack, package], cwd=work, check=True)
    # Make a second valid CTI whose code implements only direct positions. Attach
    # the original manifest to exercise the installer's nested entry check.
    missing = work / "missing.cti"
    item["fields"]["source"]["locate"] = "identity"
    (src / "plugin.json").write_text(json.dumps(manifest))
    (src / "plugin.c").write_text(PLUGIN.split("CTV ct_locate(")[0])
    subprocess.run([*pack, missing], cwd=work, check=True)
    archive = json.loads(missing.read_bytes())
    original = json.loads(package.read_bytes())["manifest"]
    digest = hashlib.sha256(original.encode() + b"\0" + base64.b64decode(archive["bitcode"]))
    missing.write_text(json.dumps(dict(archive, manifest=original, sha256=digest.hexdigest())))
    (src / "plugin.json").write_text(original)
    (src / "plugin.c").write_text(PLUGIN)
    prepare_services(host, work / 'home', runtime=runtime)
    client = Client(host, home=work / "home", mode="isolated")
    client.env.update(CUTRANS_RUNTIME=str(runtime), HOME=str(work), TMPDIR=str(work) + "/")
    rejected = []
    with client as c:
        c.call("install", path=str(helper))
        try:
            c.call("install", path=str(missing))
        except ToolError as exc:
            assert exc.payload["err"] == "MissingSymbol" and "ct_locate" in str(exc), exc
            rejected.append(exc.payload["err"])
        else:
            raise AssertionError("accepted locate=custom without ct_locate")
        c.call("install", path=str(package))
        s = c.call("blank")["space"]
        target = c.call("create", space=s, plugin=name, values=dict(tracks=[{"$id": "abc"}]))["id"]
        rows = [{"$id": key, "source": target} for key in "ab"]
        values = dict(same=target, still=target, unknown=target, tracks=rows)
        owner = c.call("create", space=s, plugin=name, values=values)["id"]
        before = c.call("state", space=s)
        revision = before["revision"]
        a, b = "/tracks/@a/source", "/tracks/@b/source"

        def hit(path=a, **q):
            return c.call("locate", space=s, id=owner, path=path, request=q)["positions"]

        mock_counts = dict(matches=0, rejections=0)

        def mock(path, q, *, invalid=False):
            mock_counts["rejections" if invalid else "matches"] += 1
            cmd = [sys.executable, "-B", sdk / "mock.py", src, "--lib", library, "--locate", path,
                   "--id", str(owner), "--revision", str(revision), "--values", json.dumps(values),
                   "--request", json.dumps(q), "--asset", "1=must-not-open.wav",
                   "--catalog", '1={"rows":[{"$id":"abc","name":"Source"}]}',
                   "--read", '1={"$file":"must-not-open.wav"}']
            p = subprocess.run(cmd, cwd=work, text=True, capture_output=True)
            if invalid:
                assert p.returncode == 1 and "must-not-open" not in p.stderr, (p.stdout, p.stderr)
                assert json.loads(p.stderr.splitlines()[-1])["error"], p.stderr
            else:
                assert p.returncode == 0, p.stderr
                reply = json.loads(p.stdout)
                assert reply["entry"] == ("ct_locate" if path == a else "locate")
                if q.get("position", {}).get("t") == 7:
                    assert reply["result"]["positions"] == [dict(position=dict(t=5), label="a")], reply
                return reply["result"]

        def reject(path=a, id=owner, revision=revision, match=None, **q):
            try:
                c.call("locate", space=s, id=id, path=path, request=q, revision=revision)
            except ToolError as exc:
                if match:
                    assert match in str(exc), exc
                rejected.append(exc.payload["err"])
                return
            raise AssertionError((path, q))

        for path, mode, positions in (("/same", "identity", [dict(position={})]), ("/still", "origin", []),
                                      ("/unknown", "unknown", []), (a, "custom", [dict(position=dict(t=-2))])):
            result = c.call("locate", space=s, id=owner, path=path, revision=revision)
            assert result == dict(revision=revision, id=owner, path=path, source=target,
                                  mode=mode, positions=positions), result
            assert mock(path, {}) == result
        # An identity link passes arbitrary non-media positions without defaults.
        place = dict(bin="A", slot=[1, 3], offset={"u": 0.5})
        assert hit("/same", position=place, reverse=True) == [dict(position=place)]
        assert hit("/same", position=place, reverse=True, branch="other") == []
        assert hit(a, position=dict(t=4)) == [dict(position=dict(t=2))]
        assert hit(b, position=dict(t=4)) == [dict(position=dict(t=-1))]
        assert hit(position=dict(t=4, signal="audio")) == [dict(position=dict(t=1))]
        assert hit(position=dict(t=4, signal="audio", rate=96000)) == [dict(position=dict(t=1.5))]
        parent = dict(collection="rows", key="a")
        child = dict(collection="rows", key="abc")
        coords = dict(t=4, x=1, y=2, width=8, height=6)
        assert hit(position=coords, member=parent) == [dict(position=dict(t=2, x=2, y=1), member=child)]
        assert hit(position=dict(t=8)) == [dict(position=dict(t=6), label="Anonymous branch")]
        # A direct dependency may compute a position by either route. Both
        # routes still reject progress inside the helper (-18 and -30).
        for t in (9, 10):
            q = dict(position=dict(t=t))
            assert hit(**q) == mock(a, q)["positions"] == [dict(position=dict(t=t+1))]
        assert hit(position=dict(t=4), reverse=True) == [
            dict(position=dict(t=6), branch="left"), dict(position=dict(t=16), branch="right")]
        reverse = dict(position=dict(t=4), reverse=True, branch="right", anchor=dict(t=18))
        assert hit(**reverse) == [dict(position=dict(t=16, until=18), branch="right")]
        assert hit(position=dict(t=4), reverse=True, branch="other") == []
        for q in (dict(position=dict(t=4, signal="audio", rate=96000)), dict(position=dict(t=4), reverse=True),
                  reverse, dict(position=coords, member=parent), dict(position=dict(t=8)),
                  dict(position=dict(t=4), reverse=True, member=child), dict(position=dict(t=7))):
            assert mock(a, q) == c.call("locate", space=s, id=owner, path=a, request=q)
        for member in ("a", {}, dict(parent, key=""), dict(parent, collection="bad.name"),
                       dict(parent, path="/tracks"), dict(key="a"), dict(collection="rows")):
            reject(member=member, match="InvalidLocationMember")
            mock(a,dict(member=member),invalid=True)
        for q in (dict(member=child), dict(member=parent,reverse=True), dict(member=dict(parent,collection="other"))):
            reject(match="MissingLocationMember", **q)
            mock(a,q,invalid=True)
        mock("/tracks/0/source", {}, invalid=True)
        for q in (dict(position=dict(x=1)), dict(position=dict(t=0), branch="left"), dict(extra=0), dict(position=dict(rate=0))):
            mock(a, q, invalid=True)
        for n in (1, 2, 4, 5, 12, 15, *range(17, 31)):
            mock(a, dict(position=dict(t=-n)), invalid=True)
        reject("/tracks/0/source", match="UnstablePath")
        reject("/tracks/@gone/source")
        reject("/offset", match="NotReference")
        reject("/unknown", id=target)
        reject(revision=revision - 1, match="StaleRevision")
        reject(position=dict(t=0), branch="left", match="InvalidLocationBranch")
        for request in (dict(t=1), dict(reverse=1), dict(position=0), dict(anchor=""),
                        dict(member="@bad"), dict(branch=""), dict(extra=0)):
            reject(**request)
        # It is the media plugin which rejects ill-formed pixel and sample coordinates.
        for position in (dict(signal="invalid"), dict(rate=0), dict(rate=44100.5),
                         dict(rate=2**31), dict(t="0"), dict(x=1, y=0, width=1, height=1), dict(y=0)):
            reject(position=position, match="invalid media parameters")
        for n in range(1, 31):
            reject(position=dict(t=-n), match="bad map" if n == 16 else "ct_locate",
                   **(dict(branch="left") if n == 9 else {}))
        assert c.call("state", space=s) == before
        c.call("patch", space=s, id=owner, revision=revision,
               patches=[dict(op="replace", path="/tracks", value=rows[::-1])])
        reject(match="StaleRevision")
        assert hit(a, position=dict(t=4)) == [dict(position=dict(t=2))]
        assert hit(b, position=dict(t=4)) == [dict(position=dict(t=-1))]
    return dict(host=hashlib.sha256(host.read_bytes()).hexdigest(), rejected=rejected,
                mock=mock_counts, rejectedReadSchemas=len(invalids),
                modes=["unknown", "origin", "identity", "custom"], stableAfterReorder=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as temp:
        os.environ["TMPDIR"] = temp
        result = check(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), Path(temp))
        summary = json.dumps(result, indent=2)
        (Path(os.environ["CUTRANS_PROOF_DIR"]) / "locate.json").write_text(summary + "\n")
        print(summary)
