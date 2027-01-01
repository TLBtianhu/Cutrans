"""Compare GUI labels for closely spaced choices against exact MCP locations."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services

ROOT = Path(__file__).resolve().parents[3]
NAME = "test.precision"

def pack(sdk, tmp):
    src = tmp / NAME
    src.mkdir()
    rows = dict(type="array", identity=True, items=dict(type="object", fields={"pitch":dict(type="number")}))
    manifest = dict(abi=46, name=NAME, title="定位刻度",
                    formats={"test.level":dict(present="value", request=dict(type="object", fields=dict(t=dict(type="number"))), collections={"a":dict(title="甲"),"b":dict(title="乙")})},
                    publish={"a":dict(path="/a"), "b":dict(path="/b")}, projection="test.level",
                    schema=dict(type="object", fields=dict(
                        source=dict(type="ref", format="test.level", locate="custom"),
                        gain=dict(type="number", unit="dB", display=dict(decimals=2)), a=rows, b=rows)))
    (src / "plugin.json").write_text(json.dumps(manifest))
    (src / "plugin.c").write_text(r'''
#include "Cutrans.h"
CTV ct_render(CT *c,CTV v) {
    CTV out=c->object(c);
    c->put(c,out,"gain",c->get(v,"gain"));
    return out;
}
CTV ct_locate(CT *c,CTV v) {
    CTV a=c->array(c);
    const double times[]={0,.0001,.0002,.0003,.0004,-.0001,59.9999,60.0001};
    const char *keys[]={"zero","one","two","three","four","before","left","right"};
    for(unsigned i=0;i<8;i++){
        CTV point=c->object(c), p=ct_location_hit(c,point);
        c->put(c,point,"t",c->num(c,times[i]));
        c->put(c,p,"label",c->str(c,i==5?"提前观察":"同一名称"));
        c->put(c,p,"branch",c->str(c,keys[i]));
        c->put(c,p,"member",ct_location_member(c, i%2 ? "b":"a", c->str(c,"same")));
        if(i<2){
            c->put(c,point,"x",c->num(c,2+i*.0001));
            c->put(c,point,"y",c->num(c,1));
        }
        if(i==5)c->put(c,point,"until",c->num(c,0));
        c->append(c,a,p);
    }
    return a;
}
''')
    out = tmp / (NAME + ".cti")
    subprocess.run([sys.executable, "-B", sdk/"pack.py", src, out], cwd=tmp,
                   check=True, stdout=subprocess.DEVNULL)
    return out

def run(args, work):
    sdk = args.sdk.resolve()
    sys.path.insert(0, str(sdk))
    from client import Client
    env = dict(os.environ, HOME=str(work), CUTRANS_HOME=str(work/"home"),
               TMPDIR=str(work)+"/", CFFIXED_USER_HOME=str(work))
    if args.runtime:
        env["CUTRANS_RUNTIME"] = str(args.runtime.resolve())
    else:
        env.pop("CUTRANS_RUNTIME", None)
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    prepare_services(args.host.resolve(), work / 'home', env=env)
    client = Client(args.host.resolve(), home=work/"home", mode="isolated")
    client.env = env
    with client as c:
        c.call("install", path=str(pack(sdk, work)))
        c.call("env.create", environment="精度")
        space = c.call("open", environment="精度")["space"]
        row = [{"$id":"same"}]
        src = c.call("create", space=space, plugin=NAME, values=dict(a=row, b=row))["id"]
        owner = c.call("create", space=space, plugin=NAME, values=dict(source=src, gain=.0004))["id"]
        assert c.call("observe", space=space, id=owner)["value"]["gain"] == .0004
        positions = c.call("locate", space=space, id=owner, path="/source")["positions"]
        assert len(positions) == 8
        revision = c.call("env.flush", space=space)["savedRevision"]
    result = dict(positions=positions, gui=[])
    for theme,choice in [("dark",4), ("light",7)]:
        steps = (["resize:980x680"] if theme == "dark" else []) + [
            f"id:composition/{owner}", "id:tab/inspector", f"targets:{work}/fields.json",
            "id:source/source", f"targets:{work}/choices.json", f"snap:{proof}/positions-{theme}.png",
            f"id:navigation/choice/{choice}", "id:tab/stage", f"targets:{work}/stage.json"]
        data = subprocess.check_output([args.desktop.resolve(), "--studio", "--silent", "--environment","精度",
                       "--nanoui-"+theme, "--nanoui-script="+";".join(steps),
                       f"--nanoui-snapshot={proof}/position-{choice}.png"], cwd=work, env=env, timeout=90)
        state = json.loads(data)
        assert state["id"]==src and state["time"] == positions[choice]["position"]["t"] and state["revision"]==revision, state
        assert state["selectionPath"] == "/" + positions[choice]["member"]["collection"], state
        assert state["selection"] == ["same"] and not state["message"], state
        def targets(name):
            return {row["id"]:row for row in json.loads((work/(name+".json")).read_text())}
        fields = targets("fields")
        assert any(item.get("value")=="0.0004 dB" for item in fields.values()), fields
        rows = targets("choices")
        labels = [rows[f"navigation/choice/{i}"]["label"] for i in range(8)]
        assert "(2.0000, 1.00) px" in labels[0] and "(2.0001, 1.00) px" in labels[1], labels
        assert "−0.0001 秒 至 0.0000 秒" in labels[5], labels
        for i,(position,label) in enumerate(zip(positions,labels)):
            assert position["label"] in label, label
            assert (position["branch"] in label) == (i != 5), label
            assert position["member"]["collection"] + "/same" in label, label
            assert ["0.0000","0.0001","0.0002","0.0003","0.0004","−0.0001","59.9999","1:00.0001"][i] in label,label
        value = targets("stage")["transport/ruler"]["value"]
        assert value == f'{state["time"]:.4f} s', value
        result["gui"].append(dict(theme=theme, choice=choice, labels=labels, ruler=value, state=state))
    (proof / "precision.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
    print("precision OK", [row["ruler"] for row in result["gui"]])

if __name__=="__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", type=Path, required=True)
    parser.add_argument("--desktop", type=Path, required=True)
    parser.add_argument("--sdk", type=Path, default=ROOT/"sdk")
    parser.add_argument("--runtime", type=Path)
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as p:
        run(parser.parse_args(), Path(p))
