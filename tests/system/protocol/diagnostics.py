"""Reproduce failed CUT writes, patches, action and view diagnostics in a clean profile."""
import argparse
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services

ROOT = Path(__file__).resolve().parents[3]


def obj(**fields):
    return dict(type="object", fields=fields)


def rows(**fields):
    return dict(type="array", items=obj(**fields), identity=True)


def check(exe, runtime, sdk, root):
    sys.path.insert(0, str(sdk))
    from client import Client, ToolError

    gain = dict(type="number", min=-6, max=6, unit="dB")
    mode = dict(type="string", enum=["peak", "mean"], default="mean", labels={"mean": "均值"})
    manifest = dict(
        abi=49, name="demo.sensors", title="Sensors", projection="demo.sensors.value",
        formats={"demo.sensors.value": dict(present="value", request=obj(gain=gain))},
        schema=obj(zones=rows(meters=rows(gain=gain, mode=mode)),
                   samples=dict(type="array", maxItems=2, items=dict(type="integer", min=0)),
                   zone=dict(type="local", target="/zones"),
                   meter=dict(type="local", target="/zones/{zone}/meters")),
        actions=dict(calibrate=dict(title="Calibrate", args=obj(gain=gain))),
        editors=dict(desk=dict(target="demo.sensors", title="Desk", schema=obj(mode=mode), **{"as": "image"})))
    (root / "plugin.json").write_text(json.dumps(manifest))
    (root / "plugin.c").write_text("""
CTV ct_render(CT*c, CTV values) { return values; }
CTV ct_action(CT*c, const char *name, CTV values, CTV args) { return values; }
CTV ct_draw(CT*c, CTV values, CTV view) {
    void *p;
    return c->buffer(c,4*c->number(c->get(c->request,"width"))*c->number(c->get(c->request,"height")),&p);
}
""")
    pack = root / "sensors.cti"
    subprocess.run([sys.executable, "-B", sdk / "pack.py", root, pack], check=True,
                   cwd=root, stdout=subprocess.DEVNULL)
    prepare_services(exe, root / 'home', runtime=runtime)
    client = Client(exe, mode="isolated", home=root / "home")
    client.env.update(HOME=str(root), TMPDIR=str(root) + "/")
    if runtime:
        client.env["CUTRANS_RUNTIME"] = str(runtime)
    report = {}
    with client as c:
        c.call("install", path=str(pack))
        c.call("env.create", environment="check")
        space = c.call("open", environment="check")["space"]

        def call(op, **kw):
            return c.call(op, space=space, **kw)

        def reject(label, op, code, hint, **kw):
            before = call("state")
            try:
                call(op, **kw)
            except ToolError as exc:
                error = exc.payload
                assert error["err"] == code and hint in error["message"], (label, error, hint)
                report[label] = error["message"]
            else:
                raise AssertionError(label)
            assert call("state") == before, label

        def replace(path, value):
            return dict(op="replace", path=path, value=value)

        def row(key, **kw):
            return {"$id": key, **kw}

        create = dict(plugin=manifest["name"])
        reject("create", "create", "ArrayLengthOutOfBounds", "/samples · 最多 2 项",
               **create, values=dict(samples=[1, 2, 3]))
        values = dict(zones=[row("one", meters=[row("a")]), row("two", meters=[row("a"), row("b")])],
                      zone="two", meter="a", samples=[1, 2])
        n = call("create", **create, values=values)["id"]
        other = call("create", **create)["id"]
        target = dict(id=n)
        path = "/zones/@two/meters/@a"
        hint = path + "/gain · 范围 -6 至 6 dB"
        edit = dict(**target, patches=[replace(path + "/gain", 7)])
        reject("patch", "patch", "AboveMaximum", hint, **edit)
        reject("request", "observe", "AboveMaximum", f"#{n} request /gain · 范围 -6 至 6 dB",
               **target, request=dict(gain=13))
        reject("preview", "preview", "AboveMaximum", hint, **edit)
        reject("batch", "batch", "AboveMaximum", f"#{n} " + hint,
               edits=[dict(id=other, values=dict(samples=[2])), edit])
        invalid = copy.deepcopy(values)
        invalid["zones"].reverse()
        invalid["zones"][0]["meters"].reverse()
        meter = invalid["zones"][0]["meters"][1]
        meter["gain"] = -7
        reject("reordered", "write", "BelowMinimum", hint, **target, values=invalid)
        del meter["gain"]
        meter["mode"] = "bad"
        reject("enum", "write", "NotInEnum", path + "/mode · 可选 peak、mean（均值）", **target, values=invalid)
        del meter["mode"]
        meter["bad/key"] = 0
        reject("unknown", "write", "UnknownField", path + "/bad~1key · 可用字段", **target, values=invalid)
        del meter["bad/key"]
        meter["$id"] = "b"
        reject("duplicate", "write", "DuplicateRowKey", "/zones/@two/meters/1/$id", **target, values=invalid)
        meter["$id"] = "?"
        reject("invalidKey", "write", "InvalidRowKey", "/zones/@two/meters/1/$id", **target, values=invalid)
        del meter["$id"]
        meter["gain"] = 12
        reject("newRow", "write", "AboveMaximum", "/zones/@two/meters/1/gain", **target, values=invalid)
        reject("position", "patch", "BelowMinimum", "/samples/1 · 至少 0", **target,
               patches=[replace("/samples/1", -1)])
        reject("local", "patch", "DanglingLocal", "/meter · 可选 a、b", **target,
               patches=[replace("/meter", "bad")])
        reject("action", "action", "AboveMaximum", "/gain · 范围 -6 至 6 dB", **target,
               name="calibrate", args=dict(gain=13))
        reject("view", "view", "NotInEnum", "/mode · 可选 peak、mean（均值）", **target,
               editor="demo.sensors/desk", settings=dict(mode="bad"))
        call("patch", **target, patches=[replace(path + "/gain", 6)])
        assert call("read", **target, path=path + "/gain")["value"] == 6
        assert call("read", **target, path="/zones/@one/meters/@a/gain")["value"] == 0
        call("undo")
        assert call("read", **target, path=path + "/gain")["value"] == 0
    return report


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("exe", type=Path)
    p.add_argument("--runtime", type=Path)
    p.add_argument("--sdk", type=Path, default=ROOT / "sdk")
    args = p.parse_args()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as temp:
        report = check(args.exe.resolve(), args.runtime.resolve() if args.runtime else None,
                       args.sdk.resolve(), Path(temp))
    out = Path(os.environ["CUTRANS_PROOF_DIR"]) / "diagnostics36.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(f"{len(report)} field diagnostics, atomic rejection and recovery OK")
