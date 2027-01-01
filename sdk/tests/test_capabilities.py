"""Check action contracts with the standalone validator and actual CTIs."""
import json
import os
from pathlib import Path
import tempfile

from test_author import blocks, pack, package


def obj(**fields):
    return dict(type="object", fields=fields)


def check(work):
    api, provider, actions = map(json.loads, blocks("Capabilities.md", "json")[:3])
    fmt = actions["analyze"]["capability"]
    caller = dict(abi=49, name="demo.caller", title="Caller", requires=[api["name"]],
                  schema=obj(), projection="demo.result", formats={"demo.result": {}}, actions=actions)
    rejected = []

    def expect(error, path, run):
        try:
            run()
        except ValueError as exc:
            if error not in str(exc) or path not in str(exc):
                raise
            rejected.append(error)
            return
        raise AssertionError(f"accepted {error} at {path}")

    def validate(*items):
        return pack.validate_manifests([dict(manifest=m, code=bool(m.get("implements") or m.get("schema")))
                                        for m in items])

    def options(**fields):
        return dict(provider, implements={fmt: dict(args=obj(**fields))})

    def action(**fields):
        return dict(caller, actions=dict(analyze=dict(actions["analyze"], args=obj(**fields))))

    assert not validate(provider, api, caller)
    assert not validate(caller, api)
    assert not validate(provider, api)
    assert validate(provider) == [dict(package=provider["name"], dependency=api["name"])]
    assert not validate(dict(caller, ui=dict(kind="action", name="analyze")), api)
    fixed = dict(caller, ui=dict(kind="action", name="analyze", args={}))
    expect("CapabilityNeedsForm", "ui.args", lambda: validate(fixed, api))
    for symbol in ("", "x.y", "a-b", "1st", "测量", "a\x00b"):
        expect("InvalidSymbol", f"formats.{fmt}.entry",
               lambda: validate(dict(api, formats={fmt: dict(entry=symbol)})))
    assert not validate(dict(api, formats={fmt: dict(entry="_Measure42")}), provider)
    for pkg in (caller, provider):
        expect("MissingCapabilityEntry", fmt, lambda: validate(pkg, dict(api, formats={fmt: {}})))
        expect("UndeclaredFormatDependency", api["name"], lambda: validate(dict(pkg, requires=[]), api))
        expect("UnknownFormat", fmt, lambda: validate(pkg, dict(api, formats={})))
    for name in ("provider", "options"):
        expect("ReservedCapabilityField", f"actions.analyze.args.fields.{name}",
               lambda: validate(action(**{name: obj()}), api))
    assert not validate(action(nested=obj(provider=obj(), options=obj())), api)
    assert not validate(dict(caller, actions=dict(other=dict(title="Other", args=obj(options=obj())))), api)
    expect("MissingArgs", f"implements.{fmt}.args",
           lambda: validate(dict(provider, implements={fmt: {}}), api))
    expect("ExpectedObjectSchema", f"implements.{fmt}.args",
           lambda: validate(dict(provider, implements={fmt: dict(args=dict(type="string"))}), api))
    expect("InvalidCapabilityField", f"implements.{fmt}.args.fields.rows",
           lambda: validate(options(rows=dict(type="array", items=obj(), identity=True)), api))
    expect("InvalidCapabilityField", f"implements.{fmt}.args.fields.row",
           lambda: validate(options(row=dict(type="local", target="/private")), api))
    refs = dict(abi=49, name="demo.types", title="Types", formats={"demo.model": {}, "demo.source": {}})
    more = options(model=dict(type="resource", format="demo.model"), file=dict(type="asset"),
                   captures=dict(type="array", items=obj(source=dict(type="ref", format=["demo.source"]))))
    expect("UndeclaredFormatDependency", "demo.types", lambda: validate(more, refs, api))
    more["requires"] = [*more["requires"], "demo.types"]
    assert not validate(more, refs, api)
    expect("InvalidCapabilityField", f"implements.{fmt}.args.fields.row",
           lambda: validate(options(source=dict(type="ref", format=fmt),
                                    row=dict(type="member", source="source", collection="rows")), api))

    contract = work / api["name"]
    contract.mkdir()
    (contract / "plugin.json").write_bytes(pack.encode(api))
    api_cti = work / "api.cti"
    api_cti.write_bytes(pack.build(contract))
    source = package(work, provider, """
const ct = @import("cutrans");
export fn measure(_: *ct.CT, request: ct.Value, _: ct.Value) ct.Value { return request; }
""")
    implementation = pack.build(source, libraries=[api_cti])
    inputs = [pack.inspect_archive(data)[2] for data in (api_cti.read_bytes(), implementation)]
    assert not pack.validate_manifests(inputs)
    expect("缺少格式声明", fmt, lambda: pack.build(source))
    expect("portable64", provider["name"], lambda: pack.build(source, "portable64", [contract]))
    (source / "plugin.zig").unlink()
    expect("可执行入口", provider["name"], lambda: pack.build(source, libraries=[contract]))
    for signature, error in [
        ("void *different(void *c, void *a, void *b)", "MissingSymbol"),
        ("void *measure(void *c, void *a)", "InvalidCapabilitySignature"),
        ("void *measure(void *c, int a, void *b)", "InvalidCapabilitySignature"),
        ("void *measure(void *c, void *a, ...)", "InvalidCapabilitySignature"),
    ]:
        (source / "plugin.c").write_text(signature + " {return c;}\n", encoding="utf-8")
        expect(error, "measure", lambda: pack.build(source, libraries=[contract]))

    # A replacement format can change the entry without changing the provider
    # archive. Validate its actual exports again in the selected bundle.
    inputs[0]["manifest"] = dict(api, formats={fmt: dict(entry="new_measure")})
    expect("MissingSymbol", "new_measure", lambda: pack.validate_manifests(inputs))
    (contract / "plugin.json").write_bytes(pack.encode(inputs[0]["manifest"]))
    (source / "plugin.c").write_text("void *new_measure(void *c, void *a, void *b) {return a;}\n",
                                    encoding="utf-8")
    compiled = pack.build(source, libraries=[contract])
    assert not pack.validate_manifests([inputs[0], pack.inspect_archive(compiled)[2]])
    return dict(exports=["measure", "new_measure"], rejected=rejected)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.getenv("CUTRANS_SCRATCH_DIR")) as tmp:
        print(json.dumps(check(Path(tmp)), ensure_ascii=False))
