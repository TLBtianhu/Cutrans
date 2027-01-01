// Helpers for borrowed JSON. Only mutate maps that belong to the current request.
const std = @import("std");
const common = @import("validator/values.zig");
pub const V = common.V;
pub const A = common.A;
pub const S = common.S;
pub const eq = common.eq;
pub const get = common.get;
pub const field = common.field;
pub const text = common.text;
pub const str = common.str;
pub const number = common.number;
pub const list = common.list;
pub const empty: V = .{ .object = .empty };

pub fn id(v: V) !i64 {
    const n = try number(v);
    if (n <= 0 or n > 9007199254740991) return error.InvalidId;
    return n;
}
pub fn int(n: i64) V {
    return .{ .integer = n };
}
pub fn string(s: S) V {
    return .{ .string = s };
}
pub fn key(a: A, n: i64) !S {
    return a.print("{d}", .{n});
}
pub fn comp(a: A, snapshot: V, n: i64) !V {
    return get(try field(snapshot, "comps"), try key(a, n)) orelse error.MissingComposition;
}
pub fn obj(a: A, entries: anytype) !V {
    var v = empty;
    inline for (@typeInfo(@TypeOf(entries)).@"struct".field_names) |name|
        try v.object.put(a, name, @as(V, @field(entries, name)));
    return v;
}
pub fn copy(a: A, v: V) !V {
    if (v != .object) return error.ExpectedObject;
    return .{ .object = try v.object.clone(a) };
}
/// Deep copy into an arena when a value must outlive its request or frame.
pub fn clone(a: A, value: V) A.Error!V {
    switch (value) {
        .object => {
            var out = empty;
            try out.object.ensureTotalCapacity(a, value.object.count());
            for (value.object.keys(), value.object.values()) |name, child|
                out.object.putAssumeCapacity(try a.dupe(u8, name), try clone(a, child));
            return out;
        },
        .array => {
            var out = try std.json.Array.initCapacity(a, value.array.items.len);
            for (value.array.items) |child| out.appendAssumeCapacity(try clone(a, child));
            return .{ .array = out };
        },
        .string => return string(try a.dupe(u8, value.string)),
        .number_string => return .{ .number_string = try a.dupe(u8, value.number_string) },
        else => return value,
    }
}
pub fn has(v: V, s: S) bool {
    if (v == .string) return eq(s, v.string);
    if (v == .array) for (v.array.items) |x| {
        if (x == .string and eq(x.string, s)) return true;
    };
    return false;
}

/// When missing and explicit null are equivalent for the caller.
pub fn valueOrNull(v: V, key_name: S) V {
    return get(v, key_name) orelse .null;
}

pub fn optionalString(v: V, k: S) !S {
    return if (get(v, k)) |value| text(value) else "";
}
