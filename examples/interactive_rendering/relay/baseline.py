from pathlib import Path
from tempfile import TemporaryDirectory
import subprocess as sp, time, os, json, hashlib, statistics as st
proof=Path(os.environ['CUTRANS_PROOF_DIR'])
def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def main():
    with TemporaryDirectory(dir=os.environ['CUTRANS_SCRATCH_DIR']) as d:
        exe=Path(d)/'field'
        sp.run(['cc','-std=c11','-O3','-ffp-contract=off','field.c','cli.c','-o',exe],check=True)
        base={'sources':{s:sha(s) for s in ('field.c','field.h','cli.c','baseline.py')},
              'compiler':'cc -std=c11 -O3 -ffp-contract=off','binary':sha(exe),
              'samples':{}, 'format':'192x108 RGBA8', 'unit':'ms'}
        for k in (112,140,220):
            raw=proof/f'{k}.rgba'
            start=time.perf_counter()
            sp.run([exe,str(k),'1',raw],check=True,capture_output=True)
            cold=(time.perf_counter()-start)*1e3
            first=sha(raw)
            timing=[float(sp.run([exe,str(k),'24',raw],check=True,capture_output=True).stderr) for _ in range(3)]
            assert first==sha(raw)
            base['samples'][str(k)]={'sha256':first,'first_process_wall':cold,'kernel_cpu_median':st.median(timing),'cpu_3x24':timing}
        f=proof/'baseline.json'
        with f.open('x') as fp: json.dump(base,fp,indent=2)
        print(sha(f),base)
if __name__=='__main__': main()
