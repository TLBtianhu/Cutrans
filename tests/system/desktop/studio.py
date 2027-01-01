"""Drive the signed NanoUI desktop and compare every persistent edit over stdio MCP."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services
from desktop.geometry import point, surface

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools"))
from plugins.factory import FACTORY_COUNT
from freeze import release, verify, binary, app, headless, sha, save
sys.path.insert(0, str(release / "SDK"))
from client import Client
import disk


def check(tmp, proof):
    gui = release / app / binary
    cli = release / app / headless
    home = tmp / "本地配置"
    env = dict(os.environ, HOME=str(tmp), CFFIXED_USER_HOME=str(tmp), TMPDIR=str(tmp) + "/",
               CUTRANS_HOME=str(home))
    env.pop("CUTRANS_RUNTIME", None)
    steps = {}
    def view(label, script="", *opts):
        shot = proof / (label + ".png")
        cmd = [gui, "--nanoui-dark", "--silent", *opts, f"--nanoui-snapshot={shot}"]
        if script:
            cmd.append("--nanoui-script=" + script)
        v = json.loads(subprocess.check_output(cmd, cwd=tmp, env=env, timeout=60))
        assert not v["message"], v
        assert shot.stat().st_size > 1000
        steps[label] = v
        return v
    assert view("home")["packages"] == 0
    empty = view("blank", "click:＋  空白空间;")
    assert empty["zone"] == "space" and empty["space"]
    assert empty["revision"] == empty["id"] == empty["packages"] == 0
    assert not disk.packages(home)
    assert not list((home / "Environments").iterdir())
    assert view("factory", "click:插件;click:安装出厂包;live:4;")["packages"] == FACTORY_COUNT + 1
    # Only the packages loading native libraries should carry them.
    shelf = disk.packages(release)
    assert disk.packages(home) == shelf and len(shelf) == FACTORY_COUNT + 1
    assert shelf["ct.speech.asr"][0]["requires"] == ["ct.mlx"]
    assert shelf["ct.speech.samples"][0]["requires"] == ["ct.speech.assets"]
    assert shelf["ct.speech.apple"][0]["requires"] == ["ct.speech"]
    for name in ("ct.speech", "ct.speech.assets", "ct.speech.apple"):
        assert [f["path"] for f in shelf[name][0]["files"]] == [name + ".cti"]
    for name, libraries in (("ct.mlx", {"libmlx.dylib", "mlx.metallib", "libcutrans-mlx.dylib"}),
                            ("ct.speech.asr", {"libcutrans-speech.dylib"}),
                            ("ct.speech.gsv5", {"libcutrans-voice.dylib", "libonnxruntime.dylib"})):
        assert {"files/" + lib for lib in libraries} <= {f["path"] for f in shelf[name][0]["files"]}
    # Independently package both public examples. Never install anything into the default profile.
    packages = []
    for kind in ("demo.scale", "demo.dial"):
        output = tmp / (kind + ".cti")
        dependencies = ["--lib", release / "SDK/example/demo.scale"] if kind == "demo.dial" else []
        subprocess.run([sys.executable,"-B",release/"SDK/pack.py",release/"SDK/example"/kind,output,*dependencies],
                       cwd=tmp,check=True,stdout=subprocess.DEVNULL)
        packages.extend(["--install",output])
    home = tmp / "演示"
    env["CUTRANS_HOME"] = str(home)
    prepare_services(cli, home, env=env)
    first = view("create","click:新环境名称;type:Live;click:新建并打开;click:新建;id:plugin/demo.dial;", *packages)
    assert (first["zone"],first["revision"],first["id"]) == ("space",1,1)
    opts = ["--studio","--environment","Live","--id","1"]
    def read(expected,rev):
        with Client(cli,home=home,mode="isolated") as c:
            item = dict(space=c.call("open",environment="Live")["space"],id=1)
            raw=c.call("read",**item)
            obs=c.call("observe",**item)
            assert (raw["revision"],obs["revision"]) == (rev,rev)
            assert abs(raw["value"]["amount"]-expected)<1e-6 and abs(obs["value"]["reading"]-expected)<1e-6
    read(.25,1)
    target_file = tmp / "targets.json"
    def targets():
        return {row["id"]: row for row in json.loads(target_file.read_bytes())}
    assert view("edit","click:0.25;type:0.72;key:enter;",*opts)["revision"]==2
    read(.72,2)
    # Select all by dragging across the visible text area.
    assert view("cut-selection",f"click:CUT;targets:{target_file}",*opts)["revision"] == 2
    text = targets()["cut/text"]
    edit = f"click:CUT;down:{point(text, .5, .6)};move:{point(text, .001, .001)};up;"
    edit += 'type:{"amount":0.57};click:提交修改;'
    assert view("write",edit,*opts)["revision"]==3
    read(.57,3)
    assert view("stage", f"targets:{target_file}", *opts)["revision"] == 3
    image = surface(targets(), "image/stage")
    gesture = f"down:{point(image, .5, .5)};move:{point(image, .75, .5)};move:-5,-5;up;"
    assert view("gesture",gesture,*opts)["revision"]==4
    read(.75,4)
    snapshot=home/"Environments/Live"
    marker=disk.stamp(snapshot)
    for route,title in [("organize","分组与素材"),("tasks","后台任务"),("inspector","完整编辑器")]:
        assert view(route,"click:"+title+";",*opts)["route"]==route
    assert view("dual","click:新窗口;",*opts)["windows"]==2
    assert view("reopen","click:打开;")["id"]==1
    assert marker==disk.stamp(snapshot)
    read(.75,4)
    save(proof/"studio.json",dict(binary=sha(gui),steps=steps,persisted=True))
    print("Desktop verified",", ".join(steps))


if __name__=="__main__":
    verify()
    proof=Path(os.environ["CUTRANS_PROOF_DIR"])/"studio"
    proof.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as work:
        check(Path(work),proof)
