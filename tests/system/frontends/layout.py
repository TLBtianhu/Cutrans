"""Hold the actual GUI service in ct_service for 5 s. Verify another writer
can commit through the live MCP connection, including changing providers.
Use a managed task. No dependency on host sources or the development profile.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

PROGRAM = r"""
#include "Workspace.h"
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>
static void flag(const char *path) {
    FILE *file=fopen(getenv(path),"w");
    if (file) { fputs("1",file); fclose(file); }
}
CTV ct_service(CT *c, CTV input) {
    const char *path=getenv("CT_START");
    if (path && (getenv("CT_FIRST") || c->number(c->get(input,"width"))==1080) && access(path,F_OK)!=0) {
        flag("CT_START");
        sleep(5);
        flag("CT_END");
    }
    CTV box=ct_ui(c,"column");
    CTV one=ct_add(c,box,ct_link(c,"custom/test","自选表单","brand-new"));
    if (getenv("CT_REPEAT")) ct_add(c,box,one);
    CTV prop=ct_add(c,box,ct_ui(c,"properties"));
    if (getenv("CT_BAD_LAYOUT")) {
        CTV canvas=ct_ui(c,"canvas");
        ct_ui_number(c,canvas,"height",12);
        ct_ui_text(c,canvas,"editor","demo.dial/main");
        c->put(c,prop,"layout",canvas);
    }
    return ct_root(c,box,"brand-new");
}
"""


def trial(release, source, work, proof, first):
    proof.mkdir(exist_ok=True)
    sdk=release/"SDK"
    sys.path.insert(0,str(sdk))
    from client import Client, install_services
    from desktop.handover import prepare, NAME
    binary=release/"Cutrans 0.49.app/Contents/MacOS"
    exe=binary/"cutrans-headless"
    home=work/"user"
    env=dict(os.environ,HOME=str(work),TMPDIR=str(work)+"/",CFFIXED_USER_HOME=str(work),CUTRANS_HOME=str(home))

    def connect(mode):
        c=Client(exe,home=home,mode=mode)
        c.env.update(env)
        return c

    def start(kind, **extra):
        cmd=[binary/"cutrans","--studio","--environment",NAME,"--id",str(i),"--silent",
             "--nanoui-script=live:0.18;resize:1080x720;live:0.4;targets:"+str(work/kind),
             "--nanoui-snapshot="+str(proof/(kind+".png"))]
        return subprocess.Popen(cmd,cwd=work,env=dict(env,**extra),stdout=subprocess.PIPE)

    def close(proc):
        try:
            data,_=proc.communicate(timeout=15)
            assert not proc.returncode,proc.returncode
            return json.loads(data)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()

    install_services(exe,home,source,env=env,services=["mcp"])
    (i,other),revision=prepare(sdk,connect,work,env)
    no_gui=close(start("no-gui"))
    assert no_gui["revision"]==revision and "tab/stage" not in (work/"no-gui").read_text()
    install_services(exe,home,source,env=env,services=["gui"])
    folder=work/"alt.pause"
    folder.mkdir()
    (folder/"plugin.json").write_text(json.dumps(dict(abi=49,name=folder.name,title="暂停界面",services=["gui"],uses=["schema"])))
    (folder/"plugin.c").write_text(PROGRAM)
    package=work/"alt.pause.cti"
    subprocess.run([sys.executable,"-B",sdk/"pack.py",folder,package],env=env,cwd=work,check=True)
    with connect("isolated") as c:
        c.call("install",path=str(package))
        assert len(c.call("service.list",service="gui")["services"])==2
    invalid=close(start("invalid",CT_REPEAT="1"))
    assert invalid["revision"]==revision and "custom/test" not in (work/"invalid").read_text()
    assert "alt.pause" in invalid["layoutIssue"] and "children[1]" in invalid["layoutIssue"],invalid
    bad=close(start("bad",CT_BAD_LAYOUT="1"))
    assert all(t in bad["layoutIssue"] for t in ("alt.pause","demo.dial","InvalidCanvasHeight","ui.height")),bad
    unique=close(start("alternative"))
    assert unique["route"]=="brand-new" and "custom/test" in (work/"alternative").read_text()
    assert "tab/stage" not in (work/"alternative").read_text()
    entered,finished=work/"entered",work/"finished"
    proc=start("switch",CT_START=str(entered),CT_END=str(finished),**({"CT_FIRST":"1"} if first else {}))
    try:
        end=time.monotonic()+12
        while not entered.exists():
            assert proc.poll() is None and time.monotonic()<end
            time.sleep(.01)
        start_time=time.monotonic()
        with connect("attach") as c:
            s=c.call("open",environment=NAME)["space"]
            target=dict(space=s,id=i)
            meta=c.call("read",**target,metadataOnly=True)
            assert set(meta)=={"title","id","revision","plugin"} and meta["plugin"]=="demo.dial"
            assert c.call("discover",space=s,plugin=meta["plugin"])["plugins"][0]["schema"]["fields"]["amount"]
            changed=c.call("patch",**target,revision=revision,patches=[dict(op="replace",path="/amount",value=.875)])
            assert c.call("read",**target,path="/amount")["value"]==.875
            latency=time.monotonic()-start_time
            c.call("plugin.set",plugin=folder.name,enabled=False)
            assert len(c.call("service.list",service="gui")["services"])==1
            elapsed=time.monotonic()-start_time
            assert not finished.exists() and elapsed<5
        result=close(proc)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    assert finished.exists() and result["revision"]==changed["revision"]==revision+1
    assert "tab/stage" in (work/"switch").read_text(),(work/"switch").read_text()[:300]
    with connect("isolated") as c:
        s=c.call("open",environment=NAME)["space"]
        assert c.call("read",space=s,id=i,path="/amount")["value"]==.875
        c.call("uninstall",plugin=folder.name)
    evidence=dict(build=release.name,first=first,meta=meta,initial=revision,final=result["revision"],value=.875,
                  gui_block_s=(finished.stat().st_mtime_ns-entered.stat().st_mtime_ns)/1e9,
                  connected_wrote_and_read_ms=1000*latency,including_disable_ms=1000*elapsed,
                  services=result["services"],fallback=True,invalid_rejected=True,treeIssue=invalid["layoutIssue"],formIssue=bad["layoutIssue"],missing_gui=True)
    print(evidence)
    (proof/"frontends.json").write_text(json.dumps(evidence,ensure_ascii=False,indent=2))


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("release",type=Path)
    parser.add_argument("source",type=Path)
    args=parser.parse_args()
    for first in (True,False):
        with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as work:
            proof=Path(os.environ["CUTRANS_PROOF_DIR"])/("first" if first else "resize")
            trial(args.release.resolve(),args.source.resolve(),Path(work),proof,first)
