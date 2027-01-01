"""Record the stand-alone program before any adapter work. Never overwrite a baseline."""
from pathlib import Path
import hashlib, json, os, statistics, subprocess, tempfile, time

source=Path(__file__).resolve().parent
proof=Path(os.environ["CUTRANS_PROOF_DIR"])
scratch=Path(os.environ["CUTRANS_SCRATCH_DIR"])
def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()
def isolated(tmp):
    user=tmp/"user"
    user.mkdir()
    return dict(os.environ,HOME=str(user),CFFIXED_USER_HOME=str(user),
                CUTRANS_HOME=str(user/"space"),TMPDIR=str(tmp),CLANG_MODULE_CACHE_PATH=str(tmp/"modules"))
def main():
    report={"sources":{n:digest(source/n) for n in ("estuary.c","estuary.h","cli.c","baseline.py")},
            "cases":[],"format":"RGBA8 packed opaque, top to bottom"}
    with tempfile.TemporaryDirectory(dir=scratch) as t:
        tmp=Path(t)
        env=isolated(tmp)
        cli=tmp/"estuary"
        subprocess.run(["clang","-O2","-std=c11","-Wall","-Wextra","-Werror",source/"estuary.c",source/"cli.c","-o",cli],env=env,check=True)
        for w,h,angle in [(320,180,0),(320,180,1),(800,450,0),(800,450,1)]:
            args=list(map(str,(w,h,angle)))
            results=[]
            for n in (1,9):
                start=time.perf_counter()
                run=subprocess.run([cli,*args,str(n)],capture_output=True,check=True,env=env)
                elapsed=(time.perf_counter()-start)*1000
                assert len(run.stdout)==4*w*h
                results.append(hashlib.sha256(run.stdout).hexdigest())
                if n==1: cold=elapsed
            assert results[0]==results[1]
            ms=list(map(float,run.stderr.splitlines()))
            report["cases"].append(dict(w=w,h=h,tide=angle,rgba=results[0],cold_cli_ms=cold,
                                        warm_compute_median_ms=statistics.median(ms[1:]),warm_run_ms=ms))
    with (proof/"baseline.json").open("x") as f: json.dump(report,f,indent=2)
    print(json.dumps(report,indent=2))
if __name__=="__main__": main()
