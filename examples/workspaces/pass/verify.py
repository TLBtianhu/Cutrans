"""Run from the Cutrans project root, under dev_task.py run pass89."""
import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

source = Path(__file__).resolve().parent
release = Path("out/releases/Cutrans 0.49 · 构建 116").resolve()
sdk = release / "SDK"
desktop = release / "Cutrans 0.49.app/Contents/MacOS/cutrans"
host = desktop.with_name("cutrans-headless")
proof = Path(os.environ["CUTRANS_PROOF_DIR"])
sandbox = tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"])
work = Path(sandbox.name)
home = work / "profile"
os.environ.update(HOME=str(work), TMPDIR=str(work), CUTRANS_HOME=str(home), CUTRANS_PROVIDERS="{}")
sys.path.insert(0, str(sdk))
from client import Client, install_services


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


report = dict(ok=False, scenarios=[7], desktop=digest(desktop), host=digest(host),
              sdk=digest(release / "Cutrans-SDK-0.49.zip"))
print(work, flush=True)
services = ["gui", "schema", "canvas", "mcp"]
packages = ["pass.sky", "pass.ridge", "pass.schema", "pass.canvas", "pass.gui", "pass.mcp"]
for package in packages:
    cmd = [sys.executable, "-B", sdk / "pack.py", source / package, work / (package + ".cti")]
    if package == "pass.ridge":
        cmd += ["--lib", source / "pass.sky"]
    subprocess.run(cmd, check=True)
install_services(host, home, release / "Plugins", services=["gui","mcp"])
environment = "山口日落"
with Client(host, home=home, mode="isolated") as c:
    for package in packages:
        assert c.call("install", path=str(work / (package + ".cti")))["name"] == package
    c.call("env.create", environment=environment)
    s = c.call("open", environment=environment)["space"]
    sky = c.call("create", space=s, plugin="pass.sky", title="落日")["id"]
    peak = c.call("create", space=s, plugin="pass.ridge", title="山口", values=dict(sky=sky))["id"]
    assert c.call("env.flush", space=s)["savedRevision"] == 2

official = dict(gui="ct.gui", mcp="ct.mcp", schema="ct.ui.schema", canvas="ct.ui.canvas")
request = dict(t=2, width=320, height=180)
report.update(measurements={}, windows={}, request=request, sky=sky, peak=peak)


def choose(*custom):
    names = {k: ("pass." + k if k in custom else official[k]) for k in services}
    os.environ["CUTRANS_PROVIDERS"] = json.dumps(names)
    return names


def check(name, selected):
    with Client(host, home=home, mode="isolated") as c:
        active = {p["service"]:p["name"] for p in c.call("service.list")["providers"] if p["selected"]}
        assert active == selected, active
        assert c.request("ping") == {}
        assert "observe" in [t["name"] for t in c.tools()]
        if active["mcp"] == "pass.mcp":
            assert c.server["serverInfo"]["name"] == "pass.mcp"
        space = c.call("open", environment=environment)["space"]
        def frame(comp, t=2):
            result = c.call("observe", space=space, id=comp, request=dict(request, t=t),
                            stats=True, delivery=dict(encoding="rgba"))
            data = base64.b64decode(result["rgba"],validate=True)
            assert len(data)==320*180*4 and set(data[3::4])=={255}
            ids = [row["id"] for row in result["stats"]["samples"]]
            assert ids == ([sky,peak] if comp==peak else [sky]), ids
            return hashlib.sha256(data).hexdigest()
        sky_digest, peak_digest = frame(sky), frame(peak)
        assert peak_digest != sky_digest and frame(peak,0) != peak_digest
        folder = work / ("export-"+name)
        receipt = c.call("env.export", space=space, path=str(folder), includePackages=True)
        data = json.loads((folder / "Environments" / environment / "environment.json").read_bytes())
        assert set(data["plugins"]) == {"pass.sky","pass.ridge"}
        assert c.call("read", space=space, id=peak)["value"]["sky"] == sky
        status = c.call("env.status",space=space)
        assert status["savedRevision"] == status["revision"] == receipt["revision"]
        result = dict(revision=status["revision"], sky=sky_digest, peak=peak_digest,
                      plugins=data["plugins"], packages=receipt["packages"],
                      files={str(p.relative_to(folder)):digest(p) for p in folder.rglob("*") if p.is_file()})
        report["measurements"][name]=dict(active=active,server=c.server["serverInfo"],**result)
        print(name, result["revision"], peak_digest, flush=True)
        return result


def window(name, custom, action="", dark=False, size="1190x700"):
    targets = work / (name+".json")
    snap = proof / (name+".png")
    script = f"resize:{size};id:composition/{peak};"
    script += ("id:pass/project;id:pass/adjust;" if custom else "id:tab/inspector;")
    if not custom:
        script += "id:tab/stage;"
    script += "id:transport/seek;type:2;key:enter;" + action + "live:0.20;targets:" + str(targets)
    cmd = [desktop,"--studio","--silent","--environment",environment,
           "--nanoui-snapshot="+str(snap), "--nanoui-script="+script]
    if dark:
        cmd.append("--nanoui-dark")
    proc = subprocess.run(cmd, capture_output=True,text=True,timeout=30)
    assert proc.returncode==0, (proc.stdout,proc.stderr[-1500:])
    result = json.loads(proc.stdout)
    controls = {entry["id"]:entry for entry in json.loads(targets.read_text())}
    screen = controls["image/stage"]["visiblePixels"]
    print(name, screen, result["time"],flush=True)
    assert result["time"] == 2 and screen["w"]>120 and screen["h"]>80
    calls = {k:v["calls"] for k,v in result["services"].items()}
    assert all(calls[k]>0 for k in ("gui","schema","canvas"))
    assert result["id"]==peak and not result.get("layoutIssue"), result
    report["windows"][name]=dict(revision=result["revision"],screen=digest(snap),visible=screen,t=result["time"],calls=calls,route=result["route"])
    return result["revision"]


baseline = None
for name, custom in [("official",[]), *[(k,[k]) for k in services], ("all",services)]:
    selected = choose(*custom)
    assert window(name, "gui" in custom, dark=name=="all")==2
    observation = check(name, selected)
    if baseline is None:
        baseline=observation
    assert baseline == observation, observation

assert window("snow",True,"id:field/snow;",dark=True,size="830x680")==3
after_gui = check("guiChanged",selected)
assert after_gui["sky"] == baseline["sky"] and after_gui["peak"] != baseline["peak"]
with Client(host, home=home, mode="isolated") as c:
    assert c.server["serverInfo"]["name"] == "pass.mcp"
    s = c.call("open",environment=environment)["space"]
    ridge = c.call("read",space=s,id=peak)
    assert ridge["value"]["snow"] is True
    sun = c.call("read",space=s,id=sky)
    c.call("write",space=s,id=sky,revision=sun["revision"],values=dict(sun["value"],sun=.38))
    assert c.call("env.flush",space=s)["savedRevision"]==4
after_mcp = check("mcpChanged",selected)
assert after_mcp["sky"] != after_gui["sky"] and after_mcp["peak"] != after_gui["peak"]
selected = choose()
with Client(host, home=home, mode="isolated") as c:
    for package in ("pass.gui","pass.canvas","pass.schema","pass.mcp"):
        c.call("uninstall", plugin=package)
    assert all(p["name"] in official.values() for p in c.call("service.list")["providers"])
assert window("reopen",False)==4
assert check("reopen",selected)==after_mcp
report["ok"]=True
(proof / "report.json").write_text(json.dumps(report, ensure_ascii=False,indent=2)+"\n")
sandbox.cleanup()
