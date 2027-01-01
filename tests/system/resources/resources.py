"""Public SDK and MCP. Publish resources, select, pin, swap, render and ship."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services

ROOT = Path(__file__).resolve().parents[3]
SDK = ROOT / "sdk"
sys.path.insert(0, str(SDK))
from client import Client, ToolError


SOURCE = r"""
#include "Cutrans.h"
#include <stdio.h>
static CTV sample(CT *c, CTV values) {
    const char *key = c->text(c->get(values, "basis"));
    if (!key || !*key) return c->num(c, -1);
    const char *path = c->file(c, key, c->number(c->get(values, "nested")) ? "core.txt" : "");
    if (!path) return c->fail(c,"Missing sample");
    FILE *fp = fopen(path, "rb");
    if (!fp) return c->fail(c,"Cannot open");
    const int n = fgetc(fp);
    fclose(fp);
    return c->num(c, n);
}
CTV ct_render(CT *c, CTV values) {
    CTV out = c->object(c);
    c->put(c, out, "sample", sample(c, values));
    c->put(c, out, "baked", c->get(values,"baked"));
    return out;
}
CTV ct_action(CT *c, const char *name, CTV values, CTV args) {
    CTV draft = c->clone(c,values);
    c->put(c,draft,"baked",sample(c,args));
    return draft;
}
"""


def obj(**fields):
    return dict(type="object", fields=fields)


def dump(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def exercise(exe, runtime, tmp):
    py = (sys.executable, "-B")
    if runtime.suffix == ".zip":
        with zipfile.ZipFile(runtime) as z:
            z.extractall(tmp / "compiler")
        runtime = tmp / "compiler/Runtime/libcutrans-llvm.dylib"
        runtime.chmod(0o755)
    os.environ.update(CUTRANS_RUNTIME=str(runtime), HOME=str(tmp), TMPDIR=str(tmp) + "/")
    report = dict(checks=[], rejected=[])

    def pack(name, label=None, *, files=None, src=None, release=1, **manifest):
        form = tmp / (label or name)
        form.mkdir()
        dump(form / "plugin.json", dict(abi=49, name=name, title=name, **manifest))
        if src:
            (form / "plugin.c").write_text(src)
        dest = tmp / (form.name + (".packed" if files else ".cti"))
        command = [*py, SDK / "pack.py", form, dest]
        for dep in manifest.get("requires", []):
            command += ["--lib", tmp / dep]
        if files:
            folder = form / "files"
            for key, content in files.items():
                f = folder / key
                f.parent.mkdir(exist_ok=True, parents=True)
                f.write_bytes(content)
            command += ["--files", folder, "--release", str(release)]
        subprocess.run(command, cwd=tmp, check=True, stdout=subprocess.DEVNULL)
        return dest

    contract = pack("lab.data", formats={"lab.palette": {}, "lab.unrelated": {}})
    field = dict(type="resource", format="lab.palette")
    nested = dict(type="boolean")
    consumer = pack("lab.ink", src=SOURCE, requires=["lab.data"],
                    formats={"lab.sample": {"present":"value"}}, projection="lab.sample",
                    schema=obj(basis=field, nested=nested, baked=dict(type="integer")),
                    actions={"bake":dict(title="Sample", background=True,
                        args=obj(basis=dict(field, required=True), nested=nested))})
    def palette(name, version, b):
        return pack(name, f"{name}-{version}", files={"sample.bin":b, "sample/core.txt":b"!", "sample.bin.scr":b"s"},
                    requires=["lab.data"], release=version, exports={
                       "solid":dict(format="lab.palette", title="Ink", path="sample.bin"),
                       "folder":dict(format="lab.palette", title="Ink", path="sample"),
                       "wrong":dict(format="lab.unrelated", title="Ink", path="sample.bin")})
    one, two = (palette("lab.tones", release, v) for release,v in enumerate([b"A",b"B"],1))
    other = palette("lab.spares",1,b"C")
    digest = json.loads((one / "package.json").read_text())["digest"]
    thin = tmp / "thin"
    full = tmp / "full"

    def client(profile):
        prepare_services(exe, tmp / profile, runtime=runtime)
        return Client(exe, home=tmp / profile, mode="isolated")

    def denied(reason, c, op, **args):
        try:
            c.call(op, **args)
        except ToolError as err:
            assert reason in str(err), err
            report["rejected"].append(reason)
            return
        raise AssertionError((op, reason))

    def observe(c, space):
        return c.call("observe", space=space, id=1)["value"]

    with client("a") as c:
        def install(path):
            c.call("install", path=str(path))

        install(contract)
        install(consumer)
        c.call("env.create", environment="Art")
        space = c.call("open", environment="Art")["space"]
        c.call("create", space=space, plugin="lab.ink", values={})
        def state():
            return c.call("state", space=space)

        def select(key, nested=False):
            c.call("patch", space=space, id=1, patches=[
                dict(op="replace",path="/basis",value=key),
                dict(op="replace",path="/nested",value=nested)])
        before = state()
        assert observe(c,space)["sample"] == -1
        assert set(before["packages"]) == {"lab.data","lab.ink"}
        denied("MissingAttachment", c, "install",path=str(one/"lab.tones.cti"))
        damaged = tmp / "incomplete"
        shutil.copytree(one, damaged, ignore=shutil.ignore_patterns("core.txt"))
        denied("FileNotFound", c, "install",path=str(damaged))
        assert not any(p["name"] == "lab.tones" for p in c.call("library")["packages"])
        install(one)
        install(other)
        assert before == state()
        report["checks"].append("empty + install untouched")
        for key, err in [("lab.tones/wrong","ResourceFormatMismatch"),("lab.tones/lost","MissingResource"),("lab.lost/solid","MissingPackage")]:
            denied(err, c, "patch", space=space, id=1, patches=[dict(op="replace",path="/basis",value=key)])
            assert before == state()
        select("lab.tones/solid")
        assert observe(c,space)["sample"] == 65
        assert state()["packages"]["lab.tones"] == digest
        assert "lab.spares" not in state()["packages"]
        old = state()
        def options():
            return {item["value"] for item in c.call("candidates", space=space, id=1, path="/basis")["items"]}
        all_options = options()
        assert "lab.tones/solid" in all_options
        c.call("plugin.set", plugin="lab.tones", enabled=False)
        assert options() == all_options - {"lab.tones/solid", "lab.tones/folder"}
        assert observe(c,space)["sample"] == 65 and state() == old
        c.call("plugin.set", plugin="lab.tones", enabled=True)
        assert options() == all_options and state() == old
        report["checks"].append("hidden provider keeps selection, playback and revision")
        base = c.call("read", space=space, id=1)
        c.call("write", space=space, id=1, revision=base["revision"], values=dict(base["value"],basis=""))
        assert observe(c,space)["sample"] == -1
        assert "lab.tones" not in state()["packages"]
        c.call("write", space=space, id=1, revision=base["revision"], values=dict(base["value"],baked=22))
        assert observe(c,space) == dict(sample=-1,baked=22)
        assert set(state()["packages"]) == {"lab.data","lab.ink"}
        base = c.call("read", space=space, id=1)
        c.call("write", space=space, id=1, revision=base["revision"], values=dict(base["value"],baked=32))
        c.call("write", space=space, id=1, revision=base["revision"], values=dict(base["value"],basis="lab.tones/solid"))
        assert observe(c,space) == dict(sample=65,baked=32)
        assert state()["packages"]["lab.tones"] == digest
        base = c.call("read", space=space, id=1)
        select("lab.spares/solid")
        denied("Conflict", c, "write", space=space, id=1, revision=base["revision"], values=dict(base["value"],basis="lab.tones/folder"))
        assert observe(c,space) == dict(sample=67,baked=32)
        assert set(state()["packages"]) == {"lab.data","lab.ink","lab.spares"}
        select("lab.tones/solid")
        report["checks"].append("drop resource, compose both write orders, reject concurrent replacements")
        select("lab.tones/folder",True)
        assert observe(c,space)["sample"] == 33
        c.call("undo",space=space)
        assert observe(c,space)["sample"] == 65
        select("lab.spares/solid")
        assert observe(c,space)["sample"] == 67
        assert "lab.tones" not in state()["packages"]
        c.call("undo",space=space)
        assert state()["packages"]["lab.tones"] == digest
        assert "lab.spares" not in state()["packages"]
        report["checks"].append("file, directory, swap, undo and re-pin")
        install(two)
        assert observe(c,space)["sample"] == 65
        assert state()["packages"]["lab.tones"] == digest
        new = c.call("blank")["space"]
        c.call("create",space=new,plugin="lab.ink",values=dict(basis="lab.tones/solid"))
        assert observe(c,new)["sample"] == 66
        report["checks"].append("version isolation")
        job = c.call("job.start", space=space, id=1, name="bake", args=dict(basis="lab.spares/solid"))["job"]
        for _ in range(250):
            status = c.call("job.status",space=space,job=job)
            if status["status"] not in ("running","queued"):
                break
            time.sleep(.02)
        assert status["status"] == "ready", status
        c.call("job.commit",space=space,job=job)
        assert observe(c,space) == dict(sample=65,baked=67)
        assert "lab.spares" not in state()["packages"]
        report["checks"].append("temporary action dependencies")
        c.call("env.flush",space=space)
        frozen = c.call("env.export",space=space,path=str(full),includePackages=True)
        assert frozen["packages"] == state()["packages"]
        assert set(p.name for p in (full/"Packages").iterdir()) == {"lab.tones","lab.ink","lab.data"}
        c.call("env.export",space=space,path=str(thin))
        target = c.call("blank")["space"]
        c.call("env.copy",space=target,roots=[1],**{"from":space})
        assert observe(c,target) == dict(sample=65,baked=67)
        assert c.call("state",space=target)["packages"] == frozen["packages"]
        report["checks"].append("copy into empty space")
    with client("a") as c:
        assert observe(c,c.call("open",environment="Art")["space"]) == dict(sample=65,baked=67)
    with client("b") as c:
        c.call("install",path=str(contract))
        c.call("install",path=str(consumer))
        denied("MissingPackage",c,"env.import",path=str(thin),environment="missing")
        c.call("env.import",path=str(full),environment="Restored")
        assert observe(c,c.call("open",environment="Restored")["space"]) == dict(sample=65,baked=67)
        report["checks"].append("reopen, missing and self-contained transfer")
    cmd = [*py,SDK/"mock.py",tmp/"lab.ink","--lib",tmp/"lab.data","--lib",tmp/"lab.tones-1",
           "--values",json.dumps(dict(basis="lab.tones/folder",nested=True))]
    result = json.loads(subprocess.check_output(cmd,cwd=tmp))
    assert result["result"]["sample"] == 33, result
    report["checks"].append("SDK mock folder")
    dump(Path(os.environ["CUTRANS_PROOF_DIR"]) / "resources.json", report)
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as work:
        exercise(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), Path(work))
