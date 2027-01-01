//! Time and polarity matching for two recordings of the same source.
//! Estimate signed normalized correlation on a decimated copy, then search
//! the winning neighbourhood at the original sample rate. Analyse fixed
//! windows incrementally. No FFT burst or allocation on the audio thread.
const std = @import("std");
const d = @import("core.zig");
const P = d.Pair;
const fp = d.fp;
const idx = d.index;
const Values = @import("catalog.zig").Values;
const max_lag = 96;
const max_factor = 48;
const coarse_capacity = 1536;
pub fn latency(sr: f64) usize {
    return 3 + idx(@ceil(sr * 0.012));
}
pub fn count(sr: f64) usize {
    return coarse_capacity + idx(@ceil(sr * 0.15)) + 3 * latency(sr) + 6;
}
pub const Reading = struct {
    reference: bool = false,
    span_ms: f64 = 12,
    locked: bool = false,
    ambiguous: bool = false,
    correlation: f64 = 0,
    shift_samples: f64 = 0,
    shift_ms: f64 = 0,
    inverted: bool = false,
};
const Shift = struct {
    offset: f64 = 0,
    sign: f64 = 1,
    fn apply(s: Shift, input: *const d.Ring, base: usize) P {
        const x = fp(base) + s.offset;
        const sample = if (x == @floor(x)) input.read(idx(x)) else input.cubic(x);
        return d.both(s.sign) * sample;
    }
};
fn mono(x: P, channel: usize) f64 {
    return switch (channel) {
        1 => x[0],
        2 => x[1],
        3 => (x[0] - x[1]) * 0.5,
        else => (x[0] + x[1]) * 0.5,
    };
}
fn correlation(r: *const d.Ring, head: usize, lag: i32, step: usize, len: usize) f64 {
    const shift: usize = @intCast(@abs(lag));
    var ai = head;
    var bi = if (lag < 0) head + shift else head - shift;
    var cross: f64 = 0;
    var sum = d.zero;
    var energy = d.zero;
    for (0..len) |_| {
        const pair = P{ r.read(ai)[0], r.read(bi)[1] };
        cross += pair[0] * pair[1];
        sum += pair;
        energy += pair * pair;
        ai += step;
        bi += step;
    }
    const n = fp(len);
    const ac = energy - sum * sum / d.both(n);
    if (@min(ac[0], ac[1]) < 1e-9 * n) return 0;
    return std.math.clamp((cross - sum[0] * sum[1] / n) / @sqrt(ac[0] * ac[1]), -1, 1);
}
const Stage = enum { warm, coarse, fine, hold };
pub const State = struct {
    input: d.Ring = .{},
    reference: d.Ring = .{},
    history: d.Ring = .{},
    coarse: d.Ring = .{},
    factor: usize = 1,
    lat: usize = 0,
    fade: usize = 0,
    period: usize = 0,
    cycle: usize = 0,
    gap: usize = 0,
    head: usize = 0,
    head_q: usize = 0,
    stride: usize = 1,
    n: usize = 0,
    q: usize = 0,
    begin: i32 = 0,
    end: i32 = 0,
    high: usize = 0,
    best: usize = 0,
    best_mag: f64 = 0,
    trace: [79]f32 = @splat(0),
    scores: [max_lag * 2 + 3]f64 = @splat(0),
    sr: f64 = 0,
    half_span: usize = 0,
    phase: Stage = .warm,
    total: usize = 0,
    down: usize = 0,
    partial: P = d.zero,
    initialized: bool = false,
    connected: bool = false,
    channel: usize = 0,
    mode: usize = 0,
    max_shift: usize = 0,
    learned: Shift = .{},
    candidate: ?Shift = null,
    active: Shift = .{},
    previous: Shift = .{},
    left: usize = 0,
    info: Reading = .{},

    pub fn init(s: *State, data: []P, sr: f64) void {
        std.debug.assert(data.len == count(sr));
        s.sr = sr;
        s.lat = latency(sr);
        s.factor = idx(@ceil(sr / 8000));
        std.debug.assert(s.factor <= max_factor);
        s.fade = idx(@round(sr * 0.009));
        s.period = idx(@round(sr * 0.045));
        s.n = idx(@round(sr * 0.036 / fp(s.factor)));
        s.stride = @max(1, idx(@floor(sr * 0.032 / 256)));
        const center = s.lat * 2 + 4;
        const tail = center + s.lat + 2;
        s.input.bind(data[0..center]);
        s.reference.bind(data[center..tail]);
        s.coarse.bind(data[tail..][0..coarse_capacity]);
        s.history.bind(data[tail + coarse_capacity ..]);
    }
    fn sweep(s: *State, stage: Stage, start: i32, last: i32) void {
        s.phase = stage;
        s.begin = start;
        s.end = last;
        s.high = 0;
        s.best = 0;
        s.best_mag = 0;
    }
    fn restart(s: *State, mode: usize, channel: usize, extent: usize, sc: bool) void {
        s.connected = sc;
        s.channel = channel;
        s.mode = mode;
        s.max_shift = extent;
        s.half_span = @min(max_lag, (extent + s.factor - 1) / s.factor);
        s.gap = @max(1, idx(s.sr * 0.026 / fp(2 * (s.half_span + s.factor) + 6)));
        s.q = 0;
        s.total = 0;
        s.partial = d.zero;
        s.down = 0;
        s.phase = .warm;
        s.info = .{ .reference = sc, .span_ms = if (mode == 0) 12 else fp(s.half_span * s.factor) * 1000 / s.sr };
        s.trace = @splat(0);
        s.learned = .{};
        s.candidate = null;
    }
    fn evaluate(s: *State, min: f64) void {
        // Peak-hold per display column, retaining polarity. 79 points place
        // zero lag exactly at the centre. This plot never drives a decision.
        if (s.phase == .coarse) {
            for (&s.trace, 0..) |*dest, j| dest.* = @floatCast(s.scores[(j * (s.high - 1) + 39) / 78]);
            for (s.scores[0..s.high], 0..) |coefficient, j| {
                const k = (j * 78 + s.half_span) / (2 * s.half_span);
                if (@abs(coefficient) > @abs(s.trace[k])) s.trace[k] = @floatCast(coefficient);
            }
        }
        const at = s.begin + @as(i32, @intCast(s.best));
        const i = s.best;
        const signed = s.scores[i];
        s.info.ambiguous = false;
        s.info.correlation = signed;
        if (s.phase == .coarse and s.best_mag >= min * 0.38) {
            // Strong repeating cycles cannot identify absolute time. Hold
            // the last reliable setting instead of following the loudest cycle.
            for (s.scores[0..s.high], 0..) |r, j| {
                if ((i +| 3 < j or j +| 3 < i) and @abs(r) >= s.best_mag * 0.98) {
                    s.info.ambiguous = true;
                    break;
                }
            }
            if (!s.info.ambiguous) {
                const grain: i32 = @intCast(s.factor);
                const limit: i32 = @intCast(s.max_shift);
                const k = at * grain;
                s.sweep(.fine, @max(-limit, k - grain - 1), @min(limit, k + grain + 1));
                return;
            }
        } else if (s.phase == .fine and s.best_mag >= min) {
            var shift = fp(@abs(at)) * (if (at < 0) @as(f64, -1) else 1);
            if (s.best_mag < 0.99999999 and i > 0 and i + 1 < s.high) {
                const l = s.scores[i - 1];
                const r = s.scores[i + 1];
                const amount = l + r - 2 * signed;
                if (@abs(amount) > 1e-9) shift += std.math.clamp(0.5 * (l - r) / amount, -0.5, 0.5);
            }
            const measured = Shift{ .offset = shift, .sign = if (signed < 0) -1 else 1 };
            if (s.candidate) |last| {
                if (@abs(last.offset - shift) < @max(1, s.sr * 0.00003) and last.sign == measured.sign) {
                    if (!s.info.locked or s.learned.sign != measured.sign or @abs(s.learned.offset - shift) > 0.055) s.learned = measured;
                    s.info.locked = true;
                }
            }
            s.candidate = measured;
            s.phase = .hold;
            return;
        }
        s.candidate = null;
        s.phase = .hold;
    }
    fn measure(s: *State, x: P, key: P, minimum: f64) void {
        const point = P{ mono(x, s.channel), mono(key, s.channel) };
        s.history.put(point);
        s.total += 1;
        s.partial += point;
        s.down += 1;
        if (s.down == s.factor) {
            s.coarse.put(s.partial / d.both(fp(s.factor)));
            s.q += 1;
            s.partial = d.zero;
            s.down = 0;
        }
        if (s.phase == .warm or s.phase == .hold) {
            if (s.phase == .warm and s.q < s.n + 2 * s.half_span + 3) return;
            if (s.phase == .hold and s.total - s.head < s.period) return;
            s.head = s.total;
            s.head_q = s.q;
            const span: i32 = @intCast(s.half_span);
            s.sweep(.coarse, -span, span);
            s.cycle = 0;
        }
        if (s.cycle != 0) {
            s.cycle -= 1;
            return;
        }
        s.cycle = s.gap - 1;
        const lag = s.begin + @as(i32, @intCast(s.high));
        const coef = if (s.phase == .coarse)
            correlation(&s.coarse, 1 + s.half_span + s.q - s.head_q, lag, 1, s.n)
        else
            correlation(&s.history, 1 + s.max_shift + s.total - s.head, lag, s.stride, 256);
        s.scores[s.high] = coef;
        if (@abs(coef) > s.best_mag) {
            s.best_mag = @abs(coef);
            s.best = s.high;
        }
        s.high += 1;
        if (lag == s.end) s.evaluate(minimum);
    }
    pub fn tick(s: *State, v: *const Values, x: P, key: P, sc: bool) P {
        const mode = idx(v[0]);
        const chan = idx(v[4]);
        const extent = @min(s.lat - 3, idx(@round(s.sr * v[2] * 0.001)));
        if (mode != s.mode or chan != s.channel or sc != s.connected or extent != s.max_shift)
            s.restart(mode, chan, extent, sc);
        if (sc and mode != 0 and (mode == 2 or !s.info.locked)) s.measure(x, key, v[5] * 0.01);
        var desired = if (mode == 0) Shift{ .offset = v[1] * 0.001 * s.sr } else s.learned;
        if (v[3] > 0) desired.sign = if (v[3] == 2) -1 else 1;
        if (@abs(desired.offset - @round(desired.offset)) < 1e-8) desired.offset = @round(desired.offset);
        if (!s.initialized) {
            s.active = desired;
            s.initialized = true;
        } else if (s.left == 0 and (s.active.sign != desired.sign or @abs(s.active.offset - desired.offset) > 1e-7)) {
            s.previous = s.active;
            s.active = desired;
            s.left = s.fade;
        }
        var y = s.active.apply(&s.input, s.lat);
        if (s.left != 0) {
            const t = fp(s.left) / fp(s.fade);
            const fade = t * t * (3 - 2 * t);
            y += d.both(fade) * (s.previous.apply(&s.input, s.lat) - y);
            s.left -= 1;
        }
        s.info.shift_samples = s.active.offset;
        s.info.shift_ms = s.active.offset * 1000 / s.sr;
        s.info.inverted = s.active.sign < 0;
        const ref = s.reference.read(s.lat);
        s.input.put(x);
        s.reference.put(if (sc) key else d.zero);
        return d.both(d.lin(v[7])) * switch (idx(v[6])) {
            1 => (y + ref) * d.both(0.5),
            2 => (y - ref) * d.both(0.5),
            3 => ref,
            else => y,
        };
    }
};

fn noise(n: usize) f64 {
    var v: u32 = @truncate(n);
    v = (v ^ (v >> 16)) *% 0x45d9f3b;
    v = (v ^ (v >> 16)) *% 0x45d9f3b;
    v ^= v >> 16;
    return fp(v & 0xffff) / 131072 - 0.25;
}
test "align both offset signs and reversed polarity with real history at host rates" {
    for ([_]f64{ 8000, 12000, 44100, 48000, 96000, 192000, 384000 }) |sr| {
        const mem = try std.testing.allocator.alloc(P, count(sr));
        defer std.testing.allocator.free(mem);
        for ([_]bool{ false, true }) |lagging| {
            var s = State{};
            s.init(mem, sr);
            const distance = idx(@floor(sr * 0.00405)) + 1;
            const late = if (lagging) distance else 0;
            const early = distance - late;
            const sign: f64 = if (lagging) -1 else 1;
            var v = @import("catalog.zig").spec(.@"align").defaults();
            v[0] = if (lagging) 1 else 2;
            for (0..idx(sr * 0.32)) |ix| {
                const t = ix + 10240;
                const a = d.both(noise(t - early));
                const b = d.both(sign * noise(t - late));
                const y = s.tick(&v, a, b, true);
                if (ix > idx(sr * 0.23)) try std.testing.expectApproxEqAbs(sign * noise(t - late - s.lat), y[0], 1e-8);
            }
            try std.testing.expect(s.info.locked);
            try std.testing.expect(s.info.inverted == lagging);
            try std.testing.expectApproxEqAbs(fp(late) - fp(early), s.info.shift_samples, 1e-6);
        }
    }
}
test "no ambiguous or uncorrelated match, no leaking key, manual delay has compensated sign" {
    const sr = 48000;
    const mem = try std.testing.allocator.alloc(P, count(sr));
    defer std.testing.allocator.free(mem);
    for (0..4) |i| {
        var s = State{};
        s.init(mem, sr);
        var v = @import("catalog.zig").spec(.@"align").defaults();
        if (i == 3) {
            v[0] = 0;
            v[1] = -2;
        }
        for (0..18000) |ix| {
            const x = switch (i) {
                0 => @sin(fp(ix) * d.pi * 2 / 48),
                1 => noise(ix),
                2 => @as(f64, 0),
                else => if (ix == 0) @as(f64, 1) else 0,
            };
            const key = if (i == 0) x else noise(ix + 23000);
            const y = s.tick(&v, d.both(x), d.both(key), true);
            if (i == 2) try std.testing.expectEqual(d.zero, y);
            if (i == 3) try std.testing.expectEqual(if (ix == s.lat - 96) @as(f64, 1) else 0, y[0]);
        }
        try std.testing.expect(!s.info.locked);
        if (i == 0) try std.testing.expect(s.info.ambiguous);
    }
}

test "fractional lag remains valid with DC, gain and a second uncorrelated signal" {
    const sr = 48000;
    const mem = try std.testing.allocator.alloc(P, count(sr));
    defer std.testing.allocator.free(mem);
    var s = State{};
    s.init(mem, sr);
    const v = @import("catalog.zig").spec(.@"align").defaults();
    const offset = 137.35;
    var taps: [1024]f64 = @splat(0);
    var sum: f64 = 0;
    var error_energy: f64 = 0;
    const coeff = d.delay(0.09, sr);
    for (0..24000) |n| {
        sum = d.track(sum, noise(n), coeff);
        taps[n % 1024] = sum;
        // Relative to the left ADC, the other ADC has a fractional recording delay.
        const copy = 0.65 * taps[(n + 1024 - 137) % 1024] + 0.35 * taps[(n + 1024 - 138) % 1024];
        const y = s.tick(&v, d.both(sum), d.both(copy * 0.7 + 0.003 + noise(n + 44100) * 0.01), true);
        if (n > 16000) {
            const e = y[0] - (0.65 * taps[(n + 1024 - 137 - s.lat) % 1024] + 0.35 * taps[(n + 1024 - 138 - s.lat) % 1024]);
            error_energy += e * e;
        }
    }
    try std.testing.expect(s.info.locked);
    try std.testing.expectApproxEqAbs(offset, s.info.shift_samples, 0.13);
    try std.testing.expect(@sqrt(error_energy / 8000) < 0.015);
}
