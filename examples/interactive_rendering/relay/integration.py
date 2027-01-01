"""Build and run against just the distributed SDK and its signed app."""
from pathlib import Path
from tempfile import TemporaryDirectory
import base64, hashlib, json, os, statistics, subprocess as sp, sys, time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from baseline import proof, sha

DIST=Path(os.environ['DIST']).resolve()
SDK=DIST/'SDK'
APP=DIST/'Cutrans 0.49.app/Contents/MacOS'
HOST, DESKTOP=APP/'cutrans-headless',APP/'cutrans'
sys.path.insert(0,str(SDK))
from client import install_services, Client, ToolError

def build(d):
    packages=[]
    for p in ['media','source','pass']:
        out=d/(p+'.cti')
        source=SDK/'deps/ct.media' if p=='media' else Path(p).absolute()
        libs=[] if p=='media' else ['--lib',SDK/'deps/ct.media']
        sp.run([sys.executable,'-B',SDK/'pack.py',source,out,*libs],check=True)
        packages.append(out)
    return packages

def setup(c,packages):
    for f in packages: c.call('install',path=str(f))
    c.call('env.create',environment='Relay')
    s=c.call('open',environment='Relay')['space']
    for title,p,values in [('轨道 A','julia',{}),('取景 A','pass',{'source':1}),
                           ('两层取景','pass',{'source':2}),('轨道 B','julia',{'k':220,'mode':'sync'})]:
        print(c.call('create',space=s,plugin='relay.'+p,title=title,values=values))
    return s

def observe(c,s,id=3,**kw):
    out=c.call('observe',space=s,id=id,request=kw.pop('request',dict(width=192,height=108)),
               delivery={'encoding':'rgba'},**kw)
    out['digest']=hashlib.sha256(base64.b64decode(out.pop('rgba'))).hexdigest()
    return out

BASE=json.loads((proof/'baseline.json').read_text())
def expected(k):
    return BASE['samples'][str(k)]['sha256']

def patch(c,s,id=1,**values):
    return c.call('patch',space=s,id=id,patches=[
        {'op':'replace','path':'/'+k,'value':v} for k,v in values.items()])['revision']

def now():
    return time.clock_gettime_ns(time.CLOCK_MONOTONIC)

def trace(log):
    events=[]
    for line in log.read_text().splitlines():
        if line.startswith('RELAY ') and len(line.split())==8:
            _,ns,key,k,delay,w,h,state=line.split()
            events.append((int(ns),key,int(k),int(delay),int(w),int(h),state))
    return events

def wait_for(fn,seconds=3):
    end=time.monotonic()+seconds
    while time.monotonic()<end:
        v=fn()
        if v: return v
        time.sleep(.005)
    raise TimeoutError(fn)

def started(log,k,delay,desktop=False,since=0):
    return wait_for(lambda:next((e for e in trace(log) if e[0]>since and e[2:4]==(k,delay)
                      and (e[4]!=192)==desktop and e[-1]=='begin'),None))

def summary(log):
    jobs=[]
    active={}
    for ns,key,k,delay,w,h,phase in trace(log):
        if phase=='begin':
            assert key not in active
            active[key]={'k':k,'delay_ms':delay,'size':[w,h],'events':[]}
        if key not in active: continue
        active[key]['events'].append([phase,ns])
        if phase=='release':
            job=active.pop(key)
            markers=[x for x,_ in job['events'] if not x.startswith('compute')]
            assert markers[1] in ('failure','cancel','success') and markers[2:]==['exit','join','release'],markers
            jobs.append(job)
    assert not active,active
    return jobs

def times(samples):
    return {'n':len(samples),'median_ms':statistics.median(samples),'p95_ms':sorted(samples)[(len(samples)*95-1)//100]}

def benchmark(c,s,log):
    comparisons=[]
    for k in [112,140,220]:
        for mode in ['async','sync']:
            patch(c,s,k=k,mode=mode)
            samples=[]
            start_log=len(trace(log))
            for _ in range(21):
                start=time.perf_counter_ns()
                result=observe(c,s,stats=True)
                samples.append((time.perf_counter_ns()-start)/1e6)
                assert result['digest']==expected(k)
            events=trace(log)[start_log:]
            kernels=[(b[0]-a[0])/1e6 for a,b in zip(events,events[1:]) if a[-1]=='compute' and b[-1]=='computed']
            assert len(kernels)==len(samples)
            chain=[[t['id'],t['depth']] for t in result['stats']['samples']]
            assert chain==[[1,2],[2,1],[3,0]]
            comparisons.append(dict(mode=mode,k=k,sha256=result['digest'],chain=chain,
                                    first_wall_ms=samples[0],kernel_wall=times(kernels[1:]),
                                    mcp_wall=times(samples[1:])))
    # Re-read one stored frame. The measured interval excludes the plugin.
    delivery={}
    trace_size=len(trace(log))
    for encoding in ('none','rgba','png'):
        samples=[]
        for _ in range(20):
            before=time.perf_counter_ns()
            frame=c.call('frame.get',space=s,frame=result['frame'],delivery={'encoding':encoding})
            samples.append((time.perf_counter_ns()-before)/1e6)
            if encoding=='rgba':
                assert hashlib.sha256(base64.b64decode(frame['rgba'])).hexdigest()==expected(220)
            c.call('frame.release',space=s,frame=frame['frame'])
        delivery[encoding]=times(samples)
    assert len(trace(log))==trace_size
    patch(c,s,mode='error',delay=10)
    try:
        observe(c,s)
        raise AssertionError('error not reported')
    except ToolError as e:
        assert e.payload['err']=='PluginFailed' and 'simulated failure' in e.payload['message']
        failure=e.payload
    patch(c,s,mode='async',k=112,delay=0)
    assert observe(c,s)['digest']==expected(112)
    return {'comparisons':comparisons,'frame_get_wall':delivery,'error':failure,'recovered':True,
            'saved':c.call('env.flush',space=s)}

def display(c,s,k,revision=None):
    def latest():
        candidates=[x for x in c.call('frame.list',space=s)['frames'] if x['desktop'] and x['id']==3 and (revision is None or x['revision']==revision)]
        if candidates: return candidates[-1]
    fr=wait_for(latest)
    listed=now()
    assert fr['desktop']
    frame=c.call('frame.get',space=s,frame=fr['frame'],delivery={'encoding':'rgba'})
    pixels=base64.b64decode(frame['rgba'])
    w,h=fr['width'],fr['height']
    # Center of each cell maps to the original pixel when the desktop is larger.
    assert w>=192 and h>=108
    sampled=b''.join(pixels[4*p:4*p+4] for y in range(108) for x in range(192)
                   for p in [((y*2+1)*h//216)*w+(x*2+1)*w//384])
    digest=hashlib.sha256(sampled).hexdigest()
    assert digest==expected(k),(k,digest)
    c.call('frame.release',space=s,frame=frame['frame'])
    return dict(frame=fr,k=k,listed_ns=listed,sampled_sha256=digest)

def read_space(c):
    environments=c.call('env.list')['spaces']
    assert len(environments)==1 and environments[0]['environment']=='Relay'
    return environments[0]['space']

def exercise(a,b,c,s,log):
    report={}
    c.call('frame.watch',space=s,enabled=True)
    report['before']=display(c,s,112)
    with ThreadPoolExecutor(max_workers=2) as pool:
        old_rev=patch(b,s,delay=1200)
        old=pool.submit(observe,a,s,editor='relay.pass/check',observer='alice',viewId='cursor')
        m=started(log,112,1200)
        desktop=started(log,112,1200,desktop=True)
        begin=now()
        rev=patch(b,s,memo='while waiting')
        read=c.call('read',space=s,id=1,path='/memo')
        read_at=now()
        assert read['value']=='while waiting' and read['revision']==rev
        quick=observe(c,s,id=4)
        quick_at=now()
        assert quick['digest']==expected(220)
        rev=patch(b,s,k=140,delay=0)
        updated=c.call('read',space=s,id=1,path='/k')
        changed=now()
        assert updated['value']==140 and updated['revision']==rev
        fresh=observe(c,s)
        fresh_at=now()
        assert fresh['digest']==expected(140) and not old.done()
        # Check what was presented before waiting for the superseded input to finish.
        report['after']=display(c,s,140,rev)
        try:
            stale=old.result()
        except ToolError as err:
            stale=err.payload

        assert stale.get('err')=='StaleInput' or stale.get('digest')==expected(140)
        events=trace(log)
        end=next(e[0] for e in events if e[1]==m[1] and e[0]>=m[0] and e[-1] in ('success','cancel'))
        assert max(m[0],desktop[0])<begin<read_at<quick_at<changed<fresh_at<report['after']['listed_ns']<end
        assert any(e[1]==desktop[1] and e[0]>=desktop[0] and e[-1]=='cancel' for e in events)
        report['concurrent']={'old_input_rev':old_rev,'mcp_start_ns':m[0],'desktop_start_ns':desktop[0],
            'edit_start_ns':begin,'memo_read_ns':read_at,'memo':read,'b_read_ns':quick_at,'b_sha':quick['digest'],
            'input_read_ns':changed,'input':updated,'fresh_ns':fresh_at,'fresh_sha':fresh['digest'],
            'slow_end_ns':end,'stale':stale,'edit_round_trip_ms':(read_at-begin)/1e6,
            'mcp_ms':(fresh_at-begin)/1e6,'desktop_ms':(report['after']['listed_ns']-begin)/1e6}
        opts=dict(editor='relay.pass/check',observer='alice',viewId='cursor')
        v=observe(a,s,**opts)
        assert v['digest']==expected(140)
        stroke=dict(space=s,observer='alice',viewId='cursor',observation=v['observation'],x=37,y=8)
        a.call('pointer',phase='down',**stroke)
        response=a.call('pointer',phase='up',**stroke)
        assert response['revision']==rev and observe(a,s,**opts)['digest']!=expected(140)
        assert observe(c,s,**opts)['digest']==expected(140)
        report['view_only_change']=response
        start=now()
        patch(b,s,delay=500)
        one=pool.submit(observe,a,s)
        started(log,140,500,since=start)
        two=pool.submit(observe,c,s)
        first,second=one.result(),two.result()
        assert first['digest']==second['digest']==expected(140)
        runs=[x for x in trace(log) if x[0]>=start and x[2:5]==(140,500,192) and x[-1]=='begin']
        assert len(runs)==1,runs
        report['two_observers']={'producer_runs':len(runs),'sha256':expected(140)}
        patch(b,s,delay=0)
        c.call('frame.watch',space=s,enabled=False)
        report['save']=b.call('env.flush',space=s)
    return report

def studio(d,home):
    log=d/'gui.log'
    ready=d/'ready.json'
    script=f'id:composition/3;targets:{ready};live:5'
    with log.open('w') as err, sp.Popen([DESKTOP,'--studio','--silent','--environment','Relay',
                 '--nanoui-script='+script,'--nanoui-snapshot='+str(proof/'after.png')],
                 stdout=sp.PIPE,stderr=err,text=True) as proc:
        wait_for(ready.exists)
        with ExitStack() as stack:
            a,b,c=[stack.enter_context(Client(HOST,home=home,mode='attach')) for _ in range(3)]
            s=read_space(a)
            assert s==read_space(b)==read_space(c)
            out=exercise(a,b,c,s,log)
        stdout=proc.communicate(timeout=8)[0]
        assert proc.returncode==0
    state=json.loads(stdout)
    assert state['id']==3 and state['revision']==out['save']['savedRevision']
    out['studio']={k:state[k] for k in ('id','revision','tab','message')}
    out['screenshot']='after.png'
    out['jobs']=summary(log)
    return out

@contextmanager
def isolated(home,log):
    # client.py passes stderr to the child at process creation.
    with log.open('w') as err, ExitStack() as stack:
        saved=os.dup(2)
        try:
            os.dup2(err.fileno(),2)
            c=stack.enter_context(Client(HOST,home=home,mode='isolated'))
        finally:
            os.dup2(saved,2)
            os.close(saved)
        yield c

def main(d):
    home=d/'home'
    home.mkdir()
    os.environ['CUTRANS_HOME']=str(home)
    install_services(HOST, home, SDK.parent / "Plugins")
    for f,h in BASE['sources'].items(): assert sha(f)==h
    packages=build(d)
    log=d/'mcp.log'
    report={'host':sha(HOST),'desktop':sha(DESKTOP),'sdk':sha(DIST/'Cutrans-SDK-0.49.zip'),
            'baseline':sha(proof/'baseline.json'),'packages':{p.name:sha(p) for p in packages}}
    start=time.perf_counter_ns()
    with isolated(home,log) as c:
        ready=time.perf_counter_ns()
        s=setup(c,packages)
        report['mcp']=benchmark(c,s,log)
        report['mcp']['startup_ms']=(ready-start)/1e6
    jobs=summary(log)
    report['mcp']['job_count']=len(jobs)
    report['mcp']['failure_trace']=next(j for j in jobs if any(x[0]=='failure' for x in j['events']))

    report['gui']=studio(d,home)
    verify_reopen(d,home,report)
    print(report['gui']['concurrent'])
    report['distribution']=DIST.name
    groups={'standalone':['cli.c','field.c','field.h'],'adapter':['source/plugin.c','pass/plugin.c'],
            'manifest':['source/plugin.json','pass/plugin.json'],'test':['baseline.py','freeze.py','integration.py']}
    report['files']={k:{f:{'sha256':sha(f),'lines':len(Path(f).read_text().splitlines())} for f in paths}
                     for k,paths in groups.items()}
    report['kernel_changed_lines']=0
    report['screenshots']={f.name:sha(f) for f in sorted(proof.glob('*.png'))}
    (proof/'integration.json').write_text(json.dumps(report,indent=2,ensure_ascii=False))

def gui_script(d,name,script,selected,dark=False):
    log=d/(name+'.log')
    snapshot=(proof if name!='close' else d)/(name+'.png')
    command=[DESKTOP,'--studio','--silent','--environment','Relay',
             '--nanoui-script='+script,'--nanoui-snapshot='+str(snapshot)]
    if dark: command.append('--nanoui-dark')
    with log.open('w') as err:
        result=sp.run(command,stdout=sp.PIPE,stderr=err,text=True,timeout=15)
    assert result.returncode==0,log.read_text()
    state=json.loads(result.stdout)
    assert state['id']==selected
    out={'script':script,'id':selected,'revision':state['revision'],'jobs':summary(log)}
    if snapshot.parent==proof: out['screenshot']=snapshot.name
    return out

def verify_reopen(d,home,report):
    gui,mcp=report['gui'],report['mcp']
    with isolated(home,d/'open.log') as c:
        s=c.call('open',environment='Relay')['space']
        r=observe(c,s)
        assert r['digest']==expected(140) and r['revision']==gui['save']['savedRevision']
        mcp['reopen']={'revision':r['revision'],'sha256':r['digest']}
        patch(c,s,delay=1800)
        c.call('env.flush',space=s)
    gui['switch']=gui_script(d,'switch','id:composition/3;live:0.30;id:composition/4;live:0.40',4,True)
    gui['close']=gui_script(d,'close','id:composition/3;live:0.25',3)
    for name in ('switch','close'):
        assert any(j['delay_ms']==1800 and j['events'][1][0]=='cancel' for j in gui[name]['jobs'])
    values={'k':220,'mode':'async','delay':0,'memo':'GUI'}
    script=('id:composition/1;id:tab/cut;id:cut/text;chord:cmd+a;type:'+json.dumps(values)+
            ';id:cut/commit;id:composition/3;id:tab/stage;live:0.8')
    gui['edit']=gui_script(d,'edit',script,3,True)
    assert gui['edit']['revision']==gui['close']['revision']+1
    gui['reopen']=gui_script(d,'reopen','id:composition/3;live:0.45',3,True)
    assert gui['reopen']['revision']==gui['edit']['revision']
    assert any(j['k']==220 and j['events'][-4][0]=='success' for j in gui['reopen']['jobs'])
    with isolated(home,d/'reopen.log') as c:
        s=c.call('open',environment='Relay')['space']
        read=c.call('read',space=s,id=1)
        assert read['value']==values and read['revision']==gui['edit']['revision']
        r=observe(c,s,editor='relay.pass/check')
        assert r['digest']==expected(220) and r['view']['cursor']==-1
        mcp['after_gui_edit']={'read':read,'sha256':r['digest'],'cursor':r['view']['cursor']}
    mcp['reopen_jobs']=summary(d/'open.log')+summary(d/'reopen.log')

if __name__=='__main__':
    with TemporaryDirectory(dir=os.environ['CUTRANS_SCRATCH_DIR']) as folder: main(Path(folder))
