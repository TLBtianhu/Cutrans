//! The little arithmetic the loudness meter needs.
const std = @import("std");
pub const pi = std.math.pi;
pub const Pair = @Vector(2, f64);
pub const zero: Pair = @splat(0);
pub inline fn both(x: f64) Pair {
    return @splat(x);
}
pub inline fn fp(n: anytype) f64 {
    return @floatFromInt(n);
}
pub inline fn index(x: f64) usize {
    return @intFromFloat(@max(0, x));
}
pub inline fn lin(d: f64) f64 {
    return @exp2(d / 6.020599913279624);
}
pub inline fn db(level: f64) f64 {
    return 6.020599913279624 * @log2(@max(level, 1e-12));
}
pub inline fn amp(x: Pair) f64 {
    return @max(@abs(x[0]), @abs(x[1]));
}
