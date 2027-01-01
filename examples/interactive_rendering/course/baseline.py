import hashlib,json,os,pathlib,subprocess,tempfile,time

sha=lambda data:hashlib.sha256(data).hexdigest()
def main():
    result=dict(files={f:sha(pathlib.Path(f).read_bytes()) for f in ('tide.c','tide.h','tide_cli.c','baseline.py')},format='240x144 RGBA8',runs=[])
    with tempfile.TemporaryDirectory(dir=os.environ['CUTRANS_SCRATCH_DIR']) as scratch:
        exe=scratch+'/tide'
        subprocess.run(['cc','-std=c11','-Wall','-Wextra','-Werror','-O2','tide_cli.c','tide.c','-o',exe],check=True)
        for spin,n in [(112,n) for n in (0,1,30,60,90,120,150,180,210,240,300,600,900)]+[(65,180),(65,240),(65,600)]:
            t=time.monotonic()
            r=subprocess.run([exe,'91',str(spin),str(n)],capture_output=True,check=True)
            result['runs'].append(dict(seed=91,spin=spin,steps=n,sha256=sha(r.stdout),cli_ms=round((time.monotonic()-t)*1000,3),compute_ms=float(r.stderr)))
    outfile=pathlib.Path(os.environ['CUTRANS_PROOF_DIR'])/'baseline.json'
    with outfile.open('x') as f:json.dump(result,f,indent=2)
    print(result['files'],result['runs'][-1])
if __name__=='__main__':main()
