"""构建 81 SDK 的外部作者验收。所有插件、用户和中间文件只在临时目录存活。"""
import base64
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

SOURCE = Path(__file__).resolve().parent
SDK = Path(sys.argv[1]).resolve()
APP = SDK.parent / "Cutrans 0.49.app/Contents/MacOS"
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"])
sys.path.insert(0, str(SDK))
from client import install_services, Client, ToolError

ENV = "八针"
BASE = "loom.tile"
CLOTH = "loom.swatch"
PEN = "loom.stitch"
CARD = "loom.paper"
MAIN, ALT = PEN + "/grid", CARD + "/grid"
SLOT = "loom.pattern"
PACKAGES = (BASE, CLOTH, PEN, CARD)


def build():
    for package in PACKAGES:
        args = [sys.executable, "-B", SDK / "pack.py", SOURCE / package, root / f"{package}.cti"]
        if package != BASE:
            args.extend(["--lib", SOURCE / BASE])
        subprocess.run(args, check=True)


def desktop(name, steps, dark=True):
    targets = root / f"{name}.json"
    out = subprocess.run([APP / "cutrans", "--studio", "--silent", "--environment", ENV,
                          "--nanoui-dark" if dark else "--nanoui-light",
                          f"--nanoui-snapshot={PROOF / (name+'.png')}",
                          f"--nanoui-script=resize:1120x760;{steps};targets:{targets}"],
                         capture_output=True, text=True, timeout=40)
    if out.returncode:
        print(name, out.stdout, out.stderr)
    out.check_returncode()
    report.setdefault("screens", {})[name] = json.loads(out.stdout)["revision"]
    return json.loads(targets.read_text())


@contextmanager
def mcp(install=False, home=None):
    install_services(APP / 'cutrans-headless', home, SDK.parent / "Plugins")
    with Client(APP / "cutrans-headless", home=home, mode="isolated") as c:
        if install:
            for package in PACKAGES:
                c.call("install", path=str(root / f"{package}.cti"))
            c.call("env.create", environment=ENV)
        s = c.call("open", environment=ENV)["space"]
        yield c, s
        c.call("env.flush", space=s)
        c.call("close", space=s)


DEFAULT = {"r1":24, "r2":90, "r3":60, "r4":231, "r5":231, "r6":60, "r7":90, "r8":24}
report = {"sdk":SDK.parent.name, "checks":[], "events":{}}


def digest(b):
    return hashlib.sha256(b).hexdigest()


def preview_hash(c, s, cloth):
    output = c.call("observe", space=s, id=cloth, request={"width":364, "height":224})
    return digest(base64.b64decode(output["image"]))


def verify(c, s, scene, values, revision, name, editors=(MAIN,ALT)):
    tile, cloth, other = scene
    item = dict(space=s,id=tile)
    read = c.call("read", **item)
    assert read["revision"] == revision and read["value"] == values, read
    assert c.call("read", space=s,id=other)["value"] == DEFAULT
    assert c.call("read", space=s,id=cloth)["value"] == dict(pattern=tile,dye="indigo",repeat=3)
    assert c.call("observe", **item)["value"] == [values[k] for k in sorted(values)]
    assert c.call("editors", **item,slot=SLOT)["editors"] == list(editors)
    assert c.call("editors", **item,slot="other")["editors"] == []
    assert c.call("editors", space=s,id=cloth,slot=SLOT)["editors"] == []
    status = c.call("env.flush", space=s)
    assert status["savedRevision"] == revision and not status["pending"],status
    out = root / name
    c.call("env.export", space=s, path=str(out), includePackages=True)
    assert {f.name for f in (out / "Packages").iterdir()} == {BASE,CLOTH}
    exported = out / "Environments" / ENV
    env = json.loads((exported/"environment.json").read_text())
    assert set(env["plugins"]) == {BASE,CLOTH} and env["revision"] == revision,env
    data = (exported/f"Compositions/{tile}.cut").read_bytes()
    assert json.loads(data) == dict(plugin=BASE,title="雪花",values=values)
    assert env["compositions"][str(tile)] == digest(data)
    frame = preview_hash(c,s,cloth)
    report["checks"].append(dict(step=name, revision=revision, values=values, editors=editors,
                                 cut=digest(data), png=frame, packages=sorted(env["plugins"])))
    print(name,revision,list(values.values()),frame[:12],list(editors),flush=True)
    return frame


def refused(c, name, op, **args):
    try:
        c.call(op,**args)
    except ToolError as exc:
        report["events"][name] = exc.payload.get("err")
        assert exc.payload.get("err") == "InvalidObservation", exc.payload
        print(name, exc,flush=True)
        return
    raise AssertionError(f"{name} 应当拒绝")


def scope(c,s,scene,values,revision,frame):
    tile,cloth,other = scene
    a = dict(space=s,observer="L",viewId="top")
    b = dict(a,viewId="bottom")
    d = dict(a,observer="R")
    def view(scope,id=tile,editor=MAIN,**kwargs):
        return c.call("view",**scope,id=id,editor=editor,**kwargs)["settings"]
    def observe(scope,editor=MAIN):
        return c.call("observe",**scope,id=tile,editor=editor,request={"width":200,"height":200})
    def temp(scope):
        return c.call("observe",**scope,id=tile,preview=True)
    settings = dict(mirror=True,guides=False)
    assert view(a,settings=settings)==settings
    assert not view(a,editor=ALT)["mirror"]
    assert not view(a,id=other)["mirror"]
    assert not view(b)["mirror"] and not view(d)["mirror"]
    assert view(a)==settings
    assert preview_hash(c,s,cloth)==frame
    assert c.call("env.status",space=s)["revision"]==revision
    shot = observe(a)
    assert shot["pointer"] and not shot["preview"]
    assert shot["image"] != observe(b)["image"]
    key = shot["observation"]
    first = dict(observation=key, x=89, y=89)
    refused(c,"wrong observer","pointer",**d,**first,phase="down")
    refused(c,"wrong view","pointer",**b,**first,phase="down")
    pending = c.call("pointer",**a,**first,phase="down")
    assert pending["values"] == dict(values,r4=255),pending
    assert temp(a)["value"][3] == 255
    assert not temp(b)["preview"] and not temp(d)["preview"]
    assert preview_hash(c,s,cloth)==frame
    assert c.call("pointer",**a,observation=key,phase="cancel")["cancelled"]
    assert temp(a)["value"][3] == 231
    assert verify(c,s,scene,values,revision,"mcp-cancel")==frame
    first["observation"] = observe(a)["observation"]
    c.call("pointer",**a,**first,phase="down")
    c.call("pointer",**a,**first,phase="up")
    updated = dict(values,r4=255)
    changed = verify(c,s,scene,updated,revision+1,"mcp-commit")
    assert changed != frame
    c.call("undo",space=s)
    assert verify(c,s,scene,values,revision+2,"mcp-undo")==frame
    c.call("redo",space=s)
    assert verify(c,s,scene,updated,revision+3,"mcp-redo")==changed
    return updated,revision+3,changed


def switch(c,s,scene,values,revision,frame):
    tile = scene[0]
    a = dict(space=s,observer="L",viewId="top")
    key = c.call("observe",**a,id=tile,editor=MAIN,request={"width":200,"height":200})["observation"]
    first = dict(observation=key,x=89,y=111)
    c.call("pointer",**a,**first,phase="down")
    c.call("plugin.set",plugin=PEN,enabled=False)
    refused(c,"disabled gesture","pointer",**a,**first,phase="up")
    assert verify(c,s,scene,values,revision,"disabled",(ALT,))==frame
    c.call("plugin.set",plugin=PEN,enabled=True)
    assert verify(c,s,scene,values,revision,"enabled")==frame
    c.call("uninstall",plugin=PEN)
    assert verify(c,s,scene,values,revision,"fallback",(ALT,))==frame


def attach(scene,frame):
    # 让桌面右栏保持按下。两个附着连接故意重用观察者、视图和编辑器名。
    tile,cloth,_ = scene
    ready = root / "ready.json"
    steps = (f"resize:1120x760;id:composition/{cloth};id:tab/stage;live:0.4;"
             f"down:844,245;move:894,245;snap:{PROOF/'pending.png'};targets:{ready};"
             "live:2.5;key:escape;live:0.3")
    args = [APP / "cutrans", "--studio", "--silent", "--environment", ENV,
            "--nanoui-dark", f"--nanoui-script={steps}",
            f"--nanoui-snapshot={PROOF/'cancelled.png'}"]
    with subprocess.Popen(args,stdout=subprocess.PIPE,text=True) as process:
        try:
            stop = time.monotonic()+15
            while not ready.exists():
                assert process.poll() is None and time.monotonic()<stop
                time.sleep(.02)
            def active(client):
                return next(v["space"] for v in client.call("env.list")["spaces"]
                            if v["environment"] == ENV)
            with Client(APP/"cutrans-headless",mode="attach") as a, \
                    Client(APP/"cutrans-headless",mode="attach") as b:
                s = active(a)
                assert active(b)==s
                area = dict(space=s,id=tile,observer="shared",viewId="left")
                a.call("view",**area,editor=MAIN,settings={"mirror":True})
                assert not b.call("view",**area,editor=MAIN)["settings"]["mirror"]
                shot = a.call("observe",**area,editor=MAIN,request={"width":200,"height":200})
                stroke = {k:v for k,v in area.items() if k!="id"}
                stroke.update(observation=shot["observation"])
                refused(b,"wrong connection","pointer",**stroke,phase="down",x=89,y=89)
                a.call("pointer",**stroke,phase="down",x=89,y=89)
                assert a.call("observe",**area,preview=True)["value"][3]==255
                assert b.call("observe",**area,preview=True)["value"]==list(DEFAULT.values())
                assert preview_hash(b,s,cloth)==frame
                assert b.call("env.status",space=s)["revision"]==3
                assert a.call("pointer",**stroke,phase="cancel")["cancelled"]
                assert process.poll() is None
            stdout,_ = process.communicate(timeout=15)
            assert process.returncode==0 and json.loads(stdout)["revision"]==3
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
    with mcp() as (c,s):
        assert verify(c,s,scene,DEFAULT,3,"gui-cancel")==frame


def imported(scene,values,revision,frame):
    install_services(APP / 'cutrans-headless', root / 'recipient-home', SDK.parent / "Plugins")
    with Client(APP/"cutrans-headless",home=root/"recipient-home",mode="isolated") as c:
        c.call("env.import", path=str(root/"restored"), environment=ENV)
        s = c.call("open", environment=ENV)["space"]
        assert verify(c,s,scene,values,revision,"recipient",())==frame
        c.call("close", space=s)


def test():
    build()
    with mcp(install=True) as (c,s):
        tile = c.call("create", space=s, plugin=BASE, title="雪花")["id"]
        cloth = c.call("create", space=s, plugin=CLOTH, title="布片", values={"pattern":tile})["id"]
        other = c.call("create", space=s, plugin=BASE, title="雪花")["id"]
        scene = (tile,cloth,other)
        frame = verify(c,s,scene,DEFAULT,3,"initial")

    attach(scene,frame)
    screen = f"id:composition/{cloth};id:tab/inspector;live:0.3"
    targets=desktop("embed",screen+";down:589,245;move:639,245;up;live:0.3")
    report["events"]["slot canvas targets"] = [t["id"] for t in targets if t["id"].startswith("canvas/")]
    values = dict(DEFAULT,r1=248)
    with mcp() as (c,s):
        after = verify(c,s,scene,values,4,"embedded")
        assert after != frame
    standalone = f"id:composition/{tile};id:tab/stage;live:0.3"
    desktop("standalone",standalone+";id:view/field/mirror;live:0.2;at:305,314;live:0.3",False)
    values = dict(values,r2=219)
    with mcp() as (c,s):
        frame = verify(c,s,scene,values,5,"stage")
        assert after != frame
    cut=f"id:composition/{tile};id:tab/cut;live:0.2"
    targets=desktop("cut",cut,False)
    assert json.loads(next(t["value"] for t in targets if t["id"]=="cut/text")) == values
    values = dict(values,r3=189)
    text = json.dumps(values)
    desktop("cut-edit",cut+f";down:256,163;move:680,353;up;type:{text};id:cut/commit;live:0.35",False)
    with mcp() as (c,s):
        after = verify(c,s,scene,values,6,"cut-change")
        assert after != frame
        values,rev,frame = scope(c,s,scene,values,6,after)
        switch(c,s,scene,values,rev,frame)

    desktop("paper",screen+";at:664,346;live:0.3",False)
    with mcp() as (c,s):
        values = dict(values,r5=247)
        rev += 1
        after = verify(c,s,scene,values,rev,"paper-edit",(ALT,))
        assert after != frame
        c.call("uninstall",plugin=CARD)
        assert verify(c,s,scene,values,rev,"no-editors",())==after
    desktop("preview",f"id:composition/{cloth};id:tab/stage;live:0.4",False)
    desktop("form",f"id:composition/{tile};id:tab/inspector;id:field/r8;type:129;key:enter;live:0.3")
    with mcp() as (c,s):
        values = dict(values,r8=129)
        rev += 1
        frame = verify(c,s,scene,values,rev,"generic-edit",())
        assert after != frame
        c.call("install",path=str(root/f"{PEN}.cti"))
        assert verify(c,s,scene,values,rev,"restored",(MAIN,))==frame
    desktop("restored",f"id:composition/{cloth};id:tab/stage;live:0.4")
    imported(scene,values,rev,frame)
    (PROOF/"results.json").write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n")


if __name__=="__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as d:
        root = Path(d)
        os.chdir(root)
        os.environ.update(CUTRANS_HOME=str(root / "home"), TMPDIR=d)
        test()
