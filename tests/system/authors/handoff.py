"""Assemble independent authors' unmodified compositions. ABI 49. No frontend package
belongs to the environment. Reopen under another profile and render in NanoUI.
"""
import argparse
import base64
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import struct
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


def check_audio(name, wav, values, request):
    """Check the known pulses independently of the renderer and the WAV encoder."""
    rate, frames = request["rate"], request["frames"]
    channels = 2 if name == "field.echo" else 1
    require(wav[:4] == b"RIFF" and wav[8:12] == b"WAVE", f"{name} 缺少 WAV 头")
    chunks, offset = {}, 12
    while offset + 8 <= len(wav):
        tag, size = struct.unpack_from("<4sI", wav, offset)
        chunks[tag] = wav[offset + 8:offset + 8 + size]
        offset += 8 + size + size % 2
    require(struct.unpack_from("<HHI", chunks[b"fmt "]) == (3, channels, rate),
            f"{name} 交付的音频格式错误")
    expected = [0.0] * (frames * channels)
    if name == "sample.level":
        expected[0] = values["level"]
    else:
        # Mirror the source across the wall. Each receiver hears a direct
        # impulse and a delayed, scaled copy travelling the reflected path.
        for channel, shift in enumerate((-1, 1)):
            dx = values["pairX"] + shift - values["sourceX"]
            for sign, gain in ((-1, 1), (1, values["reflection"])):
                distance = math.hypot(dx, values["pairY"] + sign * values["sourceY"])
                onset = round(rate * distance / 343)
                for k, tap in enumerate((1, .5, -.5, -1)):
                    expected[(onset + k) * channels + channel] = tap * gain * .35 / (1 + .12 * distance)
    require(chunks[b"data"] == struct.pack(f"<{len(expected)}f", *expected),
            f"{name} 脉冲位置、振幅或空白样本错误")


def check(work, proof, publish, plugins):
    seal = verify()
    env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work)+"/")
    for key in ("CUTRANS_HOME", "CUTRANS_RUNTIME", "CUTRANS_PROVIDERS"):
        env.pop(key, None)
    producers = {read(p)["name"]:p.parent for p in LAB.glob("**/plugin.json")}
    packages = {"ct.media":plugins / "ct.media.cti"}
    if not publish and not packages["ct.media"].is_file():
        packages["ct.media"]=work/"ct.media.cti"
        subprocess.run([sys.executable,"-B",sdk/"pack.py",sdk/"deps/ct.media",packages["ct.media"]],
                       check=True,env=env,cwd=work)
    for name in DEMOS:
        src = producers[name]
        path = work / (name+".cti")
        libs = ["--lib",sdk/"deps/ct.media"] if "ct.media" in read(src/"plugin.json").get("requires",[]) else []
        subprocess.run([sys.executable,"-B",sdk/"pack.py",src,path,*libs],check=True,env=env,cwd=work)
        packages[name] = path
    home = work/"author"
    reader = work/"newcomer"
    handoff = work/"export"
    services = {}
    def connect(profile):
        c=Client(EXE,home=profile,mode="isolated")
        c.env=dict(env,CUTRANS_HOME=str(profile))
        return c
    def start(profile):
        installed=install_services(EXE,profile,plugins,env=env)
        services[profile.name]={p:sha(plugins/(p+".cti")) for p in installed}
        return connect(profile)
    def sample():
        result={}
        for i,name in enumerate(DEMOS,1):
            meta=client.call("read",space=space,id=i,metadataOnly=True)
            require(meta["plugin"]==name,f"合成 {i} 应由 {name} 提供")
            values=client.call("read",space=space,id=i)["value"]
            fields={"values":values}
            if i!=4:
                request=dict(width=480,height=270)
                if i in (3,5):
                    request.update(rate=48000,frames=2048)
                options={"editor":"ink.route/course"} if i==2 else {}
                out=client.call("observe",space=space,id=i,request=request,**options)
                assert ("t" in out["request"]) == (name in {"field.echo", "sample.level"}), (name, out["request"])
                for key in (["image","audio"] if i in (3,5) else ["image"]):
                    data=base64.b64decode(out[key],validate=True)
                    if key=="audio":
                        check_audio(name,data,values,request)
                    else:
                        require(data.startswith(b"\x89PNG\r\n\x1a\n") and
                                struct.unpack_from(">II",data,16)==(480,270),f"{name} 画幅或编码错误")
                    fields[key]=hashlib.sha256(data).hexdigest()
            if i in (2,4):
                fields["projection"]=client.call("observe",space=space,id=i)["value"]
                if i==2:
                    require(fields["projection"]==values["marks"],"航线投影与原始航标不一致")
                else:
                    require(fields["projection"]["sheets"]==22 and
                            [r["sheets"] for r in fields["projection"]["items"]]==[9,8],
                            "印量清单未按双面逐份取整并另备 5 张")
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
    document=reader/"Environments"/TITLE
    original=files(document)
    screenshots, narrow = {}, {}
    for i,name in enumerate(DEMOS,1):
        for compact in (False,True):
            shot=proof/(f"bench-{i}-narrow.png" if compact else f"bench-{i}.png")
            theme="dark" if (i%2==1) != compact else "light"
            route="inspector" if compact else "stage"
            script="resize:787x589;id:tab/inspector;live:0.5" if compact else "live:0.5"
            status=json.loads(subprocess.check_output([release/app/binary,"--studio","--silent","--environment",TITLE,
                "--id",str(i),"--nanoui-"+theme,"--nanoui-script="+script,
                "--nanoui-snapshot="+str(shot)],cwd=work,env=dict(env,CUTRANS_HOME=str(reader)),timeout=45))
            require(status["id"]==i and status["revision"]==rev and not status["message"] and
                    status["route"]==route and not status["layoutIssue"] and status["services"]["gui"]["calls"]
                    and shot.stat().st_size>5000,
                    f'{name} {route} · {status["route"]} {status["message"]} {status["layoutIssue"]}')
            require(files(document)==original,f"{name} 浏览时改写了环境")
            (narrow if compact else screenshots)[name]=sha(shot)
    # Edit only the recipient's imported copy. A fresh MCP process must
    # hear and see the same new level after the window has closed.
    shot=proof/"bench-edited.png"
    script=("resize:787x589;id:tab/inspector;id:field/level;chord:cmd+a;"
            "type:0.625;key:enter;id:tab/stage;live:0.5")
    status=json.loads(subprocess.check_output([release/app/binary,"--studio","--silent","--environment",TITLE,
        "--id","5","--nanoui-script="+script,"--nanoui-snapshot="+str(shot)],
        cwd=work,env=dict(env,CUTRANS_HOME=str(reader)),timeout=45))
    require(status["id"]==5 and status["revision"]==rev+1 and not status["message"] and
            not status["layoutIssue"] and status["route"]=="stage","窄窗口改动电平未提交")
    with connect(reader) as client:
        space=client.call("open",environment=TITLE)["space"]
        edited=sample()
        require(client.call("env.status",space=space)["savedRevision"]==rev+1 and
                edited["5"]["values"]["level"]==.625 and
                all(edited["5"][k]!=baseline["5"][k] for k in ("audio","image")) and
                all(edited[k]==baseline[k] for k in baseline if k!="5"),"桌面修改后 MCP 读回不符")
        image=client.call("observe",space=space,id=5,request=dict(width=480,height=270,rate=48000,frames=1),
                          delivery={"encoding":"rgba"})
        row=bytes([34,193,165,255])*300+bytes([23,34,55,255])*180
        require(base64.b64decode(image["rgba"],validate=True)==row*270,"电平图的分界线或颜色错误")
    if publish:
        dest=release/TITLE
        if not dest.exists():
            shutil.copytree(handoff,dest)
        require(files(dest)==files(handoff),"已交付目录与验收后文件不符")
    save(proof/("handoff38.json" if publish else "attempt.json"),
         dict(desktop=seal["binary"],host=seal["headless"],sdk=seal["archive"],revision=rev,files=files(handoff),
              packages={n:sha(p) for n,p in packages.items()},services=services,samples=baseline,
              readerEdit=dict(revision=rev+1,level=edited["5"],screenshot=sha(shot)),
              screenshots=screenshots,narrow=narrow))
    print("接手者已在新的配置中用相同编号复核五份合成。")


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    mode=parser.add_mutually_exclusive_group()
    mode.add_argument("--publish",action="store_true")
    mode.add_argument("--services",type=Path,help="仅预验收，指定独立构建的服务目录")
    args=parser.parse_args()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        check(Path(tmp),Path(os.environ["CUTRANS_PROOF_DIR"]),args.publish,
              args.services.resolve() if args.services else release/"Plugins")
