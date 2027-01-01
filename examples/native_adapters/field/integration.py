"""Validate only through the published SDK and app, in disposable user directories."""
import base64
from contextlib import contextmanager, ExitStack
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
import plistlib
from pathlib import Path
import shutil
import struct
import subprocess as sp
import sys
import tempfile
import time
import zlib

from check import FLAGS, ROOT, PROOF, summary, rpc, stop

SDK = Path(sys.argv[1]).resolve()
BIN = SDK.parent/'Cutrans 0.46.app/Contents/MacOS'
HOST, DESKTOP = BIN/'cutrans-headless', BIN/'cutrans'
sys.path.insert(0, str(SDK))
from client import install_services, Client, ToolError

ENVIRONMENT = '涡流'
DEFAULT = dict(width=320,height=180)


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def pixels(response):
    """Decode SDK image replies. Verify the full opaque alpha channel if present."""
    data = base64.b64decode(response['image'],validate=True)
    assert data[:8] == b'\x89PNG\r\n\x1a\n'
    pos, buf = 8, bytearray()
    while pos < len(data):
        size, tag = struct.unpack_from('>I4s',data,pos)
        chunk = data[pos+8:pos+8+size]
        if tag==b'IHDR':
            w,h,bits,kind,compression,filt,interlace = struct.unpack('>IIBBBBB',chunk)
            assert (w,h)==(response['width'],response['height']) and bits==8
            assert kind in (2,6) and compression==filt==interlace==0
            channels = 3 if kind==2 else 4
        if tag==b'IDAT': buf.extend(chunk)
        pos += size+12
    scan = zlib.decompress(buf)
    width = w*channels
    assert len(scan)==h*(width+1)
    rgb, prior = bytearray(),bytearray(width)
    for i in range(0,len(scan),width+1):
        mode = scan[i]
        row = bytearray(scan[i+1:i+1+width])
        if mode:
            assert mode<=4
            for j in range(width):
                a = row[j-channels] if j>=channels else 0
                b = prior[j]
                c = prior[j-channels] if j>=channels else 0
                if mode==1: pred = a
                elif mode==2: pred = b
                elif mode==3: pred = (a+b)//2
                else:
                    pa,pb,pc = abs(b-c),abs(a-c),abs(a+b-2*c)
                    pred = a if pa<=pb and pa<=pc else b if pb<=pc else c
                row[j]=(row[j]+pred)&255
        prior=row
        if channels==4:
            assert row[3::4]==b'\xff'*w
            row=row.copy()
            del row[3::4]
        rgb.extend(row)
    return bytes(rgb)


def pack(tmp, variant):
    source = ROOT
    if variant=='media':
        source = SDK/'deps/ct.media'
    elif variant in ('async','sync'):
        source = tmp/variant
        source.mkdir()
        for file in ('plugin.json','flow.c','flow.h','probe.h'):
            shutil.copyfile(ROOT/file,source/file)
        config = '#define FIELD_TRACE\n'
        if variant=='sync': config += '#define FIELD_SYNC\n'
        (source/'plugin.c').write_text(config+(ROOT/'plugin.c').read_text())
    extra = [] if variant=='media' else ['--lib',SDK/'deps/ct.media']
    dest = tmp/(variant+'.cti')
    sp.run([sys.executable,'-B',SDK/'pack.py',source,dest,*extra],check=True,cwd=tmp)
    return dest


@contextmanager
def client(home, log, mode='isolated'):
    # Redirect only the child's inherited stderr during process creation.
    conn = Client(HOST,home=home,mode=mode)
    saved = os.dup(2)
    try:
        with log.open('ab') as f:
            os.dup2(f.fileno(),2)
            conn.__enter__()
    except Exception:
        print(log.read_text()[-1500:])
        raise
    finally:
        os.dup2(saved,2)
        os.close(saved)
    try:
        yield conn
    except Exception:
        print(log.read_text()[-1500:])
        raise
    finally:
        conn.close()


def finish_process(c):
    # Capture peak RSS of this process alone, including final PNG delivery.
    child = c.process
    child.stdin.close()
    _,status,usage = os.wait4(child.pid,0)
    child.returncode = os.waitstatus_to_exitcode(status)
    assert child.returncode==0
    return usage.ru_maxrss if sys.platform=='darwin' else usage.ru_maxrss*1024


def setup(tmp, variant):
    home = tmp/(variant+'-home')
    install_services(HOST, home, SDK.parent / "Plugins")
    with client(home,tmp/'setup.log') as c:
        for item in ('media',variant):
            c.call('install',path=str(tmp/(item+'.cti')))
        c.call('env.create',environment=ENVIRONMENT)
        s = c.call('open',environment=ENVIRONMENT)['space']
        for p in ({},{'length':64,'phase':.3}):
            c.call('create',plugin='field.currents',space=s,values=p)
        saved = c.call('env.flush',space=s)
        assert saved['revision']==saved['savedRevision']==2 and not saved['pending']
    return home


def gui_args(home,script,snapshot,theme='dark'):
    args = [DESKTOP,'--studio','--silent','--environment',ENVIRONMENT,'--nanoui-'+theme,
            '--nanoui-snapshot='+str(snapshot),'--nanoui-script='+script]
    return dict(args=args,env=dict(os.environ,CUTRANS_HOME=str(home)))


def open_target(c, ident=1):
    return dict(space=c.call('open',environment=ENVIRONMENT)['space'],id=ident)


def native(tmp,phase,twist=1,length=12,seed=7028,width=320,height=180):
    command = [tmp/'field','--output',tmp/'native.ppm','--width',str(width),'--height',str(height),
               '--phase',str(phase),'--twist',str(twist),'--length',str(length),'--seed',str(seed)]
    return command


def native_image(tmp,**params):
    sp.check_output(native(tmp,**params),timeout=10)
    return (tmp/'native.ppm').read_bytes().split(b'\n',3)[3]


def traces(path):
    return [line.split() for line in path.read_text().splitlines() if line.startswith('FIELD ')]


def observe(c,target,t):
    start = time.perf_counter_ns()
    reply = c.call('observe',**target,request=dict(DEFAULT,t=t),stats=True)
    elapsed = (time.perf_counter_ns()-start)/1e6
    s = reply['stats']
    assert s['renders']==1 and s['memoHits']==0 and s['bytes']==320*180*4
    return reply,elapsed


def paired(tmp,homes,mode):
    fresh = mode=='fresh'
    columns = ['native','sync','async','release']
    logs = {k:tmp/(mode+k+'.log') for k in homes}
    samples = {k:dict(kernel_ms=[],e2e_ms=[],observe_ms=[],rss=[]) for k in columns}
    frames = []
    with ExitStack() as stack:
        procs = {}
        if not fresh:
            worker = sp.Popen([*native(tmp,0),'--serve'],stdin=sp.PIPE,stdout=sp.PIPE,text=True)
            stack.callback(stop,worker)
            for k,home in homes.items():
                c = stack.enter_context(client(home,logs[k]))
                procs[k]=(c,open_target(c))
            for i in range(3):
                rpc(worker,'render '+str(1+i*.13))
                assert rpc(worker,'wait')['state']=='ready'
                for c,target in procs.values(): observe(c,target,8+i*1.04)
        for i in range(40):
            turn = i%len(columns)
            images = {}
            for k in columns[turn:]+columns[:turn]:
                row=samples[k]
                if k=='native':
                    cmd=native(tmp,i/40)
                    start=time.perf_counter_ns()
                    if fresh:
                        result=sp.check_output(cmd,timeout=10)
                        elapsed=(time.perf_counter_ns()-start)/1e6
                        stats=json.loads(result.splitlines()[-1])
                    else:
                        rpc(worker,'render '+str(i/40))
                        stats=rpc(worker,'wait')
                        elapsed=(time.perf_counter_ns()-start)/1e6
                    assert stats['state']=='ready'
                    row['kernel_ms'].append(stats['kernel_ms'])
                    row['rss'].append(stats['peak_bytes'])
                    images[k]=(tmp/'native.ppm').read_bytes().split(b'\n',3)[3]
                else:
                    start=time.perf_counter_ns()
                    if fresh:
                        with client(homes[k],logs[k]) as c:
                            reply,latency=observe(c,open_target(c),i/5)
                            row['rss'].append(finish_process(c))
                    else:
                        reply,latency=observe(*procs[k],i/5)
                    elapsed=(time.perf_counter_ns()-start)/1e6
                    row['observe_ms'].append(latency)
                    images[k]=pixels(reply)
                row['e2e_ms'].append(elapsed)
            assert len(set(images.values()))==1, (i,{k:sha256(v).hexdigest() for k,v in images.items()})
            frames.append(sha256(images['native']).hexdigest())
        for k,(c,_) in procs.items():
            samples[k]['rss'].append(finish_process(c))
    assert len(set(frames))==40
    assert sha256(''.join(frames).encode()).hexdigest()==BASELINE['rgb_sha256_series']
    assert not traces(logs['release'])
    for k in ('async','sync'):
        lines = traces(logs[k])
        assert len(lines)==3*(40 if fresh else 43), (k,len(lines))
        for i in range(40):
            a,b,e=lines[-120:][i*3:i*3+3]
            assert [a[1],b[1],e[1],e[-1]]==['eval','begin','end','1']
            assert a[2:6]==b[2:6]==e[2:6] and abs(float(a[5])-i/40)<1e-6
            assert (a[7]==b[7])==(k=='sync') and b[7]==e[7]
            samples[k]['kernel_ms'].append(int(e[8])/1e6)
    data=dict(distinct_exact_rgb_frames=40,async_verified_worker_frames=40,async_memo_hits=0)
    for k,row in samples.items():
        data[k]={'peak_rss_bytes':max(row.pop('rss'))}
        data[k].update({field:summary(vals) for field,vals in row.items() if vals})
    for metric in ('kernel_ms','e2e_ms'):
        pairs=zip(samples['async'][metric],samples['native'][metric])
        data['paired_async_minus_native_'+metric]=summary([a-b for a,b in pairs])
    pairs=zip(samples['async']['observe_ms'],samples['sync']['observe_ms'])
    data['paired_async_minus_sync_observe_ms']=summary([a-b for a,b in pairs])
    print(mode,json.dumps(data),flush=True)
    return data


def benchmarks(tmp):
    sp.run(['cc',*FLAGS,ROOT/'flow.c',ROOT/'studio.c','-lm','-o',tmp/'field'],check=True,cwd=tmp)
    variants=['media','async','sync','release']
    package_hashes={v:digest(pack(tmp,v)) for v in variants}
    homes={v:setup(tmp,v) for v in variants[1:]}
    metrics={mode:paired(tmp,homes,mode) for mode in ['fresh','resident']}
    return homes,package_hashes,metrics


BASELINE = json.loads((PROOF/'baseline.json').read_text())

def patch(c,target,key,value,rev):
    return c.call('patch',**target,revision=rev,
                  patches=[dict(op='replace',path='/'+key,value=value)])['revision']


def flush(c,space,rev):
    c.call('env.flush',space=space)
    saved=c.call('env.status',space=space)
    assert saved['revision']==saved['savedRevision']==rev and not saved['pending'] and not saved['error']


def until(condition,timeout=10):
    deadline=time.monotonic()+timeout
    while not condition():
        if time.monotonic()>deadline: raise TimeoutError('Desktop did not post expected event')
        time.sleep(.002)


def concurrent(tmp,home):
    log=tmp/'desktop.log'
    ready=tmp/'ready.json'
    shot=PROOF/'field-dark.png'
    script=('resize:920x640;id:composition/1;id:tab/inspector;id:field/twist;chord:cmd+a;'
            'type:-0.7;key:enter;live:0.3;id:composition/2;id:tab/stage;live:0.08;'
            'id:composition/1;live:0.7;targets:'+str(ready)+';live:3')
    with log.open('wb') as err, sp.Popen(**gui_args(home,script,shot),stdout=sp.PIPE,stderr=err) as desktop:
        try:
            until(ready.exists)
            with ExitStack() as connections:
                a,b,c=[connections.enter_context(client(home,tmp/'attach.log','attach')) for _ in range(3)]
                spaces=[v.call('env.list')['spaces'] for v in [a,b,c]]
                assert spaces[0]==spaces[1]==spaces[2] and len(spaces[0])==1
                s=spaces[0][0]['space']
                one,two=dict(space=s,id=1),dict(space=s,id=2)
                prior=c.call('read',**one)
                assert prior['value']['twist']==-.7 and prior['revision']==3
                with ThreadPoolExecutor(1) as pool:
                    # Request dimensions are deliberately distinct from the GUI viewport.
                    query=dict(t=.5,width=640,height=360)
                    job=pool.submit(a.call,'observe',**two,request=query,stats=True)
                    until(lambda:'FIELD begin 640 360 64 ' in log.read_text())
                    edit_start=time.time_ns()
                    rev=patch(b,one,'seed',773,3)
                    read=c.call('read',**one)
                    read_at=time.time_ns()
                    assert read['value']['seed']==773 and read['revision']==rev==4
                    rev=patch(b,two,'phase',.125,rev)
                    changed=c.call('read',**two)
                    change_at=time.time_ns()
                    assert changed['value']['phase']==.125 and changed['revision']==rev==5
                    try: job.result(timeout=10)
                    except ToolError as exc:
                        assert exc.payload['err']=='StaleInput', exc
                    else: raise AssertionError('obsolete observation unexpectedly published')
                flush(c,s,5)
                post=b.call('observe',**two,request=query)
            stdout,_=desktop.communicate(timeout=12)
            assert desktop.returncode==0 and json.loads(stdout)['revision']==5
        except BaseException:
            print(log.read_text()[-2800:])
            raise
    new=native_image(tmp,width=640,height=360,length=64,phase=.125+.5/8)
    assert pixels(post)==new and post['revision']==5
    events=traces(log)
    markers=[r for r in events if r[2:5]==['640','360','64'] and float(r[5])>.3]
    assert [r[1] for r in markers]==['eval','begin','end']
    a,b,e=markers
    assert a[7]!=b[7] and b[7]==e[7]
    assert int(b[6])<edit_start<=read_at<=change_at<int(e[6])
    aborted=[r for r in events if r[1]=='end' and r[4]=='64' and r[-1]=='0' and r[2]!='640']
    assert aborted, events
    abort = aborted[0]
    signal = next(r for r in events if r[1]=='cancel' and r[2:6]==abort[2:6] and r[7]==abort[7])
    assert 0<int(signal[8])<int(abort[3])
    assert any(r[1]=='end' and r[4]=='12' and r[-1]=='1' and int(r[6])>int(aborted[0][6]) for r in events)
    with client(home,tmp/'reopen.log') as c:
        target=open_target(c)
        assert c.call('read',**target)['value']==read['value']
        assert c.call('read',space=target['space'],id=2)['value']==changed['value']
        actual=pixels(c.call('observe',**target,request=DEFAULT))
        assert actual==native_image(tmp,phase=0,seed=773,twist=-.7)
    return dict(three_attached_clients=True,gui_twist=-.7,other_seed=773,changed_phase=.125,
                kernel_ms=int(e[8])/1e6,unrelated_write_and_read_ms=(read_at-edit_start)/1e6,
                both_edits_read_back_ms=(change_at-edit_start)/1e6,
                second_read_before_old_frame_finished_ms=(int(e[6])-change_at)/1e6,
                old_revision=3,new_revision=5,saved_revision=5,reopen_exact=True,
                obsolete_observation='StaleInput',new_rgb_verified=True,
                cancelled_after_work_ms=[int(r[8])/1e6 for r in aborted],
                cancelled_rows=int(signal[8]),total_rows=int(abort[3]),
                cancel_seen_to_kernel_return_ms=(int(abort[6])-int(signal[6]))/1e6,
                replacement_completed=True,screen=shot.name)


def production(tmp,home):
    shot=PROOF/'field-light.png'
    script=('resize:800x600;id:composition/1;id:tab/inspector;id:field/phase;'
            'chord:cmd+a;type:0.125;key:enter;live:0.65')
    result=sp.run(**gui_args(home,script,shot,'light'),capture_output=True,timeout=15,check=True)
    assert json.loads(result.stdout)['revision']==3
    with client(home,tmp/'production.log') as c:
        target=open_target(c)
        read=c.call('read',**target)
        assert read['value']['phase']==.125
        rev=patch(c,target,'length',18,read['revision'])
        assert c.call('read',**target)['value']['length']==18
        try: patch(c,target,'length',0,rev)
        except ToolError as exc: rejection=exc.payload['err']
        else: raise AssertionError('invalid length accepted')
        flush(c,target['space'],rev)
        expected=native_image(tmp,length=18,phase=.125)
        assert pixels(c.call('observe',**target,request=DEFAULT))==expected
    with client(home,tmp/'production.log') as c:
        target=open_target(c)
        saved=c.call('read',**target)
        assert saved['value']==dict(phase=.125,twist=1,length=18,seed=7028)
        assert pixels(c.call('observe',**target,request=DEFAULT))==expected
        assert not traces(tmp/'production.log')
    return dict(screen=shot.name,gui_phase=.125,mcp_length=18,invalid_length_error=rejection,
                exact_after_reopen=True,saved_revision=rev,rgb_sha256=sha256(expected).hexdigest())


def validate(tmp):
    started=time.monotonic()
    for name,record in BASELINE['files'].items():
        assert digest(ROOT/name)==record['sha256'], name+' changed since standalone baseline'
    artifacts={'desktop':digest(DESKTOP),'host':digest(HOST)}
    homes,packages,measures=benchmarks(tmp)
    interaction=concurrent(tmp,homes['async'])
    clean=production(tmp,homes['release'])
    assert artifacts=={'desktop':digest(DESKTOP),'host':digest(HOST)}
    added={name:dict(sha256=digest(ROOT/name),lines=len((ROOT/name).read_bytes().splitlines()))
           for name in ('plugin.c','plugin.json','probe.h','integration.py')}
    footprint=dict(kernel_changed=0,standalone_changed=0,adapter=added['plugin.c']['lines'],
                   manifest=added['plugin.json']['lines'],tests=sum(added[k]['lines'] for k in ('probe.h','integration.py')))
    version = plistlib.loads((BIN.parent/'Info.plist').read_bytes())
    report=dict(**artifacts,package_sha256=packages,abi=46,build=int(version['CFBundleVersion']),plugin='field.currents',
                files=added,added_lines=footprint,baseline_sha256=digest(PROOF/'baseline.json'),
                rgb_sha256_series=BASELINE['rgb_sha256_series'],gui=interaction,production=clean,
                paired=measures,
                method=[
                  '40 phases i/40 in each series, 320x180, length 12, seed 7028 and twist 1. Plugin uses t=i/5 seconds.',
                  'Execution order rotates among native CLI, traced sync, traced async and uninstrumented release.',
                  'Each fresh run starts a new process. Installed home reused, no OS/JIT cache purge. Resident has 3 warmups.',
                  'Nearest-rank p50/p95. Native E2E includes PPM file close. Fresh adds new process and exit.',
                  'MCP observe_ms includes observe(stats=True), PNG, wire and JSON parsing. Pixel verification excluded.',
                  'MCP e2e_ms also includes init/open/exit for fresh. RSS via wait4 for headless, getrusage for native.',
                  'Timed kernel excludes tracing, allocation, pending dispatch and PNG. Distinct thread verified by trace.',
                  'Paired differences are medians and p95 of per-phase differences, not differences of percentiles.',
                  'The GUI cancellation timer starts when the plugin first sees cancellation, not at the UI event.',
                ],
                finished_utc=datetime.now(timezone.utc).isoformat(),
                validation_seconds=round(time.monotonic()-started,2))
    (PROOF/'integration.json').write_text(json.dumps(report,indent=2,ensure_ascii=False)+'\n')
    print(json.dumps(dict(gui=interaction,production=clean,added_lines=footprint),indent=2))


if __name__=='__main__':
    with tempfile.TemporaryDirectory(dir=os.environ['CUTRANS_SCRATCH_DIR']) as d:
        os.environ.update(TMPDIR=d,CUTRANS_HOME=str(Path(d)/'home'))
        validate(Path(d))
