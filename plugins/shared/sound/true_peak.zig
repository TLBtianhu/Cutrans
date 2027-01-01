//! Reconstruction for measurements (4x) and sample-linked limiting (8x).
//! Positions between samples t-16 and t-15 use t-31...t. A second copy
//! of the history keeps the complete window contiguous at every position.
const std = @import("std");
const d = @import("core.zig");
const Pair = d.Pair;
const fp = d.fp;
const pi = d.pi;
pub const taps = 32;

pub fn kernel(comptime phase: usize, comptime factor: usize) [taps]f64 {
    @setEvalBranchQuota(30000);
    var values: [taps]f64 = undefined;
    var scale: f64 = 0;
    for (&values, 0..) |*t, k| {
        const x = fp(k) - 15 - fp(phase) / fp(factor);
        const w = 0.42 + 0.5 * @cos(pi * x / 16.0) + 0.08 * @cos(pi * x / 8.0);
        t.* = if (x == 0) 1 else w * @sin(pi * x) / (pi * x);
        scale += t.*;
    }
    for (&values) |*t| t.* /= scale;
    return values;
}

fn interpolate(history: *const [taps]Pair, comptime phase: usize, comptime factor: usize) Pair {
    const h = comptime kernel(phase, factor);
    // A separate accumulator per partial sum reduces serial FMA dependencies.
    var y: [4]Pair = @splat(d.zero);
    inline for (0..taps) |i| y[i % 4] = @mulAdd(Pair, d.both(h[i]), history[i], y[i % 4]);
    return (y[0] + y[1]) + (y[2] + y[3]);
}

// Estimate off-grid extrema from the vertex of three neighboring points.
// Evaluate only local maxima, and retain the exact reconstructed samples.
fn apex(prev: Pair, mid: Pair, next: Pair) f64 {
    var peak = d.amp(mid);
    inline for (0..2) |ch| {
        const sign: f64 = if (mid[ch] < 0) -1 else 1;
        const l = @abs(mid[ch]) - sign * prev[ch];
        const r = @abs(mid[ch]) - sign * next[ch];
        if (l > 0 and r > 0) {
            const diff = l - r;
            peak = @max(peak, @abs(mid[ch]) + diff * diff / (8 * (l + r)));
        }
    }
    return peak;
}

pub const Detector = struct {
    x: [taps * 2]Pair = @splat(d.zero),
    pos: usize = 0,
    last: Pair = d.zero,
    fn put(f: *Detector, x: Pair) *const [taps]Pair {
        f.x[f.pos] = x;
        f.x[f.pos + taps] = x;
        const history = f.x[f.pos + 1 ..][0..taps];
        f.pos = (f.pos + 1) % taps;
        return history;
    }
    pub fn tick(f: *Detector, x: Pair) f64 {
        const h = f.put(x);
        var pk = d.amp(x);
        inline for (1..4) |p| pk = @max(pk, d.amp(interpolate(h, p, 4)));
        return pk;
    }
    pub fn predict(f: *Detector, x: Pair, enabled: bool) f64 {
        const h = f.put(x);
        if (!enabled) {
            f.last = h[15];
            return d.amp(x);
        }
        var pk = d.amp(x);
        var a = f.last;
        var b = h[15];
        inline for (1..9) |p| {
            const c = if (p == 8) h[16] else interpolate(h, p, 8);
            pk = @max(pk, apex(a, b, c));
            a = b;
            b = c;
        }
        f.last = a;
        return pk;
    }
};

test "detector preserves DC, exact sample peaks and intersample maxima in either channel" {
    var detector = Detector{};
    for (0..taps * 4) |_| _ = detector.predict(.{ -0.5, 0.75 }, true);
    try std.testing.expectApproxEqAbs(@as(f64, 0.75), detector.predict(.{ -0.5, 0.75 }, true), 1e-12);
    try std.testing.expect(detector.predict(.{ -2.5, 0.75 }, true) >= 2.5);
    for ([_]f64{ 0.02, 0.17, 0.25, 0.287, 0.441, 0.495 }) |phase| {
        var peak: f64 = 0;
        for (0..64) |i| {
            const y = @sin(pi * (phase + 0.5 * fp(i)));
            const v = detector.predict(.{ 0.2, y }, true);
            if (i >= 32) peak = @max(peak, v);
        }
        try std.testing.expectApproxEqAbs(@as(f64, 1), peak, 0.0002);
    }
}
