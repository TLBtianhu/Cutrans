"""Test local and external editor bindings with only the public SDK."""
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace

SDK = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SDK))
import mock
import pack


def interaction(provider, owner, desk, settings):
    with tempfile.TemporaryDirectory(dir=os.getenv("CUTRANS_SCRATCH_DIR")) as tmp:
        root = Path(tmp)
        for pkg in [provider, owner, desk]:
            folder = root / pkg["name"]
            folder.mkdir()
            (folder / "plugin.json").write_text(json.dumps(pkg), encoding="utf-8")
        (root / owner["name"] / "plugin.zig").write_text("""
const ct = @import("cutrans");
export fn ct_render(raw: *ct.CT, _: ct.Value) ct.Value {
    const c = ct.Call{.raw=raw};
    if (c.count(c.request()) != 0)
        return c.fail("editor input leaked into projection");
    return c.object();
}
""", encoding="utf-8")
        (folder / "plugin.zig").write_text("""
const ct = @import("cutrans");
const V = ct.Value;
export fn ct_draw(raw: *ct.CT, _: V, _: V) V {
    const c = ct.Call{.raw=raw};
    _ = c.preview() orelse return c.fail("preview failed");
    if (c.number(c.get(c.request(), "position"), "column") != 3) return c.fail("snapshot lost");
    const pixels = c.buffer(4) orelse return null;
    @memset(pixels.bytes, 0);
    return pixels.value;
}
export fn ct_interact(raw: *ct.CT, _: V, view: V, event: V, _: V) V {
    const c = ct.Call{.raw=raw};
    if (c.number(c.get(c.request(), "position"), "column") != 3) return c.fail("snapshot lost");
    const reply = c.object() orelse return null;
    const marker = c.object() orelse return null;
    if (!c.putNumber(marker, "column", c.number(event, "x"))) return null;
    c.put(reply, "position", marker);
    if (c.number(c.get(view, "visible"), "size") != 7) return c.fail("lost binding");
    c.put(reply, "view", c.object());
    return reply;
}
""", encoding="utf-8")
        command = [sys.executable, "-B", Path(mock.__file__), folder,
                   "--lib", root / provider["name"], "--lib", root / owner["name"],
                   "--request", '{"width":1,"height":1,"scale":2}', "--view", json.dumps(settings),
                   "--position", '{"column":3}']
        assert json.loads(subprocess.check_output(command + ["--draw"]))["preview"]
        for phase in ["cancel", "up"]:
            events = [dict(phase="down", x=0, y=0), dict(phase=phase, x=0.5, y=0)]
            reply = json.loads(subprocess.check_output(command + ["--interact", json.dumps(events)]))["result"]
            assert reply["view"] == settings
            if phase == "cancel":
                assert "position" not in reply and reply["cancelled"]
            else:
                assert reply["position"] == {"column": 0.5}
        return reply["position"]


def check():
    def obj(**fields):
        return dict(type="object", fields=fields)

    provider = dict(abi=46, name="demo.grid", title="Grid",
                    viewTypes=dict(span=obj(start=dict(type="number"), size=dict(type="number", default=12, min=1))))
    owner = dict(abi=46, name="demo.field", title="Field", formats={"field.out": {}},
                 projection="field.out", schema=obj())
    binding = dict(type="demo.grid/span", instance="main")
    body = dict(target="demo.field", title="Plot", pointer=True, schema=obj(on=dict(type="boolean")),
                bindings=dict(visible=binding, overview=dict(binding, instance="overview")))
    body["as"] = "image"
    desk = dict(abi=46, name="demo.plot", title="Plot", requires=["demo.grid", "demo.field"],
                editors={"plot": body})
    checked = []

    def validate(*items, error=None, path=None):
        try:
            missing = pack.validate_manifests([dict(manifest=item, code="viewTypes" not in item) for item in items])
        except ValueError as exc:
            if error is None or error not in str(exc) or (path and path not in str(exc)):
                raise
            checked.append(error)
            return
        if error is not None:
            raise AssertionError(f"accepted invalid declaration ({error})")
        return missing

    with tempfile.TemporaryDirectory(dir=os.getenv("CUTRANS_SCRATCH_DIR")) as tmp:
        folder = Path(tmp)
        (folder / "plugin.json").write_text(json.dumps(provider), encoding="utf-8")
        assert json.loads(pack.build(folder))["bitcode"] == ""
    assert validate(desk, owner) == [{"package": "demo.plot", "dependency": "demo.grid"}]
    assert not validate(desk, provider, owner)
    assert not validate(provider, owner, desk)
    assert not validate(dict(owner, presentation={"grid": {"height": 2}}))
    validate(dict(owner, presentation=[]), error="ExpectedObject")
    for hint in ({"ruler": "self"}, {"ruler": "external"}, {"ruler": "none"}, {"custom": {"label": "A"}}):
        assert not validate(dict(desk, editors={"plot": dict(body, presentation=hint)}), provider, owner)
    validate(dict(desk, editors={"plot": dict(body, presentation=[])}), provider, owner, error="ExpectedObject")
    def presentation(output, hints, error=None, field=None):
        entry = dict(body, **{"as": output}, presentation=hints)
        path = "editors.plot.presentation." + field if field else None
        assert not validate(dict(desk, editors={"plot": entry}), provider, owner, error=error, path=path)

    toggle = {"field": "on", "cases": {"true": True, "false": False}}
    for output in ("audio", "av"):
        presentation(output, dict(monitor=True, transport=True, ruler="none"))
        presentation(output, dict(monitor=True, transport=False, ruler="external"))
    presentation("image", dict(monitor=False, transport=toggle))
    presentation("image", dict(monitor=True), "InvalidMonitorPresentation", "monitor")
    for invalid in (1, "false", None, toggle):
        presentation("av", dict(monitor=invalid), "ExpectedBoolean", "monitor")
    presentation("image", dict(transport=0), "ExpectedBoolean", "transport")
    presentation("av", dict(transport=dict(toggle, cases={"true": True, "false": "no"})),
                 "ExpectedBoolean", "transport.cases.false")
    for name in ["scale", "position"]:
        request = obj(**{name: obj()})
        validate(dict(owner, formats={"field.out": dict(request=request)}), error="ReservedRequestField")
    libraries = {p["name"]: (None, p) for p in [owner, provider]}
    editor, _ = mock.choose_editor(desk, SimpleNamespace(editor=None), libraries)
    settings = mock.normalize(editor["schema"], {"visible": {"size": 7}}, "view", is_view=True)
    assert settings == dict(visible=dict(start=0, size=7), overview=dict(start=0, size=12), on=False)
    assert "visible" not in body["schema"]["fields"]
    validate(dict(desk, requires=["demo.field"]), provider, owner, error="UndeclaredViewTypeDependency")
    validate(desk, dict(provider, viewTypes={}), owner, error="UnknownViewType")
    validate(dict(provider, viewTypes={"span": obj(asset=dict(type="asset"))}), error="InvalidViewTypeField")
    for field, value, error in [
        ("instance", "", "InvalidName"),
        ("type", "demo.grid/span/other", "InvalidViewType"),
        ("instance", "overview", "DuplicateViewInstance"),
        ("unknown", 1, "UnknownManifestKey"),
    ]:
        case = deepcopy(desk)
        case["editors"]["plot"]["bindings"]["visible"][field] = value
        validate(owner, provider, case, error=error)
    collision = deepcopy(desk)
    collision["editors"]["plot"]["schema"]["fields"]["visible"] = obj()
    validate(collision, provider, owner, error="DuplicateViewField")
    return dict(settings=settings, rejected=checked, position=interaction(provider, owner, desk, settings))


if __name__ == "__main__":
    print(json.dumps(check(), ensure_ascii=False))
