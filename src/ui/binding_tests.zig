//! Exercise field bindings through the same panel, layout and patch APIs as the UI.
const std = @import("std");
const Allocator = std.mem.Allocator;
const bindings = @import("bindings.zig");
const paths = @import("binding_paths.zig");
const Str = bindings.Str;
const Value = bindings.Value;
const Field = bindings.Field;
const Logic = bindings.Logic;
const ListEdit = bindings.ListEdit;
const LocalIssue = bindings.LocalIssue;
const panel = bindings.panel;
const fieldAt = bindings.fieldAt;
const number = bindings.number;
const defaults = bindings.defaults;
const get = paths.get;
const text = paths.text;
const rowKey = paths.rowKey;

fn json(a: Allocator, source: Str) !Value {
    return std.json.parseFromSliceLeaky(Value, a, source, .{ .allocate = .alloc_always });
}

const test_schema =
    \\{"type":"object","fields":{
    \\ "notes":{"type":"array","identity":true,"label":"name","items":{"type":"object","fields":{
    \\   "name":{"type":"string"},
    \\   "shift":{"title":"移调","type":"number","min":-12,"max":12,"default":2,"neutral":0,
    \\            "unit":"st","display":{"decimals":1,"plus":true,"sensitivity":0.1,"style":"dial"}},
    \\   "mute":{"type":"boolean"},
    \\   "mode":{"type":"string","enum":["legato","short"],"default":"short"}
    \\ }}},
    \\ "sample":{"type":"array","items":{"type":"integer"}},
    \\ "tempo":{"type":"integer","min":1,"max":240,"default":120}
    \\}}
;
const test_logic =
    \\{"notes":[
    \\ {"$id":"left","name":"A","shift":-2,"mute":true,"mode":"legato"},
    \\ {"$id":"right","name":"A","shift":3,"mute":false,"mode":"short"}
    \\],"sample":[1,2],"tempo":119}
;
const test_keys = [_]Str{ "left", "right" };

test "schema order, object keys, display preferences and relative vs absolute edits" {
    const t = std.testing;
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const schema = try json(a, test_schema);
    const logic = try json(a, test_logic);
    const root = try panel(a, .{ .schema = schema, .values = logic }, "", &.{});
    try t.expectEqual(3, root.len);
    try t.expectEqualStrings("[1,2]", try root[1].format(a));
    try t.expectEqual(.list, root[0].kind);
    try t.expectEqualStrings("right", root[0].rowAt(1).key);
    try t.expectEqualStrings("A", root[0].rowAt(1).label);
    try t.expectEqualStrings("2", try root[0].format(a));
    try t.expectEqual(.integer, root[2].kind);
    const notes = try panel(a, .{ .schema = schema, .values = logic }, "/notes", &test_keys);
    try t.expectEqual(4, notes.len);
    try t.expectEqual(.text, notes[0].kind);
    try t.expectEqualStrings("A", try notes[0].format(a));
    const shift = notes[1];
    try t.expectEqualStrings("移调", shift.title);
    try t.expectEqualStrings("dial", shift.display.style);
    try t.expectEqual(0.1, shift.display.sensitivity);
    try t.expect(shift.mixed);
    try t.expectEqualStrings("—", try shift.format(a));
    try t.expectEqualStrings("-1.0 … +4.0 st", try shift.previewFormat(a, 1));
    try t.expectEqualStrings("+12.0 st", try shift.previewFormat(a, 50));
    const drag = (try shift.patches(a, .{ .delta = 1 })).array.items;
    try t.expectEqual(2, drag.len);
    try t.expectEqualStrings("replace", drag[0].object.get("op").?.string);
    try t.expectEqualStrings("/notes/@left/shift", drag[0].object.get("path").?.string);
    try t.expectEqualStrings("/notes/@right/shift", drag[1].object.get("path").?.string);
    try t.expectEqual(-1, try number(drag[0].object.get("value").?));
    try t.expectEqual(4, try number(drag[1].object.get("value").?));
    const absolute = try shift.patches(a, .{ .absolute = .{ .integer = 1 } });
    try t.expectEqual(2, absolute.array.items.len);
    for (absolute.array.items) |p| try t.expectEqual(1, p.object.get("value").?.integer);
    const reset = try shift.patches(a, .reset);
    try t.expectEqual(2, shift.default.integer);
    for (reset.array.items) |p| try t.expectEqual(0, p.object.get("value").?.integer);
    try t.expectEqual(0, (try shift.patches(a, .cancel)).array.items.len);
    try t.expectEqual(0, (try shift.patches(a, .{ .delta = 0 })).array.items.len);
    try t.expectEqual(-2, logic.object.get("notes").?.array.items[0].object.get("shift").?.integer);
}

test "gesture outlives reordered frame, patch strings outlive gesture" {
    const t = std.testing;
    var commands = std.heap.ArenaAllocator.init(t.allocator);
    defer commands.deinit();
    const a = commands.allocator();
    const patches = blk: {
        var gesture = std.heap.ArenaAllocator.init(t.allocator);
        defer gesture.deinit();
        const g = gesture.allocator();
        var shift: Field = undefined;
        var mode: Field = undefined;
        {
            var frame = std.heap.ArenaAllocator.init(t.allocator);
            defer frame.deinit();
            const f = frame.allocator();
            const schema = try json(f, test_schema);
            const logic = try json(f, test_logic);
            const notes = try panel(f, .{ .schema = schema, .values = logic }, "/notes", &test_keys);
            shift = try notes[1].snapshot(g);
            mode = try notes[3].snapshot(g);
            const rows = logic.object.get("notes").?.array.items;
            std.mem.swap(Value, &rows[0], &rows[1]);
            const current = try panel(f, .{ .schema = schema, .values = logic }, "/notes", &.{"right"});
            try t.expectEqualStrings("+3.0 st", try current[1].format(f));
        }
        try t.expectEqualStrings("dial", shift.display.style);
        try t.expectEqualStrings("-1.0 … +4.0 st", try shift.previewFormat(g, 1));
        const drag = (try shift.patches(a, .{ .delta = 1 })).array.items;
        try t.expectEqualStrings("/notes/@left/shift", drag[0].object.get("path").?.string);
        try t.expectEqual(-1, try number(drag[0].object.get("value").?));
        try t.expectEqualStrings("/notes/@right/shift", drag[1].object.get("path").?.string);
        try t.expectEqual(4, try number(drag[1].object.get("value").?));
        try t.expectEqualStrings("legato", mode.value.string);
        break :blk try mode.patches(a, .{ .absolute = .{ .string = mode.options[0] } });
    };
    try t.expectEqual(1, patches.array.items.len);
    const patch = patches.array.items[0];
    try t.expectEqualStrings("/notes/@right/mode", patch.object.get("path").?.string);
    try t.expectEqualStrings("legato", patch.object.get("value").?.string);
}

test "typed input, no-ops and reset fallback" {
    const t = std.testing;
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const schema = try json(a, test_schema);
    const logic = try json(a, test_logic);
    const root = try panel(a, .{ .schema = schema, .values = logic }, "", &.{});
    const tempo = root[2];
    try t.expectEqualStrings("119", try tempo.format(a));
    try t.expectEqual(0, (try tempo.patches(a, .{ .delta = 0.3 })).array.items.len);
    try t.expectEqual(0, (try tempo.patches(a, .{ .absolute = .{ .float = 119 } })).array.items.len);
    const reset = (try tempo.patches(a, .reset)).array.items[0];
    try t.expectEqualStrings("/tempo", reset.object.get("path").?.string);
    try t.expectEqual(120, reset.object.get("value").?.integer);
    try t.expectEqualStrings("118", try tempo.previewFormat(a, -0.5));
    try t.expectEqualStrings("240", try tempo.previewFormat(a, 1e20));
    try t.expectError(error.OutOfRange, tempo.patches(a, .{ .absolute = .{ .integer = -3 } }));
    try t.expectError(error.InvalidValue, tempo.patches(a, .{ .absolute = .{ .float = 55.5 } }));
    try t.expectError(error.InvalidValue, tempo.patches(a, .{ .delta = std.math.inf(f64) }));
    try t.expectError(error.InvalidEdit, root[0].patches(a, .reset));

    const notes = try panel(a, .{ .schema = schema, .values = logic }, "/notes", &test_keys);
    const mute = notes[2];
    try t.expect(mute.mixed and notes[3].mixed);
    const on = try mute.patches(a, .{ .absolute = .{ .bool = true } });
    try t.expectEqual(1, on.array.items.len);
    try t.expectEqualStrings("/notes/@right/mute", on.array.items[0].object.get("path").?.string);
    try t.expectError(error.InvalidEdit, mute.patches(a, .{ .delta = 1 }));
    try t.expectError(error.InvalidValue, mute.patches(a, .{ .absolute = .{ .integer = 1 } }));
    try t.expectError(error.InvalidValue, notes[3].patches(a, .{ .absolute = .{ .string = "absent" } }));
    const one = try panel(a, .{ .schema = schema, .values = logic }, "/notes", &.{"left"});
    try t.expectEqualStrings("On", try one[2].format(a));
    try t.expectEqualStrings("legato", try one[3].format(a));
    var custom = one[1];
    custom.display = .{ .decimals = 0 };
    try t.expectEqualStrings("-2 st", try custom.format(a));
    const precise = (try custom.patches(a, .{ .delta = 0.25 })).array.items[0];
    try t.expectEqual(-1.75, precise.object.get("value").?.float);
}

test "invalid or stale selections never fall back to position" {
    const t = std.testing;
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const schema = try json(a, test_schema);
    const logic = try json(a, test_logic);
    try t.expectEqual(0, (try panel(a, .{ .schema = schema, .values = logic }, "/notes", &.{})).len);
    try t.expectError(error.DuplicateKey, panel(a, .{ .schema = schema, .values = logic }, "/notes", &.{ "left", "left" }));
    try t.expectError(error.MissingTarget, panel(a, .{ .schema = schema, .values = logic }, "/notes", &.{ "right", "gone" }));
    try t.expectError(error.InvalidPath, panel(a, .{ .schema = schema, .values = logic }, "/notes/0", &.{}));
    try t.expectError(error.InvalidPath, panel(a, .{ .schema = schema, .values = logic }, "/sample", &.{"0"}));
    const rows = logic.object.get("notes").?.array.items;
    try rows[0].object.put(a, "$id", .{ .string = "right" });
    try t.expectError(error.DuplicateKey, panel(a, .{ .schema = schema, .values = logic }, "/notes", &.{"right"}));
    try t.expectError(error.DuplicateKey, panel(a, .{ .schema = schema, .values = logic }, "", &.{}));
    try rows[0].object.put(a, "$id", .{ .string = "bad/key" });
    try t.expectError(error.InvalidKey, panel(a, .{ .schema = schema, .values = logic }, "", &.{}));
}

test "nested lists scope the same row key by stable parent" {
    const t = std.testing;
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const schema = try json(a,
        \\{"type":"object","fields":{
        \\ "tracks":{"type":"array","identity":true,"items":{"type":"object","fields":{
        \\   "clips":{"type":"array","identity":true,"items":{"type":"object","fields":{
        \\     "start":{"type":"number","unit":"s"}
        \\   }}}
        \\ }}}
        \\}}
    );
    const logic = try json(a,
        \\{"tracks":[{"$id":"piano","clips":[{"$id":"a","start":1},{"$id":"b","start":2}]},
        \\           {"$id":"vocal","clips":[{"$id":"a","start":8.25}]}]}
    );
    const source = Logic{ .schema = schema, .values = logic };
    const selected = "/tracks/@vocal/clips";
    // The layout's count and the editor's targets must follow the same parent.
    try t.expectEqualStrings("vocal", bindings.ancestorKey(selected, "/tracks").?);
    try t.expect(bindings.ancestorKey(selected, "/track") == null);
    try t.expectEqual(@as(?usize, 1), try bindings.rowCount(a, source, "/tracks/@/clips", selected, &.{"a"}));
    try t.expectEqual(@as(?usize, 2), try bindings.rowCount(a, source, "/tracks/@/clips", "/tracks/@piano/clips", &.{"a"}));
    try t.expect((try bindings.rowCount(a, source, "/tracks/@/clips", "", &.{})) == null);
    try t.expectError(error.MissingTarget, bindings.rowCount(a, source, "/tracks/@/clips", "/tracks/@gone/clips", &.{"a"}));
    const fields = try panel(a, source, selected, &.{"a"});
    try t.expectEqualStrings("8.25 s", try fields[0].format(a));
    const patch = (try fields[0].patches(a, .{ .delta = 1 })).array.items[0];
    try t.expectEqualStrings("/tracks/@vocal/clips/@a/start", patch.object.get("path").?.string);
    try t.expectEqual(9.25, patch.object.get("value").?.float);
}

test "integer values preserve all 64 bits during selection, display and drag" {
    const t = std.testing;
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const schema = try json(a,
        \\{"type":"object","fields":{"n":{"type":"integer","max":9223372036854775806}}}
    );
    const logic = try json(a,
        \\{"n":9223372036854775805}
    );
    const n = (try panel(a, .{ .schema = schema, .values = logic }, "", &.{}))[0];
    try t.expectEqualStrings("9223372036854775805", try n.format(a));
    try t.expectEqualStrings("9223372036854775806", try n.previewFormat(a, 1));
    const patch = (try n.patches(a, .{ .delta = 1 })).array.items[0];
    try t.expectEqual(9223372036854775806, patch.object.get("value").?.integer);
    try t.expectError(error.OutOfRange, n.patches(a, .{ .absolute = .{ .integer = std.math.maxInt(i64) } }));
}

test "a supplied initial value can be edited even without a usable implicit default" {
    const t = std.testing;
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const schema = try json(a,
        \\{"type":"object","fields":{
        \\ "tempo":{"type":"integer","min":1,"display":{"decimals":1.0}},
        \\ "mode":{"type":"string","enum":["a","b"]},
        \\ "gain":{"type":"number","min":0.01,"neutral":1}
        \\}}
    );
    const values = try json(a,
        \\{"tempo":60,"mode":"a","gain":0.5}
    );
    const fields = try panel(a, .{ .schema = schema, .values = values }, "", &.{});
    try t.expectEqualStrings("60.0", try fields[0].format(a));
    try t.expect(!fields[0].canReset() and !fields[1].canReset() and fields[2].canReset());
    try t.expectError(error.OutOfRange, fields[0].patches(a, .reset));
    try t.expectError(error.InvalidValue, fields[1].patches(a, .reset));
    try t.expectEqual(1, (try fields[2].patches(a, .reset)).array.items[0].object.get("value").?.integer);
    try t.expectEqual(1, (try fields[1].patches(a, .{ .absolute = .{ .string = "b" } })).array.items.len);
}

test "a runtime layout resolves the observer's selected rows once, including text and nested fields" {
    const t = std.testing;
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const schema = try json(a,
        \\{"type":"object","fields":{"section":{"type":"object","title":"段落","fields":{
        \\ "notes":{"type":"array","identity":true,"label":"name","items":{"type":"object","fields":{
        \\  "name":{"type":"string"},"style":{"type":"object","fields":{
        \\   "size":{"type":"integer","description":"大小","min":1,"default":12}
        \\  }}
        \\ }}}
        \\}}}}
    );
    const logic = try json(a,
        \\{"section":{"notes":[{"$id":"a","name":"一","style":{"size":10}},{"$id":"b","name":"二","style":{"size":12}}]}}
    );
    const path = "/section/notes";
    const root = try panel(a, .{ .schema = schema, .values = logic }, "", &.{});
    try t.expectEqualStrings("段落 / notes", root[0].title);
    try t.expectEqualStrings(path, root[0].path);
    const keys = &[_]Str{ "b", "a" };
    const caption = (try fieldAt(a, .{ .schema = schema, .values = logic }, path ++ "/@/name", path, keys)).?;
    try t.expect(caption.mixed and caption.changed());
    const raw = "  空 格 \n";
    const updates = (try caption.patches(a, .{ .absolute = try caption.parseInput(a, raw) })).array.items;
    try t.expectEqual(2, updates.len);
    try t.expectEqualStrings(path ++ "/@b/name", text(updates[0], "path", ""));
    try t.expectEqualStrings(path ++ "/@a/name", text(updates[1], "path", ""));
    for (updates) |patch| try t.expectEqualStrings(raw, text(patch, "value", ""));
    const sizes = (try fieldAt(a, .{ .schema = schema, .values = logic }, path ++ "/@/style/size", path, keys)).?;
    try t.expectEqualStrings("大小", sizes.description);
    try t.expectEqualStrings(path ++ "/@a/style/size", sizes.targets[1].path);
    const single = (try fieldAt(a, .{ .schema = schema, .values = logic }, path ++ "/@b/style/size", "/other", &.{})).?;
    try t.expect(!single.changed());
    try t.expectEqual(12, single.value.integer);
    try t.expect(try fieldAt(a, .{ .schema = schema, .values = logic }, path ++ "/@/name", path, &.{}) == null);
    try t.expect(try fieldAt(a, .{ .schema = schema, .values = logic }, path ++ "/@/name", "/other", keys) == null);
    try t.expectError(error.InvalidPath, fieldAt(a, .{ .schema = schema, .values = logic }, path ++ "/0/name", path, keys));
    try t.expectError(error.MissingTarget, fieldAt(a, .{ .schema = schema, .values = logic }, path ++ "/@/name", path, &.{ "a", "gone" }));
}

test "positional arrays round-trip as JSON, indexed fields preserve positions" {
    const t = std.testing;
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const schema = try json(a,
        \\{"type":"object","fields":{"points":{"type":"array","minItems":1,"maxItems":2,
        \\ "items":{"type":"object","fields":{"x":{"type":"number"},"y":{"type":"number"}}}}}}
    );
    const logic = try json(a,
        \\{"points":[{"x":2,"y":3}]}
    );
    const points = try (try fieldAt(a, .{ .schema = schema, .values = logic }, "/points", "", &.{})).?.snapshot(a);
    try t.expectEqual(.text, points.kind);
    try t.expect(!points.canReset());
    const raw = try points.format(a);
    try t.expectEqualStrings("[{\"x\":2,\"y\":3}]", raw);
    const identical = try points.parseInput(a, raw);
    try t.expectEqual(0, (try points.patches(a, .{ .absolute = identical })).array.items.len);
    const added = try points.parseInput(a, "[{\"x\":3,\"y\":4}]");
    const out = (try points.patches(a, .{ .absolute = added })).array.items[0];
    try t.expectEqual(3, get(get(out, "value").?.array.items[0], "x").?.integer);
    try t.expectError(error.OutOfRange, points.parseInput(a, "[]"));
    try t.expectError(error.InvalidValue, points.parseInput(a, "{}"));
    const x = (try fieldAt(a, .{ .schema = schema, .values = logic }, "/points/0/x", "", &.{})).?;
    try t.expectEqualStrings("/points/0/x", x.path);
    try t.expectEqual(3.5, (try x.parseInput(a, "+3.5")).float);
    try t.expectError(error.InvalidPath, fieldAt(a, .{ .schema = schema, .values = logic }, "/points/00/x", "", &.{}));
    try t.expectError(error.MissingTarget, fieldAt(a, .{ .schema = schema, .values = logic }, "/points/1/x", "", &.{}));
}

test "action defaults include placeholders, reference keys and local prerequisite paths" {
    const t = std.testing;
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const schema = try json(a,
        \\{"type":"object","fields":{
        \\ "source":{"type":"ref","format":"test.sound","required":true},
        \\ "sample":{"type":"asset"},
        \\ "track":{"type":"local","target":"/tracks","required":true},
        \\ "clip":{"type":"local","target":"/tracks/{track}/clips"},
        \\ "take":{"type":"member","source":"source","collection":"takes","required":true},
        \\ "options":{"type":"object","default":{"name":"preset"},"fields":{
        \\   "name":{"type":"string","default":"demo"},"mute":{"type":"boolean","default":true},
        \\   "style":{"type":"string","enum":["a","b"],"default":"b"}
        \\ }}
        \\}}
    );
    const values = try defaults(a, schema);
    const fields = try panel(a, .{ .schema = schema, .values = values }, "", &.{});
    try t.expectEqual(8, fields.len);
    try t.expectEqual(0, fields[0].value.integer);
    try t.expectEqualStrings("ref", fields[0].type_name);
    try t.expect(!fields[0].canReset());
    try t.expectError(error.OutOfRange, fields[0].parseInput(a, "0"));
    try t.expectError(error.InvalidEdit, fields[0].patches(a, .{ .delta = 1 }));
    try t.expectEqual(9007199254740991, (try fields[0].parseInput(a, "9007199254740991")).integer);
    try t.expectEqual(0, fields[1].value.integer);
    try t.expect(fields[1].canReset());
    try t.expectError(error.OutOfRange, fields[1].parseInput(a, "9007199254740992"));
    try t.expectEqualStrings("", fields[2].value.string);
    try t.expectEqualStrings("/tracks", fields[2].target);
    try t.expectEqualStrings("", fields[3].target);
    try t.expectEqualStrings("track", fields[3].prerequisite);
    try t.expectEqualStrings("source", fields[4].prerequisite);
    try t.expectEqualStrings("", fields[4].value.string);
    try t.expectError(error.InvalidKey, fields[4].parseInput(a, "bad/key"));
    try t.expectEqualStrings("solo-1", (try fields[4].parseInput(a, "solo-1")).string);
    try t.expectEqualStrings("preset", fields[5].value.string);
    try t.expect(fields[6].value.bool and !(try fields[6].parseInput(a, "false")).bool);
    try t.expectEqualStrings("a", (try fields[7].parseInput(a, "a")).string);
    var populated = values;
    try populated.object.put(a, "track", .{ .string = "vocal" });
    const clip = (try fieldAt(a, .{ .schema = schema, .values = populated }, "/clip", "", &.{})).?;
    try t.expectEqualStrings("/tracks/@vocal/clips", clip.target);
}

test "list edits honor the observed keys, carry no generated key on append and keep groups together" {
    const t = std.testing;
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const list = blk: {
        var frame = std.heap.ArenaAllocator.init(t.allocator);
        defer frame.deinit();
        const f = frame.allocator();
        const schema = try json(f,
            \\{"type":"object","fields":{"tracks":{"type":"array","identity":true,"minItems":1,"maxItems":5,
            \\ "items":{"type":"object","default":{"title":"new"},"fields":{"title":{"type":"string"}}}}}}
        );
        const values = try json(f,
            \\{"tracks":[{"$id":"a","title":"a"},{"$id":"b","title":"b"},{"$id":"c","title":"c"},{"$id":"d","title":"d"}]}
        );
        const current = (try fieldAt(f, .{ .schema = schema, .values = values }, "/tracks", "", &.{})).?;
        const press = try current.snapshot(a);
        std.mem.swap(Value, &current.value.array.items[0], &current.value.array.items[3]);
        break :blk press;
    };
    const add = (try list.listPatches(a, &.{}, .add)).array.items[0];
    try t.expectEqualStrings("/tracks/-", text(add, "path", ""));
    const blank = get(add, "value").?;
    try t.expectEqualStrings("new", text(blank, "title", ""));
    try t.expect(get(blank, "$id") == null);
    const keys = &[_]Str{ "c", "b" };
    const remove = (try list.listPatches(a, keys, .remove)).array.items;
    try t.expectEqual(2, remove.len);
    try t.expectEqualStrings("remove", text(remove[0], "op", ""));
    try t.expectEqualStrings("/tracks/@c", text(remove[0], "path", ""));
    try t.expectEqualStrings("/tracks/@b", text(remove[1], "path", ""));
    try t.expect(get(remove[0], "value") == null);
    for ([_]ListEdit{ .up, .down }, [_]Str{ "bcad", "adbc" }) |edit, expected| {
        const moved = (try list.listPatches(a, keys, edit)).array.items;
        try t.expectEqual(1, moved.len);
        try t.expectEqualStrings("replace", text(moved[0], "op", ""));
        try t.expectEqualStrings("/tracks", text(moved[0], "path", ""));
        for (get(moved[0], "value").?.array.items, expected) |row, ch| {
            try t.expectEqual(ch, (try rowKey(row))[0]);
            try t.expectEqual(ch, text(row, "title", "")[0]);
        }
    }
    try t.expectEqualStrings("a", try rowKey(list.value.array.items[0]));
    try t.expectEqual(0, (try list.listPatches(a, &.{"a"}, .up)).array.items.len);
    try t.expectEqual(0, (try list.listPatches(a, &.{"d"}, .down)).array.items.len);
    try t.expectError(error.OutOfRange, list.listPatches(a, &.{ "a", "b", "c", "d" }, .remove));
    try t.expectError(error.MissingTarget, list.listPatches(a, &.{ "a", "gone" }, .up));
    try t.expectError(error.DuplicateKey, list.listPatches(a, &.{ "a", "a" }, .down));
}

test "view and action selectors use sibling form values and composition rows, including repeated child keys" {
    const t = std.testing;
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const logic = Logic{
        .schema = try json(a,
            \\{"type":"object","fields":{
            \\ "tracks":{"type":"array","identity":true,"label":"name","items":{"type":"object","fields":{
            \\   "name":{"type":"string"},
            \\   "clips":{"type":"array","identity":true,"label":"name","items":{"type":"object","fields":{
            \\     "name":{"type":"string"},"gain":{"type":"number"}
            \\   }}}
            \\ }}}
            \\}}
        ),
        .values = try json(a,
            \\{"tracks":[{"$id":"piano","name":"same","clips":[{"$id":"x","name":"first","gain":1}]},
            \\           {"$id":"vocal","name":"same","clips":[{"$id":"x","name":"second","gain":2}]}]}
        ),
    };
    const form = try json(a,
        \\{"type":"object","fields":{
        \\ "track":{"type":"string"},
        \\ "picks":{"type":"array","identity":true,"items":{"type":"object","fields":{
        \\   "track":{"type":"local","target":"/tracks"},
        \\   "clip":{"type":"local","target":"/tracks/{track}/clips","required":true},
        \\   "note":{"type":"local","target":"/tracks/{track}/clips/{clip}/notes"}
        \\ }}}
        \\}}
    );
    const selections = try json(a,
        \\{"track":"decoy","picks":[{"$id":"a","track":"piano","clip":"x","note":"n"},
        \\                         {"$id":"b","track":"vocal","clip":"x","note":"n"}]}
    );
    const clip = (try fieldAt(a, .{ .schema = form, .values = selections }, "/picks/@b/clip", "", &.{})).?;
    const choices = try logic.candidates(a, clip);
    try t.expectEqualStrings("/tracks/@vocal/clips", choices.target);
    try t.expectEqualStrings("second", choices.rows[0].label);
    try t.expectEqualStrings("x", choices.options[0]);
    try t.expectEqual(1, choices.options.len);
    const multi = try panel(a, .{ .schema = form, .values = selections }, "/picks", &.{ "a", "b" });
    const mixed = try logic.candidates(a, multi[1]);
    try t.expectEqualStrings("clip", multi[2].prerequisite);
    try t.expectEqual(LocalIssue.mixed_parents, mixed.local_issue);
    try t.expectEqual(0, mixed.options.len);
    const edit = try (try multi[0].snapshot(a)).patches(a, .{ .absolute = .{ .string = "vocal" } });
    try t.expectEqual(3, edit.array.items.len);
    for (edit.array.items, [_]Str{ "/picks/@a/track", "/picks/@a/clip", "/picks/@a/note" }, 0..) |patch, path, i| {
        try t.expectEqualStrings(path, text(patch, "path", ""));
        try t.expectEqualStrings(if (i == 0) "vocal" else "", text(patch, "value", "missing"));
    }

    // A scoped parent remains visible after selecting one of its children.
    const path = "/tracks/@/clips/@/gain";
    const selection = "/tracks/@vocal/clips";
    const nested = (try fieldAt(a, logic, path, selection, &.{"x"})).?;
    try t.expectEqualStrings("/tracks/@vocal/clips/@x/gain", nested.path);
    try t.expectEqual(2, nested.value.integer);
    try t.expect((try fieldAt(a, logic, path, "/tracks", &.{"vocal"})) == null);
    try t.expect((try fieldAt(a, logic, path, "/tracks2/@vocal/clips", &.{"x"})) == null);
    try t.expectError(error.MissingTarget, fieldAt(a, logic, path, "/tracks/@deleted/clips", &.{"x"}));
    std.mem.swap(Value, &logic.values.object.get("tracks").?.array.items[0], &logic.values.object.get("tracks").?.array.items[1]);
    const moved = (try fieldAt(a, logic, path, selection, &.{"x"})).?;
    try t.expectEqualStrings(nested.path, moved.path);
    try t.expectEqual(2, moved.value.integer);
    try t.expectEqualStrings("second", (try logic.candidates(a, clip)).rows[0].label);
    logic.values.object.get("tracks").?.array.items[0].object.getPtr("$id").?.* = .{ .string = "new" };
    const gone = try logic.candidates(a, clip);
    try t.expectEqual(LocalIssue.missing_parent, gone.local_issue);
    try t.expectEqual(0, gone.options.len);
}

test "a root connection captures absolute member paths under stable keys" {
    const t = std.testing;
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const logic = Logic{
        .schema = try json(a,
            \\{"type":"object","fields":{
            \\ "input":{"type":"ref","format":"test.rows"},
            \\ "rows":{"type":"array","identity":true,"items":{"type":"object","fields":{
            \\   "member":{"type":"member","source":"/input","collection":"rows"},
            \\   "name":{"type":"string"}
            \\ }}}
            \\}}
        ),
        .values = try json(a,
            \\{"input":1,"rows":[{"$id":"a","name":"a","member":"same"},{"$id":"b","name":"b","member":""}]}
        ),
    };
    const input = (try fieldAt(a, logic, "/input", "", &.{})).?;
    const captured = try (try logic.prepareRef(a, input)).snapshot(a);
    const changes = (try captured.patches(a, .{ .absolute = try input.menuValue("2") })).array.items;
    try t.expectEqual(2, changes.len);
    try t.expectEqual(2, changes[0].object.get("value").?.integer);
    try t.expectEqualStrings("/rows/@a/member", text(changes[1], "path", ""));
    try t.expectEqualStrings("", text(changes[1], "value", "missing"));
}
