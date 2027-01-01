"""Exercise field.scope using a release SDK, an app bundle and isolated homes."""
import base64
import copy
import filecmp
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

SOURCE = Path(__file__).resolve().parent
SDK = Path(sys.argv[1]).resolve()
BIN = Path(sys.argv[2]).resolve() / "Contents" / "MacOS"
PROOF = Path(os.environ["CUTRANS_PROOF_DIR"])
os.environ["CUTRANS_RUNTIME"] = str(SDK.parent / "Runtime" / "libcutrans-llvm.dylib")
sys.path.insert(0, str(SDK))
from client import install_services, Client, ToolError

MANIFEST = json.loads((SOURCE / "plugin.json").read_text())
SIZE = 128 * 1024 * 1024 + 17
ENV = "测量台"


def sdk(script, *args, fail=False):
    p = subprocess.run([sys.executable, "-B", SDK / script, *args],
                       text=True, capture_output=True, cwd=SDK, timeout=120)
    assert (p.returncode != 0) == fail, p.stderr or p.stdout
    return p.stderr if fail else p.stdout


def isolated(home):
    if not home.exists():
        install_services(BIN / "cutrans-headless", home, SDK.parent / "Plugins", services="mcp")
    return Client(BIN / "cutrans-headless", home=home, mode="isolated")


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def reject(c, op, **args):
    try:
        c.call(op, **args)
    except ToolError as exc:
        return exc.payload
    raise AssertionError(f"{op} accepted invalid input")


def declaration_tests(w, package):
    # Repackage our own bitcode with each erroneous declaration as specified
    # in Spec.md. Checking the digest alone would miss installer diagnostics.
    bundle = json.loads(package.read_bytes())
    src = w / "invalid"
    src.mkdir()
    (src / "plugin.c").write_bytes((SOURCE / "plugin.c").read_bytes())
    report = {}
    with isolated(w / "invalid-home") as c:
        for error, mutate in (
            ("UiControlNeedsBounds", lambda m: m["schema"]["fields"]["percent"].pop("max")),
            ("UiControlTypeMismatch", lambda m: m["ui"]["children"][0].update(control="menu")),
            ("UnknownUiField", lambda m: m["ui"]["children"][0].update(path="/absent")),
            ("UnknownUiProperty", lambda m: m["ui"]["children"][0].update(conrol="auto")),
            ("InvalidReferenceId", lambda m: m["schema"]["fields"]["source"].update(default=-1)),
            ("UnknownSchemaProperty", lambda m: m["schema"]["fields"]["source"].update(requird=True)),
            ("AboveMaximum", lambda m: m["ui"]["children"][1]["children"][2].update(args={"percent":101})),
            ("RequiredReference", lambda m: m["actions"]["seek"]["args"]["fields"].update(
                file={"type": "asset", "required": True})),
            ("ReferenceInView", lambda m: m["formats"][m["projection"]].update(
                request={"type": "object", "fields": {"file": {"type":"asset"}}})),
        ):
            m = copy.deepcopy(MANIFEST)
            mutate(m)
            raw = encode(m)
            (src / "plugin.json").write_bytes(raw)
            diagnostic = sdk("pack.py", src, "--check", fail=True)
            assert error in diagnostic and m["name"] in diagnostic, diagnostic
            bundle["manifest"] = raw.decode()
            bundle["sha256"] = hashlib.sha256(raw + b"\0" + base64.b64decode(bundle["bitcode"])).hexdigest()
            bad = w / "invalid.cti"
            bad.write_bytes(encode(bundle))
            err = reject(c, "install", path=str(bad))
            assert err["err"] == error and m["name"] in err["message"], err
            report[error] = err["message"]
    return report


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as src:
        for block in iter(lambda: src.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def sample(c, item, pct, length, flip):
    offset = (SIZE - 1) * pct // 100
    levels = [(i & 255) ^ (255 if flip else 0) for i in range(offset, min(offset + length, SIZE))]
    obj = c.call("observe", **item)
    assert obj["value"] == dict(size=SIZE, offset=offset, levels=levels), obj
    return obj["revision"]


def desktop(home, target, asset, auto):
    script = [f"id:composition/{target}", "click:原始素材", f"click:#{asset} · 梯度",
              "click:反相", "click:跳到中点"]
    if auto:
        script.append("click:执行")
    # The stage has two undo buttons without IDs. Only one is visible on this tab.
    script += ["click:分组与素材", "click:撤销", "click:重做", "click:预览与编辑"]
    path = PROOF / ("auto.png" if auto else "layout.png")
    result = subprocess.run([BIN / "cutrans", "--studio", "--silent", "--environment", ENV,
                             f"--nanoui-snapshot={path}", "--nanoui-script=" + ";".join(script)],
                            env=dict(os.environ, CUTRANS_HOME=str(home)),
                            capture_output=True, text=True, timeout=90)
    assert result.returncode == 0, result.stderr
    state = json.loads(result.stdout)
    assert state["id"] == target and not state["message"], state
    return state["revision"]


def exercise(w, source, auto, binary, sha):
    name = "auto" if auto else "manual"
    root = w / name
    root.mkdir()
    home = root / "home"
    install_services(BIN / 'cutrans-headless', home, SDK.parent / "Plugins")
    cti = root / "field.scope.cti"
    checks = json.loads(sdk("pack.py", source, "--check"))
    assert checks["status"] == "checked", checks
    sdk("pack.py", source, cti)
    info = {"preflight":checks}
    if not auto:
        info["invalid"] = declaration_tests(w, cti)
    with isolated(home) as c:
        manifest = c.call("install", path=str(cti))
        assert ("ui" in manifest) != auto
        c.call("env.create", environment=ENV)
        s = c.call("open", environment=ENV)["space"]
        t = perf_counter()
        a = c.call("asset.import", space=s, path=str(binary), title="梯度")
        info["import_ms"] = round((perf_counter()-t)*1000, 2)
        assert a["sha"] == sha and a["size"] == SIZE
        created = c.call("create", space=s, plugin=manifest["name"])
        target = created["id"]
        empty = c.call("observe", space=s, id=target)["value"]
        assert empty == {"size":0, "offset":0, "levels":[]}, empty
        c.call("env.flush", space=s)
    rev = desktop(home, target, a["id"], auto)
    assert rev == created["revision"] + 5, rev
    info["gui_revision"] = rev
    export = root / "transfer"
    with isolated(home) as c:
        s = c.call("open", environment=ENV)["space"]
        item = dict(space=s, id=target)
        assert sample(c, item, 50, 64, True) == rev
        stage = c.call("read", **item)
        assert stage["value"] == dict(source=a["id"], percent=50, invert=True, length=64)
        assert c.call("observe", **item, player=manifest["name"], request={"width":128, "height":64})["image"]
        info["delete_refused"] = reject(c, "asset.delete", space=s, id=a["id"], revision=rev)
        info["absent_asset"] = reject(c, "asset.delete", space=s, id=999, revision=rev)
        assert c.call("assets", space=s)["items"][0]["id"] == a["id"]
        info["invalid_action"] = reject(c, "action", **item, name="seek", args={"percent":101}, revision=rev)["err"]
        assert sample(c, item, 50, 64, True) == rev
        environment = home / "Environments" / ENV
        table = json.loads((environment / "environment.json").read_bytes())
        entry = table["assets"][str(a["id"])]
        assert entry["sha256"] == sha and entry["size"] == SIZE
        asset_path = environment / entry["file"]
        epoch = asset_path.stat()
        t = perf_counter()
        for i in range(1, 33):
            reply = c.call("patch", **item, revision=rev, patches=[
                {"op":"replace", "path":"/length", "value":i}
            ])
            assert reply["revision"] == rev + 1
            rev += 1
        info["patch_32_ms"] = round((perf_counter()-t)*1000, 2)
        assert sample(c, item, 50, 32, True) == rev
        c.call("action", **item, revision=rev, name="seek", args={"percent":100})
        assert sample(c, item, 100, 32, True) == rev + 1
        c.call("undo", space=s, revision=rev+1)
        assert sample(c, item, 50, 32, True) == rev + 2
        c.call("redo", space=s, revision=rev+2)
        assert sample(c, item, 100, 32, True) == rev + 3
        rev += 3
        info["status"] = c.call("env.status", space=s)
        receipt = c.call("env.export", space=s, path=str(export), includePackages=True)
        assert receipt["revision"] == rev
        saved = c.call("env.flush", space=s)
        assert saved["revision"] == saved["savedRevision"] == rev and not saved["pending"] and not saved["error"]
        info["flush"] = saved
        final = asset_path.stat()
        assert epoch.st_mtime_ns == final.st_mtime_ns and epoch.st_ino == final.st_ino
        info["asset_file_unchanged"] = True
        exported = export / "Environments" / ENV
        content = exported / entry["file"]
        assert digest(content) == sha
        info["snapshot_bytes"] = sum(path.stat().st_size for path in (
            exported / "environment.json", exported / "next", exported / "Compositions" / f"{target}.cut"))
        assert info["snapshot_bytes"] < 4096
        c.call("close", space=s)
        assert sample(c, dict(space=c.call("open", environment=ENV)["space"],id=target), 100, 32, True) == rev
    with isolated(root / "receiver") as c:
        received = c.call("env.import", environment="副本", path=str(export))
        assert received["revision"] == rev
        info["packages"] = received["packages"]
    with isolated(root / "receiver") as c:
        s = c.call("open", environment="副本")["space"]
        item = dict(space=s, id=target)
        assert sample(c, item, 100, 32, True) == rev
        c.call("action", **item, revision=rev, name="seek", args={})
        assert sample(c, item, 50, 32, True) == rev + 1
        c.call("asset.export", space=s, id=a["id"], path=str(root / "original.bin"))
        assert digest(root / "original.bin") == sha
        assert filecmp.cmp(binary, root / "original.bin", shallow=False)
        info["verified_asset_sha256"] = sha
    # Replace the transfer file by a private copy before simulating corruption.
    content.unlink()
    (root / "original.bin").rename(content)
    with content.open("r+b") as blob:
        blob.seek(SIZE // 2)
        blob.write(b"\xff")
    with isolated(root / "corrupt") as c:
        info["corrupt_import"] = reject(c, "env.import", environment="损坏", path=str(export))["err"]
        assert "损坏" not in c.call("env.list")["environments"]
    print(name, info, flush=True)
    return info


with TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as wd:
    w = Path(wd)
    small = w / "small.bin"
    small.write_bytes(bytes([0,10,255,1]))
    mock = json.loads(sdk("mock.py", SOURCE, "--values", '{"source":1}', "--asset", f"1={small}"))
    assert mock["result"] == {"size":4, "offset":0, "levels":[0,10,255,1]}
    binary = w / "gradient.bin"
    with binary.open("wb") as out:
        chunk = bytes(range(256)) * 4096
        for _ in range(SIZE // len(chunk)):
            out.write(chunk)
        out.write(chunk[:SIZE % len(chunk)])
    sha = digest(binary)
    generated = w / "automatic"
    generated.mkdir()
    (generated / "plugin.c").write_bytes((SOURCE / "plugin.c").read_bytes())
    (generated / "plugin.json").write_bytes(encode({k:v for k,v in MANIFEST.items() if k != "ui"}))
    report = {"release": SDK.parent.name, "asset_bytes": SIZE, "mock": mock}
    report["manual"] = exercise(w, SOURCE, False, binary, sha)
    report["auto"] = exercise(w, generated, True, binary, sha)
    (PROOF / "results.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
