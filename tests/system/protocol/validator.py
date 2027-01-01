"""Compare the isolated SDK's layout diagnostics with the actual installer."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services
import disk

ROOT = Path(__file__).resolve().parents[3]
NAME = "probe.layout"
CODE = r"""
#include "Cutrans.h"
CTV ct_render(CT *c, CTV v) { return v; }
CTV ct_action(CT *c, const char *name, CTV v, CTV args) {
    CTV out = c->clone(c, v);
    c->put(c, out, "gain", c->get(args, "amount"));
    return out;
}
CTV ct_draw(CT *c, CTV v, CTV view) {
    size_t w = c->number(c->get(c->request, "width"));
    size_t h = c->number(c->get(c->request, "height"));
    void *data;
    return c->buffer(c, w*h*4, &data);
}
"""


def obj(**fields):
    return dict(type="object", fields=fields)


def av(**fields):
    layout = {"width": 640, "height": 360, "rate": 48000, "frames": 2048}
    fields.update({key: dict(type="integer", default=n, min=1) for key, n in layout.items()})
    return dict(present="av", request=obj(**fields))


def layout():
    gain = dict(type="number", min=0, max=1, default=.25)
    row = obj(label=dict(type="string"), pitch=dict(type="integer", min=0, max=127),
              source=dict(type="ref", format=NAME),
              clips=dict(type="array", identity=True, summary=["level"], items=obj(level=dict(type="number"))))
    schema = obj(gain=gain, mute=dict(type="boolean"), offset=dict(type="number"),
                 mode=dict(type="string", enum=["eq", "width"], labels=dict(eq="三段均衡"), default="eq"),
                 ink=dict(type="string", default="#102030", display=dict(style="color")),
                 note=dict(type="string", display=dict(lines=3)),
                 selected=dict(type="local", target="/rows"),
                 voice=dict(type="resource", format=NAME),
                 clip=dict(type="local", target="/rows/{selected}/clips"),
                 rows=dict(type="array", identity=True, label="label", items=row,
                           default=[{"$id": "a", "label": "A", "pitch": 60}]),
                 points=dict(type="array", items=dict(type="number"), maxItems=2, default=[1, 2]))
    controls = dict(kind="row", children=[
        dict(kind="field", path="/gain", control="slider"),
        dict(kind="field", path="/mute", control="toggle"),
    ])
    ui = dict(kind="column", children=[
        dict(kind="group", title="监听", children=[controls]),
        dict(kind="list", path="/rows"),
        dict(kind="field", path="/rows/@/pitch", control="knob"),
        dict(kind="action", name="set", args=dict(amount=.5)),
        dict(kind="canvas", editor=NAME + "/main", height=128),
        dict(kind="field", path="/points/0"),
        dict(kind="field", path="/rows/@a/label", control="text"),
        dict(kind="field", path="/selected", control="menu"),
        dict(kind="list", path="/rows/@/clips"),
        dict(kind="field", path="/rows/@/clips/@/level"),
        dict(kind="action", name="pick"),
        dict(kind="field", path="/note", when=dict(path="/mode", **{"is": ["eq"]})),
        dict(kind="group", title="静音时", when=dict(path="/mute", **{"is": [True]}),
             children=[dict(kind="field", path="/ink")]),
        dict(kind="canvas", slot="preview", height=100),
        dict(kind="canvas", slot="source", path="/rows/@/source", height=100),
        dict(kind="field", path="/voice", control="menu"),
    ])
    return dict(abi=49, name=NAME, title="布局检查", icon="mixer", schema=schema, ui=ui, projection=NAME,
                formats={NAME: dict(present="value")},
                actions=dict(set=dict(title="设置", args=obj(amount=gain)),
                             pick=dict(title="选中", args=obj(row=dict(type="local", target="/rows", required=True)))),
                editors=dict(main=dict(target=NAME, title="监看", slot="preview", **{"as": "image"},
                                       tools=["selected"], focus="selected", schema=obj(selected=dict(type="local", target="/rows")))))


def invalid_layouts():
    # Each mutation starts with the same valid declaration. The nested case
    # also has an unavailable package, which must not mask a local error.
    for delta in (-1, 1):
        spec = layout()
        spec["abi"] += delta
        yield spec, "WrongAbi", "abi"
    for path in ("../escape", "/absolute", "samples//a", "samples/.", "samples\\a"):
        spec = layout()
        spec["exports"] = {"first": dict(format=NAME, title="A", path=path)}
        yield spec, "InvalidExportPath", "exports.first.path"
    spec = layout()
    spec["exports"] = {"a/b": dict(format=NAME, title="A", path="take.txt")}
    yield spec, "InvalidResourceKey", "exports.a/b"
    spec = layout()
    spec["editors"]["main"]["slot"] = "a/b"
    yield spec, "InvalidName", "editors.main.slot"
    spec = layout()
    spec["requires"] = ["lab.external"]
    spec["editors"]["main"].update(target="lab.external", embeddedOnly=True)
    spec["editors"]["main"].pop("slot")
    yield spec, "MissingEditorSlot", "editors.main.slot"
    spec = layout()
    spec["reads"] = []
    yield spec, "UnknownManifestKey", "plugin.json"
    spec = layout()
    spec["schema"]["fields"]["rows"]["items"]["fields"]["source"]["reads"] = []
    yield spec, "UnknownSchemaProperty", "schema.fields.rows.items.fields.source.reads"
    spec = layout()
    spec["editors"]["main"]["focus"] = "missing"
    yield spec, "UnknownFocus", "editors.main.focus"
    spec = layout()
    spec["editors"]["main"]["schema"]["fields"]["selected"] = {"type":"string"}
    yield spec, "InvalidFocus", "editors.main.focus"
    spec = layout()
    spec["requires"] = ["absent.helper"]
    spec["ui"]["children"][0]["children"][0]["children"][0]["path"] = "/typo"
    yield spec, "UnknownUiField", "ui.children[0].children[0].children[0].path"
    spec = layout()
    spec["editors"]["main"]["schema"]["fields"]["selected"]["target"] = "/missing"
    yield spec, "MissingField", "editors.main.schema.fields.selected"
    spec = layout()
    spec["schema"]["fields"]["clip"]["target"] = "/rows/{mute}/clips"
    yield spec, "InvalidTarget", "schema.fields.clip"
    spec = layout()
    spec["projection"] = "undeclared.output"
    yield spec, "UnknownFormat", "undeclared.output"
    for field, change, error in (
        ("voice", dict(format=""), "InvalidFormatName"),
        ("voice", dict(default="lab.bank/../wrong"), "InvalidResource"),
        ("voice", dict(default="", required=True), "RequiredSelection"),
        ("mode", dict(labels=dict(other="别的")), "NotInEnum"),
        ("mode", dict(labels=dict(eq="")), "EmptyTitle"),
        ("mode", dict(labels=["三段均衡"]), "ExpectedLabels"),
        ("mode", dict(display=dict(lines=2)), "UnknownDisplayProperty"),
        ("note", dict(labels=dict(a="甲")), "LabelsNeedEnum"),
        ("note", dict(display=dict(lines=0)), "InvalidLines"),
        ("ink", dict(display=dict(style="wheel")), "UnknownTextStyle"),
        ("rows", dict(summary=["clips"]), "InvalidSummary"),
        ("rows", dict(summary=[]), "InvalidSummary"),
        ("rows", dict(summary=["missing"]), "MissingField"),
    ):
        spec = layout()
        spec["schema"]["fields"][field].update(change)
        yield spec, error, "schema.fields." + field
    for change, error in (
        (dict(min=1, max=100, display=dict(scale="cubic")), "UnknownScale"),
        (dict(min=0, max=100, display=dict(scale="log")), "InvalidLogRange"),
        (dict(min=1, display=dict(scale="log")), "InvalidLogRange"),
        (dict(type="integer", min=1, max=100, display=dict(scale="log")), "InvalidLogRange"),
    ):
        spec = layout()
        spec["schema"]["fields"]["curve"] = dict(dict(type="number", default=2), **change)
        yield spec, error, "schema.fields.curve"
    spec = layout()
    spec["icon"] = "rocket"
    yield spec, "UnknownIcon", "icon"
    spec = layout()
    spec["editors"]["main"]["tools"] = ["selected", "zoom"]
    yield spec, "UnknownTool", "editors.main.tools"
    spec = layout()
    spec["formats"]["probe.scaled"] = dict(present="value", request=obj(scale=dict(type="number")))
    yield spec, "ReservedRequestField", "formats"
    spec = layout()
    spec["formats"]["probe.picture"] = dict(present="image", request=obj(height=dict(type="integer", default=360)))
    yield spec, "MissingRequestSize", "formats.probe.picture.request.fields.width"
    for rate in (dict(type="number", default=48000), dict(type="integer")):
        spec = layout()
        spec["formats"]["probe.sound"] = dict(present="audio", request=obj(
            rate=rate, frames=dict(type="integer", default=2048)))
        yield spec, "InvalidRequestSize", "formats.probe.sound.request.fields.rate"
    for signal in (
        dict(type="string", enum=["audio", "both"], default="both"),
        dict(type="string", enum=["audio", "image", "image"], default="image"),
        dict(type="string", enum=["both", "image", "audio"], default="audio"),
        dict(type="string", enum=["audio", "image", "both", "extra"], default="both"),
        dict(type="boolean"),
    ):
        spec = layout()
        spec["formats"]["probe.av"] = av(signal=signal)
        yield spec, "InvalidSignalSelector", "formats.probe.av.request.fields.signal"
    for index, change, error, prop in (
        (0, dict(children=[]), "EmptyUiChildren", "children"),
        (1, dict(path="/points"), "UiListNeedsIdentity", "path"),
        (2, dict(path="/rows/0/pitch"), "InvalidUiRow", "path"),
        (2, dict(path="/offset"), "UiControlNeedsBounds", "control"),
        (2, dict(control="toggle"), "UiControlTypeMismatch", "control"),
        (2, dict(control="wheel"), "UnknownUiControl", "control"),
        (2, dict(color="red"), "UnknownUiProperty", "color"),
        (3, dict(name="missing"), "UnknownAction", "name"),
        (3, dict(args=dict(amount=3)), "AboveMaximum", "args"),
        (4, dict(editor="other.layout/main"), "InvalidCanvasEditor", "editor"),
        (4, dict(editor=NAME + "/missing"), "InvalidCanvasEditor", "editor"),
        (4, dict(height=47), "InvalidCanvasHeight", "height"),
        (4, dict(height=1025), "InvalidCanvasHeight", "height"),
        (4, dict(path="/rows/@/source"), "InvalidCanvasTarget", "path"),
        (5, dict(path="/points/@a"), "InvalidUiRow", "path"),
        (5, dict(path="/points/2"), "InvalidUiRow", "path"),
        (7, dict(control="segments"), "UiControlTypeMismatch", "control"),
        (9, dict(path="/rows/@/clips/0/level"), "InvalidUiRow", "path"),
        (10, dict(args={}), "RequiredSelection", "args"),
        (11, dict(when=dict(path="/mode")), "InvalidUiCondition", "when"),
        (11, dict(when=dict(path="/mode", **{"is": ["loud"]})), "InvalidUiCondition", "when"),
        (11, dict(when=dict(path="/gain", **{"is": [1]})), "InvalidUiCondition", "when"),
        (12, dict(when=dict(path="/mute", **{"is": ["yes"]})), "InvalidUiCondition", "when"),
        (12, dict(when=dict(path="/absent", **{"is": [True]})), "UnknownUiField", "when"),
        (13, dict(editor=NAME + "/main"), "InvalidCanvasSlot", "slot"),
        (13, dict(slot=""), "InvalidCanvasSlot", "slot"),
        (14, dict(path="/voice"), "InvalidCanvasTarget", "path"),
        (14, dict(path="/rows/0/source"), "InvalidUiRow", "path"),
        (15, dict(control="toggle"), "UiControlTypeMismatch", "control"),
    ):
        spec = layout()
        spec["ui"]["children"][index].update(change)
        yield spec, error, f"ui.children[{index}].{prop}"


def encode(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def exercise(host, runtime, tmp):
    sdk = shutil.copytree(ROOT / "sdk", tmp / "独立 SDK")
    plugin = tmp / "author"
    plugin.mkdir()
    (plugin / "plugin.c").write_text(CODE, encoding="utf-8")
    manifest = plugin / "plugin.json"
    archive = tmp / "valid.cti"
    candidate = tmp / "candidate.cti"
    home = tmp / "profile"
    env = dict(os.environ, HOME=str(tmp), TMPDIR=str(tmp), CUTRANS_SCRATCH_DIR=str(tmp))
    for key in ("PYTHONPATH", "CUTRANS_HOME", "CUTRANS_RUNTIME"):
        env.pop(key, None)

    def invoke(tool, *args, reject=False, source=plugin):
        proc = subprocess.run([sys.executable, "-B", sdk / tool, source, *args],
                              cwd=tmp, env=env, capture_output=True, text=True, timeout=180)
        assert (proc.returncode != 0) == reject, (tool, proc.returncode, proc.stdout, proc.stderr)
        return proc

    valid = layout()
    signal = dict(type="string", enum=["image", "both", "audio"], default="both")
    valid["formats"]["probe.av"] = av(signal=signal)
    valid["formats"]["probe.unsplit"] = av()
    manifest.write_bytes(encode(valid))
    assert json.loads(invoke("pack.py", "--check").stdout)["status"] == "checked"
    invoke("pack.py", archive)
    mock = json.loads(invoke("mock.py").stdout)["result"]
    assert mock["gain"] == .25 and mock["rows"][0]["$id"] == "a", mock
    box = json.loads(archive.read_bytes())
    code = base64.b64decode(box["bitcode"], validate=True)
    assert code and json.loads(box["manifest"]) == valid

    manifest.write_bytes(encode(dict(valid, requires=["absent.helper"])))
    warning = invoke("pack.py", tmp / "partial.cti").stderr
    assert "MissingDependency" in warning and "absent.helper" in warning, warning
    partial = json.loads(invoke("pack.py", "--check").stdout)
    assert partial == dict(name=NAME, status="incomplete", missing=[dict(package=NAME, dependency="absent.helper")])

    sys.path.insert(0, str(sdk))
    from client import Client, ToolError
    prepare_services(host, home, runtime=runtime, services="mcp")
    client = Client(host, home=home, mode="isolated")
    client.env.update(HOME=str(tmp), TMPDIR=str(tmp), CUTRANS_RUNTIME=str(runtime))
    rejected = []
    with client as c:
        baseline = c.call("plugins")["plugins"]
        assert [p["name"] for p in baseline] == ["ct.mcp"]
        for spec, error, path in invalid_layouts():
            raw = encode(spec)
            manifest.write_bytes(raw)
            messages = [invoke("pack.py", candidate, reject=True).stderr,
                        invoke("mock.py", reject=True).stderr]
            assert not candidate.exists(), "Invalid manifest produced an archive"

            # Keep the valid code and recompute the CTI digest. An archive
            # integrity failure would not exercise the installer's layout rules.
            digest = hashlib.sha256(raw + b"\0" + code).hexdigest()
            candidate.write_bytes(encode(dict(box, manifest=raw.decode(), sha256=digest)))
            try:
                c.call("install", path=str(candidate))
            except ToolError as exc:
                assert exc.payload["err"] == error, exc
                messages.append(exc.payload["message"])
            else:
                raise AssertionError(("Invalid layout installed", path, error))
            for message in messages:
                assert all(part in message for part in (NAME, error, path)), (path, error, message)
            assert c.call("plugins")["plugins"] == baseline and {p.name for p in (home / "Packages").iterdir()} == {"ct.mcp"}
            candidate.unlink()
            rejected.append(dict(abi=spec["abi"], path=path, error=error))

        assert c.call("install", path=str(archive)) == valid
        assert sorted(c.call("plugins")["plugins"], key=lambda p: p["name"]) == sorted(baseline + [valid], key=lambda p: p["name"])
        note, = disk.packages(home)[NAME]
        assert (home / "Packages" / NAME / f"1-{note['digest'][:8]}" / (NAME + ".cti")).read_bytes() == archive.read_bytes()
        manifest.write_bytes(encode(valid))

        # An external editor can validate its own form before it knows the
        # target's logical fields. Supplying the target resolves that gap.
        editor = tmp / "editor"
        editor.mkdir()
        (editor / "plugin.c").write_text(CODE, encoding="utf-8")
        declaration = editor / "plugin.json"
        form = obj(parent=dict(type="local", target="/rows"),
                   child=dict(type="local", target="/rows/{parent}/absent"))
        ext = dict(abi=49, name="probe.editor", title="独立编辑器", requires=[NAME],
                   editors={"edit": {"target": NAME, "title": "编辑", "as": "image", "schema": form}})
        declaration.write_bytes(encode(ext))
        assert json.loads(invoke("pack.py", "--check", source=editor).stdout)["status"] == "incomplete"
        assert "MissingDependency" in invoke("pack.py", candidate, source=editor).stderr
        errors = [invoke("pack.py", "--check", "--lib", plugin, source=editor, reject=True).stderr,
                  invoke("mock.py", "--draw", "--lib", plugin, source=editor, reject=True).stderr]
        try:
            c.call("install", path=str(candidate))
        except ToolError as exc:
            errors.append(exc.payload["message"])
        else:
            raise AssertionError("Invalid third-party editor installed")
        for message in errors:
            assert all(part in message for part in ("probe.editor", "MissingField", "editors.edit.schema.fields.child")), message
        assert sorted(c.call("plugins")["plugins"], key=lambda p: p["name"]) == sorted(baseline + [valid], key=lambda p: p["name"])
        form["fields"]["child"]["target"] = "/rows/{missing}/clips"
        declaration.write_bytes(encode(ext))
        failed = invoke("pack.py", "--check", source=editor, reject=True).stderr
        assert "MissingField" in failed and "editors.edit.schema.fields.child" in failed, failed
        form["fields"]["child"]["target"] = "/rows/{parent}/clips"
        declaration.write_bytes(encode(ext))
        assert json.loads(invoke("pack.py", "--check", "--lib", plugin, source=editor).stdout)["status"] == "checked"
        invoke("pack.py", candidate, "--lib", plugin, source=editor)
        assert json.loads(invoke("mock.py", "--draw", "--lib", plugin, source=editor).stdout)["entry"] == "ct_draw"
        assert c.call("install", path=str(candidate)) == ext
    return dict(package=NAME, abi=valid["abi"], host=hashlib.sha256(host.read_bytes()).hexdigest(),
                externalEditor=dict(target=NAME, missingFieldRejected=True, validInstalled=True), checked=["pack", "mock", "install"], rejected=rejected,
                partial="MissingDependency", validInstalled=True, sha256=hashlib.sha256(archive.read_bytes()).hexdigest())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host", type=Path)
    parser.add_argument("runtime", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as folder:
        report = exercise(args.host.resolve(), args.runtime.resolve(), Path(folder).resolve())
    proof = Path(os.environ["CUTRANS_PROOF_DIR"]) / "validator.json"
    proof.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Layout validation matched for {len(report['rejected'])} rejections, one valid package and an independent editor. {proof}")


if __name__ == "__main__":
    main()
