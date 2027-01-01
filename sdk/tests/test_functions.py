"""Compile both sides of the public Function examples without host source."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


SDK = Path(__file__).resolve().parents[1]
API, PROVIDER, DYNAMIC, LINKED, SELECTED = [
    part.split("\n```")[0] for part in (SDK / "docs/Calls.md").read_text().split("```zig\n")[1:]
]


def run(program, package, *args, error=None):
    command = [sys.executable, "-B", SDK / program, package, *args]
    app = subprocess.run(command, cwd=package.parent, capture_output=True, text=True, timeout=120)
    if error:
        assert app.returncode and error in app.stderr, (command, error, app.stderr)
        return
    assert not app.returncode, (command, app.stderr)
    if program == "mock.py":
        return json.loads(app.stdout)


def package(work, name, code, **meta):
    directory = work / name
    directory.mkdir()
    (directory / "plugin.json").write_text(json.dumps(dict(abi=49, name=name, title=name, **meta)))
    (directory / "build.json").write_text(json.dumps(dict(modules={"table": "../table.zig"})))
    (directory / "plugin.zig").write_text(code)
    return directory


def sample(work):
    (work / "table.zig").write_text(API + """
pub const Init = ct.Function("demo.math", "table_init", fn (*ct.CT) callconv(.c) u32);
pub const Write = ct.Function("demo.math", "table_write", fn (*u32) callconv(.c) void);
pub const Unit = ct.Function("demo.math", "table_unit", fn () callconv(.c) u32);
""")
    provider = package(work, "demo.math", PROVIDER + """
comptime {
    table.Init.implement(&start);
    table.Write.implement(&write);
    table.Unit.implement(&unit);
}
fn start(raw: *ct.CT) callconv(.c) u32 {
    const c = ct.Call{ .raw = raw };
    return if (c.fileDigest(null, "table.txt") != null) 3 else 0;
}
fn write(x: *u32) callconv(.c) void {
    x.* += 2;
}
fn unit() callconv(.c) u32 {
    return 1;
}
""")
    (provider / "files").mkdir()
    (provider / "files/table.txt").write_text("table")
    result = {}
    for mode, body, expected in [
        ("dynamic", DYNAMIC + """
    const times = table.Scale.dynamic(c) orelse return null;
    const init = table.Init.dynamic(c) orelse return null;
    const write = table.Write.dynamic(c) orelse return null;
    const unit = table.Unit.dynamic(c) orelse return null;
    var value = times.invoke(.{ result, 2 }) + init.invoke(.{}) + unit.invoke(.{});
    write.invoke(.{&value});
""", 344),
        ("linked", LINKED + """
    const init = table.Init.linked(c) orelse return null;
    var value = scaled + init.invoke(.{}) + table.Unit.pure(.{});
    table.Write.pure(.{&value});
""", 344),
    ]:
        caller = package(work, "demo." + mode, """
const ct = @import("cutrans");
const table = @import("table");
export fn ct_render(raw: *ct.CT, _: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
""" + body + """
    const out = c.object() orelse return null;
    if (!c.putNumber(out, "value", @floatFromInt(value))) return null;
    return out;
}
""", requires=[provider.name], **({"link": [provider.name]} if mode == "linked" else {}),
                         schema=dict(type="object", fields={}), projection="demo.number",
                         formats={"demo.number": dict(present="value")})
        trial = run("mock.py", caller, "--lib", provider)
        assert trial["result"] == dict(value=expected), trial
        result[mode] = trial["result"]
    selection = package(work, "demo.selection", """
const ct = @import("cutrans");
export fn choose(raw: *ct.CT, request: ct.Value, options: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
""" + SELECTED + "\n}\n")
    run("pack.py", selection, work / "selection.cti")
    return result


def reject(work):
    (work / "table.zig").write_text(API)
    bad = package(work, "demo.bad", "")
    cases = dict(
        convention=('ct.Function("a", "b", fn (u32) u32)', "fixed callconv(.c)"),
        interface=('ct.Function("@a", "b", fn (u32) callconv(.c) u32)', "use selected(c)"),
        late_context=('ct.Function("a", "b", fn (u32, *ct.CT) callconv(.c) u32)', "first argument"),
        optional_context=('ct.Function("a", "b", fn (?*ct.CT) callconv(.c) u32)', "first argument"),
        implementation=('table.Square.implement(&wrong)', "expected type"),
        selected=('table.Square.selected(c)', "selected expects"),
        unbound=('table.Square.pure(.{1})', "requires a bound call"),
        extra_context=('(table.Square.linked(c) orelse return).invoke(.{raw, 13})', "expected"),
        missing=('(table.Square.dynamic(c) orelse return).invoke(.{})', "missing"),
        argument=('(table.Square.dynamic(c) orelse return).invoke(.{false})', "expected type"),
    )
    for name, (expr, error) in cases.items():
        (bad / "plugin.zig").write_text("""
const ct = @import("cutrans");
const table = @import("table");
fn wrong(_: *ct.CT, _: u8) callconv(.c) u64 { return 0; }
export fn check(raw: *ct.CT) void {
    const c = ct.Call{ .raw = raw };
    if (c.cancelled()) return;
    _ = """ + expr + """;
}
""")
        run("pack.py", bad, work / "bad.cti", error=error)
    return list(cases)


def selected(work):
    doc = (SDK / "docs/Capabilities.md").read_text()
    interface, provider, actions = [json.loads(part.split("\n```")[0]) for part in doc.split("```json\n")[1:4]]
    declaration = doc.split("```zig\n")[1].split("\n```")[0]
    api = work / interface["name"]
    api.mkdir()
    (api / "plugin.json").write_text(json.dumps(interface))
    args = ["--lib", api, "--action", "analyze"]
    # Both providers have the same title. Only their own options and files are valid.
    for name, key in ((provider["name"], "weight"), ("demo.second", "bias")):
        target = work / name
        target.mkdir()
        (target / "plugin.json").write_text(json.dumps({**provider, "name": name}).replace("weight", key))
        (target / "files").mkdir()
        (target / "files" / key).write_text(key)
        (target / "plugin.zig").write_text(declaration + """
comptime { Measure.implement(&compute); }
const Instance = struct {
    factor: u8,
    pub fn init(_: *ct.Memory, _: void) !Instance { return .{ .factor = 2 }; }
};
fn compute(raw: *ct.CT, request: ct.Value, options: ct.Value) callconv(.c) ct.Value {
    const c = ct.Call{ .raw = raw };
    if (c.scalar(request) == 7) _ = Measure.selected(c);
    if (c.fileDigest(null, "KEY") == null) return c.fail("wrong context");
    const item = ct.Pool(Instance, void).borrow(c, .{ .kind = "scale", .key = "" }, {}) orelse return null;
    defer item.release();
    return c.num(c.scalar(request) * c.number(options, "KEY") * @as(f64, @floatFromInt(item.item.factor)));
}
""".replace("KEY", key))
        args.extend(["--lib", target])
    caller = package(work, "demo.caller", declaration + """
export fn ct_render(_: *ct.CT, values: ct.Value) ct.Value { return values; }
export fn ct_action(raw: *ct.CT, _: ct.String, _: ct.Value, args: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const count = c.get(args, "count");
    if (c.scalar(count) == 6) _ = c.bind("@demo.stat", "private");
    if (c.scalar(count) == 8) _ = c.bind("@demo.other", "measure");
    if (c.scalar(count) == 9) _ = c.bind("demo.mean", "measure");
    const api = Measure.selected(c) orelse return null;
    const out = c.object() orelse return null;
    c.put(out, "value", api.invoke(.{ count, c.get(args, "options") }) orelse return null);
    return out;
}
""", actions=actions, requires=[api.name], schema=dict(type="object", fields={"value": dict(type="number")}),
                     formats={"demo.answer": dict(present="value")}, projection="demo.answer")
    results = []
    for fields, value in [(dict(provider="demo.mean"), 10),
                          (dict(provider="demo.mean", options={"weight": 2}), 20),
                          (dict(provider="demo.second", options={"bias": 3}), 30)]:
        trial = run("mock.py", caller, *args, "--args", json.dumps(fields))
        assert trial["result"] == dict(value=value), trial
        assert [row["provider"] for row in trial["entries"]] == [fields["provider"]], trial
        results.append(dict(provider=fields["provider"], value=value))
    for fields, reason in [
        (dict(provider=""), "MissingProvider"),
        (dict(provider="unknown"), "UnavailableProvider"),
        (dict(provider=api.name), "UnavailableProvider"),
        (dict(provider="demo.second", options={"weight": 1}), "args/options"),
        (dict(provider="demo.mean", count=6), "InvalidCapabilityEntry"),
        (dict(provider="demo.mean", count=7), "UndeclaredCapability"),
        (dict(provider="demo.mean", count=8), "UndeclaredCapability"),
        (dict(provider="demo.mean", count=9), "UndeclaredDependency"),
    ]:
        run("mock.py", caller, *args, "--args", json.dumps(fields), error=reason)
    (work / provider["name"] / "plugin.zig").write_text("export fn measure() u32 { return 0; }\n")
    run("mock.py", caller, *args, "--args", json.dumps(dict(provider=provider["name"])),
        error="InvalidCapabilitySignature")
    # The simulator must not load a different, unselected implementation.
    second = run("mock.py", caller, *args, "--args", json.dumps(dict(provider="demo.second")))
    assert second["result"] == dict(value=10), second
    return results


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=os.getenv("CUTRANS_SCRATCH_DIR")) as temp:
        root = Path(temp).resolve()
        print(json.dumps(dict(results=sample(root), rejected=reject(root), selected=selected(root)), indent=2))
