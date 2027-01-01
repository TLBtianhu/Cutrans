"""Compile, verify, profile and retain only compact evidence. Python 3.9+."""
import hashlib
import json
import math
import os
import platform
import random
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
FLAGS = ['-std=c11', '-O3', '-Wall', '-Wextra', '-Werror']
N = 31
SIZES = [(320, 180), (1280, 720), (1920, 1080), (3840, 2160)]


def sha(data):
    return hashlib.sha256(data).hexdigest()


def code_info():
    files = {}
    for name in ('luma.h', 'luma.c', 'cli.c', 'bench.c', 'baseline.py', 'README.md'):
        buf = (ROOT / name).read_bytes()
        files[name] = dict(sha256=sha(buf), lines=len(buf.splitlines()))
    return dict(files=files, sha256=sha(json.dumps(files, sort_keys=True).encode()))


def oracle(pixels, w, h, radius, strength, noise, edge):
    """Independent direct 2D neighborhood implementation using Python integers."""
    def lum(p):
        return (13933*p[0] + 46871*p[1] + 4732*p[2] + 32768) // 65536
    result = bytearray()
    for i, p in enumerate(pixels):
        y, x = divmod(i, w)
        if not p[3]:
            result.extend(p)
            continue
        area = [pixels[j*w+k] for j in range(max(0, y-radius), min(h, y+radius+1))
                for k in range(max(0, x-radius), min(w, x+radius+1))]
        a = sum(q[3] for q in area)
        s = sum(lum(q)*q[3] for q in area)
        v = sum(q[3]*(lum(q)*a-s)**2 for q in area)
        v = (v+a**3//2)//a**3
        d = lum(p)*256 - (s*256+a//2)//a
        num = strength*d*(noise**2 if strength < 0 else v)*edge**2
        den = 25600*(v+noise**2)*(edge**2+v+(d**2+32768)//65536)
        delta = ((abs(num)+den//2)//den if num else 0) * (-1 if num < 0 else 1)
        delta = max(-min(p[:3]), min(delta, 255-max(p[:3])))
        result.extend([c+delta for c in p[:3]] + [p[3]])
    return bytes(result)


def pam(raw, w, h):
    return (f'P7\nWIDTH {w}\nHEIGHT {h}\nDEPTH 4\nMAXVAL 255\n'
            'TUPLTYPE RGB_ALPHA\nENDHDR\n').encode()+raw


def verify():
    rng = random.Random(735)
    checks = 0
    for w, h in [(1, 1), (1, 17), (13, 1), (17, 11)]:
        pixels = [tuple([rng.randrange(40, 191) for _ in range(3)] +
                        [rng.choice([0, 1, 48, 254, 255])]) for _ in range(w*h)]
        Path('check.pam').write_bytes(pam(bytes(c for p in pixels for c in p), w, h))
        for settings in [(1, 300, 0, 255), (3, -100, 64, 180), (5, 0, 1, 1),
                         (127, 120, 4, 32), (9, -100, 0, 20), (2, 87, 3, 43)]:
            args = [arg for k, v in zip(['radius', 'strength', 'noise', 'edge'], settings)
                    for arg in ['--'+k, str(v)]]
            subprocess.run(['./luma', 'check.pam', 'result.pam']+args, check=True)
            assert Path('result.pam').read_bytes() == pam(oracle(pixels, w, h, *settings), w, h)
            checks += 1
    white = pam(bytes([255])*4*259*261, 259, 261)
    Path('check.pam').write_bytes(white)
    subprocess.run(['./luma', 'check.pam', 'result.pam', '--radius', '127'], check=True)
    assert Path('result.pam').read_bytes() == white
    rgb = bytes(range(3*17*5))
    Path('check.ppm').write_bytes(b'P6\n# rgb test\n17 5\n255\n'+rgb)
    for ext in ('ppm', 'bmp'):
        subprocess.run(['./luma', 'check.ppm', 'result.'+ext, '--strength', '0'], check=True)
    assert Path('result.ppm').read_bytes() == b'P6\n17 5\n255\n'+rgb
    bmp = Path('result.bmp').read_bytes()
    assert bmp[:2] == b'BM' and bmp[54:] == b''.join(
        b''.join(rgb[k:k+3][::-1] for k in range(y*51, (y+1)*51, 3))+b'\0' for y in range(5))
    for bad in (['--radius', '0'], ['--edge', '256'], ['--strength', '301'], ['--noise', '-1']):
        assert subprocess.run(['./luma', 'check.ppm', 'result.ppm']+bad,
                              stderr=subprocess.DEVNULL).returncode == 2
    # Measure residual noise on a flat patch and gain of a fine luminance pattern.
    quality = {}
    for name, amp, strength in [('flat_sd', 4, -100), ('texture_sd', 12, 120)]:
        codes = [128+amp*(-1 if (x//4+y//4)%2 else 1) for y in range(96) for x in range(96)]
        Path('check.pam').write_bytes(pam(b''.join(bytes([v,v,v,255]) for v in codes),96,96))
        subprocess.run(['./luma','check.pam','result.pam','--strength',str(strength)],check=True)
        got = Path('result.pam').read_bytes().split(b'ENDHDR\n',1)[1][::4]
        quality[name] = [statistics.pstdev(codes), round(statistics.pstdev(got), 4)]
    assert quality['flat_sd'][1] < 4 and quality['texture_sd'][1] > 12
    return dict(oracle_cases=checks, max_window=True, ppm_bmp_roundtrip=True,
                invalid_args=4, pattern_stddev=quality)


def spawn(args):
    start = time.perf_counter_ns()
    pid = os.posix_spawn(args[0], args, os.environ)
    _, status, usage = os.wait4(pid, 0)
    ms = (time.perf_counter_ns()-start)/1e6
    if status:
        raise RuntimeError((args,status))
    mib = usage.ru_maxrss / (1048576 if sys.platform == 'darwin' else 1024)
    return ms, round(mib, 4)


def timings(ms):
    warm = ms[1:]
    return dict(first_ms=ms[0], median_ms=statistics.median(warm),
                p95_ms=sorted(warm)[math.ceil(.95*len(warm))-1])


def measure(w, h):
    with open('kernel.txt','w') as file:
        saved = os.dup(1)
        try:
            os.dup2(file.fileno(),1)
            _, rss = spawn(['./bench', str(w), str(h), str(N)])
        finally:
            os.dup2(saved,1)
            os.close(saved)
    samples = list(map(float,Path('kernel.txt').read_text().splitlines()))
    assert len(samples) == N+1
    src = Path('chart.pam').read_bytes().split(b'ENDHDR\n',1)[1]
    expected = Path('kernel.rgba').read_bytes()
    assert len(expected) == len(src) == w*h*4 and src != expected and src[3::4] == expected[3::4]
    rows = []
    for _ in range(N+1):
        rows.append(spawn(['./luma', 'chart.pam', 'out.pam']))
        assert Path('out.pam').read_bytes().split(b'ENDHDR\n',1)[1] == expected
    return dict(width=w, height=h, src_rgba_sha256=sha(src), dst_rgba_sha256=sha(expected),
                kernel=timings(samples), cli=timings([v[0] for v in rows]),
                kernel_process_peak_MiB=rss, cli_process_max_peak_MiB=max(v[1] for v in rows),
                repeat_matches=len(rows))


def main():
    start = datetime.now(timezone.utc)
    proof = Path(os.environ['CUTRANS_PROOF_DIR'])
    with tempfile.TemporaryDirectory(dir=os.environ['CUTRANS_SCRATCH_DIR']) as tmp:
        os.chdir(tmp)
        os.environ.update(TMPDIR=tmp, CLANG_MODULE_CACHE_PATH=tmp+'/modules')
        for target, name in [('luma','cli.c'),('bench','bench.c')]:
            subprocess.run(['cc', *FLAGS, str(ROOT/'luma.c'), str(ROOT/name), '-o', target], check=True)
        report = dict(source=code_info(), started=start.isoformat(), warm_runs=N, flags=FLAGS,
                      host=platform.platform(), cc=subprocess.check_output(
                          ['cc','--version'],text=True).splitlines()[0])
        if sys.platform == 'darwin':
            report['cpu'] = subprocess.check_output(['sysctl','-n','machdep.cpu.brand_string'],
                                                    text=True).strip()
        report['tests'] = verify()
        report['sizes'] = []
        for size in SIZES:
            result = measure(*size)
            report['sizes'].append(result)
            print(result, flush=True)
        assert report['source'] == code_info()
        report['finished'] = datetime.now(timezone.utc).isoformat()
        dest = proof/('luma-baseline-'+start.strftime('%Y%m%dT%H%M%SZ')+'.json')
        dest.write_text(json.dumps(report,indent=2)+'\n')
        print(dest, report['tests'], report['source'])


if __name__ == '__main__':
    main()
