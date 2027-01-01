import hashlib, json, os, pathlib, statistics, subprocess, tempfile, time
from pathlib import Path
HERE = Path(__file__).resolve().parent
INPUT = [12.5, 17, 8.25, 23, 343, 0.55]
def sha(path): return hashlib.sha256(Path(path).read_bytes()).hexdigest()
def setup(tmp):
    home=tmp / 'home'
    home.mkdir()
    os.environ.update(HOME=str(home),CFFIXED_USER_HOME=str(home),CUTRANS_HOME=str(home/'sonar'),
                      TMPDIR=str(tmp),CLANG_MODULE_CACHE_PATH=str(tmp / 'clang'))
def independent(tmp):
    exe=tmp/'sonar'
    out=tmp/'mono.f32'
    src=['sonar.c','sonar.h','cli.c','baseline.py']
    subprocess.run(['clang','-std=gnu11','-O2','-Wall','-Wextra','-Werror','sonar.c','cli.c','-o',exe],check=True)
    cpu=[]
    for _ in range(3):
        start=time.perf_counter_ns()
        parsed=json.loads(subprocess.check_output([exe,*map(str,INPUT),out]))
        cpu.append(parsed.pop('trace_us'))
        if len(cpu)==1: first=(time.perf_counter_ns()-start)/1e6
    for d,r in zip(INPUT,parsed['readings']):
        assert abs(r['metres']-d)<=INPUT[4]/96000
        assert abs(r['correlation']-INPUT[5])<1e-6
    assert out.stat().st_size==4*parsed['frames']
    return dict(sources={s:sha(s) for s in src}, input=INPUT, output=parsed, f32le=sha(out),
                startup_plus_101_traces_ms=first, trace_median_us=statistics.median(cpu), trace_cpu_us=cpu)
if __name__=='__main__':
    with tempfile.TemporaryDirectory(dir=os.environ['CUTRANS_SCRATCH_DIR']) as d:
        setup(Path(d))
        data=independent(Path(d))
        print(json.dumps(data,indent=2))
        with (HERE/'baseline.json').open('x') as f: json.dump(data,f,indent=2)
