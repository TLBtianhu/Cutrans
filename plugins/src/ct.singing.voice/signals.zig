//! Units used by every part of the singer.
const std = @import("std");
pub fn f(v: anytype) f32 {
    return @floatFromInt(v);
}
pub fn d(v: anytype) f64 {
    return @floatFromInt(v);
}
pub fn idx(v: anytype) usize {
    return @intFromFloat(@max(v, 0));
}
pub fn hz(note: f32) f32 {
    return 440 * @exp2((note - 69) / 12);
}
pub fn smooth(t: f32) f32 {
    const x = std.math.clamp(t, 0, 1);
    return x * x * (3 - 2 * x);
}
pub fn clamp(x: f32, lo: f32, hi: f32) f32 {
    return @min(hi, @max(lo, x));
}
/// An authored decimal second and the same point rebuilt from a frame count
/// are one time. The tolerance is below 0.2 ns even after 24 hours.
pub fn sameTime(a: f64, b: f64) bool {
    return @abs(a - b) <= 8 * std.math.floatEps(f64) * @max(1, @abs(a), @abs(b));
}
