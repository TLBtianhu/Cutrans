"""Verify the three independent authors together in a third, empty profile."""
import argparse
import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import only_services
from authors.independent import ROOT, connect
from freeze import app, binary, digest, files, release, require, save, sha, verify
from client import ToolError

LABEL = "三位作者的观察实验"
AUTHORS = ROOT/"examples/media_kernels"


def read(path):
    return json.loads(path.read_bytes())


def package(work, final):
    sdk = release/"SDK"
    receipt = {}
    for author, name, source, dependency in (
        (None, "ct.media", sdk/"deps/ct.media", None),
        ("delta", "delta.estuary", AUTHORS/"delta", None),
        ("delta", "delta.relay", AUTHORS/"delta/relay", AUTHORS/"delta"),
        ("echo", "lab.echo", AUTHORS/"echo", sdk/"deps/ct.media"),
        ("orbit", "orbit.eclipse", AUTHORS/"orbit", None),
    ):
        deps = ["--lib",dependency] if dependency else []
        path = work/(name+".cti")
        subprocess.run([sys.executable,"-B",sdk/"pack.py",source,path,*deps],cwd=work,check=True)
        receipt[name] = sha(path)
        if final and author:
            records=ROOT/".local/task-records"/(author+"86")/"proof"
            original=read(records/"baseline.json")["sources"]
            for item,value in original.items():
                require(sha(AUTHORS/author/item)==value, f"独立内核或基线有改动 {item}")
            require(receipt[name] in read(records/"integration.json")["packages"].values(),
                    f"作者验收与重打包不一致 {name}")
    return receipt


def run(work, proof, publish=False):
    seal=verify()
    packages=package(work,publish)
    handoff=work/"shared"
    def call(method,**kwargs):
        return client.call(method,space=space,**kwargs)
    def capture(n,**kwargs):
        return call("observe",id=n,request=dict(t=0.5,width=720,height=400),
                    delivery=dict(encoding="rgba"),**kwargs)
    def pixels(frame):
        return digest(base64.b64decode(frame["rgba"],validate=True))
    def actual():
        result=[pixels(capture(n)) for n in (1,2,3,4)]
        audio=call("observe",id=5,request=dict(t=0,rate=48000,frames=96000))
        return result+[digest(base64.b64decode(audio["audio"],validate=True))]
    def replace(n,path,value):
        return call("patch",id=n,patches=[dict(op="replace",path=path,value=value)])
    with connect(work/"owner",work) as client:
        require(only_services(client),"应从空白用户开始")
        for name in packages:
            client.call("install",path=str(work/(name+".cti")))
        client.call("env.create",environment=LABEL)
        space=client.call("open",environment=LABEL)["space"]
        for i,(plugin,title,values) in enumerate((
            ("delta.estuary","潮沟 · 调节潮角",dict(tide=0.8)),
            ("delta.relay","潮沟 · 一层引用",dict(source=1)),
            ("delta.relay","潮沟 · 二层引用",dict(source=2)),
            ("orbit.eclipse","环影 · 调节倾角",dict(tilt=21)),
            ("lab.echo","测距 · 拖动探头",{}),
        ),1):
            require(call("create",plugin=plugin,title=title,values=values)["id"]==i,plugin)
        baseline=actual()
        require(len(set(baseline[:3]))==1 and len(set(baseline))==3,"投影引用错误")
        old=capture(3,observer="editor",viewId="map",demand="latest")
        # A new view of the same frame shares the exact original and keeps its own crop.
        same=call("frame.get",frame=old["frame"],delivery=dict(encoding="none",maxWidth=180))
        require(old["sourceId"]==same["sourceId"] and old["frame"]!=same["frame"],"帧身份错误")
        call("frame.release",frame=old["frame"])
        replace(1,"/tide",3.2)
        chart=actual()
        require(chart[3:]==baseline[3:] and chart[0]!=baseline[0] and len(set(chart[:3]))==1,"改动未按引用传播")
        require(pixels(call("frame.get",frame=same["frame"],delivery=dict(encoding="rgba")))==baseline[2],
                "复看历史被改写")
        replace(4,"/tilt",-13)
        ring=actual()
        require([i+1 for i,(a,b) in enumerate(zip(chart,ring)) if a!=b]==[4],"另一条链受牵连")
        current=call("read",id=5)["value"]
        current["gain"]=0.22
        call("write",id=5,values=current)
        echo=actual()
        require(echo[:4]==ring[:4] and echo[4]!=ring[4],"测距音频未更新")
        try:
            replace(2,"/source",4)
        except ToolError as error:
            mismatch=error.payload["err"]
        else:
            raise AssertionError("不同投影格式被当成同一契约")
        require(mismatch=="ProjectionMismatch" and actual()==echo,"拒绝无效引用时改变作品")
        for _ in range(3):
            call("undo")
        require(actual()==baseline,"撤销未恢复作品")
        rev=call("env.flush")["savedRevision"]
        call("env.export",path=str(handoff),includePackages=True)
    with connect(work/"reader",work) as client:
        require(only_services(client),"接手者已有插件")
        client.call("env.import",environment=LABEL,path=str(handoff))
        space=client.call("open",environment=LABEL)["space"]
        require(actual()==baseline,"独立配置重开结果不同")
        env=dict(client.env,CUTRANS_HOME=str(work/"reader"))
    screens={}
    for i in (1,3,4,5):
        picture=proof/f"blind36-{i}.png"
        # The default audio player shows an overview. Select the author's
        # editor explicitly so the proof also covers the registered surface.
        view = ["--nanoui-script=live:0.2;id:stage/next;live:0.4"] if i==5 else []
        status=json.loads(subprocess.check_output([release/app/binary,"--silent","--studio","--environment",LABEL,
                    "--id",str(i),*view,f"--nanoui-snapshot={picture}"],cwd=work,env=env,timeout=60))
        require(status['revision']==rev and status['id']==i and not status['message'],str(status.get('message')))
        screens[str(i)]=sha(picture)
    if publish:
        dest=release/LABEL
        if not dest.exists():
            shutil.copytree(handoff,dest)
        require(files(dest)==files(handoff),"已交付目录与验收内容不一致")
    save(proof/("handoff36.json" if publish else "preflight36.json"),
         dict(host=seal['headless'],desktop=seal['binary'],sdk=seal['archive'],screens=screens,packages=packages,
              revision=rev,content=baseline,chart=chart,ring=ring,echo=echo,mismatch=mismatch,files=files(handoff)))
    print("独立软件联调通过",rev, "示例已发布" if publish else "仅预检")


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--publish",action="store_true")
    args=parser.parse_args()
    with tempfile.TemporaryDirectory(dir=os.environ['CUTRANS_SCRATCH_DIR']) as folder:
        run(Path(folder),Path(os.environ['CUTRANS_PROOF_DIR']),args.publish)
