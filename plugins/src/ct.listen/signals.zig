//! Units and the two results of listening: a curve over time, and events.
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
pub fn midi(freq: f32) f32 {
    return 69 + 12 * @log2(@max(freq, 1e-6) / 440);
}
pub fn cents(freq: f32, centre: f32) f32 {
    return 1200 * @log2(@max(1.0e-6, freq / centre));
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
/// Evenly spaced values. A weight of zero means nothing could be heard.
pub const Curve = struct {
    step: f64,
    values: []const f32,
    weights: []const f32,
    pub fn weight(c: Curve, i: usize) f32 {
        return c.weights[i];
    }
};
pub const Event = extern struct { time: f64, duration: f64, value: f32, strength: f32, confidence: f32 = 1 };
