// Helpers for borrowed JSON. Only mutate maps that belong to the current request.
const std = @import("std");
pub const V = std.json.Value;
pub const A = std.mem.Allocator;
pub const S = []const u8;

pub fn eq(a: S, b: S) bool {
    return std.mem.eql(u8, a, b);
}
pub fn get(v: V, k: S) ?V {
    return if (v == .object) v.object.get(k) else null;
}
pub fn field(v: V, k: S) !V {
    return get(v, k) orelse error.MissingField;
}
pub fn text(v: V) !S {
    return if (v == .string) v.string else error.ExpectedString;
}
pub fn str(v: V, k: S) !S {
    return text(try field(v, k));
}
pub fn number(v: V) !i64 {
    return switch (v) {
        .integer => v.integer,
        .float => |f| if (@trunc(f) == f and @abs(f) <= 9007199254740991.0) @intFromFloat(f) else error.ExpectedInteger,
        else => error.ExpectedInteger,
    };
}
pub fn list(v: V) ![]const V {
    return if (v == .array) v.array.items else error.ExpectedArray;
}
