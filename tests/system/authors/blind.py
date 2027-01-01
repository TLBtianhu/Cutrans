"""Three independent authors. Drive the unchanged signed host, including real NanoUI events."""
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import only_services, prepare_services

ROOT=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT/"tools"))
from freeze import release, app, binary, headless, sha, verify, save
sys.path.insert(0,str(release/"SDK"))
from client import Client, ToolError

gui,cli=(release/app/f for f in (binary,headless))
authors=("auto","layout","canvas")
proof=Path(os.environ["CUTRANS_PROOF_DIR"])/"blind"
proof.mkdir(exist_ok=True)
report=dict(gui=sha(gui),host=sha(cli),packages={},steps={})


def run(work):
    home=work/"无插件"
    env=dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work), CUTRANS_HOME=str(home), TMPDIR=str(work)+"/")
    env.pop("CUTRANS_RUNTIME",None)
    prepare_services(cli, home, env=env)
    def client():
        c=Client(cli,home=home,mode="isolated")
        c.env=env
        return c
    with client() as c:
        assert only_services(c)
        c.call("env.create",environment="盲测")
        space=c.call("open",environment="盲测")["space"]
        for i,key in enumerate(authors,1):
            path=work/f"blind.{key}.cti"
            subprocess.run([sys.executable,"-B",release/"SDK/pack.py",ROOT/"examples/forms"/key,path],
                           cwd=work,check=True,stdout=subprocess.DEVNULL)
            report["packages"][key]=sha(path)
            c.call("install",path=str(path))
            plugin="blind."+key
            assert c.call("create",space=space,plugin=plugin)["id"]==i
            assert c.call("discover",plugin=plugin)["plugins"][0]["name"]==plugin
        c.call("folder.set",space=space,name="三种界面",ids=[1,2,3])
        sample=work/"三种界面"
        c.call("env.export",space=space,path=str(sample),includePackages=True)
        packages=list(sample.rglob("*.cti"))
        assert len(packages)==len(authors)
        assert {p.stem:sha(p) for p in packages}=={"blind."+k:d for k,d in report["packages"].items()}
    prepare_services(cli, work / '接收', env=env)
    with Client(cli,home=work/"接收",mode="isolated") as receiver:
        receiver.call("env.import",environment="三种界面",path=str(sample))
        s=receiver.call("open",environment="三种界面")["space"]
        assert receiver.call("state",space=s)["folders"]=={"三种界面":[1,2,3]}
        assert receiver.call("observe",space=s,id=1)["value"]["totalFrames"]==144
    # The plugin and its composition have the same title. Address the
    # composition by its persistent key, even after the window is resized.
    sample_env=dict(env,CUTRANS_HOME=str(work/"接收"))
    for i in (1,2,3):
        image=proof/f"desktop-{i}.png"
        cmd=[gui,"--nanoui-dark",f"--nanoui-snapshot={image}",
             f"--nanoui-script=click:打开;id:composition/{i};"]
        state=json.loads(subprocess.check_output(cmd,cwd=work,env=sample_env,timeout=45))
        assert state["id"]==i and state["revision"]==4 and state["packages"]==3,state
    def desk(i,key,script=""):
        cmd=[gui,"--environment","盲测","--id",str(i),"--nanoui-dark",
             f"--nanoui-snapshot={proof / (key+'.png')}"]
        if script: cmd.append("--nanoui-script="+script)
        v=json.loads(subprocess.check_output(cmd,cwd=work,env=env,timeout=45))
        with client() as c:
            item=dict(space=c.call("open",environment="盲测")["space"],id=i)
            logic=c.call("read",**item)
            observation=c.call("observe",**item)
            assert observation==v["observation"], (v,observation)
            assert logic["revision"]==v["revision"]
        result=observation["value"]
        print(key,v["revision"],result,flush=True)
        report["steps"][key]=dict(id=i,logic=logic["value"],projection=result,revision=v["revision"])
        return result,{x["label"]:x for x in v["controls"]}
    initial,boxes=desk(1,"auto")
    assert initial["totalFrames"]==144
    assert desk(1,"duration","click:成片时长;type:6.5;key:enter;")[0]["totalFrames"]==180
    assert desk(1,"handles","click:首尾预留")[0]["totalFrames"]==156
    initial,boxes=desk(2,"layout")
    assert initial["frames"]==240 and initial["take"]==1
    controls="click:打尾板;click:120;"
    v,boxes=desk(2,"segments",controls)
    assert v["tail"] and v["frames"]==480
    v,_=desk(2,"action","click:下一条")
    assert v["take"]==2 and not v["tail"]
    initial,boxes=desk(3,"canvas")
    assert initial==dict(left=480,top=270,width=960,height=540)
    b=boxes["blind.canvas/frame"]
    x,y=b["x"],b["y"]
    drag=f"down:{x},{y};move:{x+b['width']/4},{y-b['height']/4};"
    assert desk(3,"cancel",drag+"key:escape;up;")[0]==initial
    assert report["steps"]["cancel"]["revision"]==report["steps"]["canvas"]["revision"]
    rect=dict(left=960,top=0,width=960,height=540)
    assert desk(3,"drag",drag+"move:-20,-20;up;")[0]==rect
    assert report["steps"]["drag"]["revision"]==report["steps"]["canvas"]["revision"]+1
    with client() as c:
        s=c.call("open",environment="盲测")["space"]
        def change(i,**fields):
            item=dict(space=s,id=i)
            r=c.call("read",**item)
            patches=[dict(op="replace",path="/"+k,value=v) for k,v in fields.items()]
            c.call("patch",**item,revision=r["revision"],patches=patches)
            return c.call("observe",**item)["value"]
        assert change(1,duration=8,includeHandles=True)["totalFrames"]==216
        v=change(2,tail=True,take=999,timelineFps="30",seconds=5,angle=90)
        assert v["frames"]==600 and v["playbackSeconds"]==20 and math.isclose(v["exposureMs"],1000/480)
        r=c.call("state",space=s)["revision"]
        try: c.call("action",space=s,id=2,name="nextTake",args={})
        except ToolError as e: report["rejected"]=str(e)
        else: raise AssertionError("accepted take 1000")
        assert c.call("state",space=s)["revision"]==r
        change(2,take=1)
        c.call("action",space=s,id=2,name="nextTake",args={})
        assert not c.call("read",space=s,id=2)["value"]["tail"]
        c.call("undo",space=s)
        assert c.call("read",space=s,id=2)["value"]["tail"]
        c.call("redo",space=s)
        assert change(3,x=.5,y=.5)==initial
        scope=dict(space=s,observer="operator",viewId="crop")
        editor="blind.canvas/frame"
        c.call("view",**scope,id=3,editor=editor,settings={"guides":False})
        frame=c.call("observe",**scope,id=3,editor=editor,request=dict(width=200,height=100))
        stroke=dict(scope,observation=frame["observation"])
        c.call("pointer",**stroke,phase="down",x=100,y=50)
        c.call("pointer",**stroke,phase="drag",x=150,y=25)
        assert c.call("observe",**scope,id=3,preview=True)["value"]==rect
        assert c.call("observe",space=s,id=3)["value"]==initial
        c.call("pointer",**stroke,phase="up",x=205,y=25)
        assert c.call("observe",space=s,id=3)["value"]==rect
        assert change(3,zoom=4)==dict(left=1200,top=135,width=480,height=270)
    assert desk(1,"reopen-auto")[0]["totalFrames"]==216
    assert desk(2,"reopen-layout")[0]["take"]==2
    assert desk(3,"reopen-canvas")[0]==dict(left=1200,top=135,width=480,height=270)
    save(proof/"results.json",report)
    if (release/sample.name).exists():
        from freeze import files
        # Every environment has an identity of its own. All else is the same.
        def content(folder):
            table=next(folder.glob("Environments/*/environment.json"))
            return {k:v for k,v in files(folder).items() if k!=str(table.relative_to(folder))}, json.loads(table.read_bytes())|{"id":None}
        assert content(sample)==content(release/sample.name)
    if "--publish-example" in sys.argv:
        assert not (release/sample.name).exists()
        sample.rename(release/sample.name)


if __name__=="__main__":
    verify()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        run(Path(tmp))
    verify()
