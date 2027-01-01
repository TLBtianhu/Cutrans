"""Run in a managed task. Only the supplied, released SDK and binaries are used."""
import base64
import hashlib
import json
import os
from pathlib import Path
from statistics import mean, median
import subprocess
import sys
import tempfile
import time

from baseline import sha

root = Path(sys.argv[1]).resolve()
sdk = root/'SDK'
sys.path.insert(0, str(sdk))
from client import install_services, Client

app = root/'Cutrans 0.46.app/Contents/MacOS'
desktop = app/'cutrans'
host = app/'cutrans-headless'
proof = Path(os.environ['CUTRANS_PROOF_DIR'])
scratch = Path(os.environ['CUTRANS_SCRATCH_DIR'])
baseline = json.loads((proof/'baseline.json').read_text())
for name,digest in baseline['source'].items():
    assert sha(name) == digest, name
A,B,C = [dict(x=r['x'],y=r['y']) for r in baseline['runs']]
expected = {(r['x'],r['y']):r['sha256'] for r in baseline['runs']}
title = 'Prism'
editor = 'optics.prism/tip'
native = dict(width=480,height=300)
package = 'optics.prism'

def time_call(fn, *args, **kwargs):
    start = time.perf_counter_ns()
    data = fn(*args, **kwargs)
    return data, (time.perf_counter_ns()-start)/1e6

def digest(response):
    return hashlib.sha256(base64.b64decode(response['rgba'])).hexdigest()

def project(c,item,xy):
    r = c.call('observe',**item,request=native,delivery={'encoding':'rgba'},stats=True)
    assert r['stats']['renders']==1 and digest(r)==expected[xy['x'],xy['y']]
    return digest(r)

def save(c,s):
    c.call('env.flush',space=s)
    info=c.call('env.status',space=s)
    assert not info['pending'] and info['error'] is None and info['revision']==info['savedRevision']
    return info

def prepare(c,cti):
    c.call('install',path=str(cti))
    c.call('env.create',environment=title)
    s=c.call('open',environment=title)['space']
    i=c.call('create',space=s,plugin=package)['id']
    return dict(space=s,id=i)

def timed_package(tmp):
    src=tmp/'meter'; src.mkdir()
    for f in ['plugin.json','prism.h','prism.c']:
        (src/f).write_bytes(Path(f).read_bytes())
    instrumented = Path('plugin.c').read_text().replace('exposure(*photo,top(c,v));', '''
    Point p=top(c,v);
    clock_t before=clock();
    exposure(*photo,p);
    clock_t delta=clock()-before;
    fprintf(stderr,"PRISM %.3f\\n",1e6*delta/CLOCKS_PER_SEC);
    ''')
    (src/'plugin.c').write_text('#include <stdio.h>\n#include <time.h>\n'+instrumented)
    cti=tmp/'meter.cti'
    subprocess.run([sys.executable,'-B',sdk/'pack.py',src,cti],check=True)
    return cti

def measure(tmp):
    # Capture stderr from the instrumented test plugin only.
    cti=timed_package(tmp)
    file=tmp/'kernel.log'
    records=[]
    with file.open('wb') as out:
        old=os.dup(2)
        os.dup2(out.fileno(),2)
        try:
            install_services(host, tmp / 'meter-home', sdk.parent / "Plugins")
            with Client(host,home=tmp/'meter-home',mode='isolated') as c:
                item=prepare(c,cti)
                for xy in [A,B,C]:
                    if xy!=A:
                        rev=c.call('read',**item)['revision']
                        c.call('write',**item,revision=rev,values=xy)
                    for i in range(101):
                        r=c.call('observe',**item,request=native,stats=True,
                                 delivery=dict(encoding='none' if i else 'rgba'))
                        assert r['stats']['renders']==1
                        if i==0:
                            assert digest(r)==expected[xy['x'],xy['y']]
                        c.call('frame.release',space=item['space'],frame=r['frame'])
        finally:
            os.dup2(old,2)
            os.close(old)
    log=file.read_text()
    durations=[float(line.split()[1]) for line in log.splitlines() if line.startswith('PRISM ')]
    assert len(durations)==303,log[-600:]
    for j,xy in enumerate([A,B,C]):
        times=durations[101*j:101*(j+1)]
        records.append(dict(**xy,first_us=times[0],steady_us=mean(times[1:]),median_us=median(times[1:])))
    return dict(instrumented_package=sha(cti),samples_per_input=101,clock='clock() CPU us',runs=records)

def cold_start(tmp,cti):
    # Start from an installed plugin and saved work, without a running client.
    result=[]
    for xy in [A,B,C]:
        home=tmp/f"cold-{xy['x']}"
        install_services(host, home, sdk.parent / "Plugins")
        with Client(host,home=home,mode='isolated') as c:
            item=prepare(c,cti)
            if xy!=A:
                rev=c.call('read',**item)['revision']
                c.call('write',**item,revision=rev,values=xy)
            save(c,item['space'])
        path=tmp/'first.rgba'
        t=time.perf_counter_ns()
        with Client(host,home=home,mode='isolated') as c:
            item['space']=c.call('open',environment=title)['space']
            r=c.call('observe',**item,request=native,stats=True,
                     delivery=dict(encoding='file',path=str(path)))
            elapsed=(time.perf_counter_ns()-t)/1e6
            assert r['stats']['renders']==1 and sha(path)==expected[xy['x'],xy['y']]
            path.unlink()
        result.append(dict(**xy,cold_open_to_file_ms=elapsed))
    return result

def benchmark(c,item,tmp):
    details=[]
    for xy in [A,B,C]:
        r=c.call('read',**item)
        if r['value']!=xy:
            c.call('write',**item,revision=r['revision'],values=xy)
        row=dict(**xy,sha256=expected[xy['x'],xy['y']])
        for codec in ['file','none','png','rgba']:
            times=[]
            for i in range(11):
                path=tmp/'uncompressed.rgba'
                delivery=dict(encoding=codec)
                if codec=='file':
                    delivery.update(path=str(path))
                r,ms=time_call(c.call,'observe',**item,request=native,stats=True,delivery=delivery)
                assert r['stats']['renders']==1 and r['stats']['bytes']==576000
                if codec=='file':
                    assert sha(path)==expected[xy['x'],xy['y']]
                    path.unlink()
                if codec=='rgba':
                    assert digest(r)==expected[xy['x'],xy['y']]
                times.append(ms)
                c.call('frame.release',space=item['space'],frame=r['frame'])
            row[codec]=dict(first_ms=times[0],median_next_10_ms=median(times[1:]))
        details.append(row)
    return details

def miss(c,item):
    # A 10-point hit radius at 2x must reject a pickup 21 pixels from the vertex.
    r=c.call('observe',**item,editor=editor,request=dict(width=960,height=600,scale=2),
             delivery=dict(encoding='none'))
    stroke=dict(space=item['space'],observation=r['observation'])
    c.call('pointer',**stroke,phase='down',x=501,y=100)
    c.call('pointer',**stroke,phase='drag',x=480,y=100)
    c.call('pointer',**stroke,phase='up',x=640,y=200)
    read=c.call('read',**item)
    assert read['value']==A and read['revision']==r['revision']
    return dict(offset_pixels=21,scale=2,revision=read['revision'])

def themes(c,item):
    s=item['space']
    before=c.call('read',**item)
    hashes={}
    for mode in ['dark','light']:
        scope=dict(observer='checker',viewId=mode)
        c.call('view',**item,**scope,editor=editor,settings={'ruler':mode=='light'})
        r=c.call('observe',**item,**scope,editor=editor,request=native,
                 appearance=mode,delivery=dict(encoding='rgba'))
        assert r['view']['ruler']==(mode=='light')
        if mode=='light':
            assert not c.call('state',space=s,observer='checker',viewId='dark')['view']['settings']['ruler']
        if mode=='dark':
            c.call('view',**item,observer='comparison',viewId=mode,editor=editor,settings={'ruler':True})
            scope['observer']='comparison'
        r=c.call('observe',**item,**scope,editor=editor,request=native,
                 appearance=mode,delivery=dict(encoding='rgba'))
        hashes[mode]=digest(r)
        pixels=base64.b64decode(r['rgba'])
        i=4*(480*A['y']+A['x'])
        assert pixels[i:i+3].hex()==('ffb74d' if mode=='dark' else '8e4200')
        c.call('pointer',space=s,**scope,phase='down',observation=r['observation'],**A)
        drag=c.call('pointer',space=s,**scope,phase='drag',observation=r['observation'],includeValues=True,**B)
        assert drag['values']==B and drag['preview']
        assert c.call('read',**item)==before
        assert c.call('pointer',space=s,**scope,phase='cancel',observation=r['observation'])['cancelled']
        assert project(c,item,A)==expected[A['x'],A['y']]
    assert hashes['light']!=hashes['dark'] and c.call('read',**item)==before
    return dict(editor_sha256=hashes,projection_sha256=project(c,item,A),
                cancel_preserved_revision=before['revision'],both_themes_drag_preview=B)

def crop_drag(c,item):
    s=item['space']
    scope=dict(observer='prism-writer',viewId='canvas')
    roi=dict(x=410,y=44,width=240,height=160)
    r=c.call('observe',**item,**scope,editor=editor,appearance='dark',
             request=dict(width=960,height=600,scale=2),
             delivery=dict(crop=roi,maxWidth=60,encoding='rgba'))
    assert (r['width'],r['height'])==(60,40)
    pt=c.call('frame.point',space=s,frame=r['frame'],x=30,y=20)
    assert (pt['x'],pt['y'],pt['observation'])==(532,126,r['observation']),pt
    full=c.call('frame.get',space=s,frame=r['frame'],delivery=dict(encoding='rgba'))
    assert (full['width'],full['height'])==(960,600)
    i=(20*60+30)*4
    j=(pt['y']*960+pt['x'])*4
    px=base64.b64decode(r['rgba'])[i:i+4]
    assert px==base64.b64decode(full['rgba'])[j:j+4]==bytes.fromhex('ffb74dff')
    stroke=dict(space=s,observation=pt['observation'],**scope)
    c.call('pointer',**stroke,phase='down',x=pt['x'],y=pt['y'])
    # Keep the same 2-pixel pickup offset on the 2x canvas.
    dest=dict(x=422,y=182)
    drag=c.call('pointer',**stroke,phase='drag',includeValues=True,**dest)
    assert drag['values']==C and c.call('read',**item)['value']==B,drag
    up=c.call('pointer',**stroke,phase='up',**dest)
    assert c.call('read',**item)['value']==C
    old=c.call('frame.get',space=s,frame=r['frame'],delivery=dict(encoding='rgba'))
    assert digest(old)==digest(full)
    for frame in [old,full,r]:
        assert c.call('frame.release',space=s,frame=frame['frame'])['released']
    return dict(crop=roi,delivery=[60,40],delivery_point=[30,20],source_point=pt,
                up=up,values=C,old_frame_preserved=True,projection_sha256=project(c,item,C))

def gui_args(i,path,steps,dark=False,size='910x660'):
    commands=['resize:'+size,'id:composition/'+str(i),'id:tab/inspector','live:0.20']+steps
    return [desktop,'--studio','--silent','--environment',title,
            '--nanoui-snapshot='+str(path),'--nanoui-script='+';'.join(commands)]+(['--nanoui-dark'] if dark else [])

def targets(path,xy):
    controls={t['id']:t for t in json.loads(path.read_text())}
    for key in ('x','y'):
        assert controls['field/'+key]['value']==str(xy[key])+' px',(key,controls['field/'+key])
    surface=next(v for v in controls.values() if v['action']=='editSurface')
    assert surface['available'] and surface['role']=='image'
    return surface['rect']

def wait_for(path,proc):
    until=time.monotonic()+10
    while not path.exists() and time.monotonic()<until and proc.poll() is None:
        time.sleep(.02)
    assert path.is_file(),path

def snapshot(i,d,xy,name,dark=False,size='910x660'):
    t=d/(name+'.json')
    status=json.loads(subprocess.check_output(gui_args(i,proof/(name+'.png'),['targets:'+str(t)],dark,size)))
    return dict(rect=targets(t,xy),xy=xy,revision=status['revision'],png_sha256=sha(proof/(name+'.png')))

def linked(i,d,rect):
    assert rect['h']==300 and rect['w']>=480
    dx=int(rect['x']+(rect['w']-480)/2+.5)
    dy=rect['y']
    start=f"{dx+A['x']},{dy+A['y']}"
    end=f"{dx+B['x']},{dy+B['y']}"
    commands=['down:'+start,'move:'+end,'up','live:0.25',
              'snap:'+str(proof/'gui-drag.png'),'targets:'+str(d/'drag.json'),'live:2.5',
              'snap:'+str(proof/'gui-mcp.png'),'targets:'+str(d/'mcp.json'),
              'id:studio/undo','live:0.25','targets:'+str(d/'undo.json'),'live:1.25',
              'targets:'+str(d/'redo.json')]
    with subprocess.Popen(gui_args(i,proof/'gui-redo.png',commands,dark=True),stdout=subprocess.PIPE) as proc:
        wait_for(d/'drag.json',proc)
        assert targets(d/'drag.json',B)==rect
        with Client(host,mode='attach') as c:
            s=next(row['space'] for row in c.call('env.list')['spaces'] if row['environment']==title)
            item=dict(space=s,id=i)
            after_gui=c.call('read',**item)
            assert after_gui['value']==B
            gui_hash=project(c,item,B)
            converted=crop_drag(c,item)
            wait_for(d/'undo.json',proc)
            assert targets(d/'mcp.json',C)==targets(d/'undo.json',B)==rect
            after_undo=c.call('read',**item)
            assert after_undo['value']==B,after_undo
            assert project(c,item,B)==gui_hash
            redo=c.call('redo',space=s)
            assert c.call('read',**item)['value']==C
            saved=save(c,s)
        status=json.loads(proc.communicate(timeout=10)[0])
        assert proc.returncode==0 and targets(d/'redo.json',C)==rect
    assert saved['revision']==status['revision']==redo['revision']==after_gui['revision']+3
    return (dict(gui_drag=[start,end],read_after_gui=after_gui,after_mcp=C,read_after_gui_undo=after_undo,
                 gui_after_mcp_redo=C,final_revision=status['revision'],projection_after_drag=gui_hash),
            dict(frame=converted,redo=redo,save=saved))

def main(d):
    result=dict(host=sha(host),desktop=sha(desktop),sdk=sha(root/'Cutrans-SDK-0.46.zip'),
                baseline=sha(proof/'baseline.json'),kernel_changes=0,
                sources={f:dict(sha256=sha(f),lines=len(Path(f).read_text().splitlines()))
                         for f in [*baseline['source'],'plugin.c','plugin.json','integration.py']})
    cti=d/'optics.prism.cti'
    subprocess.run([sys.executable,'-B',sdk/'pack.py','.',cti],check=True)
    result['package']=sha(cti)
    result['kernel']=measure(d)
    result['cold']=cold_start(d,cti)
    install_services(host, d / 'bench-home', sdk.parent / "Plugins")
    with Client(host,home=d/'bench-home',mode='isolated') as c:
        bench_item=prepare(c,cti)
        result['delivery']=benchmark(c,bench_item,d)
    os.environ['CUTRANS_HOME']=str(d/'user')
    install_services(host, os.environ['CUTRANS_HOME'], sdk.parent / "Plugins")
    with Client(host,mode='isolated') as c:
        item=prepare(c,cti)
        i=item['id']
        miss_test=miss(c,item)
        themes_test=themes(c,item)
        save(c,item['space'])
    light=snapshot(i,d,A,'light')
    dark=snapshot(i,d,A,'dark',True)
    assert light['rect']==dark['rect'] and light['revision']==dark['revision']==1
    gui,mcp=linked(i,d,light['rect'])
    gui.update(light=light,dark=dark,reopened=snapshot(i,d,C,'reopened-narrow',False,'780x610'))
    mcp.update(themes=themes_test,miss=miss_test)
    with Client(host,mode='isolated') as c:
        item=dict(space=c.call('open',environment=title)['space'],id=i)
        reopened=c.call('read',**item)
        assert reopened['value']==C
        mcp.update(reopened=reopened,reopened_projection_sha256=project(c,item,C))
    result.update(mcp=mcp,gui=gui,release=root.name,
                  screenshots={path.name:sha(path) for path in sorted(proof.glob('*.png'))})
    (proof/'integration.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps(result,indent=2))

if __name__=='__main__':
    with tempfile.TemporaryDirectory(dir=scratch) as tmp:
        main(Path(tmp))
