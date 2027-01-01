"""Run with the matching public SDK and signed application in RELEASE."""
import base64, hashlib, json, os, statistics, subprocess, sys, tempfile, time
from pathlib import Path
from baseline import setup, sha, independent, HERE, INPUT

RELEASE=Path(os.environ['RELEASE'])
SDK=RELEASE/'SDK'
DESK=RELEASE/'Cutrans 0.49.app/Contents/MacOS/cutrans'
EXE=DESK.with_name('cutrans-headless')
PROOF=Path(os.environ['CUTRANS_PROOF_DIR'])
sys.path.insert(0,str(SDK))
from client import install_services, Client

PLUGIN='lab.echo'
EDITOR=PLUGIN+'/scope'
ENV='Echo'
BASELINE=HERE/'baseline.json'
BASE=json.loads(BASELINE.read_text())
report=dict(host=sha(EXE),desktop=sha(DESK),sdk=sha(RELEASE/'Cutrans-SDK-0.49.zip'),
            baseline=sha(BASELINE),packages={},gui={},mcp={})
def digest(data): return hashlib.sha256(data).hexdigest()
def milliseconds(start): return (time.perf_counter_ns()-start)/1e6
def pcm(c,s,n,first=0,count=96000,**kw):
    r=c.call('observe',space=s,id=n,request=dict(t=first/48000,rate=48000,frames=count),**kw)
    assert r['channels']==1 and r['latency']==0
    if kw.get('stats'): assert r['stats']['renders']==1
    wav=base64.b64decode(r['audio'])
    assert wav[:4]==b'RIFF' and wav[8:16]==b'WAVEfmt ' and wav[20:24]==bytes((3,0,1,0))
    x=wav.index(b'data')+8
    assert len(wav)-x==count*4
    return wav[x:]
def packfile(src,path,*deps):
    subprocess.run([sys.executable,'-B',SDK/'pack.py',src,path,*deps],check=True)

def pack(tmp):
    install_services(EXE, os.environ['CUTRANS_HOME'], SDK.parent / "Plugins")
    with Client(EXE,mode='isolated') as c:
        for name,src,deps in [('ct.media',SDK/'deps/ct.media',[]),(PLUGIN,HERE,['--lib',str(SDK/'deps/ct.media')])]:
            cti=tmp/(name+'.cti')
            packfile(src,cti,*deps)
            report['packages'][cti.name]=sha(cti)
            c.call('install',path=str(cti))
        c.call('env.create',environment=ENV)
        s=c.call('open',environment=ENV)['space']
        n=c.call('create',space=s,plugin=PLUGIN)['id']
        c.call('env.flush',space=s)
        c.call('close',space=s)
    return n

def check_delivery(tmp,n):
    start=time.perf_counter_ns()
    with Client(EXE,mode='isolated') as c:
        init=milliseconds(start)
        s=c.call('open',environment=ENV)['space']
        opened=milliseconds(start)
        data=pcm(c,s,n,stats=True)
        cold=milliseconds(start)
        raw=(tmp/'mono.f32').read_bytes()
        assert raw==data, (digest(raw),digest(data),sum(a!=b for a,b in zip(data,raw)))
        warm=[]
        for _ in range(15):
            t=time.perf_counter_ns()
            b=pcm(c,s,n,stats=True)
            warm.append(milliseconds(t))
            assert data==b
        cuts=[0,110,3499,3555,23998,47812,73112,95570,96000]
        chunks=[pcm(c,s,n,i,j-i) for i,j in reversed(list(zip(cuts,cuts[1:])))]
        assert b''.join(reversed(chunks))==data
        assert pcm(c,s,n,-2,8)==bytes(8)+data[:24]
        assert pcm(c,s,n,96000,8)==bytes(32)
        report['mcp'].update(pcm_sha256=digest(data),reverse_blocks=cuts,first_sample=-2,
                            duration_frames=len(data)//4,rate=48000)
        report['timing'].update(init_ms=init,open_ms=opened-init,first_pcm_ms=cold-opened,
            launch_through_pcm_ms=cold,steady_pcm_ms=statistics.median(warm),n=len(warm))
        c.call('close',space=s)

def check_kernel(tmp):
    # Temporary instrumented build. The normal CTI does not call clock or write diagnostic output.
    src=tmp/'instrumented'
    src.mkdir()
    for name in ['sonar.h','sonar.c','plugin.json']:
        (src/name).write_bytes((HERE/name).read_bytes())
    original=(HERE/'plugin.c').read_text()
    needle='trace(&r.tank,(int)lround(t*RATE),n,dst);'
    timed='{ clock_t a=clock(); '+needle+' fprintf(stderr,"kernel %ld\\n",(long)(clock()-a)); }'
    assert original.count(needle)==1
    (src/'plugin.c').write_text('#include <time.h>\n'+original.replace(needle,timed))
    cti=tmp/'timer.cti'
    packfile(src,cti,'--lib',SDK/'deps/ct.media')
    saved=os.dup(2)
    logfile=tmp/'timer.txt'
    try:
        with logfile.open('wb') as log: os.dup2(log.fileno(),2)
        install_services(EXE, tmp / 'bench', SDK.parent / "Plugins")
        with Client(EXE,mode='isolated',home=tmp/'bench') as c:
            c.call('install',path=str(tmp/'ct.media.cti'))
            c.call('install',path=str(cti))
            s=c.call('blank')['space']
            n=c.call('create',space=s,plugin=PLUGIN)['id']
            for _ in range(16): assert digest(pcm(c,s,n,stats=True))==BASE['f32le']
            c.call('close',space=s)
    finally:
        os.dup2(saved,2)
        os.close(saved)
    samples=[int(t.split()[1]) for t in logfile.read_text().splitlines() if t.startswith('kernel ')]
    assert len(samples)==16, samples
    report['timing'].update(probe_cti_sha256=sha(cti),probe_calls=len(samples),
                            plugin_first_trace_cpu_us=samples[0],
                            plugin_steady_trace_cpu_us=statistics.median(samples[1:]))

def snapshot(path):
    return 'snap:'+str(PROOF/(path+'.png'))

def targets(tmp,name):
    return 'targets:'+str(tmp/(name+'.json'))

def controls(tmp,name):
    return {x['id']:x for x in json.loads((tmp/(name+'.json')).read_text())}

def args(n,name,steps,dark=False):
    script=['resize:1120x740',f'id:composition/{n}','live:0.12',*steps]
    return [DESK,'--studio','--environment',ENV,'--silent','--nanoui-snapshot='+str(PROOF/(name+'.png')),
            '--nanoui-script='+';'.join(script)]+(['--nanoui-dark'] if dark else [])

def desktop(tmp,n,name,steps,dark=False):
    run=subprocess.run(args(n,name,steps,dark),capture_output=True,text=True,timeout=20)
    assert run.returncode==0,(run.stderr,run.stdout)
    return json.loads(run.stdout)

def native(tmp,n):
    zoom=['id:transport/closer']*2
    seek=['id:transport/seek','type:2.86','key:enter','live:0.1']
    desktop(tmp,n,'geometry',zoom+['live:0.2',targets(tmp,'geometry')])
    geometry=controls(tmp,'geometry')
    def midpoint(control):
        p=geometry['transport/'+control]['plot']
        return f'at:{p["x"]+p["w"]/2},{p["y"]+p["h"]/2}'
    result=desktop(tmp,n,'ruler',zoom+[midpoint('waveform'),'live:0.2',targets(tmp,'wave'),snapshot('wave')]
                   +seek+[midpoint('ruler'),'live:0.2',targets(tmp,'ruler')])
    reads=[]
    for name,expected in [('wave','1.000 s'),('ruler','3.000 s')]:
        t=controls(tmp,name)
        wave,ruler=t['transport/waveform'],t['transport/ruler']
        assert wave['value']==ruler['value']==expected,(wave,ruler)
        for key in ('x','w','a','b'): assert wave['plot'][key]==ruler['plot'][key]
        assert wave['plot']['mapping']==ruler['plot']['mapping']=='linear'
        assert (ruler['plot']['a']+ruler['plot']['b'])/2==float(expected.split()[0])
        reads.append(dict(wave=wave['plot'],ruler=ruler['plot'],waveTime=wave['value'],rulerTime=ruler['value']))
    assert result['revision']==1 and result['time']==3 and result['rulerFirst']==result['rulerSpan']==2
    report['gui']['native']=dict(picks=reads,first=result['rulerFirst'],span=result['rulerSpan'],time=result['time'])

def wait_for(proc,path):
    deadline=time.monotonic()+15
    while time.monotonic()<deadline:
        if path.exists() and path.stat().st_size: return
        assert proc.poll() is None,proc.communicate()
        time.sleep(.015)
    raise TimeoutError(path)

def watch(c,s,revision):
    for _ in range(100):
        seen=c.call('frame.list',space=s)['frames']
        for frame in seen:
            if frame['desktop'] and frame['editor']==EDITOR and frame['revision']==revision:
                return frame
        time.sleep(.01)
    raise AssertionError((revision,seen))

def inspect_state(c,s,n):
    result=c.call('read',space=s,id=n)
    assert result['revision']==2
    d=result['value']['banks'][0]['shots'][0]['distance']
    assert abs(d-(12.5+13*343/474))<1e-9
    report['gui']['drag']=dict(start=[269,355],end=[282,355],before=12.5,mcpReadMetres=d,revision=2)
    report['mcp']['firstGuiRead']=result['value']

def verify_cursor(encoded,expected):
    raw=base64.b64decode(encoded)
    ink=bytes.fromhex('91bdffff')
    marks=[x for x in range(800) if raw[4*(800*65+x):4*(800*65+x+1)]==ink]
    assert marks and abs(sum(marks)/len(marks)+.5-expected)<1,(marks,expected)
    return marks

def mcp_edit(a,b,s,n):
    left=dict(space=s,observer='shore',viewId='overview')
    right=dict(space=s,observer='ship',viewId='detail')
    def view(c,who,**settings):
        return c.call('view',**who,id=n,editor=EDITOR,settings=settings)['settings']
    def observe(c,who,t=.56,encoding='rgba'):
        return c.call('observe',**who,id=n,editor=EDITOR,appearance='dark',
                      request=dict(t=t,width=800,height=320),delivery=dict(encoding=encoding))
    def state(c,who): return c.call('state',**who)['view']['settings']
    def drag(obs,start,end,finish,*,values=False):
        kw=dict(**left,observation=obs['observation'])
        a.call('pointer',**kw,phase='down',x=start[0],y=start[1])
        move=a.call('pointer',**kw,phase='drag',x=end[0],y=end[1],includeValues=values)
        if finish:
            a.call('pointer',**kw,phase='up',x=end[0],y=end[1])
        return move,kw
    view(a,left,bank='pier',shot='b')
    detail=view(b,right,bank='dam',shot='a',first=1,span=.5,follow=True)
    items={}
    for client,who in [(a,left),(b,right)]:
        items[who['observer']]=[x['value'] for x in client.call(
            'candidates',**who,id=n,path='/shot',editor=EDITOR)['items']]
    assert items['shore']==['','a','b'] and items['ship']==['','a','c'],items
    before=pcm(b,s,n)
    drag(observe(a,left),(209,20),(400,20),True)
    fitted=state(a,left)
    assert fitted['first']==fitted['span']==.5 and state(b,right)==detail
    assert b.call('read',space=s,id=n)['revision']==2 and pcm(b,s,n)==before
    fixed=observe(a,left)
    measured=verify_cursor(fixed['rgba'],18+.06/.5*764)
    page=verify_cursor(observe(b,right,t=1.5)['rgba'],18)
    assert state(b,right)==detail
    report['mcp'].update(fitted=fitted,other=detail,candidates=items,
        cursorAt056=measured,pageAt150=page,viewOnlyRevision=2)
    start=(18+4758/48000*2*764,42+(320-72)*.27)
    end=(start[0]+30,start[1])
    move,kw=drag(fixed,start,end,False,values=True)
    draft=move['values']['banks'][0]['shots'][1]['distance']
    expected=17+30*343/(4*764)
    assert abs(draft-expected)<1e-8,(draft,expected)
    modified=pcm(a,s,n,observer='shore',viewId='overview',preview=True)
    assert before!=modified and pcm(b,s,n)==before
    a.call('pointer',**kw,phase='cancel')
    assert before==pcm(a,s,n) and b.call('read',space=s,id=n)['revision']==2
    _,kw=drag(observe(a,left),start,end,False)
    # A second writer edits the gain while the pointer is down on probe b.
    b.call('patch',space=s,id=n,revision=2,patches=[dict(op='replace',path='/gain',value=.72)])
    a.call('pointer',**kw,phase='up',x=end[0],y=end[1])
    committed=b.call('read',space=s,id=n)
    assert committed['revision']==4 and committed['value']['gain']==.72
    assert abs(committed['value']['banks'][0]['shots'][1]['distance']-expected)<1e-8
    b.call('undo',space=s,revision=4)
    assert a.call('read',space=s,id=n)['value']['banks'][0]['shots'][1]['distance']==17
    a.call('redo',space=s,revision=5)
    assert b.call('read',space=s,id=n)['value']==committed['value']
    assert state(b,right)==detail
    final=pcm(b,s,n)
    assert final!=modified and final!=before
    report['mcp'].update(draftMetres=draft,cancelRevision=2,mergedRevision=4,redoRevision=6,
        afterGuiSha=digest(before),draftSha=digest(modified),finalSha=digest(final),
        finalValues=committed['value'])
    return observe(a,left,encoding='png')

def exchange(tmp,n,proc):
    wait_for(proc,tmp/'ready.json')
    with Client(EXE,mode='attach') as a, Client(EXE,mode='attach') as b:
        s=next(x['space'] for x in a.call('env.list')['spaces'] if x['environment']==ENV)
        assert a.call('frame.watch',space=s,enabled=True)['enabled']
        inspect_state(b,s,n)
        f=watch(a,s,2)
        guiFrame=a.call('frame.get',space=s,frame=f['frame'])
        assert guiFrame['sourceId']==f['sourceId']
        (PROOF/'gui-frame.png').write_bytes(base64.b64decode(guiFrame['image']))
        mcpFrame=mcp_edit(a,b,s,n)
        (PROOF/'mcp-frame.png').write_bytes(base64.b64decode(mcpFrame['image']))
        new=watch(a,s,6)
        changed=a.call('frame.get',space=s,frame=new['frame'])
        assert changed['image']!=guiFrame['image']
        reread=b.call('frame.get',space=s,frame=guiFrame['frame'])
        assert reread['image']==guiFrame['image'] and reread['sourceId']==f['sourceId']
        assert b.call('frame.get',space=s,frame=mcpFrame['frame'])['image']==mcpFrame['image']
        a.call('env.flush',space=s)
        wait_for(proc,tmp/'after.json')
        gain=controls(tmp,'after')['field/gain']['value']
        assert gain=='0.72',gain
        # Display the original GUI frame in the second window and the MCP frame in the first.
        aux=b.call('frame.show',space=s,observer='stage-2',frame=guiFrame['frame'])
        show=a.call('frame.show',space=s,observer=f['observer'],frame=mcpFrame['frame'])
        assert aux['frame']==guiFrame['frame'] and show['frame']==mcpFrame['frame']
        a.call('frame.watch',space=s,enabled=False)
        report['gui'].update(firstDisplayed=f,lastDisplayed=new,otherWindow=aux,review=show,
                            oldFrameSha=digest(base64.b64decode(reread['image'])),
                            afterMcpSha=digest(base64.b64decode(changed['image'])),gain=gain,
                            mcpFrameSha=digest(base64.b64decode(mcpFrame['image'])))
        for token in [guiFrame,changed,reread,mcpFrame]:
            assert a.call('frame.release',space=s,frame=token['frame'])['released']

def attached(tmp,n):
    script=['id:transport/closer','id:transport/closer','id:transport/seek','type:0.56','key:enter',
            'id:stage/next','live:0.2',targets(tmp,'empty'),
            'id:view/field/bank','id:view/option/bank/pier','id:view/field/shot',
            'id:view/option/shot:/banks/@pier/shots/a',targets(tmp,'pier'),
            'id:view/field/bank','id:view/option/bank/dam',targets(tmp,'switched'),
            'id:view/field/shot',targets(tmp,'options'),'id:view/option/shot:/banks/@dam/shots/a',targets(tmp,'dam'),
            'live:0.3','down:269,355','move:282,355','up','live:0.12',
            'id:studio/newWindow','live:0.15',snapshot('gui-edit'),targets(tmp,'ready'),
            'live:2.8',snapshot('mcp-edit'),targets(tmp,'after'),'live:1.4',targets(tmp,'shown')]
    proc=subprocess.Popen(args(n,'review',script),stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
    try:
        exchange(tmp,n,proc)
    finally:
        out,err=proc.communicate(timeout=20)
        if proc.returncode: print(out,err,file=sys.stderr)
    assert proc.returncode==0,(out,err)
    result=json.loads(out)
    assert result['windows']==2 and result['revision']==6 and result['reviewFrame']==report['gui']['review']['frame'],result
    assert 'stage/dismissFrame' in controls(tmp,'shown')
    trail=[]
    for label in ['empty','pier','switched','dam','ready']:
        fields=controls(tmp,label)
        bank,shot=fields['view/field/bank'],fields['view/field/shot']
        assert bank['rect']['x']<shot['rect']['x']
        trail.append([bank['value'],shot['value']])
    assert trail==[['无','请先选择上级'],['码头','近端'],['堤坝','无'],['堤坝','近端'],['码头','近端']],trail
    choices=[k for k in controls(tmp,'options') if k.startswith('view/option/shot:')]
    assert all('/@dam/shots/' in k for k in choices) and len(choices)==3
    report['gui'].update(windows=result['windows'],linkedControls=trail,enabledAfterSwitch=choices,
                         lastRevision=result['revision'],reviewFrame=result['reviewFrame'])

def reopen(tmp,n):
    result=desktop(tmp,n,'narrow',[
        'id:stage/next','resize:900x620','live:0.14',targets(tmp,'narrow'),
        'id:view/field/bank','id:view/option/bank/dam','id:view/inspector/more',targets(tmp,'expanded'),
        'id:view/field/shot','id:view/option/shot:/banks/@dam/shots/c',
        'id:view/inspector/more','live:0.15',targets(tmp,'restored')],dark=True)
    collapsed=controls(tmp,'narrow')
    assert 'view/field/bank' in collapsed and 'view/field/shot' not in collapsed
    assert 'view/field/shot' in controls(tmp,'expanded')
    assert controls(tmp,'restored')['field/gain']['value']=='0.72'
    report['gui']['reopen']=dict(revision=result['revision'],gain=.72,width=900,primary='bank',expanded='shot')
    with Client(EXE,mode='isolated') as c:
        s=c.call('open',environment=ENV)['space']
        saved=c.call('read',space=s,id=n)
        assert saved['value']==report['mcp']['finalValues'] and digest(pcm(c,s,n))==report['mcp']['finalSha']
        report['mcp']['reopen']=dict(revision=saved['revision'],digest=digest(pcm(c,s,n)))
        c.call('close',space=s)

def validate(tmp,n):
    native(tmp,n)
    attached(tmp,n)
    reopen(tmp,n)
    report['screenshots']={name+'.png':sha(PROOF/(name+'.png')) for name in
       ('wave','ruler','gui-edit','mcp-edit','review','narrow','gui-frame','mcp-frame')}

def main(tmp):
    setup(tmp)
    check=independent(tmp)
    for k in ('sources','input','output','f32le'): assert check[k]==BASE[k],k
    report['timing']=dict(cli_101_traces_ms=check['startup_plus_101_traces_ms'],
                          cli_trace_cpu_us=check['trace_median_us'])
    n=pack(tmp)
    check_delivery(tmp,n)
    check_kernel(tmp)
    validate(tmp,n)
    final=report['mcp']['finalValues']
    metres=[p['distance'] for bank in final['banks'] for p in bank['shots']]
    cli_data=tmp/'final.f32'
    cmd=[tmp/'sonar',*map(str,metres),str(final['speed']),str(final['gain']),cli_data]
    result=json.loads(subprocess.check_output(cmd))
    assert sha(cli_data)==report['mcp']['finalSha']
    report['mcp']['independentCheck']=dict(sha256=sha(cli_data),readings=result['readings'])
    # A single-run probe measures command startup + one synthesis + file handoff.
    # Remove the analysis and timing loops in the caller only, leaving sonar.c unchanged.
    cli=(HERE/'cli.c').read_text().split('    printf(')[0]+'    return 0;\n}\n'
    (tmp/'once.c').write_text(cli)
    subprocess.run(['clang','-std=gnu11','-O2','-I',HERE,'sonar.c',tmp/'once.c','-o',tmp/'once'],check=True)
    handoff=[]
    for _ in range(16):
        t=time.perf_counter_ns()
        subprocess.run([tmp/'once',*map(str,INPUT),cli_data],check=True)
        content=cli_data.read_bytes()
        handoff.append(milliseconds(t))
        assert digest(content)==BASE['f32le']
    report['timing'].update(cli_single_launch_through_pcm_ms=handoff[0],
                           cli_new_process_median_ms=statistics.median(handoff[1:]))
    report['sourceCheck']=check['sources']
    report['cost']={file:len((HERE/file).read_text().splitlines())
        for file in ('sonar.h','sonar.c','cli.c','baseline.py','plugin.c','plugin.json','verify.py')}
    report['cost']['kernel_changes']=0
    report['limitations']=['48 kHz ideal simulated reflections, no physical sensor or acoustic path',
        'macOS ARM64 only, silent offscreen GUI, no realtime loudspeaker or device latency test',
        'First-window controls scripted. Second desktop accepted frame.show, with no independent screenshot.',
        'Other sample rates use linear interpolation and were not part of the bitwise 48 kHz check.']
    saved=json.dumps(report,ensure_ascii=False,indent=2)+'\n'
    (PROOF/'integration.json').write_text(saved)
    if '--record' in sys.argv:
        (HERE/'integration.json').write_text(saved)
    print(json.dumps(dict(packages=report['packages'],timing=report['timing'],cost=report['cost'],
                          revision=report['gui']['lastRevision'],final=report['mcp']['finalSha']),indent=2))

if __name__=='__main__':
    with tempfile.TemporaryDirectory(dir=os.environ['CUTRANS_SCRATCH_DIR']) as d:
        main(Path(d))
