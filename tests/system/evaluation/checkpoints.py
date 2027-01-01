"""ABI 46 state checkpoints on a real headless host. Public SDK only.

Run in a managed task. --local HOST RUNTIME uses the source SDK before freeze.
The normal run verifies the frozen build first and uses the packaged SDK.
"""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from statistics import median
import subprocess
import sys
import tempfile
from time import perf_counter_ns

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services

ROOT = Path(__file__).resolve().parents[3]
NAME = "history.fixed"
# Save the entire recurrence; the recurrence coefficient is supplied by
# another composition. Restoring skips the upstream read on purpose.
SOURCE = r'''
#include "Cutrans.h"
#include <stdio.h>
CTV ct_render(CT *c, CTV v) {
    if (c->appearance(c)) return c->fail(c,"theme in render");
    CTV out = c->object(c);
    uint64_t source = c->number(c->get(v,"source"));
    if (!source) {
        c->put(c,out,"n",c->get(v,"seed"));
        return out;
    }
    uint64_t target = c->number(c->get(c->request,"t"));
    int mode = c->number(c->get(c->request,"frames"));
    if (mode >= 6) {
        uint64_t found=0;
        void *p=NULL;
        CTV data=c->buffer(c,8,&p);
        if (!data) return NULL;
        memcpy(p,&target,8);
        char key[]="cursor";
        if (mode==6) {
            c->checkpoint(c,key,UINT64_MAX-1,data);
            (void)c->text(c->get(v,"title"));
            c->checkpoint(c,key,UINT64_MAX,data);
        } else if (mode==7) {
            if (c->restore(c,key,UINT64_MAX,&found))
                c->put(c,out,"earlier",c->num(c,found==UINT64_MAX-1));
        } else if (mode==8) {
            for (unsigned i=0;i<129;++i) c->checkpoint(c,key,i,data);
        } else {
            c->ephemeral(c);
            c->restore(c,key,10,&found);
            c->checkpoint(c,key,10,data);
        }
        memset(key,'x',sizeof key-1);
        c->put(c,out,"n",c->num(c,target));
        return out;
    }
    int other = c->number(c->get(c->request,"rate")) == 96000;
    const char *key = other ? "state/v1/96000" : "state/v1/48000";
    uint64_t s[2], found = 0;
    CTV old=c->restore(c,key,target,&found);
    if (old) {
        size_t n=0;
        const void *p=c->data(old,&n);
        if (!p || n<sizeof s || found>target) return c->fail(c,"bad state");
        memcpy(s,p,sizeof s);
    } else {
        CTV input=c->read(c,source,NULL);
        if (!input) return NULL;
        s[0]=c->number(c->get(v,"seed"));
        s[1]=c->number(c->get(input,"n")) + other;
    }
    for (uint64_t i=found;i<target;++i)
        s[0]=(s[0]*7+s[1]+i)%1000003;
    void *p=0;
    CTV block=c->buffer(c, mode==5 ? (1<<20) : sizeof s, &p);
    if(!block) return NULL;
    memcpy(p,s,sizeof s);
    if (mode==4) {
        if(c->restore(c,key,target,NULL)) return c->fail(c,"absent cursor");
        if(c->checkpoint(c,"",target,block) ||
           c->checkpoint(c,key,target,out) ||
           c->checkpoint(c,key,target,c->buffer(c,(1<<20)+1,&p)))
            return c->fail(c,"invalid accepted");
    }
    int accepted=c->checkpoint(c,key,target,block);
    fprintf(stderr,"state %llu %d %llu %d\n",target,old!=NULL,found,accepted);
    if(mode==2) c->ephemeral(c);
    if(mode==3) return c->fail(c,"incomplete");
    c->put(c,out,"n",c->num(c,s[0]));
    return out;
}
'''


def build(work, sdk):
    folder=work/'source'
    folder.mkdir()
    spec=dict(name=NAME,title="状态恢复对照",abi=46,projection='history.value',
              formats={'history.value':dict(present='value')},schema=dict(type='object',fields=dict(
                  source=dict(type='ref',format='history.value'),seed=dict(type='integer'),
                  title=dict(type='string'))))
    (folder/'plugin.c').write_text(SOURCE)
    (folder/'plugin.json').write_text(json.dumps(spec,ensure_ascii=False))
    archive=work/(NAME+'.cti')
    subprocess.run([sys.executable,'-B',sdk/'pack.py',folder,archive],cwd=work,check=True)
    return archive


def exercise(work,host,runtime,archive,enabled):
    from client import Client, ToolError
    profile=work/('on' if enabled else 'off')
    profile.mkdir()
    log=profile/'trace.txt'
    prepare_services(host, profile / 'home', runtime=runtime)
    client=Client(host,home=profile/'home',mode='isolated')
    client.env.update(HOME=str(profile),CFFIXED_USER_HOME=str(profile),TMPDIR=str(profile)+'/',
                      CUTRANS_PROJECTION_CACHE=str(int(enabled)),CUTRANS_PROJECTION_STATS="1",
                      CUTRANS_RUNTIME=str(runtime),TRACE=str(log))
    client.command=['/bin/sh','-c','exec "$@" 2>"$TRACE"','mcp',*client.command]
    events=[]
    with client as c:
        c.call('install',path=str(archive))
        def start():
            space=c.call('blank')['space']
            def create(**values):
                return c.call('create',space=space,plugin=NAME,values=values)['id']
            leaf=create(seed=13)
            alternate=create(seed=13)
            effect=create(source=leaf,seed=23)
            second=create(source=leaf,seed=23)
            return space,leaf,alternate,effect,second

        space,leaf,alternate,effect,second=start()
        def patch(i,path,value):
            c.call('patch',space=space,id=i,patches=[dict(op='replace',path=path,value=value)])

        def records():
            return re.findall(r'^state (\d+) (\d+) (\d+) (\d+)$',log.read_text(),re.M)

        def sample(label,t,hit=None,coeff=13,seed=23,rate=48000,mode=1,target=None,stats=True,cached=False,
                   reference=None):
            before=len(records())
            begin=perf_counter_ns()
            try:
                response=c.call('observe',space=space,id=target or effect,stats=stats,
                                request=dict(t=t,frames=mode,rate=rate))
                value=response['value']['n']
            except ToolError as exc:
                assert mode==3 and 'incomplete' in str(exc),str(exc)
                value=None
            else:
                elapsed=perf_counter_ns()-begin
                assert mode!=3
                assert ("stats" in response)==stats
                expected=reference
                if expected is None:
                    expected=seed
                    for i in range(t):
                        expected=(7*expected+coeff+(rate==96000)+i)%1000003
                assert expected==value,(label,expected,value)
            rows=records()[before:]
            if enabled and cached:
                assert not rows,(label,rows)
                return
            assert len(rows)==1,(label,rows)
            stamp,ok,pos,accepted=map(int,rows[0])
            assert stamp==t
            actual=pos if ok else None
            assert actual==(hit if enabled else None),(label,actual,hit,enabled)
            assert accepted==enabled,(label,accepted)
            events.append(dict(label=label,t=t,restored=actual,value=value))
            if stats and mode!=3:
                info=response["stats"]
                assert not info["checkpointsTruncated"]
                points=info["checkpoints"]
                assert len(points)>=2 and all(p["id"]==(target or effect) and p["at"]==str(t)
                                              and p["key"]==f"state/v1/{rate}" for p in points),points
                skipped=points[:-2]
                assert all(p["status"]=="invalid" and p["reason"]=="dependencyMismatch"
                           and p["op"]=="restore" and p["bytes"]>0 for p in skipped)
                restore,offer=points[-2:]
                assert restore["op"]=="restore" and offer["op"]=="checkpoint"
                assert restore["position"]==(None if actual is None else str(actual))
                assert offer["position"]==str(t) and offer["bytes"]==(1<<20 if mode==5 else 16)
                if not enabled:
                    assert all(p["status"]=="skipped" and p["reason"]=="disabled" for p in points)
                else:
                    assert offer["status"]=="staged" and offer["reason"] is None
                    if actual is None:
                        assert restore["status"]=="miss" and restore["bytes"]==0
                        assert restore["reason"]==("allInvalid" if skipped else "notFound")
                    else:
                        assert restore["status"]=="hit" and restore["reason"] is None and restore["bytes"]>0
                events[-1]["checkpoints"]=points
            if reference is not None:
                events[-1].update(steps=t-(actual or 0),mcp_ns=elapsed)
                return elapsed

        sample('origin',0)
        sample('zero is valid',10,0)
        sample('forward',30,10)
        sample('rewind',18,10)
        sample('nearest, not latest',31,30)
        sample('same id in another series',31,rate=96000)
        sample('second series',33,31,rate=96000)
        sample('other composition',33,target=second)
        sample('invalid offers rejected',34,31,mode=4)
        patch(leaf,'/title','unrelated')
        sample('unread field',37,34)
        sample('ephemeral',40,37,mode=2)
        sample('failed',41,37,mode=3)
        sample('unpublished after failure',42,37,stats=False)
        sample('projection built from recovered state',42,stats=False,cached=True)
        patch(leaf,'/seed',29)
        sample('inherited source invalidates projected cache',42,coeff=29,stats=False)
        sample('new source state',43,42,coeff=29)
        patch(effect,'/source',alternate)
        sample('reference rebound',45)
        patch(leaf,'/seed',17)
        sample('old source unrelated',46,45)
        patch(alternate,'/seed',21)
        sample('replacement source changed',47,coeff=21)
        patch(effect,'/seed',31)
        sample('own logic changed',48,coeff=21,seed=31)
        space,leaf,alternate,effect,second=start()
        sample('isolated space',100)
        for t in range(101,152):
            sample('bounded one MiB',t,t-1,mode=5)
        sample('nearest after eviction',152,151)

        # Measure MCP from the same warm host without terminal projection
        # caching. The independent recurrence stays outside the timed region.
        last=152
        ref=23
        timings=[]
        for t in range(3_000_000,3_001_000,100):
            for i in range(last if timings else 0,t):
                ref=(7*ref+13+i)%1000003
            timings.append(sample('long seek',t,last,reference=ref))
            last=t
        typical_ms=median(timings[1:])/1e6

        def diagnostic(mode):
            response=c.call('observe',space=space,id=effect,stats=True,request=dict(t=17,frames=mode))
            assert response["value"]["n"]==17
            stats=response["stats"]
            assert not stats["truncated"] and stats["checkpointsTruncated"]==(mode==8)
            events=stats["checkpoints"]
            assert all(p["id"]==effect and p["key"]=="cursor" for p in events)
            return response["value"],events

        _,offered=diagnostic(6)
        high=str(2**64-1)
        low=str(2**64-2)
        assert [p["at"] for p in offered]==[low,high]
        patch(effect,"/title","only read before second offer")
        value,fallback=diagnostic(7)
        if enabled:
            assert value["earlier"]==1 and [p["status"] for p in fallback]==["invalid","hit"],(value,fallback)
            assert [p["position"] for p in fallback]==[high,low]
            assert all(p["at"]==high and p["bytes"]==8 for p in fallback)
        else:
            assert "earlier" not in value and fallback[0]["reason"]=="disabled"
        _,skipped=diagnostic(9)
        assert len(skipped)==2 and all(p["status"]=="skipped" and p["reason"]=="ephemeral" for p in skipped)
        _,limited=diagnostic(8)
        assert len(limited)==128 and [p["at"] for p in limited]==list(map(str,range(128)))
        if enabled:
            assert all(p["status"]=="staged" for p in limited[:32])
            assert all(p["reason"]=="batchFull" for p in limited[32:])
        diagnostics=dict(offered=offered,fallback=fallback,ephemeral=skipped,
                         truncated=True,kept=len(limited),last=limited[-1])

    stats=[json.loads(m) for m in re.findall(r'CUTRANS_PROJECTION_STATS (\{.*?\})',log.read_text())]
    if enabled:
        assert stats and all(r['peak_bytes']<=96*(1<<20) for r in stats),stats
    else:
        assert not stats
    return dict(cases=events,stats=stats,seek_median_ms=typical_ms,diagnostics=diagnostics)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--local',nargs=2,type=Path,metavar=('HOST','RUNTIME'))
    args=p.parse_args()
    if args.local:
        host,runtime=[path.resolve() for path in args.local]
        sdk=ROOT/'sdk'
    else:
        sys.path.insert(0,str(ROOT/'tools'))
        from freeze import app,headless,compiler,embedded,release,verify
        verify()
        host=release/app/headless
        runtime=release/embedded/compiler
        sdk=release/'SDK'
    sys.path.insert(0,str(sdk))
    with tempfile.TemporaryDirectory(dir=os.environ['CUTRANS_SCRATCH_DIR']) as tmp:
        work=Path(tmp)
        archive=build(work,sdk)
        result=dict(frozen=not args.local,host=sha256(host.read_bytes()).hexdigest(),
                    runtime=sha256(runtime.read_bytes()).hexdigest(),package=sha256(archive.read_bytes()).hexdigest(),
                    on=exercise(work,host,runtime,archive,True),
                    off=exercise(work,host,runtime,archive,False))
    name='checkpoints35'+('-local' if args.local else '')+'.json'
    (Path(os.environ['CUTRANS_PROOF_DIR'])/name).write_text(json.dumps(result,indent=2)+'\n')
    print('checkpoint restore, warm/cold equivalence and invalidation passed',result['on']['stats'])
    print('MCP seek synthetic recurrence, median of nine in ms',
          {flag:result[flag]['seek_median_ms'] for flag in ('on','off')})


if __name__=='__main__':
    main()
