"""Run from a managed workspace with the path to a frozen Cutrans release."""
import base64
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import math
import os
import plistlib
from pathlib import Path
import shutil
import statistics
import struct
import subprocess
import sys
import tempfile
import time
import zlib

import baseline as b

ROOT = Path(__file__).resolve().parent
RELEASE = Path(sys.argv[1]).resolve()
SDK = RELEASE / "SDK"
APP = RELEASE / "Cutrans 0.46.app/Contents/MacOS"
HOST, DESKTOP = APP / "cutrans-headless", APP / "cutrans"
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"]).resolve()
sys.path.insert(0, str(SDK))
from client import install_services, Client

NAME = 'Luma'
MEDIA = SDK / 'deps/ct.media'
SIZES = b.SIZES


@contextmanager
def workspace():
    with tempfile.TemporaryDirectory(dir=os.environ['CUTRANS_SCRATCH_DIR']) as tmp:
        os.chdir(tmp)
        os.environ.update(TMPDIR=tmp, CLANG_MODULE_CACHE_PATH=tmp+'/modules',
                          CUTRANS_HOME=tmp+'/gui')
        yield Path(tmp)


def build(tmp):
    for target, file in [('luma', 'cli.c'), ('bench', 'bench.c'), ('pair', 'pair.c')]:
        subprocess.run(['cc', *b.FLAGS, ROOT/'luma.c', ROOT/file, '-o', target], check=True)
    meter = tmp/'meter'
    meter.mkdir()
    for name in ('plugin.json', 'luma.c', 'luma.h'):
        shutil.copyfile(ROOT/name, meter/name)
    (meter/'plugin.c').write_text('#define LUMA_PROFILE 1\n'+(ROOT/'plugin.c').read_text())
    for source, name in [(MEDIA,'media'), (ROOT/'fixture','fixture'), (ROOT,'normal'), (meter,'meter')]:
        cmd = [sys.executable,'-B',SDK/'pack.py',source,tmp/(name+'.cti')]
        if source != MEDIA:
            cmd += ['--lib', MEDIA]
        subprocess.run(cmd, check=True)


@contextmanager
def session(home, peaks):
    # Capture the instrumented build's timestamps without modifying its projection.
    with open('events.txt','wb') as log:
        saved = os.dup(2)
        try:
            os.dup2(log.fileno(),2)
            c = Client(HOST, home=home, mode='isolated').__enter__()
        finally:
            os.dup2(saved,2)
            os.close(saved)
        try:
            yield c
        finally:
            proc = c.process
            proc.stdin.close()
            proc.stdout.close()
            _, code, usage = os.wait4(proc.pid,0)
            proc.returncode = os.waitstatus_to_exitcode(code)
            peaks.append(round(usage.ru_maxrss/1048576,4))
            if code or sys.exc_info()[0]:
                print(Path('events.txt').read_text()[-1000:])
            assert code == 0


def install(c, tmp, profile):
    for pkg in ('media','fixture','meter' if profile else 'normal'):
        c.call('install',path=str(tmp/(pkg+'.cti')))


def setup(c,tmp,env):
    if env:
        c.call('env.create',environment=NAME)
        s = c.call('open',environment=NAME)['space']
    else:
        s = c.call('blank')['space']
    item = c.call('asset.import',space=s,path=str(tmp/'chart.pam'))
    asset = item['id']
    src = c.call('create',space=s,plugin='luma.fixture',title='PAM',values=dict(file=asset))['id']
    dst = c.call('create',space=s,plugin='luma.detail',title='Luma',values=dict(source=src))['id']
    return dict(space=s,id=dst)


def observe(c,target,w,h):
    start = time.perf_counter_ns()
    r = c.call('observe',**target,stats=True,request=dict(width=w,height=h))
    elapsed = (time.perf_counter_ns()-start)/1e6
    return elapsed,r


def gui(tmp,target,script,name,theme='dark'):
    box = [DESKTOP,'--studio','--silent','--environment',NAME,'--nanoui-'+theme,
           '--nanoui-snapshot='+str(PROOF/(name+'.png')),
           '--nanoui-script=resize:1050x720;id:composition/'+str(target['id'])+';'+script]
    return subprocess.check_output(box,text=True,timeout=35)


def pixels(image, w, h):
    data = base64.b64decode(image,validate=True)
    assert data[:8] == b'\x89PNG\r\n\x1a\n' and struct.unpack('>IIBB',data[16:26]) == (w,h,8,6)
    pos = 8
    compressed = []
    while pos < len(data):
        n = int.from_bytes(data[pos:pos+4],'big')
        if data[pos+4:pos+8] == b'IDAT':
            compressed.append(data[pos+8:pos+8+n])
        pos += n+12
    raw = zlib.decompress(b''.join(compressed))
    stride = w*4+1
    assert len(raw) == stride*h and set(raw[::stride]) == {0}, 'Expected RGBA PNG filter type 0'
    return b''.join(raw[i+1:i+stride] for i in range(0,len(raw),stride))


def cli_values(values):
    cmd = ['./luma','chart.pam','out.pam']
    for name in ('strength','noise','edge','radius'):
        cmd += ['--'+name,str(values[name])]
    subprocess.run(cmd,check=True)
    return Path('out.pam').read_bytes().split(b'ENDHDR\n',1)[1]


def check_frame(c,q,w,h,expected):
    ms, result = observe(c,q,w,h)
    assert result['width'] == w and result['height'] == h
    stats = result['stats']
    assert stats['renders'] == 2 and stats['memoHits'] == 0,stats
    assert [step['bytes'] for step in stats['samples']] == [w*h*4,w*h*4]
    assert pixels(result['image'],w,h) == expected
    return ms


def check_edits(tmp):
    w,h = 320,180
    subprocess.run(['./bench',str(w),str(h),'1'],check=True,stdout=subprocess.DEVNULL)
    home = tmp/'gui'
    install_services(HOST, home, SDK.parent / "Plugins")
    peaks = []
    states = []
    def verify(c,q,expected_strength,expected_noise):
        r = c.call('read',**q)
        values = r['value']
        assert (values['strength'],values['noise']) == (expected_strength,expected_noise), r
        frame = cli_values(values)
        check_frame(c,q,w,h,frame)
        states.append(dict(revision=r['revision'],values=values,sha256=b.sha(frame)))
        return r

    with session(home,peaks) as c:
        install(c,tmp,False)
        q = setup(c,tmp,True)
        verify(c,q,120,4)
        c.call('env.flush',space=q['space'])
    script = ('id:tab/inspector;id:field/strength;chord:cmd+a;type:-85;key:enter;'
              'live:0.25;targets:'+str(tmp/'gui.json'))
    edited = json.loads(gui(tmp,q,script,'controls'))
    assert edited['revision'] == states[0]['revision']+1
    controls = json.loads(Path('gui.json').read_text())
    by_id = {i['id']:i['value'] for i in controls if i['id'].startswith('field/')}
    assert '-85' in by_id['field/strength']
    with session(home,peaks) as c:
        q['space'] = c.call('open',environment=NAME)['space']
        r = verify(c,q,-85,4)
        c.call('patch',**q,revision=r['revision'],patches=[dict(op='replace',path='/noise',value=10)])
        r = verify(c,q,-85,10)
        status = c.call('env.flush',space=q['space'])
        assert status == c.call('env.status',space=q['space'])
        assert not status['pending'] and status['error'] is None
        assert status['savedRevision'] == status['revision'] == r['revision']
    script = ('id:tab/inspector;live:0.15;targets:'+str(tmp/'reopened.json')+
              ';snap:'+str(PROOF/'reopened.png')+';id:tab/stage;live:0.25')
    reopened = json.loads(gui(tmp,q,script,'stage','light'))
    assert reopened['revision'] == status['savedRevision']
    after = json.loads(Path('reopened.json').read_text())
    final = {i['id']:i['value'] for i in after if i['id'].startswith('field/')}
    assert '-85' in final['field/strength'] and final['field/noise'] == '10'
    with session(home,peaks) as c:
        q['space'] = c.call('open',environment=NAME)['space']
        verify(c,q,-85,10)
    assert states[-1] == states[-2] and len(set(s['sha256'] for s in states)) == 3
    return dict(states=states, after_gui=by_id, reopened=final, saved=status['savedRevision'],
                captures=['controls.png','reopened.png','stage.png'], host_peak_MiB=max(peaks))


def dist(samples):
    return dict(n=len(samples),p50_ms=round(statistics.median(samples),6),
                p95_ms=round(sorted(samples)[math.ceil(.95*len(samples))-1],6))


def summary(rows):
    stats = {key:dist([r[key] for r in rows]) for key in rows[0]}
    ratios = [r['plugin']/r['independent'] for r in rows]
    stats.update(paired_median_ratio=round(statistics.median(ratios),6),
                 paired_median_delta_ms=round(statistics.median(
                     r['plugin']-r['independent'] for r in rows),6))
    return stats


@contextmanager
def reference(w,h,peaks):
    proc = subprocess.Popen(['./pair',str(w),str(h)],stdin=subprocess.PIPE,stdout=subprocess.PIPE)
    try:
        def measure():
            proc.stdin.write(b'X')
            proc.stdin.flush()
            return float(proc.stdout.readline())
        yield measure
    finally:
        proc.stdin.close()
        proc.stdout.close()
        _, status, usage = os.wait4(proc.pid,0)
        proc.returncode = os.waitstatus_to_exitcode(status)
        peaks.append(round(usage.ru_maxrss/1048576,4))
        assert status == 0


COLD = 20
WARM = 31


def benchmark(tmp,w,h,frozen):
    subprocess.run(['./bench',str(w),str(h),'1'],check=True,stdout=subprocess.DEVNULL)
    raw = Path('chart.pam').read_bytes().split(b'ENDHDR\n',1)[1]
    expected = Path('kernel.rgba').read_bytes()
    assert b.sha(raw) == frozen['src_rgba_sha256'] and b.sha(expected) == frozen['dst_rgba_sha256']
    Path('in.rgba').write_bytes(raw)
    del raw
    home = tmp/('p'+str(w))
    install_services(HOST, home, SDK.parent / "Plugins")
    host_peaks, indep_peaks, cli_peaks = [], [], []
    cold, warm = [], []
    for i in range(COLD):
        rows = []
        with session(home,host_peaks) as c, reference(w,h,indep_peaks) as run:
            if i == 0:
                install(c,tmp,True)
            q = setup(c,tmp,False)
            # Reverse the order in every other pair. MCP timing ends after
            # receiving and parsing its complete JSON/base64 response.
            for j in range(1+(WARM if i == COLD-1 else 0)):
                if (i+j) % 2 == 0:
                    direct = run()
                mcp = check_frame(c,q,w,h,expected)
                if (i+j) % 2:
                    direct = run()
                cli,rss = b.spawn(['./luma','chart.pam','out.pam'])
                cli_peaks.append(rss)
                assert Path('out.pam').read_bytes().split(b'ENDHDR\n',1)[1] == expected
                rows.append(dict(independent=direct,mcp=mcp,cli=cli))
        assert Path('pair.rgba').read_bytes() == expected
        events = [line.split() for line in Path('events.txt').read_text().splitlines()
                  if line.startswith('LUMA_MS ')]
        assert len(events) == len(rows), (events, len(rows))
        for event,row in zip(events,rows):
            assert [int(v) for v in event[1:3]] == [w,h]
            row['plugin'] = float(event[3])
            assert 0 < row['plugin'] <= row['mcp']
        cold.append(rows[0])
        warm += rows[1:]
        if (i+1) % 10 == 0:
            print(w,h,i+1,'launches',len(warm),'warm',flush=True)
    assert (len(cold),len(warm)) == (COLD,WARM)
    result = dict(width=w,height=h,src_rgba_sha256=frozen['src_rgba_sha256'],
                  dst_rgba_sha256=b.sha(expected),exact_matches=COLD+WARM,
                  kernel_events=COLD+WARM,memo_hits=0,renders_per_request=2,
                  cold=summary(cold),warm=summary(warm),
                  peak_MiB=dict(host=max(host_peaks),cli=max(cli_peaks),independent=max(indep_peaks)))
    print(result,flush=True)
    return result


def sources():
    files = ['plugin.c','plugin.json','pair.c','integration.py','fixture/plugin.c','fixture/plugin.json']
    return {f:dict(sha256=b.sha((ROOT/f).read_bytes()),lines=len((ROOT/f).read_bytes().splitlines()))
            for f in files}


def fingerprints():
    return dict(desktop=b.sha(DESKTOP.read_bytes()),host=b.sha(HOST.read_bytes()))


def main():
    assert __debug__, 'Assertions are required'
    start = datetime.now(timezone.utc)
    baseline = max(PROOF.glob('luma-baseline-*.json'))
    frozen = json.loads(baseline.read_text())
    assert frozen['source'] == b.code_info()
    files = sources()
    version = plistlib.loads((APP.parent/'Info.plist').read_bytes())
    report = dict(**fingerprints(),version=f"0.46 build {version['CFBundleVersion']}",baseline=baseline.name,
                  started=start.isoformat(),hardware=frozen['cpu'],source=files,
                  unchanged=b.code_info()['sha256'],sizes=[],
                  lines=dict(core=0,cli=0,adapter=files['plugin.c']['lines'],
                             manifest=files['plugin.json']['lines'],
                             tests=sum(v['lines'] for k,v in files.items()
                                       if k not in ('plugin.c','plugin.json'))),
                  method='20 fresh processes per size, first render after setup. 31 subsequent '
                  'requests in the last process. Paired order alternates. Host receives PAM through '
                  'a fixture, direct reads identical RGBA, CLI launches fresh for every sample. '
                  'Observe includes stats and JSON/base64 PNG delivery, excludes PNG decode and '
                  'comparison. Instrumented renders call ephemeral, assert one timing entry and '
                  'two real renders per request. No filesystem cache purge. Peak is wait4 ru_maxrss.')
    with workspace() as tmp:
        build(tmp)
        report['edits'] = check_edits(tmp)
        print(report['edits'],flush=True)
        for item in frozen['sizes']:
            report['sizes'].append(benchmark(tmp,item['width'],item['height'],item))
        assert files == sources() and frozen['source'] == b.code_info()
        assert all(report[k] == v for k,v in fingerprints().items())
        report['finished'] = datetime.now(timezone.utc).isoformat()
        report['run_seconds'] = (datetime.now(timezone.utc)-start).total_seconds()
        (PROOF/'integration.json').write_text(json.dumps(report,indent=2,ensure_ascii=False)+'\n')
        print('Complete',PROOF/'integration.json',report['lines'],report['run_seconds'])


if __name__ == '__main__':
    main()
