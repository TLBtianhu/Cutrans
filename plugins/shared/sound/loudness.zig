//! K weighting with gated power histogram. The 0.05 LU histogram
//! bounds memory no matter how long the session runs. True peak is an
//! estimate from the original sample and 3 phases of a 32-tap interpolator.
const std = @import("std");
const d = @import("core.zig");
const Pair = d.Pair;
const B = d.both;
const fp = d.fp;
const pi = d.pi;
pub const Detector = @import("true_peak.zig").Detector;
const Section = struct {
    z: Pair = d.zero,
    u: Pair = d.zero,
    a1: f64 = 0,
    a2: f64 = 0,
    b0: f64 = 1,
    b1: f64 = 0,
    b2: f64 = 0,
    fn tick(s: *Section, x: Pair) Pair {
        const v = s.z + B(s.b0) * x;
        s.z = s.u + B(s.b1) * x - B(s.a1) * v;
        s.u = B(s.b2) * x - B(s.a2) * v;
        return v;
    }
    fn init(freq: f64, rate: f64, q: f64, shelf: bool) Section {
        const K = @tan(pi * @min(0.45, freq / rate));
        const a = 1 + K / q + K * K;
        const v = d.lin(3.999843853973347);
        const w = std.math.pow(f64, v, 0.4996667741545416);
        return .{ .a1 = 2 * (K * K - 1) / a, .a2 = (1 - K / q + K * K) / a, .b0 = if (shelf) (v + w * K / q + K * K) / a else 1, .b1 = if (shelf) 2 * (K * K - v) / a else -2, .b2 = if (shelf) (v - w * K / q + K * K) / a else 1 };
    }
};
const Bucket = struct { n: u64 = 0, sum: f64 = 0 };
pub const Readout = extern struct {
    moment: f64 = -120,
    short: f64 = -120,
    integrated: f64 = -120,
    peak: f64 = -120,
    correlation: f64 = 0,
};
pub const Meter = struct {
    shelf: Section = .{},
    hp: Section = .{},
    fir: Detector = .{},
    out: Readout = .{},
    peak: f64 = 0,
    previous: [30]f64 = @splat(0),
    slot: usize = 0,
    period: usize = 4800,
    pos: usize = 0,
    e: f64 = 0,
    ll: f64 = 0,
    rr: f64 = 0,
    lr: f64 = 0,
    all: Bucket = .{},
    histogram: [2201]Bucket = @splat(.{}),
    last: f64 = 0,
    pub fn init(sr: f64) Meter {
        return .{ .shelf = Section.init(1681.974450955533, sr, 0.7071752369554196, true), .hp = Section.init(38.13547087602444, sr, 0.5003270373238773, false), .period = d.index(@round(sr * 0.1)) };
    }
    fn lu(p: f64) f64 {
        return @max(-120, 0.5 * d.db(p) - 0.691);
    }
    pub fn tick(s: *Meter, x: Pair, sr: f64, command: f64, mono: bool) void {
        if (command == 1 and s.last != 1) s.* = init(sr);
        s.last = command;
        if (command == 2) return;
        const y = if (mono) Pair{ x[0], 0 } else x;
        s.peak = @max(s.peak, s.fir.tick(y));
        const k = s.hp.tick(s.shelf.tick(y));
        s.e += @reduce(.Add, k * k);
        s.ll += x[0] * x[0];
        s.rr += x[1] * x[1];
        s.lr += x[1] * x[0];
        s.pos += 1;
        if (s.pos < s.period) return;
        s.pos = 0;
        s.out.peak = @max(-120, d.db(s.peak));
        s.out.correlation = std.math.clamp(s.lr / @sqrt(@max(1e-30, s.ll * s.rr)), -1, 1);
        s.ll = 0;
        s.rr = 0;
        s.lr = 0;
        s.previous[s.slot % 30] = s.e / fp(s.period);
        s.e = 0;
        var a: f64 = 0;
        var b: f64 = 0;
        for (0..30) |j| {
            const v = s.previous[(s.slot + 30 - j) % 30];
            a += v;
            if (j < 4) b += v;
        }
        s.slot += 1;
        if (s.slot >= 30) s.out.short = lu(a / 30);
        if (s.slot < 4) return;
        const power = b * 0.25;
        s.out.moment = lu(power);
        if (s.out.moment <= -70) return;
        const index = @min(s.histogram.len - 1, d.index(@round((s.out.moment + 70) * 20)));
        s.histogram[index].n += 1;
        s.histogram[index].sum += power;
        s.all.sum += power;
        s.all.n += 1;
        const threshold = lu(s.all.sum / fp(s.all.n)) - 10;
        var kept = Bucket{};
        const start = if (threshold < -70) 0 else @min(s.histogram.len - 1, d.index((threshold + 70) * 20) + 1);
        for (s.histogram[start..]) |bucket| {
            kept.n += bucket.n;
            kept.sum += bucket.sum;
        }
        if (kept.n > 0) s.out.integrated = lu(kept.sum / fp(kept.n));
    }
};
test "1 kHz stereo sine at -20 dBFS peak, phase and gated silence" {
    const testing = std.testing;
    for ([_]usize{ 44100, 48000, 96000 }) |sr| {
        var m = Meter.init(fp(sr));
        for (0..sr * 4) |k| {
            const sample = 0.1 * @sin(2 * pi * 1000 * fp(k) / fp(sr));
            m.tick(.{ sample, -sample }, fp(sr), 0, false);
        }
        try testing.expectApproxEqAbs(@as(f64, -20), m.out.integrated, 0.1);
        try testing.expectApproxEqAbs(m.out.integrated, m.out.short, 0.05);
        try testing.expectApproxEqAbs(@as(f64, -20), m.out.peak, 0.05);
        try testing.expectApproxEqAbs(@as(f64, -1), m.out.correlation, 1e-8);
        for (0..sr * 4) |_| m.tick(d.zero, fp(sr), 0, false);
        try testing.expect(m.out.short < -100 and m.out.integrated > -20.3);
    }
}
test "4x interpolation detects the hidden peak of a quarter-rate sine" {
    var meter = Meter.init(48000);
    for (0..6000) |i| meter.tick(B(@sin(pi * (fp(i) * 0.5 + 0.25))), 48000, 0, false);
    try std.testing.expect(meter.out.peak > -0.01);
}
