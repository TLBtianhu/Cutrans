"""Build the standalone renderer and compare fresh vs resident process requests."""
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import platform
from struct import pack
import subprocess as sp
from tempfile import TemporaryDirectory
from time import perf_counter_ns
import zlib

ROOT = Path(__file__).resolve().parent
PROOF = Path(os.environ['CUTRANS_PROOF_DIR'])
FLAGS = '-std=c11 -pedantic -Wall -Wextra -Werror -O3 -ffp-contract=off -pthread'.split()


def summary(samples):
    ordered = sorted(samples)
    return {f'p{q}': round(ordered[math.ceil(len(samples)*q/100)-1], 4) for q in (50, 95)}


def png(ppm, width, height, target):
    header = ('P6\n%d %d\n255\n' % (width,height)).encode()
    assert ppm.startswith(header) and len(ppm) == len(header)+width*height*3
    stride = width*3
    rgb = ppm[len(header):]
    scanlines = b''.join(b'\0'+rgb[i:i+stride] for i in range(0,len(rgb),stride))
    def block(tag, content):
        return pack('>I',len(content))+tag+content+pack('>I',zlib.crc32(tag+content))
    target.write_bytes(b'\x89PNG\r\n\x1a\n'+block(b'IHDR',pack('>IIBBBBB',width,height,8,2,0,0,0))+
                       block(b'IDAT',zlib.compress(scanlines))+block(b'IEND',b''))


def rpc(process, command):
    process.stdin.write(command+'\n')
    process.stdin.flush()
    return json.loads(process.stdout.readline())


def stop(process):
    process.stdin.write('quit\n')
    process.stdin.flush()
    assert process.wait(timeout=10) == 0


def standalone(tmp):
    exe = tmp/'field'
    output = tmp/'frame.ppm'
    env = dict(os.environ, TMPDIR=str(tmp))
    sp.run(['cc',*FLAGS,ROOT/'flow.c',ROOT/'studio.c','-lm','-o',exe],check=True,env=env,cwd=tmp)
    base = [exe,'--output',output]
    render = [*base,'--width','320','--height','180','--length','12']
    report = dict(timestamp=datetime.now(timezone.utc).isoformat(), system=platform.platform(),
                  compiler=sp.check_output(['cc','--version'],text=True).splitlines()[0],
                  flags=FLAGS, width=320,height=180,length=12,seed=7028,twist=1,files={})
    for filename in ['flow.h','flow.c','studio.c','check.py']:
        data = (ROOT/filename).read_bytes()
        report['files'][filename] = dict(lines=len(data.splitlines()),sha256=sha256(data).hexdigest())
    report['method'] = ('Nearest rank. 40 distinct phases i/40 per series. Kernel times flow_paint. '
                        'Client E2E includes submit, wait, PPM write and close. Fresh includes process '
                        'start/exit. Resident starts after 3 warmups. RSS high water sampled by getrusage.')
    frames = {}
    for mode in ['fresh','resident']:
        kernels, wall, memory = [],[],[]
        if mode=='resident':
            proc = sp.Popen([*render,'--serve'],stdin=sp.PIPE,stdout=sp.PIPE,text=True,cwd=tmp)
            for i in range(3):
                rpc(proc,'render -0.1')
                assert rpc(proc,'wait')['state']=='ready'
        for i in range(40):
            phase = str(i/40)
            start = perf_counter_ns()
            if mode=='fresh':
                result = sp.check_output([*render,'--phase',phase],cwd=tmp,timeout=10)
                stats = json.loads(result.splitlines()[-1])
            else:
                ticket = rpc(proc,'render '+phase)
                stats = rpc(proc,'wait')
                assert stats['job']==ticket['job']
            wall.append((perf_counter_ns()-start)/1e6)
            kernels.append(stats['kernel_ms'])
            memory.append(stats['peak_bytes'])
            assert stats['state']=='ready' and stats['rows']==180
            pixels = output.read_bytes().split(b'\n',3)[3]
            assert len(pixels)==320*180*3
            digest = sha256(pixels).hexdigest()
            if mode=='fresh':
                frames[i] = digest
            else:
                assert frames[i]==digest
        if mode=='resident':
            stop(proc)
        report[mode] = dict(kernel_ms=summary(kernels),e2e_ms=summary(wall),
                            peak_rss_bytes=max(memory),n=len(wall))
    assert len(set(frames.values()))==40
    report['verified_rgb_frames']=len(frames)
    report['rgb_sha256_phase_zero']=frames[0]
    report['rgb_sha256_series']=sha256(''.join(frames.values()).encode()).hexdigest()

    proc = sp.Popen([*base,'--serve','--width','1920','--height','1080','--length','32'],
                    stdin=sp.PIPE,stdout=sp.PIPE,text=True,cwd=tmp)
    output.unlink()
    cancelled = []
    for i in range(20):
        ticket = rpc(proc,'render 0.4')
        assert ticket['state']=='queued'
        deadline = perf_counter_ns()+3_000_000_000
        while True:
            state = rpc(proc,'status')
            if state['state']=='painting' and state['rows']>=4: break
            assert perf_counter_ns()<deadline
        start = perf_counter_ns()
        rpc(proc,'cancel')
        status = rpc(proc,'wait')
        cancelled.append((perf_counter_ns()-start)/1e6)
        assert status['job']==ticket['job'] and status['state']=='cancelled' and not output.exists()
    stop(proc)
    report['cancel'] = dict(n=20, acknowledged_ms=summary(cancelled),published=0,
                            request='1920x1080, length 32, after 4 or more complete rows')
    proc = sp.Popen([*render,'--serve'],stdin=sp.PIPE,stdout=sp.PIPE,text=True,cwd=tmp)
    for i in range(100):
        rpc(proc,'render '+str((99-i)/100))
    status = rpc(proc,'wait')
    assert status['job']==100 and status['state']=='ready'
    assert sha256(output.read_bytes().split(b'\n',3)[3]).hexdigest()==frames[0]
    report['replaced_jobs_final_verified']=100
    stop(proc)
    assert sp.run([*render,'--length','0'],stderr=sp.DEVNULL,cwd=tmp).returncode==2
    stats=json.loads(sp.check_output(base,cwd=tmp).splitlines()[-1])
    png(output.read_bytes(),960,540,PROOF/'flow.png')
    report['preview_960x540']=stats
    text=json.dumps(report,indent=2)
    (PROOF/'baseline.json').write_text(text+'\n')
    print(text)


if __name__=='__main__':
    with TemporaryDirectory(dir=os.environ['CUTRANS_SCRATCH_DIR']) as d:
        standalone(Path(d))
