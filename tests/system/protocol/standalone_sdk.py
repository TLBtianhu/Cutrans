"""Build an independent SDK in six locations and exercise its service example.

Run under dev_task.py. Pass the path to a frozen SDK when available.
"""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools"))
from plugins.factory import compiler_environment

TARGET = ("sunset", "duotone", "monitor")
LOCATIONS = ("A", "SDK", "tools", "copy with spaces/SDK", "平等/独立开发/新 SDK", "long-path-"+"z"*88+"/SDK")
PYTHON = [sys.executable, "-B"]


def execute(cmd, cwd, failure=None, *, env=None):
    p = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, timeout=180)
    if failure:
        if p.returncode == 0 or failure.encode() not in p.stderr:
            raise AssertionError((cmd, failure, p.returncode, p.stderr.decode(errors="replace")))
        return
    if p.returncode:
        raise RuntimeError((cmd, p.returncode, p.stderr.decode(errors="replace")))
    return p.stdout


def digest(data):
    return hashlib.sha256(data).hexdigest()


def metadata(bitcode, tmp, *, require_asm):
    zig = os.getenv("ZIG", "zig")
    if os.path.dirname(zig):
        zig = str(Path(zig).resolve())
    data = subprocess.run([zig, "-cc1", "-triple", "arm64-apple-macosx", "-Wno-override-module",
                           "-emit-llvm", "-x", "ir", "-", "-o", "-"],
                          cwd=tmp, input=bitcode, stdout=subprocess.PIPE, check=True).stdout.decode()
    markers = re.findall(r"!srcloc !(\d+)", data)
    if not markers and (require_asm or " asm sideeffect " in data):
        raise AssertionError("Lost assembly location metadata")
    return [re.search(r"^!"+i+r" = (.+)$", data, flags=re.M)[1] for i in markers]


def metal(tmp, sdk):
    # Move the actual SDK tree. A symlink would resolve to the same directory.
    author = shutil.copytree(ROOT/"examples/metal", tmp/"测试作者")
    if any(json.loads((author/k/"plugin.json").read_text())["abi"] != 49 for k in TARGET):
        raise AssertionError("Metal examples must target ABI 49")
    # The Metal examples no longer use dispatch_once. Keep the exact
    # memory-barrier probe independent of their implementation and verify
    # that -include Cutrans.h preserves its location in all six SDK paths.
    probe = author/"barrier"
    probe.mkdir()
    (probe/"plugin.json").write_text(json.dumps(dict(abi=49, name="test.barrier",
                                                    title="定位", services=["test.barrier"])))
    (probe/"plugin.m").write_text('CTV ct_service(CT *c, CTV value) {\n    __asm__ volatile("" ::: "memory");\n    return value;\n}\n')
    records, originals = {}, {}
    for directory in LOCATIONS:
        kit = shutil.copytree(sdk, tmp/directory)
        path_bytes = len(os.fsencode(kit.resolve()))
        print("Metal SDK", path_bytes, directory, flush=True)
        for name in (*TARGET, "barrier"):
            package = tmp/(name+".cti")
            deps = ["--lib", author/"sunset"] if name in ("duotone", "monitor") else []
            execute([*PYTHON, kit/"pack.py", author/name, package, *deps], tmp, env=compiler_environment())
            data = package.read_bytes()
            envelope = json.loads(data)
            bc = base64.b64decode(envelope["bitcode"], validate=True)
            if digest(envelope["manifest"].encode()+b"\0"+bc) != envelope["sha256"]:
                raise AssertionError("Broken archive")
            result = dict(directory=directory, pathBytes=path_bytes, bytes=len(data),
                          archive=digest(data), bitcode=digest(bc), srcloc=metadata(bc, tmp, require_asm=name == "barrier"))
            records.setdefault(name, []).append(result)
            if originals.setdefault(name, data) != data:
                raise AssertionError((name, records[name][0], result))
    assert len({item["pathBytes"] for item in records["sunset"]}) == len(LOCATIONS)
    return records


def service(tmp, sdk):
    kit = shutil.copytree(sdk, tmp/"SDK")
    p = tmp/"echo"
    p.mkdir()
    section = (kit/"docs/Mock.md").read_text().split("## 单独验证服务\n")[1].split("\n## ")[0]
    parts = dict(re.findall(r"```(\w+)\n([\s\S]*?)\n```", section))
    for lang in ("json","c"):
        (p/("plugin."+lang)).write_text(parts[lang]+"\n")
    doc = []
    for line in parts["sh"].splitlines():
        args = shlex.split(line)
        doc.append(json.loads(execute([*PYTHON,*args[2:]],tmp)))
    assert doc == [dict(entry="ct_service",result=dict(label="第一轨",index=0)),
                   dict(entry="ct_service",result="demo.which")], doc
    mock = [*PYTHON, kit/"mock.py", p, "--service"]
    echo = [*mock, "demo.echo", "--input"]
    payloads = [None, False, 0, 2.75, '原样', [1,"a"], {"$file":"literal-field"}]
    for value in payloads:
        got = json.loads(execute([*echo, json.dumps(value)],tmp))
        assert got["result"] == value and type(got["result"]) == type(value), got
    execute([*mock, "demo.absent"],tmp,"未声明服务")
    execute([*echo, '{"x":1,"x":2}'],tmp,"重复的 JSON 键")
    execute([*echo, "NaN"],tmp,"Out of range")
    # Verify that moving -include to the search path cannot silently select
    # an incompatible local ABI declaration.
    build = [*PYTHON, kit/"pack.py", p, tmp/"echo.cti"]
    execute(build,tmp)
    client = tmp/"client"
    client.mkdir()
    manifest = dict(name="demo.client", abi=49, title="服务使用者", requires=["demo.tools"])
    check = [*PYTHON, kit/"pack.py", client, "--lib", p, "--check"]
    def validate(**extra):
        (client/"plugin.json").write_text(json.dumps(dict(manifest, **extra)))
    validate()
    assert json.loads(execute(check,tmp))["status"] == "checked"
    validate(link=["demo.tools"])
    execute(check,tmp,"NotLinkLibrary")
    for names, problem in (([], "EmptyServices"), (["x", "x"], "DuplicateName"), (["a/b"], "InvalidName")):
        validate(services=names)
        execute(check,tmp,problem)
    collision = p/"Cutrans.h"
    collision.write_text("#error wrong SDK\n")
    execute(build,tmp,"遮挡")
    collision.unlink()
    c = p/"plugin.c"
    c.write_text('''CTV ct_service(CT *c, CTV v) {
        CTV out = c->object(c);
        c->put(c, out, "key", c->get(v, "nullValue"));
        c->put(c, out, "index", c->at(c->get(v, "array"), 0));
        c->put(c, out, "absent", c->get(v, "missing"));
        return out;
    }''')
    nested = json.loads(execute([*echo,'{"nullValue":null,"array":[null]}'],tmp))
    assert nested["result"] == {"key":None, "index":None}, nested
    c.write_text("int other(void){return 1;}\n")
    execute(build,tmp,"ct_service")
    c.write_text("CTV ct_service(CT *c,CTV v){void *bytes=0;return c->buffer(c,4,&bytes);}\n")
    execute([*echo,"{}"],tmp,"只能返回 JSON")
    return dict(documented=doc, echo=payloads, nested=nested["result"],
                rejected=["missing service", "duplicate key", "non-finite number", "shadow header", "missing symbol",
                          "buffer", "NotLinkLibrary", "EmptyServices", "DuplicateName", "InvalidName"])


def main():
    sdk = Path(sys.argv[1]).resolve() if len(sys.argv)>1 else ROOT/"sdk"
    proof = Path(os.environ["CUTRANS_PROOF_DIR"])
    for job in (service,metal):
        with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as d:
            result = job(Path(d),sdk)
            (proof/("sdk37-"+job.__name__+".json")).write_text(json.dumps(result,indent=2,ensure_ascii=False)+"\n")
            print(job.__name__, "OK", flush=True)


if __name__ == "__main__":
    main()
