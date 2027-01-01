//! Persist the complete origin of a public collection. A selector can
//! change meaning even when its direct source and terminal key are unchanged.
const std = @import("std");
const j = @import("../values.zig");
const catalog = @import("../registry/catalog.zig");
const schema = @import("../validator/schema.zig");
const V = j.V;

pub fn chain(a: j.A, snapshot: V, modules: anytype, id: i64, collection: j.S) !V {
    var ids = std.json.Array.init(a);
    if (id != 0) {
        const resolved = catalog.resolve(a, snapshot, modules, id, collection) catch |err| switch (err) {
            // A union ref may be connected to a format without this
            // collection. Its corresponding selector must then be empty.
            error.MissingCollection => null,
            else => return err,
        };
        if (resolved) |origin| {
            const path = try origin.chain(a);
            try ids.ensureTotalCapacity(path.len);
            for (path) |n| ids.appendAssumeCapacity(j.int(n));
            return .{ .array = ids };
        }
    }
    try ids.append(j.int(id));
    return .{ .array = ids };
}

pub fn checkChain(value: V, allow_zero: bool) !void {
    const ids = try j.list(value);
    if (ids.len == 0) return error.InvalidMemberSource;
    if (allow_zero and ids.len == 1 and try j.number(ids[0]) == 0) return;
    for (ids) |id| _ = try j.id(id);
}

pub fn checkEditor(refs: V) !void {
    if (refs != .object) return error.ExpectedObject;
    for (refs.object.keys(), refs.object.values()) |key, ids| {
        const i = std.mem.findScalar(u8, key, '#') orelse return error.InvalidMemberSource;
        if (i < 2 or key[0] != '/' or !schema.fieldName(key[1..i]) or !schema.fieldName(key[i + 1 ..]))
            return error.InvalidMemberSource;
        try checkChain(ids, true);
    }
}
