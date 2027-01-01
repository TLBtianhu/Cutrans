"""Compare delivering the same MOV from independent macOS release processes."""
import argparse
import ctypes
import hashlib
import itertools
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import install_packages, prepare_services

LIBC = ctypes.CDLL(None, use_errno=True)


def meter(pid):
    v = (ctypes.c_uint64 * 37)()
    if LIBC.proc_pid_rusage(pid, 4, ctypes.byref(v)):
        raise OSError(ctypes.get_errno(), 'proc_pid_rusage')
    return dict(rss=v[8], physical=v[9], peak=v[30])


def run(release, method, folder, duration):
    sys.path.insert(0, str(release / 'SDK'))
    from client import Client
    app, = release.glob('*.app')
    exe = app / 'Contents/MacOS/cutrans-headless'
    home = folder / 'profile'
    prepare_services(exe, home)
    with Client(exe, home=home, mode='isolated') as client:
        install_packages(client, release/'Plugins','ct.edit')
        client.call('env.create', environment='file')
        space = client.call('open', environment='file')['space']

        def call(op, **args):
            return client.call(op, space=space, **args)

        movie = call('create',plugin='ct.edit',values=dict(duration=duration,tracks=[]))['id']
        revision = call('env.flush')['revision']
        before = meter(client.process.pid)
        target = folder/'destination'
        path = target/'test.mov'
        direct = method == 'file'
        kws = {'output':str(target)} if direct else {}
        started = time.perf_counter()
        ticket = call('job.start',id=movie,name='export',
                      args=dict(title=path.name,width=16,height=16,fps=1),**kws)['job']
        while True:
            state = call('job.status',job=ticket)
            if state['status'] not in ('queued','running'):
                break
            if time.perf_counter()-started > 120:
                raise TimeoutError(state)
            time.sleep(.004)
        if direct:
            assert state['status']=='exported', state
        else:
            assert state['status']=='ready',state
            aid, = call('job.commit',job=ticket)['createdAssets']
            target.mkdir()
            call('asset.export',id=aid,path=str(path))
        rev = call('env.flush')['revision']
        finished = time.perf_counter()
        after = meter(client.process.pid)
        assert rev-revision == int(not direct)
        digest = hashlib.sha256()
        with path.open('rb') as f:
            for block in iter(lambda: f.read(1<<20), b''):
                digest.update(block)
        # The current encoder reserves eight bytes to extend mdat on demand.
        # Compare the entire decoded video and PCM across container versions.
        streams = subprocess.check_output(['ffmpeg','-v','error','-i',path,
            '-map','0:v','-map','0:a','-c:v','rawvideo','-c:a','pcm_f32le',
            '-f','streamhash','-hash','sha256','-'],text=True).splitlines()
        # FFmpeg reports either index/type/hash or index/size/hash after comment lines.
        streams = [','.join(field.strip() for field in line.split(',')[:3])
                   for line in streams if line and not line.startswith('#')]
        assert len(streams)==2 and streams[0].startswith('0,') and streams[1].startswith('1,'), streams
        with path.open('rb') as f:
            mdat = f.read(128).index(b'mdat')
        disk = sum(f.stat().st_size for f in (home/'Environments/file').rglob('*') if f.is_file())
        return dict(release=release.name, method=method, seconds=duration, bytes=path.stat().st_size,
                    sha256=digest.hexdigest(), environmentBytes=disk, revisions=rev-revision,
                    streams=streams,mdat=mdat,before=before, after=after, peakGrowth=after['peak']-before['peak'],
                    elapsedMs=(finished-started)*1000)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--release',type=Path,required=True)
    p.add_argument('--baseline',type=Path)
    p.add_argument('--duration',type=int,default=300)
    p.add_argument('--mode',choices=('file','asset'))
    p.add_argument('--save',type=Path)
    args=p.parse_args()
    scratch=os.environ['CUTRANS_SCRATCH_DIR']
    if args.mode:
        with tempfile.TemporaryDirectory(dir=scratch) as tmp:
            row = run(args.release.resolve(),args.mode,Path(tmp),args.duration)
        args.save.write_text(json.dumps(row))
        return
    trials={'previous':(args.baseline,'asset'),'current':(args.release,'asset'),'direct':(args.release,'file')}
    results={k:[] for k in trials}
    digests=set()
    with tempfile.TemporaryDirectory(dir=scratch) as tmp:
        save=Path(tmp)/'last.json'
        for order in itertools.permutations(trials):
            for key in order:
                release,mode=trials[key]
                subprocess.run([sys.executable,'-B',__file__,'--release',release,'--mode',mode,
                                '--duration',str(args.duration),'--save',save],check=True)
                row=json.loads(save.read_bytes())
                digests.add(tuple(row['streams']))
                results[key].append(row)
    summary={k:{f:statistics.median(r[f] for r in rows)
                for f in ['bytes','environmentBytes','peakGrowth','elapsedMs']} for k,rows in results.items()}
    print(summary)
    (Path(os.environ['CUTRANS_PROOF_DIR'])/'export-modes.json').write_text(
        json.dumps(dict(runs=results,summary=summary),indent=2,ensure_ascii=False)+'\n')
    assert len(digests)==1, digests
    assert len({r['sha256'] for k in ('current','direct') for r in results[k]})==1
    assert len({r['sha256'] for r in results['previous']})==1


if __name__=='__main__':
    main()
