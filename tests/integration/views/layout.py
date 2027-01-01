"""Measure actual NanoUI mounts with a public SDK probe. Run under dev_task.py.

    python3 -B tests/integration/views/layout.py --release 'out/releases/Cutrans 0.49 · 构建 116'

The probe records service inputs, not latency. Compare with the original 89
experiment in tests/system/desktop/layout_cost.py. Neither test modifies an installation.
"""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tests/system"))
from desktop.handover import NAME, prepare

# NanoUI starts in the light theme before applying --nanoui-dark. Keep the
# sampled theme in the key, including during startup. Reject leaked values.
FORM = r"""
#include "Workspace.h"
#include <stdio.h>
#include <stdlib.h>
CTV ct_service(CT *c, CTV input) {
    if(c->get(input,"values") || c->get(input,"revision"))
        return c->fail(c,"unexpected composition data");
    const double w=c->number(c->get(input,"width"));
    const double h=c->number(c->get(input,"height"));
    FILE *f=fopen(getenv("CT_SIZE_LOG"),"a");
    if(!f) return c->fail(c,"cannot record input");
    fprintf(f,"%s.%s %.5f %.5f\n",c->text(c->get(input,"plugin")),
            c->number(c->get(input,"dark"))?"dark":"light",w,h);
    fclose(f);
    if(!(w>0 && h>0)) return c->fail(c,"invalid panel size");
    CTV p=c->object(c);
    CTV layout=c->get(input,"ui");
    if(!strcmp(getenv("CT_LAYOUT"),"responsive")){
        layout=ct_ui(c,w<500?"field":"list");
        ct_ui_text(c,layout,"path",w<500?"/amount":"/rows");
    }
    c->put(c,p,"layout",layout);
    return p;
}
"""

PROBE = r"""
#include "Workspace.h"
#include <stdlib.h>
static CTV leaf(CT *c, CTV parent, const char *kind, double w, double h) {
    CTV n=ct_add(c,parent,ct_ui(c,kind));
    if(w>0) ct_ui_number(c,n,"width",w);
    if(h>0) ct_ui_number(c,n,"height",h);
    return n;
}
CTV ct_service(CT *c, CTV input) {
    const char *test=getenv("CT_LAYOUT");
    CTV root=ct_ui(c,"column");
    if (!strcmp(test,"only-monitor")) {
        leaf(c,root,"monitor",0,0);
    } else if (!strcmp(test,"only-transport")) {
        leaf(c,root,"transport",0,0);
        leaf(c,root,"ruler",0,0);
    } else if (!strcmp(test,"split")) {
        leaf(c,root,"transport",0,0);
        leaf(c,root,"monitor",0,0);
        leaf(c,root,"ruler",0,0);
    } else if (!strcmp(test,"hidden")) {
        leaf(c,root,"spacer",0,2000);
        leaf(c,root,"properties",0,0);
    } else if (!strncmp(test,"clip",4)) {
        CTV parent=leaf(c,root,"column",242,210);
        leaf(c,parent,"properties",340,280);
    } else {
        CTV box=leaf(c,root,"properties",340,210);
        CTV body=ct_ui(c,"column");
        for(int i=0; i<4; i++) {
            CTV group=leaf(c,body,"group",0,0);
            ct_ui_text(c,group,"title","很长的标题，用来检查面板缩窄后文字是否仍然留在当前一栏中");
            CTV field=leaf(c,group,"field",0,0);
            ct_ui_text(c,field,"path",!strcmp(test,"error")?"/unknown":"/amount");
        }
        CTV action=leaf(c,body,"action",0,0);
        ct_ui_text(c,action,"name","set");
        c->put(c,box,"layout",body);
    }
    CTV out=ct_root(c,root,"main");
    c->put(c,out,"chrome",c->boolean(c,0));
    return out;
}
"""


def run(paths, work, proof):
    sys.path.insert(0, str(paths.sdk))
    from client import Client, install_services

    user = work / "profile"
    env = dict(os.environ, HOME=str(work), TMPDIR=f"{work}/", CUTRANS_HOME=str(user),
               CFFIXED_USER_HOME=str(work), CUTRANS_PROVIDERS="{}")
    if paths.runtime:
        env["CUTRANS_RUNTIME"] = str(paths.runtime)
    install_services(paths.host, user, paths.services, services=["gui", "mcp"], env=env)

    def connect(mode):
        client = Client(paths.host, home=user, mode=mode)
        client.env.update(env)
        return client

    (target, _), rev = prepare(paths.sdk, connect, work, env)
    with connect("isolated") as client:
        for service, source in (("schema", FORM), ("gui", PROBE)):
            package = work / ("size." + service)
            package.mkdir()
            (package / "plugin.c").write_text(source)
            manifest = dict(name=package.name, title="尺寸跟踪", abi=49, services=[service])
            if service == "gui":
                manifest["uses"] = ["schema", "canvas"]
            (package / "plugin.json").write_text(json.dumps(manifest))
            archive = work / (package.name + ".cti")
            subprocess.run([sys.executable, "-B", paths.sdk / "pack.py", package, archive],
                           check=True, cwd=work, env=env, stdout=subprocess.DEVNULL)
            client.call("install", path=str(archive))

    report = dict(desktop=hashlib.sha256(paths.desktop.read_bytes()).hexdigest(),
                  gui=hashlib.sha256((paths.services / "ct.gui.cti").read_bytes()).hexdigest(),
                  schema=hashlib.sha256(FORM.encode()).hexdigest(), cases={})

    def trial(name, script, custom=False, screenshot=False, dark=False, commits=0):
        log = work / (name + "-sizes")
        targets = work / (name + "-targets")
        env["CT_SIZE_LOG"] = str(log)
        providers = {"schema": "size.schema"}
        if custom:
            providers["gui"] = "size.gui"
        env["CUTRANS_PROVIDERS"] = json.dumps(providers)
        env["CT_LAYOUT"] = name
        output = proof / (name + ".png") if screenshot else work / "status.png"
        cmd = [paths.desktop, "--studio", "--environment", NAME, "--id", str(target), "--silent",
               "--nanoui-script=" + script + f";targets:{targets}", "--nanoui-snapshot=" + str(output)]
        if dark:
            cmd.append("--nanoui-dark")
        out = json.loads(subprocess.check_output(cmd, cwd=work, env=env, timeout=35))
        rows = {row["id"]: row for row in json.loads(targets.read_bytes())}
        events = log.read_text().splitlines() if log.exists() else []
        assert out["revision"] == rev + commits and (name == "error") == bool(out["layoutIssue"]), out
        assert len(events) == out["services"]["schema"]["calls"], (events, out)
        assert all(min(map(float, line.split()[1:])) > 0 for line in events), events
        keys = ("transport/play", "transport/ruler", "image/stage", "inspector/editor",
                "composition/delete", "action/set", "cancel/set", "submit/set", "field/amount")
        geometry = {k: {field: rows[k][field] for field in ("rect", "available")}
                    for k in keys if k in rows}
        report["cases"][name] = dict(targets=geometry, time=out["time"], inputCounts=dict(Counter(events)), events=events, revision=out["revision"],
                                     properties=out["properties"], issue=out["layoutIssue"])
        print(name, len(events), out["properties"], flush=True)
        return out, events, rows

    for count in (0, 6):
        sequence = "live:0.4;" + "id:tab/inspector;live:0.08;id:tab/stage;live:0.08;" * count + "live:0.4"
        out, events, rows = trial(str(count), sequence)
        assert out["route"] == "stage" and len(events) == len(set(events)) == (2 if count else 1), events
        assert events[0] == "demo.dial.light 352.00000 610.00000", events
        if count:
            assert events[1] == "demo.dial.light 1022.00000 610.00000", events
        assert not out["properties"]["overflowX"] and not out["properties"]["overflowY"]
        assert rows["transport/play"]["available"] and rows["field/amount"]["available"]

    wide = work / "wide"
    out, events, rows = trial("responsive", f"id:tab/inspector;targets:{wide};id:tab/stage")
    other = {row["id"] for row in json.loads(wide.read_bytes())}
    assert len(events) == 2 and "row/rows/@first" in other and "field/amount" not in other
    assert "row/rows/@first" not in rows and "field/amount" in rows

    for width in (787, 680):
        out, events, rows = trial(str(width), f"resize:{width}x589;live:0.25;id:transport/reset;live:0.1",
                                  screenshot=True, dark=width == 680)
        assert all(rows[key]["available"] for key in (
            "studio/home", "studio/workspace", "studio/plugins", "studio/newWindow", "studio/views",
            "transport/play", "transport/reset", "transport/seek", "field/amount", "tab/inspector", "tab/tasks"))
        for key in ("composition/delete", "composition/duplicate", "composition/rename", "inspector/editor"):
            row = rows[key]
            assert row["available"] and row["pixels"] == row["visiblePixels"] and not row["occludedPixels"], row
        assert len(events) == len(set(events)) and len(events) <= 2 + int(width == 680), events
        assert events[-1].startswith("demo.dial.dark" if width == 680 else "demo.dial.light")
        assert (out["properties"]["panelWidth"], out["properties"]["panelHeight"]) == tuple(map(float, events[-1].split()[1:]))
    for name in ("only-monitor", "only-transport", "split"):
        control = name != "only-monitor"
        script = "live:0.2"
        if control:
            script += ";id:transport/play;live:0.19;id:transport/pause;id:transport/seek;type:2.75;key:enter;live:0.2"
        out, events, rows = trial(name, script, True, name == "split")
        assert not events and out["properties"] is None
        assert ("transport/play" in rows) == control
        assert ("transport/ruler" in rows) == control
        assert ("image/stage" in rows) == (name != "only-transport")
        if control:
            assert out["time"] == 2.75
        if name == "split":
            assert rows["transport/play"]["rect"]["y"] < rows["image/stage"]["rect"]["y"] < rows["transport/ruler"]["rect"]["y"]

    out, events, _ = trial("hidden", "live:0.15", True)
    assert not events and out["properties"]["visibleHeight"] == 0
    out, events, _ = trial("clip", "live:0.2", True, True)
    bounds = out["properties"]
    assert (bounds["visibleWidth"], bounds["visibleHeight"]) == (242, 210)
    assert (bounds["overflowX"], bounds["overflowY"]) == (98, 70)
    assert events == ["demo.dial.light 218.00000 122.00000"], events
    bottom = "live:0.2;move:100,70;scroll:-800;live:0.2"
    out, events, rows = trial("clip-bottom", bottom, True, True)
    assert events == ["demo.dial.light 218.00000 122.00000"] and rows["action/set"]["available"]
    assert out["properties"]["scrollY"] == out["properties"]["scrollMaxY"] > 0
    out, events, rows = trial("clip-args", bottom + ";id:action/set;live:0.2;move:100,70;scroll:-800;live:0.2", True, True)
    assert rows["submit/set"]["available"] and rows["cancel/set"]["available"]
    out, events, rows = trial("scroll", "live:0.15;move:100,90;scroll:-800;live:0.25", True, True)
    bounds = out["properties"]
    assert not events and bounds["scrollMaxY"] > 0 and bounds["scrollY"] == bounds["scrollMaxY"]
    assert rows["action/set"]["available"], rows
    out, _, _ = trial("error", "live:0.2", True, True)
    assert all(s in out["layoutIssue"] for s in ("size.gui", "demo.dial", "ui.children[0]")), out
    # A warm descriptor cache never substitutes for re-binding values.
    changed = work / "changed"
    script = ("id:tab/inspector;id:field/amount;type:0.75;key:enter;live:0.3;"
              f"id:tab/stage;targets:{changed};id:studio/undo;live:0.2;id:tab/inspector;id:tab/stage")
    out, events, rows = trial("rebind", script, commits=2)
    assert len(events) == 2
    first = next(row for row in json.loads(changed.read_bytes()) if row["id"] == "field/amount")
    result = report["cases"]["rebind"]
    result["changed"], result["undone"] = first["value"], rows["field/amount"]["value"]
    assert (float(result["changed"]), float(result["undone"])) == (.75, .25), result
    with connect("isolated") as client:
        space = client.call("open", environment=NAME)["space"]
        assert client.call("state", space=space)["revision"] == rev + 2
        assert client.call("read", space=space, id=target, path="/amount")["value"] == 0.25
    (proof / "layout.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path)
    for name in ("host", "desktop", "runtime", "sdk", "services"):
        parser.add_argument("--" + name, type=lambda path: Path(path).resolve())
    paths = parser.parse_args()
    if paths.release:
        release = paths.release.resolve()
        subprocess.run(["codesign", "--verify", "--strict", "--deep", release / "Cutrans 0.49.app"], check=True)
        binary = release / "Cutrans 0.49.app/Contents/MacOS"
        paths.desktop, paths.host = binary / "cutrans", binary / "cutrans-headless"
        paths.sdk, paths.services = release / "SDK", release / "Plugins"
    assert paths.desktop and paths.host and paths.sdk and paths.services
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    if paths.release:
        proof = proof / "signed"
        proof.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as root:
        run(paths, Path(root), proof)


if __name__ == "__main__":
    main()
