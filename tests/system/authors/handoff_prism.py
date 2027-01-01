"""Put the three black-box submissions into one transportable editing environment."""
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
from freeze import app, binary, release, require, digest, files, save, sha, verify
from client import ToolError


def run(work, proof, publish):
    record = verify()
    authors = ROOT / "examples/interactive_rendering"
    sdk = release / "SDK"
    evidence = ROOT / ".local/task-records"
    expected = {}
    for tag in ("prism", "course", "relay"):
        folder = evidence / "speed86" / "proof" / tag
        result = json.loads((folder / "integration.json").read_bytes())
        require(result["host"] == record["headless"] and result["desktop"] == record["binary"]
                and result["sdk"] == record["archive"] and result["baseline"] == sha(folder/"baseline.json"), tag)
        if tag == "prism":
            expected["prism"] = result["package"]
        else:
            for key in (["course"] if tag == "course" else ["source","pass","media"]):
                expected[key] = result["packages"][key+".cti"]
    packages = {}
    for key, directory in (("media",sdk/"deps/ct.media"), ("prism",authors/"prism"), ("course",authors/"course"),
                           ("source",authors/"relay/source"), ("pass",authors/"relay/pass")):
        package = work / (key+".cti")
        deps = [] if key in ("media","prism") else ["--lib",sdk/"deps/ct.media"]
        subprocess.run([sys.executable,"-B",sdk/"pack.py",directory,package,*deps], cwd=work, check=True)
        require(sha(package) == expected[key], "重打包与独立提交不同 "+key)
        packages[key] = package
    label, path = "三位作者的画布", work/"joint"
    def observe(i):
        size = dict(width=480,height=300) if i==1 else dict(width=384,height=216)
        if i==2:
            size.update(t=30)
        return call("observe", id=i, request=size, delivery=dict(encoding="rgba"))
    def pixels(r):
        return digest(base64.b64decode(r["rgba"],validate=True))
    def sample():
        return [pixels(observe(i)) for i in range(1,6)]
    with connect(work/"author",work) as c:
        require(only_services(c), "需要空用户")
        for file in packages.values():
            c.call("install",path=str(file))
        c.call("env.create",environment=label)
        space = c.call("open",environment=label)["space"]
        def call(op, **args):
            return c.call(op,space=space,**args)
        for i,(name,title,values) in enumerate([
                ("optics.prism","折射 · 拖动顶角",{}),
                ("course.tide","浮光潮汐 · 拖动时间",{}),
                ("relay.julia","朱利亚集 · 异步上游",{"k":112,"mode":"async","delay":0}),
                ("relay.pass","第一次取景",{"source":3}),
                ("relay.pass","再次取景",{"source":4})],1):
            require(call("create",plugin=name,title=title,values=values)["id"]==i, name)
        baseline = sample()
        require(len(set(baseline))==3 and len(set(baseline[2:]))==1,"双层引用结果不同")
        saved = observe(5)
        def replace(i,key,v):
            return call("patch",id=i,patches=[dict(op="replace",path="/"+key,value=v)])
        try:
            replace(4,"source",1)
        except ToolError as exc:
            mismatch = exc.payload["err"]
        else:
            raise ValueError("仅凭同为图片就接受了不同格式")
        require(sample()==baseline, "失败的改指改变了作品")
        replace(3,"k",220)
        after = sample()
        require(after[:2]==baseline[:2] and after[2]!=baseline[2] and len(set(after[2:]))==1, "改参传播不符")
        old = call("frame.get", frame=saved["frame"], delivery=dict(encoding="rgba"))
        require(pixels(old)==baseline[4], "旧编号复看被刷新")
        call("undo")
        require(sample()==baseline, "撤销未恢复作品")
        rev = call("env.flush")["savedRevision"]
        call("env.export",path=str(path),includePackages=True)
    with connect(work/"reader",work) as c:
        require(only_services(c), "复验配置非空")
        c.call("env.import",environment=label,path=str(path))
        space = c.call("open",environment=label)["space"]
        require(sample()==baseline,"换用户交接后像素不同")
        env = dict(c.env,CUTRANS_HOME=str(work/"reader"))
    screens = {}
    for i in (1,2,5):
        image = proof/f"independent35-{i}.png"
        result = json.loads(subprocess.check_output([release/app/binary,"--silent","--studio","--environment",
                              label,"--id",str(i),f"--nanoui-snapshot={image}"],env=env,cwd=work,timeout=60))
        require(result["revision"]==rev and result["id"]==i and not result["message"], "桌面打开错误")
        screens[str(i)] = sha(image)
    if publish:
        require(not publish.exists(), "不能覆盖已有目录")
        shutil.copytree(path,publish)
        require(files(path)==files(publish), "发布副本不一致")
    save(proof/"handoff35.json",dict(host=record["headless"],desktop=record["binary"],sdk=record["archive"],
         expected=expected,files=files(path),baseline=baseline,edited=after,restored=pixels(old),mismatch=mismatch,
         screens=screens,revision=rev))
    print("三种独立工具在同一环境往返重开通过", mismatch, rev)


if __name__=="__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--publish",type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        run(Path(tmp),Path(os.environ["CUTRANS_PROOF_DIR"]),args.publish)
