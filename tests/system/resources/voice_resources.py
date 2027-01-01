"""Isolated test of packaged GSV5, optional adapters and accepted playback.

Use --release with a frozen Cutrans release containing SDK and the app.
--packages points to installed packages, including local ct.speech.models.
--binary-dir, --runtime, --speech allow a quick preflight before freezing.
Nothing is sent to an external server. No personal voices are used.
"""
import argparse
import base64
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[3]
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"])
SCRATCH = Path(os.environ["CUTRANS_SCRATCH_DIR"])


def probe_adapter(dst):
    """Deterministic nonpersonal LoRA fixture. Shapes match the real S1/S2.
    This exercises inference and routing, without claiming any training result.
    """
    rank = 4
    metadata = dict(__metadata__=dict(format="cutrans.gsv5.lora/1", rank=str(rank)))
    dimensions = {}
    for part in ("dev", "turbo", "gpt"):
        layers = 24 if part == "gpt" else 22
        shapes = dict(qkv=(1536,512), out=(512,512)) if part == "gpt" else dict.fromkeys(
            ("q", "k", "v", "out"), (1024,1024))
        for i in range(layers):
            for projection, (n, k) in shapes.items():
                key = f"{part}.{i}.{projection}"
                dimensions[key + ".a"] = [rank, k]
                dimensions[key + ".b"] = [n, rank]
    payload = bytearray()
    for name, shape in sorted(dimensions.items()):
        n = math.prod(shape)
        size = 4*n
        metadata[name] = dict(data_offsets=[len(payload),len(payload)+size], dtype="F32", shape=shape)
        if name.startswith(("turbo.0.out", "dev.0.out", "gpt.0.out")):
            payload.extend(struct.pack(f"<{n}f", *(math.sin(.141*j)*.012 for j in range(n))))
        else:
            payload.extend(bytes(size))
    text=json.dumps(metadata, sort_keys=True, separators=(",",":")).encode()
    text += b" " * (-len(text)%8)
    dst.write_bytes(struct.pack("<Q",len(text))+text+payload)


def fixture(tmp, name, title, exports, payload):
    """Use only the public SDK and the published format declarations."""
    import pack
    src = tmp / ("src-" + name)
    files = src / "files"
    files.mkdir(parents=True)
    spec = dict(abi=46, name=name, title=title, requires=["ct.speech"], exports=exports)
    (src / "plugin.json").write_bytes(pack.encode(spec))
    for f, data in payload.items():
        (files / f).parent.mkdir(parents=True, exist_ok=True)
        (files / f).write_bytes(data)
    dst = tmp / name
    pack.folder(pack.build(src, libraries=[tmp / "speech-api"]), files, dst)
    return dst


def package_adapter(tmp, file, name, title):
    exports = dict(main=dict(format="ct.speech.lora", title=title, path=file.name))
    return fixture(tmp, name, title, exports, {file.name: file.read_bytes()})


def run(args, tmp):
    if args.release:
        sys.path.insert(0, str(args.release / "SDK"))
        bindir = args.release / "Cutrans 0.46.app/Contents/MacOS"
    else:
        sys.path.insert(0, str(ROOT / "sdk"))
        bindir = args.binary_dir
    from client import Client, install_services
    model = next((args.packages / "ct.speech.models").glob("*/package.json")).parent
    samples = next(((SCRATCH/"public/Packages" if args.speech else args.packages) / "ct.speech.samples").glob("*/package.json")).parent
    if args.speech:
        sys.path.insert(0,str(ROOT / "tools"))
        from plugins.profile_root import plugin
        for name, cti in (("ct.speech",SCRATCH/"ct.speech.cti"),("ct.tts",SCRATCH/"ct.tts.cti"),
                          ("ct.media", SCRATCH/"bank-cti/ct.media.cti")):
            # Keep any APFS clone metadata changes local to this run.
            copy = tmp / cti.name
            copy.write_bytes(cti.read_bytes())
            plugin(tmp,copy,args.speech if name=="ct.speech" else None)
        root = tmp/"Packages"
    else:
        root = args.packages
    declaration = next((root / "ct.speech").glob("*/ct.speech.cti"))
    api = tmp / "speech-api"
    api.mkdir()
    (api / "plugin.json").write_text(json.loads(declaration.read_bytes())["manifest"])
    profile=tmp/"home"
    tune=tmp/"adapter.safetensors"
    probe_adapter(tune)
    adapter_digest=sha256(tune.read_bytes()).hexdigest()
    tuned = package_adapter(tmp,tune,"probe.adapt","小秩差分")
    # Keep the file complete but give one matrix an incompatible shape.
    original = tune.read_bytes()
    invalid = original.replace(b'"shape":[4,1024]', b'"shape":[8,1024]', 1)
    assert original != invalid
    tune.write_bytes(invalid)
    wrong = package_adapter(tmp,tune,"probe.wrong","不兼容")
    malformed = fixture(tmp, "probe.malformed", "格式错误", dict(
        reference=dict(format="ct.speech.sample", title="错误音色", path="reference"),
        turbo=dict(format="ct.speech.gsv5", title="错误模型", path="model")), {
            "reference/voice.json": b'{"format":"cutrans.gsv5.voice/1","samples":false}',
            "model/gsv5.json": b'{"format":"cutrans.gsv5.model/1","modes":[],"sha256":1}'})
    report=dict(test="TTS",voices=[],models=[],adapters=[],takes=[],syntheticAdapter=True,
                executable=sha256((bindir/"cutrans-headless").read_bytes()).hexdigest(),
                desktop=sha256((bindir/"cutrans").read_bytes()).hexdigest())
    title="配音验证"

    def client():
        c=Client(bindir/"cutrans-headless",home=profile,mode="isolated")
        c.env.update(HOME=str(tmp),TMPDIR=str(tmp)+"/",CFFIXED_USER_HOME=str(tmp))
        if args.runtime:
            c.env["CUTRANS_RUNTIME"]=str(args.runtime)
        else:
            c.env.pop("CUTRANS_RUNTIME",None)
        return c
    def call(tool,**params):
        return c.call(tool,space=space,**params)
    def choices(path):
        return [r["value"] for r in call("candidates",id=voice,action="synthesize",path=path)["items"] if r["value"]]
    def snapshot():
        return call("read",id=voice)
    def audio(job=None, *, whole=False):
        request = dict(t=0,frames=48000 * (6 if whole else 1),rate=48000)
        if job:
            result = call("job.observe", job=job, request=request)
            assert result["preview"]
        else:
            result = call("observe", id=voice, request=request)
        encoded = result["audio"]
        arr=base64.b64decode(encoded,validate=True)
        pcm=arr[arr.index(b"data")+8:]
        assert len(pcm)==request["frames"]*4
        if whole:
            assert not any(pcm[-48000*4:])
        peak=max(abs(v) for v, in struct.iter_unpack("<f",pcm))
        assert 1e-5<peak<1.01
        return sha256(pcm).hexdigest()
    def generate(model,adapter="",want_error="",sample=None):
        start=time.monotonic()
        args=dict(segment="one",sample=sample or report["voices"][0],model=model,adapter=adapter)
        job=call("job.start",id=voice,name="synthesize",args=args)["job"]
        while (s:=call("job.status",job=job))["status"] in ("queued","running"):
            if time.monotonic()-start>150:
                call("job.cancel",job=job)
                raise TimeoutError(s)
            time.sleep(.04)
        if want_error:
            assert s["status"]=="failed" and want_error in str(s),s
            report.setdefault("rejected",{})[want_error]=s["error"]
            return
        assert s["status"]=="ready",s
        preview = audio(job)
        full_preview = audio(job, whole=True)
        call("job.commit",job=job)
        row=snapshot()["value"]["segments"][0]
        recipe=json.loads(row["recipe"])
        assert recipe["model"]==model and recipe["sample"]==args["sample"] and recipe["adapter"]==adapter
        assert recipe["adapterDigest"]==(adapter_digest if adapter else "")
        trace=dict(seconds=round(time.monotonic()-start,3),model=model,adapter=adapter,pcm=audio(),preview=preview,
                   fullPcm=audio(whole=True), fullPreview=full_preview)
        assert trace["pcm"]==preview
        assert trace["fullPcm"]==full_preview
        print(trace,flush=True)
        report["takes"].append(trace)
        return trace["pcm"]

    services = args.services or (args.release / "Plugins" if args.release else None)
    if services is None:
        raise ValueError("外部宿主请用 --services 指定独立服务包目录")
    install_services(bindir / "cutrans-headless", profile, services, env=client().env)
    with client() as c:
        for package in ("ct.media","ct.speech","ct.tts"):
            src=next((root/package).glob("*/package.json")).parent
            c.call("install",path=str(src))
        c.call("env.create",environment=title)
        space=c.call("open",environment=title)["space"]
        voice=call("create",plugin="ct.tts",values=dict(segments=[{"$id":"one","text":"大家好，欢迎来到海边。"}]))["id"]
        original=snapshot()
        for path in ("/sample","/model","/adapter"):
            assert not choices(path)
        for package in (samples,model,tuned,wrong):
            before=time.monotonic()
            c.call("install",path=str(package))
            if package==model: report["installSeconds"]=round(time.monotonic()-before,3)
        report["voices"]=choices("/sample")
        report["models"]=choices("/model")
        report["adapters"]=choices("/adapter")
        assert snapshot()==original
        assert len(report["voices"])==4 and len(report["models"])==2 and len(report["adapters"])==2,report
        quick="ct.speech.models/turbo"
        first=generate(quick)
        second=generate(quick,"probe.adapt/main")
        assert first!=second,"LoRA 没有影响输出"
        generate(quick,"probe.wrong/main","微调")
        assert audio()==second
        last=generate("ct.speech.models/dev")
        assert last not in (first,second)
        rev=call("env.flush")["revision"]
        env=json.loads((profile/"Environments"/title/"environment.json").read_bytes())
        report["required"]=sorted(env["plugins"])
        assert set(report["required"])=={"ct.tts","ct.media","ct.speech"},report
    app_env=client().env
    for theme in ("dark","light"):
        variant = "turbo" if theme=="dark" else "dev"
        choice = "argument/synthesize/option/model/ct.speech.models%2F" + variant
        script=["id:tab/inspector","id:action/synthesize",f"targets:{tmp}/form.json",
                "id:argument/synthesize/field/sample", "id:argument/synthesize/option/sample/ct.speech.samples%2Faishell3_0011",
                "id:argument/synthesize/field/adapter", "id:argument/synthesize/option/adapter/probe.adapt%2Fmain",
                "id:argument/synthesize/field/model", "id:"+choice,
                "id:argument/synthesize/field/model", f"targets:{tmp}/options.json"]
        cmd=[bindir/"cutrans","--studio","--silent","--environment",title,"--id",str(voice),
             "--nanoui-"+theme,f"--nanoui-snapshot={PROOF}/tts-{theme}.png","--nanoui-script="+";".join(script)]
        status=subprocess.run(cmd,cwd=tmp,env=app_env,capture_output=True,timeout=70)
        if status.returncode:
            form=json.loads((tmp/"form.json").read_bytes()) if (tmp/"form.json").exists() else []
            raise AssertionError((status.stderr[-750:],status.stdout[-420:],[r["id"] for r in form if "synth" in r["id"]]))
        shown=json.loads(status.stdout)
        assert shown["revision"]==rev and not shown["message"],shown
        controls=[r for r in json.loads((tmp/"options.json").read_bytes()) if r["available"] and "models" in r["id"]]
        selected=[r["id"] for r in controls if r["selected"]]
        assert len(controls)==2 and selected==[choice],controls
        report[theme]=dict(options=[r["id"] for r in controls],selected=selected,revision=rev)
    with client() as c:
        c.call("install",path=str(malformed))
        space=c.call("open",environment=title)["space"]
        generate(quick,sample="probe.malformed/reference",want_error="音色")
        generate("probe.malformed/turbo",want_error="模型")
        assert snapshot()["revision"]==rev and audio()==last
    with client() as c:
        for name in ("ct.speech.models","ct.speech.samples","probe.adapt","probe.wrong","probe.malformed"):
            c.call("uninstall",plugin=name)
        space=c.call("open",environment=title)["space"]
        assert snapshot()["revision"]==rev
        report["reopenedAfterUninstall"]=audio()
        assert report["reopenedAfterUninstall"]==last
        assert audio(whole=True)==report["takes"][-1]["fullPcm"]
    (PROOF/"voice-resources.json").write_text(json.dumps(report,ensure_ascii=False,indent=2))
    print("配音模型、微调及采纳后复听通过")


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    for k in ("release","binary-dir","runtime","speech","packages","services"):
        p.add_argument("--"+k,type=lambda s:Path(s).resolve(),required=k=="packages")
    args=p.parse_args()
    with tempfile.TemporaryDirectory(dir=SCRATCH) as tmp:
        run(args,Path(tmp))
