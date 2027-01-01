//! Small linear-phase low-pass splits. Four boxcar stages have a nonnegative
//! sinc^4 response. Line up their centres before interpolating the cutoff.
//! A band's complement is always a subtraction from the SAME delayed input.
//! Both the shape and the reported latency therefore survive live edits.
const std = @import("std");
const d = @import("core.zig");
const P = d.Pair;

// Each accumulator is completely re-summed once per revolution. This avoids
// an integrator retaining round-off noise indefinitely in the silence after
// an event, but doesn't add a periodic O(window length) audio-thread spike.
const Box = struct {
    ring: d.Ring = .{},
    sum: P = d.zero,
    refresh: P = d.zero,
    fn next(self: *Box, x: P) P {
        self.sum += x - self.ring.data[self.ring.head];
        self.refresh += x;
        self.ring.put(x);
        if (self.ring.head == 0) {
            self.sum = self.refresh;
            self.refresh = d.zero;
        }
        return self.sum;
    }
};
fn size(sr: f64, hz: f64) usize {
    // Solve the -3 dB crossing including short windows near Nyquist.
    return @max(1, d.index(@round(@sqrt(1 + std.math.pow(f64, 0.22751 * sr / hz, 2)))));
}
fn lag(n: usize) usize {
    return 2 * (n - 1);
}
fn power4(n: usize, w: f64) f64 {
    if (n == 1 or @abs(w) < 1e-14) return 1;
    const amp = @sin(w * d.fp(n) * 0.5) / (d.fp(n) * @sin(0.5 * w));
    const sq = amp * amp;
    return sq * sq;
}
const Kernel = struct {
    boxes: [4]Box = @splat(.{}),
    scale: f64 = 1,
    post: d.Ring = .{},
    fn init(k: *Kernel, mem: []P, n: usize) void {
        for (&k.boxes, 0..) |*b, i| b.ring.bind(mem[i * n ..][0..n]);
        k.post.bind(mem[n * 4 ..]);
        const inv = 1 / d.fp(n);
        k.scale = inv * inv * inv * inv;
    }
    inline fn next(k: *Kernel, x: P) P {
        var s = x;
        inline for (&k.boxes) |*b| s = b.next(s);
        s *= d.both(k.scale);
        if (k.post.data.len == 0) return s;
        const out = k.post.data[k.post.head];
        k.post.put(s);
        return out;
    }
};
pub const Focus = struct {
    // All kernels run continuously, including when automated past a bound.
    knots: [3]f64,
    ahead_ms: f64 = 0,
    pub fn latency(f: Focus, sr: f64) usize {
        return lag(size(sr, f.knots[0])) + d.index(@round(sr * f.ahead_ms * 0.001));
    }
    pub fn count(f: Focus, sr: f64, pdc: usize) usize {
        var n: usize = 0;
        for (f.knots) |hz| n += needed(sr, hz, pdc);
        return n;
    }
    fn needed(sr: f64, hz: f64, pdc: usize) usize {
        const n = size(sr, hz);
        return 4 * n + pdc - lag(n);
    }
    pub fn weights(f: Focus, sr: f64, hz: f64) Weights {
        var a: usize = 0;
        var b: usize = 2;
        const w = d.pi * 2 * std.math.clamp(hz, 1, 0.479 * sr) / sr;
        const p = std.math.sqrt1_2;
        const middle = power4(size(sr, f.knots[1]), w);
        if (middle > p) b = 1 else a = 1;
        const na = size(sr, f.knots[a]);
        const nb = size(sr, f.knots[b]);
        const lo = power4(na, w);
        const hi = power4(nb, w);
        const t = if (hi - lo > 1e-12) std.math.clamp((p - lo) / (hi - lo), 0, 1) else 0;
        return .{ .a = a, .b = b, .na = na, .nb = nb, .t = t };
    }
};
pub const Weights = struct {
    a: usize = 0,
    b: usize = 1,
    na: usize = 1,
    nb: usize = 1,
    t: f64 = 0,
    pub fn coeffs(m: Weights, w: f64) f64 {
        return (1 - m.t) * power4(m.na, w) + m.t * power4(m.nb, w);
    }
};
pub const Split = struct {
    kernels: [3]Kernel = @splat(.{}),
    w: Weights = .{},
    pub fn init(s: *Split, f: Focus, mem: []P, sr: f64, pdc: usize) void {
        var i: usize = 0;
        for (&s.kernels, f.knots) |*k, hz| {
            const len = Focus.needed(sr, hz, pdc);
            k.init(mem[i..][0..len], size(sr, hz));
            i += len;
        }
        std.debug.assert(i == mem.len);
    }
    pub inline fn tick(s: *Split, x: P) P {
        var y: [3]P = undefined;
        inline for (&s.kernels, 0..) |*k, i| y[i] = k.next(x);
        return y[s.w.a] + d.both(s.w.t) * (y[s.w.b] - y[s.w.a]);
    }
};
test "symmetric low pass has the declared phase centre and analytical gain, then goes silent" {
    const sr: f64 = 48000;
    const band = Focus{ .knots = .{ 66, 140, 310 }, .ahead_ms = 6 };
    const pdc = band.latency(sr);
    const store = try std.testing.allocator.alloc(P, band.count(sr, pdc));
    defer std.testing.allocator.free(store);
    var split = Split{};
    split.init(band, store, sr, pdc);
    split.w = band.weights(sr, 112);
    const w = 2 * d.pi * 112.0 / sr;
    const expected = split.w.coeffs(w);
    try std.testing.expectApproxEqAbs(0.70710678, expected, 0.0001);
    var amp: f64 = 0;
    var phase: f64 = 0;
    var sum: f64 = 0;
    for (0..2048) |i| {
        const v = split.tick(if (i == 0) d.both(1) else d.zero)[0];
        const angle = w * (d.fp(i) - d.fp(pdc));
        amp += v * @cos(angle);
        phase += v * @sin(angle);
        sum += v;
        if (i > 1850) try std.testing.expect(v == 0);
    }
    try std.testing.expectApproxEqAbs(1.0, sum, 1e-11);
    try std.testing.expectApproxEqAbs(expected, amp, 1e-11);
    try std.testing.expect(@abs(phase) < 1e-11);
}
