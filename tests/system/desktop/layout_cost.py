"""Explain repeated schema work from outside the sealed desktop.
The logger changes latency, so only count requests and compare input fields.
"""
import argparse
import collections
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from desktop.handover import NAME, prepare

FORM = r"""
#include "Cutrans.h"
#include <stdio.h>
#include <stdlib.h>
CTV ct_service(CT *c,CTV input){
    FILE *f=fopen(getenv("CT_SIZE_LOG"),"a");
    if(f){
        fprintf(f,"%s %.5f %.5f\n",c->text(c->get(input,"plugin")),
            c->number(c->get(input,"width")),c->number(c->get(input,"height")));
        fclose(f);
    }
    CTV p=c->object(c);
    c->put(c,p,"layout",c->get(input,"ui"));
    return p;
}
"""


def trial(release, tmp):
    sdk = release/"SDK"
    sys.path.insert(0, str(sdk))
    from client import Client, install_services
    binary = release/"Cutrans 0.46.app/Contents/MacOS"
    host = binary/"cutrans-headless"
    user = tmp/"profile"
    env = dict(os.environ, HOME=str(tmp), TMPDIR=str(tmp)+"/", CUTRANS_HOME=str(user), CFFIXED_USER_HOME=str(tmp))
    install_services(host,user,release/"Plugins",services=["gui","mcp"],env=env)
    def connect(mode):
        client=Client(host,home=user,mode=mode)
        client.env.update(env)
        return client
    (target,_), rev=prepare(sdk,connect,tmp,env)
    source=tmp/"probe.size"
    source.mkdir()
    (source/"plugin.c").write_text(FORM)
    (source/"plugin.json").write_text(json.dumps(dict(name=source.name,title="尺寸跟踪",abi=46,services=["schema"])))
    subprocess.run([sys.executable,"-B",sdk/"pack.py",source,tmp/"probe.cti"],check=True,env=env,cwd=tmp)
    with connect("isolated") as c:
        c.call("install",path=str(tmp/"probe.cti"))
    env.update(CUTRANS_PROVIDERS=json.dumps({"schema":source.name}))
    report={}
    for count in (0,6):
        log=tmp/f"sizes{count}"
        sequence="live:0.4;"+"id:tab/inspector;live:0.08;id:tab/stage;live:0.08;"*count+"live:0.4"
        out=json.loads(subprocess.check_output([binary/"cutrans","--studio","--environment",NAME,
                "--id",str(target),"--silent","--nanoui-script="+sequence,
                "--nanoui-snapshot="+str(tmp/"status.png")],
                cwd=tmp,env=dict(env, CT_SIZE_LOG=str(log)),timeout=35))
        assert out["revision"]==rev and out["route"]=="stage" and not out["layoutIssue"],out
        events=log.read_text().splitlines()
        assert len(events)==out["services"]["schema"]["calls"]
        report[str(count)]=dict(inputCounts=dict(collections.Counter(events)),events=events)
    print({k:v["inputCounts"] for k,v in report.items()})
    (Path(os.environ["CUTRANS_PROOF_DIR"])/"layout-cost.json").write_text(json.dumps(report,indent=2))


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("release",type=Path)
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as path:
        trial(parser.parse_args().release.resolve(),Path(path))
