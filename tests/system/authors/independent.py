"""Rebuild three 0.34-era standalone kernels with current adapters, then test interoperability."""
import argparse
import array
import base64
import json
import os
from pathlib import Path
import random
import shutil
import subprocess
import sys
import tempfile
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import only_services, prepare_services

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools"))
from freeze import app, binary, build, digest, headless, release, require, save, sha, verify
sys.path.insert(0, str(release / "SDK"))
from client import Client

LAB = ROOT / "examples/native_adapters"
SOURCE = {"field": "baseline.json", "luma": "luma-baseline-*.json", "wave": "standalone.json"}


def authors():
    result = {}
    for name, pattern in SOURCE.items():
        root = ROOT / f".local/task-records/{name}83/proof"
        baseline, = root.glob(pattern)
        data = json.loads(baseline.read_bytes())
        original = data.get("source", data.get("frozen", data))["files"]
        for filename, info in original.items():
            path = LAB / name / filename
            require(sha(path) == info["sha256"], f"独立软件基线发生变化 {path}")
        entry = dict(baseline=sha(baseline), files=len(original), lines=sum(v["lines"] for v in original.values()))
        entry["baselineBuild"] = 83
        result[name] = entry
    return result


def connect(home, work):
    prepare_services(release / app / headless, home)
    c = Client(release / app / headless, home=home, mode="isolated")
    c.env.update(HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work)+"/")
    c.env.pop("CUTRANS_RUNTIME", None)
    return c


def test_noise(work):
    # Deliberately quiet, nonmusical stereo noise and impulses for the detector.
    rng = random.Random(9571)
    source = work / "测量信号.wav"
    with wave.open(str(source), "wb") as audio:
        audio.setparams((2, 2, 48000, 0, "NONE", ""))
        a = array.array("h")
        for i in range(96000):
            a.extend((rng.randint(-220,220) + (4200 if i==57600 else 0), rng.randint(-170,170)))
        audio.writeframes(a.tobytes())
    return source


def hashes(reply):
    return {k:digest(base64.b64decode(reply[k],validate=True)) for k in ("image","audio") if k in reply}


def exercise(work, proof, publish):
    label = "涡流与动态范围"
    home = work / "one"
    env = work / "environment"
    packages = {k:release / "Plugins" / (k+".cti") for k in
                ("ct.media","ct.curve","ct.decode","ct.decode.audio","ct.edit")}
    for name in [*SOURCE, "sample"]:
        src = LAB / name
        target = work / (name + ".cti")
        subprocess.run([sys.executable, "-B", release / "SDK/pack.py",src,target,"--lib",release / "SDK/deps/ct.media"], check=True, cwd=work)
        packages[json.loads((src/"plugin.json").read_bytes())["name"]] = target
    req = dict(t=.375, width=320, height=180, rate=48000, frames=2048)
    with connect(home,work) as c:
        require(only_services(c), "初始用户已有插件")
        for path in packages.values():
            c.call("install", path=str(path))
        c.call("env.create", environment=label)
        s = c.call("open", environment=label)["space"]
        def call(op, **kw):
            return c.call(op, space=s, **kw)
        def make(plugin,title,**values):
            return call("create",plugin=plugin,title=title,values=values)["id"]
        field = make("field.currents","涡流",length=5)
        shot = make("lab.currentFrame","沿时间取当前帧",source=field)
        graded = make("luma.detail","局部明暗",source=shot)
        file = call("asset.import", path=str(test_noise(work)))["id"]
        raw = make("ct.decode.audio","低电平测量信号",asset=file)
        effect = make("quietspan.expand","左右联动扩展",source=raw)
        def layer(source,name):
            return dict(name=name,clips=[dict(source=source,duration=2)])
        edit = make("ct.edit","三位作者联调",duration=2,tracks=[layer(graded,"涡流 · 明暗"),layer(effect,"测试信号 · 扩展")])
        def read(**extra):
            return call("observe",id=edit,request=dict(req,**extra),stats=True)
        full = read()
        before = hashes(full)
        parts = {}
        for sig, needed, unused in (("image",{field,shot,graded},{raw,effect}),("audio",{raw,effect},{field,shot,graded})):
            result = read(signal=sig)
            ids = {x["id"] for x in result["stats"]["samples"]}
            require(needed <= ids and ids.isdisjoint(unused) and hashes(result)=={sig:before[sig]}, sig)
            parts[sig] = sorted(ids)
        require(hashes(read(t=.625))["image"] != before["image"], "取帧时间未传播")
        def patch(id,key,value):
            call("patch",id=id,patches=[dict(op="replace",path="/"+key,value=value)])
            return hashes(call("observe",id=edit,request=req))
        picture = patch(graded,"strength",-100)
        require(picture["audio"] == before["audio"] and picture["image"] != before["image"], "画面改动范围不符")
        sound = patch(effect,"range",0)
        require(sound["audio"] != picture["audio"] and sound["image"] == picture["image"], "声音改动范围不符")
        call("undo")
        call("undo")
        require(hashes(read()) == before, "撤销后内容未还原")
        call("env.flush")
        call("env.export",path=str(env),includePackages=True)
    second = work / "two"
    with connect(second,work) as c:
        require(only_services(c), "复验用户已有插件")
        c.call("env.import",environment=label,path=str(env))
        s = c.call("open",environment=label)["space"]
        require(hashes(c.call("observe",space=s,id=edit,request=req)) == before, "环境重开内容不同")
        config = dict(c.env)
    config["CUTRANS_HOME"] = str(second)
    png = proof / "三位作者联调.png"
    info = json.loads(subprocess.check_output([release/app/binary, "--silent","--studio","--environment",label,
                       "--id",str(edit),"--nanoui-dark",f"--nanoui-snapshot={png}"],cwd=work,env=config,timeout=80))
    require(info["id"]==edit and not info["message"], "GUI 重开")
    contents = {str(p.relative_to(env)): sha(p) for p in env.rglob("*") if p.is_file()}
    if publish:
        require(not publish.exists(), f"已有交付 {publish}")
        shutil.copytree(env,publish)
    return dict(packages={k:sha(v) for k,v in packages.items()}, files=contents, result=before, isolated=parts, patch=[picture,sound],
                target=edit, gui=sha(png), revision=info["revision"])


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--publish",type=Path)
    parser.add_argument("--final",action="store_true")
    args=parser.parse_args()
    if args.publish and not args.final:
        parser.error("--publish requires --final")
    rec=verify()
    proof=Path(os.environ["CUTRANS_PROOF_DIR"])
    out=dict(host=rec["headless"],desktop=rec["binary"],sdk=rec["archive"],authors=authors())
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as folder:
        out.update(exercise(Path(folder).resolve(),proof,args.publish))
    save(proof/"independent34.json",out)
    print("三位独立作者在同一环境中验证通过",out["isolated"])
