"""Exercise a tabless GUI via NanoUI, with a second writer on the same view.

Run under dev_task.py run with the --desktop, --host, --runtime, --sdk and
--services paths of the installation being tested, as for tests/system/desktop/handover.py.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from desktop.handover import NAME, prepare


GUI = r"""
#include "Workspace.h"
static CTV button(CT *c, CTV page, const char *key, const char *title) {
    CTV b=ct_add(c,page,ct_ui(c,"button"));
    ct_ui_text(c,b,"key",key);
    ct_ui_text(c,b,"text",title);
    ct_ui_number(c,b,"width",200);
    return b;
}
static CTV command(CT *c, CTV page, const char *op, const char *title) {
    CTV b=button(c,page,op,title), cmd=c->object(c), args=c->object(c);
    ct_ui_text(c,cmd,"op",op);
    ct_ui_text(c,args,"revision","$revision");
    c->put(c,cmd,"args",args);
    c->put(c,b,"command",cmd);
    return args;
}
CTV ct_service(CT *c, CTV input) {
    const char *route=c->text(c->get(input,"route"));
    const char *event=c->text(c->get(input,"event"));
    CTV out=c->object(c), page=ct_ui(c,"column");
    c->put(c,out,"root",page);
    c->put(c,out,"chrome",c->boolean(c,0));
    ct_ui_number(c,page,"padding",20);
    ct_ui_number(c,page,"gap",12);
    // Only an event supplies an explicit output route. A resize after the
    // event must preserve the route without delivering the event twice.
    if (*event) {
        if (!*route && !strcmp(event,"reveal")) route="opened";
        else if (!strcmp(route,"opened") && !strcmp(event,"reset")) route="";
        else return c->fail(c,"unexpected event");
        ct_ui_text(c,out,"route",route);
    }
    if (!strcmp(route,"opened")) {
        ct_ui_text(c,button(c,page,"close","关闭详情"),"event","reset");
    } else if (!strcmp(route,"detail")) {
        ct_add(c,page,ct_link(c,"back","返回",""));
    } else if (!strcmp(route,"edit")) {
        ct_ui_text(c,out,"openRoute","full");
        CTV prop=ct_add(c,page,ct_ui(c,"properties")), canvas=ct_ui(c,"canvas");
        ct_ui_text(c,canvas,"editor","demo.dial/main");
        ct_ui_number(c,canvas,"height",160);
        c->put(c,prop,"layout",canvas);
    } else if (!strcmp(route,"full")) {
        ct_add(c,page,ct_ui(c,"monitor"));
    } else if (!*route) {
        CTV args=command(c,page,"patch","修改当前合成");
        ct_ui_text(c,args,"id","$active");
        CTV patches=c->array(c), change=c->object(c);
        ct_ui_text(c,change,"op","replace");
        ct_ui_text(c,change,"path","/amount");
        ct_ui_number(c,change,"value",0.625);
        c->append(c,patches,change);
        c->put(c,args,"patches",patches);
        ct_ui_number(c,command(c,page,"delete","移除第三份合成"),"id",DELETE_ID);
        ct_add(c,page,ct_link(c,"detail","详情","detail"));
        ct_ui_text(c,button(c,page,"event","显示详情"),"event","reveal");
        ct_add(c,page,ct_link(c,"edit",c->number(c->get(input,"id"))==FIRST_ID?
            "编辑第一份合成":"编辑第二份合成","edit"));
    } else return c->fail(c,"unexpected route");
    return out;
}
"""


def exercise(paths, work, proof):
    sys.path.insert(0, str(paths.sdk))
    from client import Client, install_services

    home = work / "profile"
    env = dict(os.environ, HOME=str(work), CFFIXED_USER_HOME=str(work), TMPDIR=str(work) + "/",
               CUTRANS_HOME=str(home), CUTRANS_RUNTIME=str(paths.runtime), CUTRANS_PROVIDERS="{}")
    install_services(paths.host, home, paths.services, services=["mcp", "canvas"], env=env)

    def connect(mode):
        client = Client(paths.host, home=home, mode=mode)
        client.env.update(env)
        return client

    (a, b), _ = prepare(paths.sdk, connect, work, env)
    with connect("isolated") as client:
        space = client.call("open", environment=NAME)["space"]
        third = client.call("create", space=space, plugin="demo.dial")["id"]
        revision = client.call("state", space=space)["revision"]
        client.call("env.flush", space=space)
        folder = work / "test.routes"
        folder.mkdir()
        manifest = dict(abi=49, name=folder.name, title="无标签操作", services=["gui"], uses=["canvas"])
        (folder / "plugin.json").write_text(json.dumps(manifest, ensure_ascii=False))
        (folder / "plugin.c").write_text(GUI.replace("DELETE_ID", str(third)).replace("FIRST_ID", str(a)))
        package = work / "routes.cti"
        subprocess.run([sys.executable, "-B", paths.sdk / "pack.py", folder, package],
                       cwd=work, env=env, check=True, stdout=subprocess.DEVNULL)
        client.call("install", path=str(package))
    env["CUTRANS_PROVIDERS"] = json.dumps({"gui": folder.name})

    def command(script, snapshot):
        return [paths.desktop, "--studio", "--silent", "--environment", NAME, "--id", str(a),
                "--nanoui-script=" + ";".join(script), "--nanoui-snapshot=" + str(proof / snapshot)]

    def targets(name):
        return {row["id"]: row for row in json.loads((work / name).read_bytes())}

    def amounts(client, space):
        return [client.call("read", space=space, id=i, path="/amount")["value"] for i in (a, b)]

    probe = ["resize:840x600", "id:detail", "resize:1024x720", f"targets:{work}/detail",
             "id:back", "id:event", "resize:840x600", f"targets:{work}/opened",
             "id:close", f"targets:{work}/empty"]
    first = json.loads(subprocess.check_output(command(probe, "empty.png"), cwd=work, env=env, timeout=30))
    assert first["revision"] == revision and first["route"] == "" and first["id"] == a, first
    assert targets("detail")["back"]["available"] and targets("opened")["close"]["available"]
    assert set(targets("empty")) == {"patch", "delete", "detail", "event", "edit"}, targets("empty")
    button = targets("empty")["patch"]
    assert button["available"]
    p, scale = button["pixels"], button["deviceScale"]
    point = f'{(p["x"] + p["w"] / 2) / scale},{(p["y"] + p["h"] / 2) / scale}'
    report = dict(desktop_sha256=hashlib.sha256(paths.desktop.read_bytes()).hexdigest(),
                  routes=["", "detail", "", "opened", ""], initialRevision=revision,
                  ids=[a, b, third], button=button["rect"])
    print("双向路由、事件与空路由通过", report, flush=True)

    # The plugin defines its own route to the full-size editor. There is no
    # tab or other manual fallback for opening the monitor.
    promote = ["id:edit", "live:0.3", "id:canvas/demo.dial/main", "live:0.4", f"targets:{work}/full"]
    full = json.loads(subprocess.check_output(command(promote, "full.png"), cwd=work, env=env, timeout=30))
    assert full["revision"] == revision and full["route"] == "full" and full["view"] == "demo.dial/main", full
    assert "image/stage" in targets("full")
    report["promoted"] = dict(route=full["route"], editor=full["view"])

    # Even an unchanged target must not inherit an old press when the GUI
    # is rebuilt. The patch button stays in the same place at both sizes.
    resize = ["resize:840x600", f"down:{point}", "resize:1024x720", f"targets:{work}/resized", "up", "live:0.4"]
    rebuilt = json.loads(subprocess.check_output(command(resize, "resized.png"), cwd=work, env=env, timeout=30))
    assert targets("resized")["patch"]["rect"] == button["rect"]
    assert rebuilt["revision"] == revision and rebuilt["id"] == a, rebuilt
    report["revisionAfterResize"] = rebuilt["revision"]

    # Use the same physical button for a target switch, a concurrent change
    # to the same field, and an uncontested positive control.
    script = ["resize:840x600", "live:0.2", f"down:{point}", f"targets:{work}/pressed",
              "live:1.7", f"targets:{work}/switchDeadline", "up", "live:0.4",
              f"down:{point}", f"targets:{work}/pressedAgain", "live:1.5",
              f"targets:{work}/editDeadline", "up", "live:0.45", f"snap:{proof}/conflict.png",
              f"targets:{work}/conflict",
              "live:1.0", f"down:{point}", f"targets:{work}/control", "live:0.35",
              f"targets:{work}/controlEnd", "up", "live:0.55", "id:delete", "live:0.6"]
    app = subprocess.Popen(command(script, "end.png"), cwd=work, env=env, stdout=subprocess.PIPE)

    def wait(name):
        end = time.monotonic() + 20
        while not (work / name).exists():
            assert app.poll() is None and time.monotonic() < end, (name, app.returncode)
            time.sleep(.01)

    try:
        wait("pressed")
        with connect("attach") as client:
            space = client.call("open", environment=NAME)["space"]
            view, = client.call("view.list", space=space)["views"]
            key = dict(space=space, observer=view["observer"], viewId=view["viewId"])
            before = client.call("view.attach", **key)
            assert before["id"] == a and before["connections"] == 2, before
            moved = client.call("view.update", **key, id=b, generation=before["generation"])
            assert moved["id"] == b and not (work / "switchDeadline").exists(), moved

            wait("pressedAgain")
            report["duringPress"] = [targets(name)["edit"]["label"] for name in ("pressed", "switchDeadline")]
            assert report["duringPress"] == ["编辑第一份合成", "编辑第二份合成"], report
            report["afterSwitch"] = amounts(client, space)
            assert report["afterSwitch"] == [.25, .75], report
            assert client.call("state", space=space)["revision"] == revision
            peer = client.call("patch", space=space, id=b, revision=revision,
                               patches=[dict(op="replace", path="/amount", value=.875)])
            assert peer["revision"] == revision + 1 and not (work / "editDeadline").exists(), peer
            wait("conflict")
            report["afterConflict"] = amounts(client, space)
            assert report["afterConflict"] == [.25, .875], report
            assert client.call("state", space=space)["revision"] == revision + 1
        output, _ = app.communicate(timeout=12)
        assert not app.returncode, app.returncode
        result = json.loads(output)
        assert result["id"] == b and result["revision"] == revision + 3 and not result["message"], result
        for name in ("pressed", "switchDeadline", "pressedAgain", "editDeadline", "control", "controlEnd"):
            assert targets(name)["patch"]["rect"] == button["rect"], name
        report.update(activeAfterDelete=result["id"], finalRevision=result["revision"],
                      finalMessage=result["message"])
    finally:
        if app.poll() is None:
            app.kill()
            app.wait()

    with connect("isolated") as client:
        space = client.call("open", environment=NAME)["space"]
        state = client.call("state", space=space)
        assert set(state["comps"]) == {str(a), str(b)} and state["revision"] == revision + 3
        report["reopened"] = amounts(client, space)
        assert report["reopened"] == [.25, .625], report
    (proof / "routes38.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print("按下后换源、同字段冲突、正常提交、删除其他合成与重开通过", proof)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for arg in ("host", "desktop", "runtime", "services"):
        parser.add_argument("--" + arg, type=lambda p: Path(p).resolve(), required=True)
    parser.add_argument("--sdk", type=lambda p: Path(p).resolve(),
                        default=Path(__file__).resolve().parents[3] / "sdk")
    proof_dir = Path(os.environ["CUTRANS_PROOF_DIR"]) / "routes38"
    proof_dir.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as tmp:
        exercise(parser.parse_args(), Path(tmp), proof_dir)
