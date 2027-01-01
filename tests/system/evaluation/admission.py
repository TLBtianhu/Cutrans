"""Exercise cache admission through two real ABI 49 producers.

Run via python3 -B tools/dev_task.py run cache83 -- python3 -B tests/system/evaluation/admission.py.
The opaque child publishes 8 MiB + one byte. The parent reads both ends and
returns a tiny value, so serializing the actual 8 MiB is outside these timings.
The callback counter is on stderr and never part of a projection.
"""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services

ROOT = Path(__file__).resolve().parents[3]
MIB = 1 << 20
SIZE = 8 * MIB + 1
CHILD = "admission.block"
PARENT = "admission.consumer"
BLOCK = r'''
#include "Cutrans.h"
extern long write(int,const void *,size_t);
extern int usleep(unsigned int);
CTV ct_render(CT *c,CTV v) {
    write(2,"call:block\n",11);
    if(c->number(c->get(v,"volatileInput"))) c->ephemeral(c);
    int n=(int)c->number(c->get(v,"n"));
    int t=(int)c->number(c->get(c->request,"t"));
    void *p=NULL;
    size_t size=8*1024*1024+1;
    CTV result=c->buffer(c,size,&p);
    if (!result || !p) return c->fail(c,"Missing buffer");
    memset(p,n,size);
    ((unsigned char*)p)[size-1]=t;
    usleep(7000);
    return result;
}
'''
CONSUMER = r'''
#include "Cutrans.h"
extern long write(int,const void *,size_t);
CTV ct_render(CT *c,CTV v) {
    write(2,"call:reader\n",12);
    CTV child=c->read(c,(uint64_t)c->number(c->get(v,"source")),NULL);
    if(!child) return NULL;
    size_t n=0;
    const unsigned char *p=c->data(child,&n);
    if(n!=8*1024*1024+1 || !p) return c->fail(c,"Wrong block");
    CTV result=c->object(c);
    c->put(c,result,"n",c->num(c,p[0]));
    c->put(c,result,"last",c->num(c,p[n-1]));
    if(c->number(c->get(v,"inspect"))) {
        // Do not confuse a parent hit with an upstream hit.
        c->ephemeral(c);
        c->put(c,result,"available",c->num(c,c->cacheAvailable(c)));
    }
    return result;
}
'''


def build(work, sdk):
    def pack(name, fields, code, **options):
        src = work / name
        src.mkdir()
        spec = dict(abi=49, name=name, title=name,
                    schema=dict(type="object", fields=fields), **options)
        (src/"plugin.c").write_text(code)
        (src/"plugin.json").write_text(json.dumps(spec))
        output = work / (name+".cti")
        libs=[item for name in options.get("requires",()) for item in ("--lib",work/name)]
        subprocess.run([sys.executable, "-B", sdk/"pack.py", src, output,*libs], check=True, cwd=work)
        return output

    request = dict(type="object", fields={"t": dict(type="number", default=0)})
    child = pack(CHILD, dict(n=dict(type="integer"), note=dict(type="string"),
                            volatileInput=dict(type="boolean")), BLOCK,
                 projection="admission.bytes", formats={"admission.bytes":dict(request=request)})
    reader = pack(PARENT, dict(source=dict(type="ref",format="admission.bytes"),
                              inspect=dict(type="boolean")), CONSUMER,
                  requires=[CHILD], projection="admission.value",
                  formats={"admission.value":dict(present="value", request=request)})
    return [child,reader]


def trial(work, host, runtime, archives, enabled):
    from client import Client
    profile = work/("on" if enabled else "off")
    profile.mkdir()
    notes = profile/"callbacks.txt"
    prepare_services(host, profile / 'home', runtime=runtime)
    client = Client(host, home=profile/"home", mode="isolated")
    client.env.update(HOME=str(profile), CFFIXED_USER_HOME=str(profile), TMPDIR=str(profile)+"/",
                      CUTRANS_PROJECTION_CACHE=str(int(enabled)), CUTRANS_LOG=str(notes),
                      CUTRANS_PROJECTION_STATS="1", CUTRANS_RUNTIME=str(runtime))
    client.command = ["/bin/sh","-c",'exec "$@" 2>"$CUTRANS_LOG"',"mcp",*client.command]
    events = []

    def markers():
        return re.findall(r"^call:(block|reader)$", notes.read_text(), re.M)

    with client as c:
        for archive in archives:
            c.call("install", path=str(archive))
        space = c.call("blank")["space"]
        child = c.call("create", space=space, plugin=CHILD, values={"n":13})["id"]
        parent = c.call("create", space=space, plugin=PARENT,
                        values={"source":child,"inspect":True})["id"]

        def patch(i,path,value):
            c.call("patch", space=space, id=i, patches=[dict(op="replace",path=path,value=value)])

        def sample(title, t, n=13, expect_hit=False):
            first=len(markers())
            result=c.call("observe", space=space, id=parent, request=dict(t=t))["value"]
            remain=result.pop("available",None)
            assert result==dict(n=n,last=t), (title,result)
            callbacks=markers()[first:]
            assert callbacks==(["reader"] if expect_hit and enabled else ["reader","block"]), (title,callbacks)
            events.append(dict(title=title,t=t,output=result,callbacks=callbacks,remaining=remain))
            return remain

        initial = sample("cold",0)
        for i in range(1,10):
            assert sample("forward",i)==initial
        second=sample("second visit",9)
        third=sample("hot",9,expect_hit=True)
        assert second==third and (initial-second>=SIZE if enabled else initial==second)
        patch(child,"/note","unrelated")
        sample("unrelated",9,expect_hit=True)
        patch(child,"/n",23)
        sample("changed",9,n=23)
        sample("changed hit",9,n=23,expect_hit=True)
        patch(parent,"/inspect",False)
        patch(child,"/volatileInput",True)
        for _ in range(3):
            sample("ephemeral propagation",9,n=23)
    stats = [json.loads(m) for m in re.findall(r"CUTRANS_PROJECTION_STATS (\{.*?\})",notes.read_text())]
    if enabled:
        assert sum(s["stores"] for s in stats)==2, stats
        assert sum(s["hits"] for s in stats)==3
        assert sum(s["skipped"] for s in stats)==10
        assert sum(s["shared_bytes"] for s in stats)==2*SIZE
        assert sum(s["borrowed_bytes"] for s in stats)==3*SIZE
        assert max(s["peak_bytes"] for s in stats)<=96*MIB
    else:
        assert not stats
    return dict(events=events,stats=stats)


def main():
    sys.path.insert(0,str(ROOT/"tools"))
    from freeze import app,compiler,embedded,headless,release,verify
    verify()
    host = release/app/headless
    sdk = release/"SDK"
    runtime = release/embedded/compiler
    sys.path.insert(0,str(sdk))
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as temp:
        work=Path(temp)
        packages=build(work,sdk)
        report=dict(host=sha256(host.read_bytes()).hexdigest(),
                    on=trial(work,host,runtime,packages,True),
                    off=trial(work,host,runtime,packages,False))
    (Path(os.environ["CUTRANS_PROOF_DIR"])/"admission34.json").write_text(
        json.dumps(report,indent=2)+"\n")
    print("admission34 PASS",report["on"]["stats"])


if __name__=="__main__":
    main()
