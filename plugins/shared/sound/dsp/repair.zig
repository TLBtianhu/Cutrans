//! Vocal restoration and a mono-compatible width matrix. The same kernels
//! calculate the plotted curves and the sound, including finite notch depth.
const std = @import("std");
const d = @import("core.zig");
const fir = @import("fir.zig");
const V = @import("table.zig").Values;
const P = d.Pair;
const B = d.both;
const focus = fir.Focus{ .knots = .{ 68, 124, 225 }, .ahead_ms = 3 };
const bass = fir.Focus{ .knots = .{ 65, 148, 365 } };
const air = fir.Focus{ .knots = .{ 985, 3300, 11200 } };

pub const Hum = struct {
    filters: [16]d.Filter = @splat(.{}),
    frequencies: [16]f64 = @splat(0),
    used: usize = 0,
    pub fn setup(s: *Hum, sr: f64, v: *const V) void {
        const line = (if (v[0] == 0) @as(f64, 50) else 60) + v[1];
        const depth = 1 - d.lin(-v[4]);
        const last = d.index(v[2]) + 1;
        const mode = d.index(v[3]);
        s.used = 0;
        for (1..last + 1) |k| {
            if ((mode == 1 and k % 2 == 0) or (mode == 2 and k % 2 != 0) or (mode == 3 and k != last)) continue;
            const hz = line * d.fp(k);
            if (hz >= sr * 0.47) break;
            const bw = v[5] * @sqrt(d.fp(k));
            const f = &s.filters[s.used];
            if (s.frequencies[s.used] != 0 and @abs(s.frequencies[s.used] - hz) > 24) f.* = .{};
            s.frequencies[s.used] = hz;
            f.set(.notch, sr, hz, hz / bw, 0);
            // Blend each notch with unity, limiting its depth at the centre.
            f.m1 *= depth;
            s.used += 1;
        }
        @memset(s.filters[s.used..], .{});
        @memset(s.frequencies[s.used..], 0);
    }
    pub fn tick(s: *Hum, v: *const V, x: P) P {
        const z = d.select(x, v[6]);
        var y = z;
        for (s.filters[0..s.used]) |*f| y = f.tick(y);
        return if (v[7] == 1) z - y else (x + (y - z)) * B(d.lin(v[8]));
    }
    pub fn gain(s: *const Hum, sr: f64, hz: f64) f64 {
        var a: f64 = 1;
        const w = 2 * d.pi * hz / sr;
        for (s.filters[0..s.used]) |*f| a *= f.power(w);
        return 0.5 * d.db(a);
    }
};

// Count whole cycles. Stable period and power over several repetitions
// make a held note more likely than a puff of air. This is only a release
// accelerator, never a reason to suppress a fresh level jump.
const Cycles = struct {
    last: f64 = 0,
    n: usize = 0,
    old: usize = 0,
    level: f64 = 0,
    power: f64 = 0,
    matched: u8 = 0,
    pub fn same(s: *Cycles, x: f64, limit: usize) bool {
        s.n +|= 1;
        s.level += x * x;
        if ((s.last < 0 and x >= 0) or s.n > limit) {
            const match = s.n <= limit and s.old > 0 and
                s.n * 100 >= s.old * 96 and s.n * 100 <= s.old * 104 and
                s.level > 1e-9 and s.level >= s.power * 0.68 and s.level <= s.power * 1.48;
            s.matched = if (match) s.matched +| 1 else 0;
            s.old = s.n;
            s.power = s.level;
            s.n = 0;
            s.level = 0;
        }
        s.last = x;
        return s.matched >= 3 and s.n * 100 <= s.old * 111 and s.level <= s.power * 1.75;
    }
};
pub const Plosive = struct {
    tone: Cycles = .{},
    limit: usize = 0,
    clear: f64 = 0,
    gate: f64 = 0,
    contrast: f64 = 0,
    split: fir.Split = .{},
    low: d.Filter = .{},
    base: d.Filter = .{},
    high: d.Filter = .{},
    fast: f64 = 0,
    slow: f64 = 0,
    rel: f64 = 0,
    atk: f64 = 0,
    strength: f64 = 0,
    rolling: f64 = 0,
    voice: f64 = 0,
    hold: usize = 0,
    window: usize = 0,
    peak: f64 = 0,
    pub fn latency(sr: f64) usize {
        return focus.latency(sr);
    }
    pub fn count(sr: f64) usize {
        return focus.count(sr, latency(sr));
    }
    pub fn init(s: *Plosive, mem: []P, sr: f64) void {
        s.split.init(focus, mem, sr, latency(sr));
    }
    pub fn setup(s: *Plosive, sr: f64, v: *const V) void {
        s.split.w = focus.weights(sr, v[0]);
        const hz = std.math.clamp(v[0] * 0.9, 70, 144);
        s.low.set(.low, sr, hz, 0.5411961, 0);
        s.base.set(.low, sr, hz, 1.306563, 0);
        s.high.set(.high, sr, 1.45 * hz, 0.707, 0);
        s.fast = d.delay(3.2, sr);
        s.slow = d.delay(92, sr);
        s.atk = d.delay(1.2, sr);
        s.rel = d.delay(v[5], sr);
        s.clear = d.delay(@min(v[5], 9), sr);
        s.limit = d.index(sr / 32);
        s.gate = d.lin(2 * v[1]);
        s.contrast = d.lin(2 * v[2]);
        s.window = d.index(sr * v[4] * 0.001);
    }
    pub fn tick(s: *Plosive, v: *const V, x: P, dry: P, reduction: *f64) P {
        // Reject regular low notes, breaths and quiet rumble. Pressure
        // bursts must exceed the running bass level AND the rest of the
        // voice. Hold the event across its zero crossings.
        const band = s.split.tick(x);
        const key = s.base.tick(s.low.tick(x));
        const low = d.amp(key);
        const high = d.amp(s.high.tick(x));
        s.strength = d.track(s.strength, low * low, s.fast);
        s.voice = d.track(s.voice, high * high, s.fast);
        s.rolling = d.track(s.rolling, low * low, s.slow);
        const base = @max(s.gate, s.voice * s.contrast, s.rolling * 1.9);
        const ratio = s.strength / base;
        const prop = std.math.clamp((ratio - 1) * 0.57, 0, 1);
        const tone = s.tone.same(if (@abs(key[1]) > @abs(key[0])) key[1] else key[0], s.limit) and v[7] == 1 and ratio < 1.15;
        if (tone) {
            s.hold = 0;
            s.peak = 0;
        } else if (prop > 0 and prop >= s.peak) {
            s.hold = s.window;
            s.peak = prop;
        } else if (s.hold > 0) {
            s.hold -= 1;
        } else s.peak = prop;
        _ = d.follow(reduction, s.peak * v[3], s.atk, if (tone) s.clear else s.rel);
        const removed = band * B(1 - d.lin(-reduction.*));
        return if (v[6] == 1) removed else if (v[6] == 2) band else dry - removed;
    }
    pub fn response(s: *const Plosive, w: f64, db: f64) f64 {
        return d.db(1 - s.split.w.coeffs(w) * (1 - d.lin(-db)));
    }
};

pub const Prism = struct {
    bottom: fir.Split = .{},
    top: fir.Split = .{},
    pub fn latency(sr: f64) usize {
        return bass.latency(sr);
    }
    pub fn count(sr: f64) usize {
        return bass.count(sr, latency(sr)) + air.count(sr, latency(sr));
    }
    pub fn init(s: *Prism, mem: []P, sr: f64) void {
        const n = bass.count(sr, latency(sr));
        s.bottom.init(bass, mem[0..n], sr, latency(sr));
        s.top.init(air, mem[n..], sr, latency(sr));
    }
    pub fn setup(s: *Prism, sr: f64, v: *const V) void {
        s.bottom.w = bass.weights(sr, v[0]);
        s.top.w = air.weights(sr, v[1]);
    }
    pub fn tick(s: *Prism, v: *const V, x: P, dry: P) P {
        const side = d.side(x);
        const l = s.bottom.tick(side);
        const lo_mid = s.top.tick(side);
        const m = lo_mid - l;
        const h = d.side(dry) - lo_mid;
        const diff = l * B(v[2] * 0.01 - 1) + m * B(v[3] * 0.01 - 1) + h * B(v[4] * 0.01 - 1);
        return switch (d.index(v[5])) {
            1 => l * B(v[2] * 0.01),
            2 => m * B(v[3] * 0.01),
            3 => h * B(v[4] * 0.01),
            4 => diff,
            5 => d.side(dry) + diff,
            else => (dry + diff) * B(d.lin(v[6])),
        };
    }
    pub fn response(s: *const Prism, v: *const V, w: f64) f64 {
        const a = s.bottom.w.coeffs(w);
        const b = s.top.w.coeffs(w);
        return d.db(@abs(a * v[2] + (b - a) * v[3] + (1 - b) * v[4]) * 0.01) + v[6];
    }
};

test "hum depth at a detuned line, even harmonics and difference signal" {
    const c = @import("table.zig");
    var v = c.spec(.hum).defaults();
    v[0] = 1;
    v[1] = 0.27;
    v[3] = 2;
    v[4] = 48;
    v[6] = 1;
    var s = Hum{};
    s.setup(48000, &v);
    try std.testing.expectEqual(3, s.used);
    try std.testing.expect(s.gain(48000, 60.27) > -0.02);
    try std.testing.expect(s.gain(48000, 120.54) < -47.99);
    var diff = s;
    var u = v;
    u[7] = 1;
    for (0..36000) |k| {
        const x = P{ @sin(d.fp(k) * 0.02), @cos(d.fp(k) * 0.011) };
        const wet = s.tick(&v, x);
        const removed = diff.tick(&u, x);
        try std.testing.expect(d.amp(x - removed - wet) < 1e-12);
        try std.testing.expect(d.amp(d.side(x) - d.side(wet)) < 1e-12);
    }
}
test "the pressure detector leaves a steady low voice and high syllables intact" {
    const c = @import("table.zig");
    const sr: f64 = 48000;
    const v = c.spec(.plosive).defaults();
    const tmp = try std.testing.allocator.alloc(P, Plosive.count(sr));
    defer std.testing.allocator.free(tmp);
    var s = Plosive{};
    s.init(tmp, sr);
    s.setup(sr, &v);
    var r: f64 = 0;
    var peak: f64 = 0;
    var last: f64 = 0;
    for (0..48000) |k| {
        const t = d.fp(k) / sr;
        const env = if (t > 0.48 and t < 0.55) 0.78 * @sin(2 * d.pi * 45 * t) else 0;
        const voice = 0.12 * @sin(2 * d.pi * 216 * t) + 0.06 * @cos(2 * d.pi * 3330 * t);
        const x = if (t < 0.32) 0.2 * @sin(2 * d.pi * 70 * t) else voice + env;
        _ = s.tick(&v, B(x), d.zero, &r);
        if (t >= 0.15 and t < 0.31) last = @max(last, r);
        if (t > 0.48 and t < 0.55) peak = @max(peak, r);
    }
    try std.testing.expect(peak > 16);
    try std.testing.expect(last < 0.03);
    try std.testing.expect(r < 0.001);
}
test "side crossovers null at unity, width changes never alter the sum" {
    const c = @import("table.zig");
    const sr: f64 = 44100;
    var v = c.spec(.prism).defaults();
    const tmp = try std.testing.allocator.alloc(P, Prism.count(sr));
    defer std.testing.allocator.free(tmp);
    var s = Prism{};
    s.init(tmp, sr);
    @memset(v[2..5], 100);
    s.setup(sr, &v);
    for (0..8192) |i| {
        const k = d.fp(i);
        const x = P{ 0.23 * @sin(2 * d.pi * 69 * k / sr), 0.22 * @cos(2 * d.pi * 7333 * k / sr) };
        if (i == 4096) {
            v[2] = 0;
            v[3] = 83;
            v[4] = 173;
        }
        if (i % 4 == 0) {
            v[0] = 105 + 80 * k / 8192;
            v[1] = 1200 + 6300 * k / 8192;
            s.setup(sr, &v);
        }
        const wet = s.tick(&v, x, x);
        if (i < 4096) try std.testing.expect(d.amp(wet - x) == 0);
        try std.testing.expect(d.amp(d.mid(x) - d.mid(wet)) < 1e-12);
    }
}
