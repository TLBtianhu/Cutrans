//! Stereo plate-like reverb. All-pass diffusion feeds a four-section
//! recirculating tank. Delay loss, including the storage of each all-pass,
//! is proportional to the traversal time. Diffusion and modulation can
//! change independently of the decay. No impulse responses or sample files.
const std = @import("std");
const d = @import("core.zig");
const V = @import("catalog.zig").Values;
const P = d.Pair;
const B = d.both;
const Entry = [2]f64;
const scatter = [4]Entry{ .{ 1.832, 2.083 }, .{ 4.138, 3.817 }, .{ 6.59, 7.087 }, .{ 12.331, 10.537 } };
const spread = [4]Entry{ .{ 8.83, 13.39 }, .{ 15.79, 11.92 }, .{ 9.59, 6.27 }, .{ 16.47, 20.63 } };
const transit = [4]Entry{ .{ 5.41, 6.53 }, .{ 18.69, 14.87 }, .{ 22.31, 27.29 }, .{ 27.73, 31.67 } };
pub const sync = [_]f64{ 0, 1.0 / 16.0, 1.0 / 12.0, 1.0 / 8.0, 1.0 / 6.0, 0.25, 1.0 / 3.0 };
pub fn lead(v: *const V, bpm: f64) f64 {
    return if (v[2] == 0) v[0] * 0.001 else sync[d.index(v[2])] * 60 / std.math.clamp(bpm, 10, 999);
}
fn capacity(sr: f64, e: Entry) usize {
    return d.index(@ceil(sr * (@max(e[0], e[1]) + 1.9) * 0.001)) + 4;
}
fn preSize(sr: f64) usize {
    return d.index(@ceil(2 * sr)) + 4;
}
fn roundLength(ms: f64, sr: f64) usize {
    return d.index(@round(ms * 0.001 * sr));
}
const Line = struct {
    history: d.Ring = .{},
    len: [2]usize = @splat(0),
    loss: P = B(1),
    fn bind(self: *Line, mem: []P, offset: *usize, sr: f64, ms: Entry) void {
        const n = capacity(sr, ms);
        self.history.bind(mem[offset.*..][0..n]);
        offset.* += n;
        self.len = .{ roundLength(ms[0], sr), roundLength(ms[1], sr) };
    }
    fn decay(self: *Line, per_sample: f64) void {
        inline for (0..2) |ch| self.loss[ch] = d.lin(per_sample * d.fp(self.len[ch]));
    }
    inline fn tap(self: *const Line) P {
        return P{ self.history.read(self.len[0])[0], self.history.read(self.len[1])[1] } * self.loss;
    }
    inline fn fractional(self: *const Line, change: P) P {
        return P{
            self.history.tap(d.fp(self.len[0]) + change[0])[0],
            self.history.tap(d.fp(self.len[1]) + change[1])[1],
        } * self.loss;
    }
    inline fn diffuse(self: *Line, x: P, z: P, g: f64) P {
        const y = z - B(g) * x;
        self.history.put(x + B(g) * y);
        return y;
    }
};
const Stage = struct {
    scatter: Line = .{},
    spread: Line = .{},
    transit: Line = .{},
    phase: P = d.zero,
    delta: P = d.zero,
    low: P = d.zero,
};
const Early = struct {
    memory: d.Ring = .{},
    from: f64 = 0,
    to: f64 = 0,
    target: ?f64 = null,
    advance: f64 = 0,
    f: f64 = 1,

    fn set(s: *Early, frames: f64) void {
        if (s.target == null) {
            s.from = frames;
            s.to = frames;
        }
        s.target = frames;
    }
    inline fn tap(s: *const Early, lag: f64, x: P) P {
        if (lag == 0) return x;
        if (lag < 1) return x + (s.memory.read(1) - x) * B(lag);
        return s.memory.tap(lag);
    }
    // Crossfade a pair of stationary taps. A new tempo or an automation
    // ramp can arrive while changing delay, without creating a pitch slide.
    inline fn process(s: *Early, x: P) P {
        if (s.f >= 1 and s.target.? != s.to) {
            s.f = 0;
            s.from = s.to;
            s.to = s.target.?;
        }
        var now = s.tap(s.to, x);
        if (s.f < 1) {
            const prev = s.tap(s.from, x);
            now = prev + (now - prev) * B(s.f * s.f * (3 - 2 * s.f));
            s.f += s.advance;
        }
        s.memory.put(x);
        return now;
    }
};
fn rotate(v: P, sign: f64) P {
    return P{ v[0] + sign * v[1], v[1] - sign * v[0] } * B(std.math.sqrt1_2);
}
pub fn phaseDelta(i: usize, step: f64) P {
    return P{ 0.73 + d.fp(i) * 0.163, 1.139 - d.fp(i) * 0.097 } * B(step);
}
pub const Plate = struct {
    pre: Early = .{},
    hp: d.Filter = .{},
    lp: d.Filter = .{},
    stages: [4]Stage = @splat(.{}),
    depth: f64 = 0,
    density: f64 = 0,
    pole: f64 = 0,
    trim: f64 = 1,
    feed: P = d.zero,
    detector: f64 = 0,
    atk: f64 = 0,
    rel: f64 = 0,

    pub fn count(sr: f64) usize {
        var total = preSize(sr);
        for (0..4) |i| total += capacity(sr, scatter[i]) + capacity(sr, spread[i]) + capacity(sr, transit[i]);
        return total;
    }
    pub fn init(s: *Plate, mem: []P, sr: f64) void {
        var k = preSize(sr);
        s.pre.memory.bind(mem[0..k]);
        s.pre.advance = 1 / (0.018 * sr);
        for (&s.stages, 0..) |*r, i| {
            r.scatter.bind(mem, &k, sr, scatter[i]);
            r.spread.bind(mem, &k, sr, spread[i]);
            r.transit.bind(mem, &k, sr, transit[i]);
            r.phase = .{ 0.256 * d.fp(i), 0.123 + 0.149 * d.fp(i) };
        }
        std.debug.assert(k == mem.len);
    }
    pub fn setup(s: *Plate, sr: f64, bpm: f64, v: *const V) void {
        s.pre.set(sr * lead(v, bpm));
        s.hp.set(.high, sr, v[4], 0.707, 0);
        s.lp.set(.low, sr, v[5], 0.707, 0);
        s.density = 0.22 + v[3] * 0.0051;
        s.pole = @exp(-2 * d.pi * v[6] / sr);
        s.depth = v[7] * sr * 0.001;
        s.atk = d.delay(4, sr);
        s.rel = d.delay(v[11], sr);
        const gain = -60.0 / (v[1] * sr);
        var seconds: f64 = 0;
        for (&s.stages, 0..) |*r, i| {
            r.delta = phaseDelta(i, v[8] / sr);
            r.spread.decay(gain);
            r.transit.decay(gain);
            seconds += 0.0005 * (spread[i][0] + spread[i][1] + transit[i][0] + transit[i][1]);
        }
        s.trim = @sqrt(1 - d.lin(-120 * seconds / v[1]));
    }
    pub fn tick(s: *Plate, v: *const V, x: P, key: P, gr: *f64) P {
        const early = s.lp.tick(s.hp.tick(x));
        var z = s.pre.process(early);
        inline for (&s.stages, 0..) |*p, i| {
            z = p.scatter.diffuse(z, p.scatter.tap(), s.density * (if (i % 2 == 0) @as(f64, 1) else -0.91));
        }
        var a = s.feed + z * B(s.trim);
        // Feed the diffusers directly to the pickup as well. The first
        // response then arrives at the requested musical pre-delay, not
        // another 5–7 ms later when the first tank section is traversed.
        var wet = z * B(0.182);
        inline for (&s.stages, 0..) |*r, i| {
            const wobble = @sin(r.phase * B(2 * d.pi)) * B(s.depth);
            r.phase += r.delta;
            r.phase -= @floor(r.phase);
            const dispersed = r.spread.diffuse(a, r.spread.fractional(wobble), if (i % 2 == 0) -s.density else 0.89 * s.density);
            const tap = r.transit.tap();
            r.transit.history.put(dispersed);
            // Orthogonal rotations preserve energy. Varying signs on the
            // output taps spread a centred source without copying a delay.
            wet += tap * P{ if (i == 2) -0.5 else 0.5, if (i == 1 or i == 3) -0.5 else 0.5 };
            r.low = tap + B(s.pole) * (r.low - tap);
            a = rotate(r.low, if (i == 2) -1 else 1);
        }
        s.feed = a;
        wet = d.mid(wet) + d.side(wet) * B(v[9] * 0.01);
        if (v[10] > 0 or s.detector > 0.000001) {
            const u = std.math.clamp((d.db(d.amp(key)) + 42) / 30, 0, 1);
            _ = d.follow(&s.detector, u, s.atk, s.rel);
            gr.* = v[10] * s.detector;
        } else gr.* = 0;
        return d.mix(x, wet * B(d.lin(-gr.*)), v[12]) * B(d.lin(v[13]));
    }
};

test "tempo changes blend stationary pre-delay taps without pitch bending" {
    var frames: [1024]P = undefined;
    var early = Early{ .advance = 1.0 / 256.0 };
    early.memory.bind(&frames);
    early.set(320);
    // 320, 128 and 16 frames are all integral periods for the test tone.
    // A swept delay would shift the pitch moving across all those cycles.
    for (0..1824) |n| {
        if (n == 650) early.set(128);
        if (n == 740) early.set(16);
        const x = B(@sin(2 * d.pi * d.fp(n) / 16));
        const y = early.process(x);
        if (n >= 320) try std.testing.expect(d.amp(x - y) < 1e-11);
    }
    try std.testing.expectEqual(@as(f64, 16), early.to);
}
test "wet-only plate aligns to a note and the key ducks only the return" {
    const book = @import("catalog.zig");
    const sr: f64 = 48000;
    const a = std.testing.allocator;
    const mem = try a.alloc(P, Plate.count(sr) * 2);
    defer a.free(mem);
    var v = book.spec(.plate).defaults();
    v[2] = 3;
    v[10] = 12;
    v[12] = 100;
    var reverb = Plate{};
    var aux = Plate{};
    reverb.init(mem[0 .. mem.len / 2], sr);
    aux.init(mem[mem.len / 2 ..], sr);
    reverb.setup(sr, 140, &v);
    aux.setup(sr, 140, &v);
    var g: f64 = 0;
    var gs: f64 = 0;
    var onset: usize = 0;
    var max: f64 = 0;
    var spread_energy: f64 = 0;
    for (0..96000) |i| {
        const x = if (i == 0) B(0.8) else d.zero;
        const wet = reverb.tick(&v, x, d.zero, &g);
        const dug = aux.tick(&v, x, if (i < 24000) B(0.5) else d.zero, &gs);
        if (onset == 0 and d.amp(wet) > 1e-10) onset = i;
        max = @max(max, d.amp(wet));
        spread_energy += std.math.pow(f64, wet[0] - wet[1], 2);
        if (i > 5000 and i < 24000) try std.testing.expect(d.amp(dug - wet * B(d.lin(-12))) < 1e-8);
    }
    try std.testing.expectEqual(@as(usize, 2571), onset);
    try std.testing.expect(max < 0.8 and spread_energy > 0.05);
    try std.testing.expect(gs < 0.005 and g == 0);
}
