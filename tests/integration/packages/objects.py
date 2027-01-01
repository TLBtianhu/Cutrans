"""Compile, link and open each shipped module with only its declared frameworks.
Individual dlopen processes prevent an earlier plugin masking missing symbols."""
import argparse
import base64
import ctypes as ct
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT/"tools"))
from freeze import release, embedded, compiler, sha, save

LOAD = """
import ctypes as c, os, sys
for name in sys.argv[2:]:
    c.CDLL('/System/Library/Frameworks/'+name+'.framework/'+name, mode=os.RTLD_GLOBAL|os.RTLD_NOW)
c.CDLL(sys.argv[1], mode=os.RTLD_LOCAL|os.RTLD_NOW)
"""

class IR(ct.Structure):
    _fields_ = [("bytes", ct.c_char_p), ("length", ct.c_size_t)]
    @classmethod
    def from_bytes(cls, code):
        return cls(code,len(code))

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--packages",type=Path,default=release/"Plugins")
    parser.add_argument("--label",default="objects")
    args = parser.parse_args()
    source = args.packages
    sdk, runtime = release/"SDK",release/embedded/compiler
    index = json.loads((source/"index.json").read_bytes())
    mods = {}
    for name, row in index.items():
        path = source/(name+".cti")
        assert sha(path) == row["sha256"]
        arc = json.loads(path.read_bytes())
        mods[name] = (json.loads(arc["manifest"]),base64.b64decode(arc["bitcode"],validate=True))
    engine=ct.CDLL(str(runtime))
    end = [ct.c_char_p,ct.c_size_t]
    engine.ct30_compile.argtypes = [IR,ct.POINTER(IR),ct.c_size_t,ct.c_char_p,*end]
    engine.ct30_dylib.argtypes = [ct.c_char_p,ct.c_char_p,*end]
    err = ct.create_string_buffer(4096)
    report = dict(engine=sha(runtime), index=sha(source/"index.json"), loaded={}, errors={})
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        work = Path(tmp)
        for name,(spec,code) in mods.items():
            if not code:
                continue
            libnames = []
            def dependency(pkg):
                if pkg not in libnames:
                    for more in mods[pkg][0].get("link",[]):
                        dependency(more)
                    libnames.append(pkg)
            dependency(name)
            frameworks = sorted({f for p in libnames for f in mods[p][0].get("frameworks",[])})
            libs = (IR*(len(libnames)-1))(*(IR.from_bytes(mods[p][1]) for p in libnames[:-1]))
            obj, dylib = work/(name+".o"),work/(name+".dylib")
            if not engine.ct30_compile(IR.from_bytes(code), libs, len(libs), os.fsencode(obj), err, len(err)) or not engine.ct30_dylib(os.fsencode(obj), os.fsencode(dylib),err,len(err)):
                report["errors"][name]=err.value.decode()
            else:
                check = subprocess.run([sys.executable,"-I","-S","-c",LOAD,dylib,*frameworks],capture_output=True,text=True,cwd=work)
                if check.returncode:
                    report["errors"][name]=check.stderr.splitlines()[-1].replace(str(work),"<scratch>")
                else:
                    report["loaded"][name]=dict(bytes=dylib.stat().st_size,libs=libnames[:-1],frameworks=frameworks)
            if name in report["errors"]:
                print(name,report["errors"][name],flush=True)
    save(Path(os.environ["CUTRANS_PROOF_DIR"])/(args.label+".json"),report)
    print(len(report["loaded"]), "modules opened,",len(report["errors"]),"errors",flush=True)
    return int(bool(report["errors"]))

if __name__=="__main__":
    sys.exit(main())
