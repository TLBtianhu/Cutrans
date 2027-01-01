import hashlib, json, os, pathlib, subprocess, tempfile, time

def sha(path):
    return hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest()

def baseline():
    proof = pathlib.Path(os.environ['CUTRANS_PROOF_DIR'])
    record = {'source': {p:sha(p) for p in ['prism.h','prism.c','main.c','baseline.py']},
              'format':'RGBA8 480x300, rows top to bottom', 'runs':[]}
    with tempfile.TemporaryDirectory(dir=os.environ['CUTRANS_SCRATCH_DIR']) as tmp:
        exe = pathlib.Path(tmp)/'prism'
        subprocess.run(['clang','-std=c11','-O2','-Wall','-Wextra','-Werror','prism.c','main.c','-o',exe],check=True)
        for x,y in [(240,50),(265,62),(210,90)]:
            frame = pathlib.Path(tmp)/'frame.rgba'
            t = time.perf_counter()
            subprocess.check_call([exe,str(x),str(y),'1',frame])
            wall = (time.perf_counter()-t)*1000
            perf = json.loads(subprocess.check_output([exe,str(x),str(y),'501',frame]))
            record['runs'].append(dict(x=x,y=y,cold_cli_ms=wall,sha256=sha(frame),**perf))
    print(record)
    (proof/'baseline.json').write_text(json.dumps(record,indent=2)+'\n')

if __name__=='__main__': baseline()
