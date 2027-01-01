//! The JSON depth limit, text representation and document identifiers
//! are shared by CUT and VIEW. Neither owns the other's file or history.
const std = @import("std");
const j = @import("values.zig");
const sameStorage = @import("validator/schema.zig").sameStorage;
const A = j.A;
const V = j.V;
const get = j.valueOrNull;

// std.json.Stringify checks nesting to 256 levels. Reject deeper inputs before
// comparing or writing them, including inputs loaded directly from disk.
pub fn checkDepth(v: V, depth: usize) !void {
    return checkChanges(v, depth, .null);
}

// Only a pinned, previously checked snapshot at exactly the same depth
// supplies this proof. No draft or deserialized value can opt into it.
pub fn checkChanges(v: V, depth: usize, before: V) !void {
    if (sameStorage(v, before)) return;
    const items = switch (v) {
        .object => v.object.values(),
        .array => v.array.items,
        .float => return if (std.math.isFinite(v.float)) {} else error.InvalidNumber,
        else => return,
    };
    if (depth == 256) return error.TooDeep;
    for (items, 0..) |child, i| {
        const old = if (v == .object and before == .object) get(before, v.object.keys()[i]) else V.null;
        try checkChanges(child, depth + 1, old);
    }
}

/// CUT and VIEW share a text encoding. Their schemas, histories and
/// persistence policy remain independent.
pub fn documentText(a: A, value: anytype) ![]u8 {
    var out: std.Io.Writer.Allocating = .init(a);
    errdefer out.deinit();
    try std.json.Stringify.value(value, .{ .whitespace = .indent_1 }, &out.writer);
    try out.writer.writeByte('\n');
    return out.toOwnedSlice();
}

pub const Id = [36]u8;

pub fn newId(io: std.Io) Id {
    var raw: [16]u8 = undefined;
    io.random(&raw);
    raw[6] = raw[6] & 0x0f | 0x40;
    raw[8] = raw[8] & 0x3f | 0x80;
    const hex = std.fmt.bytesToHex(raw, .lower);
    return (hex[0..8] ++ "-" ++ hex[8..12] ++ "-" ++ hex[12..16] ++ "-" ++ hex[16..20] ++ "-" ++ hex[20..32]).*;
}

pub fn validId(v: V) !Id {
    if (v != .string or v.string.len != 36) return error.InvalidEnvironment;
    for (v.string, 0..) |ch, i| {
        const dash = i == 8 or i == 13 or i == 18 or i == 23;
        if (if (dash) ch != '-' else !std.ascii.isDigit(ch) and (ch < 'a' or ch > 'f')) return error.InvalidEnvironment;
    }
    return v.string[0..36].*;
}
