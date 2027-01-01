//! View bindings are resolved only for the current target. One schema comes
//! from the provider, one value from the mounted view. A private, unmounted
//! editor uses the same schema and simply owns all of its settings.
const std = @import("std");
const j = @import("../values.zig");
const views = @import("views.zig");
const merge = @import("../editing/merge.zig");
const Modules = @import("../registry/modules.zig").Modules;
const A = j.A;
const S = j.S;
const V = j.V;

pub fn declarations(modules: *const Modules, full: S) V {
    const delim = std.mem.findScalar(u8, full, '/') orelse return j.empty;
    const m = modules.manifest(full[0..delim]) orelse return j.empty;
    const editors = j.get(m, "editors") orelse return j.empty;
    const entry = j.get(editors, full[delim + 1 ..]) orelse return j.empty;
    return j.get(entry, "bindings") orelse j.empty;
}

pub fn expanded(a: A, modules: *const Modules, entry: V) !V {
    const spec = try j.field(entry, "schema");
    const bindings = j.get(entry, "bindings") orelse return spec;
    var result = try j.copy(a, spec);
    var fields = try j.copy(a, try j.field(spec, "fields"));
    for (bindings.object.keys(), bindings.object.values()) |name, binding| {
        const key = try j.str(binding, "type");
        try fields.object.put(a, name, try views.stateSchema(modules, key));
    }
    try result.object.put(a, "fields", fields);
    return result;
}

/// Observe only the private scalar fields used to select layout hints.
/// A cursor move, an unrelated tool or an uncommitted gesture must not
/// rebuild the workspace. Both identifiers and choices outlive the call.
pub const Presentation = struct {
    editor: S = "",
    choices: []const Choice = &.{},

    const Choice = struct {
        field: S,
        initial: S,
        selected: S,

        fn key(v: V) S {
            return switch (v) {
                .bool => if (v.bool) "true" else "false",
                .string => v.string,
                else => unreachable, // checked by the manifest and settings schema
            };
        }

        fn read(self: Choice, settings: V) S {
            return if (j.get(settings, self.field)) |v| key(v) else self.initial;
        }
    };

    pub fn matches(self: Presentation, settings: V) bool {
        for (self.choices) |choice| {
            if (!j.eq(choice.selected, choice.read(settings))) return false;
        }
        return true;
    }

    pub fn clone(self: Presentation, a: A) !Presentation {
        if (self.choices.len == 0) return .{};
        const choices = try a.alloc(Choice, self.choices.len);
        for (choices, self.choices) |*dest, src| dest.* = .{
            .field = try a.dupe(u8, src.field),
            .initial = try a.dupe(u8, src.initial),
            .selected = try a.dupe(u8, src.selected),
        };
        return .{ .editor = try a.dupe(u8, self.editor), .choices = choices };
    }

    pub fn resolve(self: *Presentation, a: A, editor: S, entry: V, settings: V) !V {
        self.* = .{};
        const hints = j.get(entry, "presentation") orelse return j.empty;
        var result = try j.copy(a, hints);
        var choices: std.ArrayList(Choice) = .empty;
        for (result.object.values()) |*hint| {
            const cases = j.get(hint.*, "cases") orelse continue;
            const name = try j.str(hint.*, "field");
            const fields = try j.field(try j.field(entry, "schema"), "fields");
            const spec = try j.field(fields, name);
            const initial = if (j.get(spec, "default")) |v|
                Choice.key(v)
            else if (j.eq(try j.str(spec, "type"), "boolean")) "false" else "";
            var choice = Choice{ .field = name, .initial = initial, .selected = "" };
            choice.selected = choice.read(settings);
            hint.* = try j.field(cases, choice.selected);
            try choices.append(a, choice);
        }
        if (choices.items.len != 0) self.* = try (Presentation{ .editor = editor, .choices = choices.items }).clone(a);
        return result;
    }
};

test "layout tracks only active private presentation choices" {
    const t = std.testing;
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const spec = try std.json.parseFromSliceLeaky(V, a,
        \\{"schema":{"fields":{"tool":{"type":"string","default":"move"},"grid":{"type":"boolean"}}},
        \\"presentation":{"paint":{"field":"tool","cases":{"move":"here","edit":"there"}},
        \\"legend":{"field":"grid","cases":{"true":1,"false":2}},"icon":"mark"}}
    , .{});
    var watch: Presentation = .{};
    const first = try watch.resolve(a, "demo/main", spec, j.empty);
    try t.expectEqualStrings("here", try j.str(first, "paint"));
    try t.expectEqualStrings("mark", try j.str(first, "icon"));
    try t.expectEqual(2, try j.number(try j.field(first, "legend")));
    var values = try j.obj(a, .{ .tool = j.string("move"), .grid = V{ .bool = false }, .amount = j.int(5) });
    try t.expect(watch.matches(values));
    try values.object.put(a, "tool", j.string("edit"));
    try t.expect(!watch.matches(values));
    const second = try watch.resolve(a, "demo/main", spec, values);
    try t.expectEqualStrings("there", try j.str(second, "paint"));
    try values.object.put(a, "grid", .{ .bool = true });
    try t.expect(!watch.matches(values));
}

/// Preserve an omitted binding while private fields follow their usual schema
/// rules. This allows a standalone tools panel to send only private settings.
pub fn inherit(a: A, entry: V, before: V, supplied: V) !V {
    const bindings = j.get(entry, "bindings") orelse return supplied;
    var result = try j.copy(a, supplied);
    for (bindings.object.keys()) |name| {
        if (result.object.contains(name)) continue;
        if (j.get(before, name)) |value| try result.object.put(a, name, value);
    }
    return result;
}

pub fn uses(bindings: V, changes: V) bool {
    for (bindings.object.values()) |binding| {
        const key = j.str(binding, "instance") catch continue;
        if (changes.object.contains(key)) return true;
    }
    return false;
}

/// Missing instances get schema defaults during normalization. Never retain
/// the borrowed result across a session unlock.
pub fn read(a: A, bindings: V, settings: V, states: ?V) !V {
    const src = states orelse return settings;
    if (bindings.object.count() == 0) return settings;
    var value = try j.copy(a, settings);
    for (bindings.object.keys(), bindings.object.values()) |name, binding| {
        const key = try j.str(binding, "instance");
        const state = j.get(src, key) orelse continue;
        if (!j.eq(try j.str(state, "type"), try j.str(binding, "type"))) return error.ViewTypeMismatch;
        try value.object.put(a, name, try j.field(state, "value"));
    }
    return value;
}

/// Reconstitute the private settings and a minimal instance patch. Both the
/// candidate value and its baseline have already passed expanded validation.
pub const Split = struct {
    private: V,
    changes: V = j.empty,
};

pub fn split(a: A, bindings: V, shared: bool, normalized: V, before: ?V) !Split {
    if (!shared or bindings.object.count() == 0) return .{ .private = normalized };
    var result = Split{ .private = try j.copy(a, normalized) };
    for (bindings.object.keys(), bindings.object.values()) |name, binding| {
        const value = try j.field(normalized, name);
        _ = result.private.object.orderedRemove(name);
        const prior = before orelse continue;
        if (j.get(prior, name)) |old| if (merge.equal(value, old)) continue;
        const key = try j.str(binding, "instance");
        try result.changes.object.put(a, key, try j.obj(a, .{ .type = try j.field(binding, "type"), .value = value }));
    }
    return result;
}
