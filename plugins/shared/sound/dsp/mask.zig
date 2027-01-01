//! Shared bandwidth, level and analyzer conventions for spectral masks.
//! v[1] is depth, v[2..4] span, v[9] mix, v[10] output, all in physical units.
const std = @import("std");
const d = @import("core.zig");
const c = @import("catalog.zig");
const V = c.Values;
pub const n = 2048;
pub const transform = @import("window.zig").Transform(n);
pub fn curve(t: f64) f64 {
    const u = std.math.clamp(t, 0, 1);
    return u * u * (3 - 2 * u);
}
pub fn span(v: *const V, hz: f64) f64 {
    const f = @max(1, hz);
    const low = @min(v[2], v[3]);
    const high = @max(v[2], v[3]);
    return curve((f / low - 0.6) * 2.5) * curve((high / f - 0.6) * 2.5);
}
pub fn gain(v: *const V, reduction: f64) f64 {
    return d.db(1 - v[9] * 0.01 * (1 - d.lin(-reduction))) + v[10];
}
/// Keep the actual positive-frequency bins. Only a reader needs them.
/// k * sample_rate / n is the center in Hz, not a logarithmic axis.
pub const Table = [transform.bins]f32;
pub fn capture(loss: *const transform.Curve) Table {
    var out: Table = undefined;
    for (&out, loss) |*y, x| y.* = @floatCast(x);
    return out;
}

/// A single analysis/synthesis path for self-keyed attenuation. Reconstruct
/// what was removed, so all unchanged samples retain the exact delayed dry
/// value, even when using Mid, Side or a single channel. No extra dry FFT.
pub inline fn process(s: anytype, v: *const V, sr: f64, x: d.Pair, dry: d.Pair, reduction: *f64) d.Pair {
    return finish(v, dry, change(s, v, sr, x, reduction));
}
pub inline fn change(s: anytype, v: *const V, sr: f64, x: d.Pair, reduction: *f64) d.Pair {
    const i = s.index;
    const removed = s.out[i] * d.both(v[9] * 0.01);
    s.input[i] = d.select(x, v[7]);
    s.out[i] = d.zero;
    s.index = (i + 1) % n;
    if (s.index % (n / 4) == 0) reduction.* = s.solve(v, sr);
    return removed;
}
pub inline fn finish(v: *const V, dry: d.Pair, removed: d.Pair) d.Pair {
    return if (v[8] == 1) removed else (dry - removed) * d.both(d.lin(v[10]));
}
