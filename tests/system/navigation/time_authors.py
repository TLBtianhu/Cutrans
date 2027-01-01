"""Compose independent time-mapping packages without touching the frozen runtime."""
import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import only_services, prepare_services

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools"))
from freeze import app, archive, binary, headless, release, verify, sha, save
sdk = release / "SDK"
sys.path.insert(0, str(sdk))
from client import Client
from packages.picture import W, H, unpng

authors = ROOT / "examples/time_mapping"
proof = Path(os.environ["CUTRANS_PROOF_DIR"])
label = "时间映射"


def run(work):
    report = dict(archive=sha(release / archive), packages={})
    env = dict(os.environ, CUTRANS_HOME=str(work/"home"), HOME=str(work), TMPDIR=str(work)+"/",
               CFFIXED_USER_HOME=str(work))
    env.pop("CUTRANS_RUNTIME", None)
    host = release / app / headless
    gui = release / app / binary
    prepare_services(host, work / 'home', env=env)
    client = Client(host, home=work/"home", mode="isolated")
    client.env = env
    sample = work / label
    with client as c:
        assert only_services(c)
        for name in ("media", "iris/wheel", "iris", "orbit", "reed/reed.gate",
                     "reed/reed.slitscan", "tide/field.meter", "tide/field.sampler"):
            directory = sdk / "deps/ct.media" if name == "media" else authors / name
            manifest = json.loads((directory/"plugin.json").read_bytes())
            package = work / (manifest["name"] + ".cti")
            command = [sys.executable, "-B", sdk/"pack.py", directory, package]
            for dep in manifest.get("requires", []):
                command.extend(["--lib", {"ct.media": sdk/"deps/ct.media", "field.meter": authors/"tide/field.meter"}[dep]])
            subprocess.run(command, cwd=work, check=True, stdout=subprocess.DEVNULL)
            report["packages"][manifest["name"]] = sha(package)
            c.call("install", path=str(package))
        c.call("env.create", environment=label)
        space = c.call("open", environment=label)["space"]
        def call(op, **kw):
            return c.call(op, space=space, **kw)
        def create(plugin, title, **values):
            return call("create", plugin=plugin, title=title, values=values)["id"]
        def group(title, *items):
            call("folder.set", name=title, ids=list(items))
        sky = create("orbit.iris", "天球")
        ring = create("orbit.iris", "第一道光圈", source=sky)
        star = create("orbit.iris", "三相星盘", source=ring)
        group("星盘 · 加速、定格、折返", star, ring, sky)
        wheel = create("iris.wheel", "旋转标定靶")
        strip = create("iris.slit", "横向五次曝光", source=wheel, bands=5, span=1, center=.68)
        grid = create("iris.slit", "纵向三次曝光", source=strip, axis="y", bands=3, span=.5, center=.45)
        group("摄影 · 两轴分时曝光", grid, strip, wheel)
        gate = create("reed.gate", "越线校准片")
        scan = create("reed.slitscan", "越线判读", source=gate, bands=3, step=125)
        replay = create("reed.slitscan", "三次采样", source=scan, bands=3, step=250, gate=100)
        group("判读 · 终点线", replay, scan, gate)
        meter = create("field.meter", "电导率原始记录")
        pump = create("field.sampler", "分样泵", source=meter, offset=5, ramp=1, hold=2)
        sampler = create("field.sampler", "河口取水", source=pump)
        group("河口 · 取水与换瓶", sampler, pump, meter)
        middle = create("orbit.iris", "判读片的三相光圈", source=scan)
        final = create("iris.slit", "跨作者三层取样", source=middle, axis="y", bands=3, span=.5, center=.45)
        group("跨作者 · 三种映射串联", final, middle, scan, gate)
        revision = call("state")["revision"]
        def render(item, t):
            output = call("observe", id=item, stats=True, request=dict(t=t,width=W,height=H))
            return unpng(base64.b64decode(output["image"])), output["stats"]
        samples = []
        for initial in [0, 1.375, 2.25]:
            rgba, trace = render(final, initial)
            frames = {}
            for x in range(2,W,13):
                for y in range(3,H,13):
                    point = dict(t=initial, x=x+.5, y=y+.5, width=W, height=H)
                    for parent, child in [(final,middle),(middle,scan),(scan,gate)]:
                        result = call("locate", id=parent, path="/source",request=dict(position=point))
                        assert result["source"] == child and len(result["positions"]) == 1, result
                        hit = result["positions"][0]
                        point.update({k:hit["position"][k] for k in ("t","x","y")})
                    t = point["t"]
                    if t not in frames:
                        frames[t] = render(gate,t)[0]
                    q = 4 * (int(point["x"]) + W*int(point["y"]))
                    p = 4 * (x+W*y)
                    assert rgba[p:p+4] == frames[t][q:q+4], (initial,x,y,point)
                    samples.append(t)
            assert {a["request"]["t"] for a in trace["samples"] if a["id"]==gate} >= set(frames)
        report["pixels"] = len(samples)
        report["trace"] = trace
        slots = dict(observer="cross", viewId="main")
        hops = []
        for item, choice in [(final,1),(middle,2),(scan,1)]:
            response = call("nav.enter", id=item, path="/source",request=dict(choice=choice), **slots)
            hops.append(response["position"]["t"])
        for _ in range(3):
            last = call("nav.back", **slots)
        assert last["position"] == {} and last["id"] == final
        assert call("env.flush")["savedRevision"] == revision
        call("env.export", path=str(sample), includePackages=True)
        report.update(times=hops, revision=revision, top=final)
    # Import into another profile and exercise the same sequence on NanoUI.
    env["CUTRANS_HOME"] = str(work / "receive")
    prepare_services(host, work / 'receive', env=env)
    receiver = Client(host, home=work/"receive", mode="isolated")
    receiver.env = env
    with receiver as c:
        c.call("env.import", environment=label, path=str(sample))
    shot=proof/"mixed-time.png"
    steps = ["click:查找合成","type:跨作者",f"id:composition/{final}","snap:"+str(shot)]
    for choice in (1,2,1):
        steps.extend(["id:tab/inspector","id:source/source",f"id:navigation/choice/{choice}"])
    for state in ("leaf","return"):
        if state == "return":
            steps.extend(["id:stage/back"]*3)
        raw = subprocess.check_output([gui,"--studio","--silent","--environment",label,
                                       "--nanoui-snapshot="+str(work/(state+".png")),
                                       "--nanoui-script="+";".join(steps)],env=env,cwd=work,timeout=80)
        result = json.loads(raw)
        assert not result["message"] and result["revision"]==revision, result
        assert (result["depth"], result["id"], result["time"]) == ((3,gate,hops[-1]) if state=="leaf" else (0,final,0)), result
        report[state] = result
    if "--publish" in sys.argv:
        target = release/label
        assert not target.exists()
        sample.rename(target)
    published = release / label
    if published.exists():
        installed = {f.stem: sha(f) for f in published.glob("Packages/*/*/*.cti")}
        assert report["packages"] == installed
        def contents(folder):
            target, = folder.glob("Environments/*/environment.json")
            return json.loads(target.read_bytes()) | {"id":None}
        if sample.exists():
            assert contents(sample) == contents(published)
    save(proof/"mixed-time.json", report)
    print(report["pixels"], "pixels from three independent authors. Times",hops, "revision",revision)


if __name__ == "__main__":
    verify()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as d:
        run(Path(d))
    verify()
