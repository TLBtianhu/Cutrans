"""Supplementary controls. Run after integration.py against the same release."""
import json
import os
from pathlib import Path
import statistics
import subprocess

import integration as it

N = 21


def precomputed(c, tmp, space, raw, w, h):
    file = tmp/'ready.pam'
    file.write_bytes(it.b.pam(raw,w,h))
    aid = c.call('asset.import',space=space,path=str(file))['id']
    src = c.call('create',space=space,plugin='luma.fixture',values=dict(file=aid))['id']
    return dict(space=space,id=src)


def delivery(tmp,w,h,expected):
    peaks = []
    with it.session(tmp/('control'+str(w)),peaks) as c:
        it.install(c,tmp,True)
        filtered = it.setup(c,tmp,False)
        ready = precomputed(c,tmp,filtered['space'],expected,w,h)
        targets = [filtered,ready]
        times = [[],[]]
        for i in range(N+1):
            for k in (i%2,1-i%2):
                elapsed,r = it.observe(c,targets[k],w,h)
                assert r['stats']['renders'] == 2-k and r['stats']['memoHits'] == 0
                assert it.pixels(r['image'],w,h) == expected
                if i == k == 0:
                    encoded = r['image']
                assert encoded == r['image']
                if i:
                    times[k].append(elapsed)
    kernel = [float(line.split()[3]) for line in Path('events.txt').read_text().splitlines()
              if line.startswith('LUMA_MS ')]
    assert len(kernel) == N+1
    return dict(filtered=it.dist(times[0]),ready=it.dist(times[1]),kernel=it.dist(kernel[1:]),
                identical_base64_chars=len(encoded), paired_median_delta_ms=round(
                    statistics.median(a-b for a,b in zip(*times)),6))


def compilers(w,h,expected):
    info = {}
    for compiler,cmd in [('apple',['cc']),('zig',[os.environ.get('ZIG','zig'),'cc',
                                                  '-target','aarch64-macos'])]:
        for opt in ('-O2','-O3'):
            args = [*cmd,'-std=c11',opt,'-g0','-fPIC','-fno-modules','-c',it.ROOT/'luma.c',
                    '-o','luma.o']
            subprocess.run(args,check=True)
            subprocess.run(['cc',*it.b.FLAGS,'luma.o',it.ROOT/'bench.c','-o','bench'],check=True)
            out = subprocess.check_output(['./bench',str(w),str(h),str(N)],text=True)
            assert Path('kernel.rgba').read_bytes() == expected
            info[compiler+opt] = it.dist(list(map(float,out.splitlines()[1:])))
    return info


def main():
    record = json.loads((it.PROOF/'integration.json').read_text())
    assert record['source'] == it.sources() and record['unchanged'] == it.b.code_info()['sha256']
    assert all(record[k] == v for k,v in it.fingerprints().items())
    result = dict(**it.fingerprints(),tests=len(Path(__file__).read_bytes().splitlines()),
                  method='21 warm pairs in alternating order. Ready serves the exact same PNG via '
                  'the upstream fixture without filtering. Each request verified against the '
                  'frozen RGBA and identical base64, with stats. Independent compiler controls '
                  'use a common C runner, 21 warm consecutive calls per build, no host.',sizes=[])
    with it.workspace() as tmp:
        it.build(tmp)
        for row in record['sizes'][-2:]:
            w,h = row['width'],row['height']
            subprocess.run(['./bench',str(w),str(h),'1'],check=True,stdout=subprocess.DEVNULL)
            expected = Path('kernel.rgba').read_bytes()
            assert it.b.sha(expected) == row['dst_rgba_sha256']
            entry = dict(width=w,height=h,delivery=delivery(tmp,w,h,expected),
                         standalone=compilers(w,h,expected))
            print(entry,flush=True)
            result['sizes'].append(entry)
        (it.PROOF/'controls.json').write_text(json.dumps(result,indent=2)+'\n')


if __name__ == '__main__':
    main()
