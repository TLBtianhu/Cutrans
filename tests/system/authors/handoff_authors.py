"""Assemble independent authors' unmodified compositions. No frontend package
belongs to the environment. Reopen under another profile and render in NanoUI.
"""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools"))
from freeze import app, binary, files, headless, release, require, save, sha, verify
sdk = release / "SDK"
sys.path.insert(0, str(sdk))
from client import Client, install_services

LAB = ROOT / "examples/services"
TITLE = "独立作者的编辑台"
DEMOS = ["tidal.seascape", "ink.route", "field.echo", "folio.print", "sample.level"]
EXE = release / app / headless


def read(f):
    return json.loads(f.read_bytes())


def check(work, proof, publish):
    seal = verify()
    env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work)+"/")
    producers = {read(p)["name"]:p.parent for p in LAB.glob("**/plugin.json")}
    packages = {"ct.media":release / "Plugins/ct.media.cti"}
    for name in DEMOS:
        src = producers[name]
        path = work / (name+".cti")
        libs = ["--lib",sdk/"deps/ct.media"] if "ct.media" in read(src/"plugin.json").get("requires",[]) else []
        subprocess.run([sys.executable,"-B",sdk/"pack.py",src,path,*libs],check=True,env=env,cwd=work)
        packages[name] = path
    home = work/"author"
    reader = work/"newcomer"
    handoff = work/"export"
    def start(profile):
        install_services(EXE,profile,release/"Plugins",env=env)
        c=Client(EXE,home=profile,mode="isolated")
        c.env.update(env)
        return c
    def sample():
        result={}
        for i in range(1,len(DEMOS)+1):
            values=client.call("read",space=space,id=i)["value"]
            fields={"values":values}
            if i!=4:
                request=dict(width=480,height=270,t=0.0)
                if i in (3,5):
                    request.update(rate=48000,frames=2048)
                options={"editor":"ink.route/course"} if i==2 else {}
                out=client.call("observe",space=space,id=i,request=request,**options)
                for key in (["image","audio"] if i in (3,5) else ["image"]):
                    fields[key]=hashlib.sha256(base64.b64decode(out[key],validate=True)).hexdigest()
            if i in (2,4):
                fields["projection"]=client.call("observe",space=space,id=i)["value"]
            result[str(i)]=fields
        return result
    with start(home) as client:
        for pkg in packages.values():
            client.call("install",path=str(pkg))
        client.call("env.create",environment=TITLE)
        space=client.call("open",environment=TITLE)["space"]
        for i,name in enumerate(DEMOS,1):
            creation=dict(space=space,plugin=name)
            if name=="folio.print":
                creation["values"]={"runs":[{"name":"海图","copies":3,"pages":5},
                                             {"name":"观测记录","copies":2,"pages":8}]}
            result=client.call("create",**creation)
            require(result["id"]==i,"编号不一致")
        baseline=sample()
        rev=client.call("state",space=space)["revision"]
        client.call("patch",space=space,id=1,revision=rev,patches=[dict(op="replace",path="/sun",value=77)])
        updated=sample()
        require(updated["1"]["image"]!=baseline["1"]["image"] and
                all(updated[k]==baseline[k] for k in updated if k!="1"),"跨作品的值或结果串改")
        client.call("undo",space=space)
        require(sample()==baseline,"撤销未恢复第一幅图或其他输入")
        rev=client.call("env.flush",space=space)["savedRevision"]
        client.call("env.export",space=space,path=str(handoff),includePackages=True)
    actual={f.name for f in (handoff/"Packages").iterdir()}
    require(actual==set(packages),"作品依赖泄漏 "+str(actual))
    with start(reader) as client:
        client.call("env.import",environment=TITLE,path=str(handoff))
        space=client.call("open",environment=TITLE)["space"]
        require(sample()==baseline,"重新安装后采样不一致")
    screenshots={}
    for i,name in enumerate(DEMOS,1):
        shot=proof/f"bench-{i}.png"
        status=json.loads(subprocess.check_output([release/app/binary,"--studio","--silent","--environment",TITLE,
            "--id",str(i),"--nanoui-dark" if i%2 else "--nanoui-light","--nanoui-script=live:0.5",
            "--nanoui-snapshot="+str(shot)],cwd=work,env=dict(env,CUTRANS_HOME=str(reader)),timeout=45))
        require(status["id"]==i and status["revision"]==rev and not status["message"],str(status.get("message")))
        screenshots[name]=sha(shot)
    if publish:
        dest=release/TITLE
        if not dest.exists():
            shutil.copytree(handoff,dest)
        require(files(dest)==files(handoff),"已交付目录与验收后文件不符")
    save(proof/("handoff37.json" if publish else "attempt.json"),
         dict(desktop=seal["binary"],sdk=seal["archive"],revision=rev,files=files(handoff),
              packages={n:sha(p) for n,p in packages.items()},samples=baseline,screenshots=screenshots))
    print("接手者已在新的配置中用相同编号复核五份合成。")


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--publish",action="store_true")
    args=parser.parse_args()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        check(Path(tmp),Path(os.environ["CUTRANS_PROOF_DIR"]),args.publish)
