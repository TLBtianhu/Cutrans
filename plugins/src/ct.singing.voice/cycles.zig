//! Voicebank preparation. Find a repeatable glottal phase near
//! each predicted period, then refine it using normalized correlation.
//! Breath and consonant intervals get a low periodicity estimate instead
//! of inventing a pitch there.
const std = @import("std");
const s = @import("signals.zig");
const Mark = @import("bank.zig").Mark;
const f = s.f;
const idx = s.idx;
const S = []const u8;
const A = std.mem.Allocator;
pub fn uint(comptime T: type, raw: S, offset: usize) T {
    return std.mem.readInt(T, raw[offset..][0..@sizeOf(T)], .little);
}
fn real(raw: S, offset: usize) f64 {
    return @bitCast(uint(u64, raw, offset));
}
pub const Frq = struct {
    raw: S = "",
    hop: usize = 256,
    n: usize = 0,
    typical: f32 = 300,
    pub fn read(raw: S) Frq {
        if (raw.len < 56 or !std.mem.eql(u8, raw[0..8], "FREQ0003")) return .{};
        const stride = uint(u32, raw, 8);
        const count: usize = uint(u32, raw, 36);
        const hz = real(raw, 12);
        if (stride < 8 or stride > 4096 or count == 0 or raw.len != 40 + count * 16) return .{};
        return .{ .raw = raw, .hop = stride, .n = count, .typical = if (hz >= 55 and hz <= 1200) @floatCast(hz) else 300 };
    }
    pub fn value(fr: Frq, i: usize) f32 {
        if (i >= fr.n) return 0;
        const x = real(fr.raw, 40 + i * 16);
        if (!(x >= 62 and x <= 1300 and x > fr.typical * 0.5 and x < fr.typical * 1.95)) return 0;
        return @floatCast(x);
    }
    fn frequency(fr: Frq, x: usize) f32 {
        const ind = x / fr.hop;
        const a = fr.value(ind);
        const b = fr.value(ind + 1);
        if (a == 0) return b;
        if (b == 0) return a;
        return a + (b - a) * f(x % fr.hop) / f(fr.hop);
    }
};
const Wave = struct {
    pcm: []const f32,
    fn corr(w: Wave, a: usize, b: usize, radius: usize, step: usize) f32 {
        @setFloatMode(.optimized);
        const pre = @min(@min(a, b), radius);
        const post = @min(w.pcm.len - @max(a, b), radius);
        var xx: f32 = 1.0e-8;
        var yy: f32 = 1.0e-8;
        var xy: f32 = 0;
        var i: usize = 0;
        while (i < pre + post) : (i += step) {
            const p = w.pcm[a - pre + i];
            const q = w.pcm[b - pre + i];
            xx += p * p;
            yy += q * q;
            xy += p * q;
        }
        return xy / @sqrt(xx * yy);
    }
    fn amplitude(w: Wave, c: usize, r: usize) f32 {
        const range = w.pcm[c -| r..@min(w.pcm.len, c + r)];
        var sum: f32 = 0;
        for (range) |v| sum += v * v;
        return @sqrt(sum / @max(1, f(range.len)));
    }
    // Fallback for unlabelled recordings. A normalized peak in 65..800
    // Hz provides a local prior. An unvoiced interval returns zero.
    fn estimate(w: Wave, c: usize, rate: usize) f32 {
        const last = @min(rate / 65, w.pcm.len -| c + 1);
        const min = rate / 800;
        if (c >= w.pcm.len or last <= min + 2) return 0;
        var peak: f32 = 0.54;
        var picked: usize = 0;
        var lag = min;
        while (lag < last and c + lag < w.pcm.len) : (lag += 3) {
            const cc = w.corr(c, c + lag, rate / 130, 5) - 0.12 * f(lag) / f(last);
            if (cc > peak) {
                peak = cc;
                picked = lag;
            }
        }
        if (picked == 0) return 0;
        return f(rate) / f(picked);
    }
};
pub fn marks(a: A, pcm: []const i16, frequency: Frq, rate: usize) ![]Mark {
    if (pcm.len < 8) return error.TooShort;
    const floats = try a.alloc(f32, pcm.len);
    defer a.free(floats);
    var dc: f32 = 0;
    for (pcm, floats) |v, *x| {
        const q = @as(f32, @floatFromInt(v)) / 32768;
        dc += 0.007 * (q - dc);
        x.* = q - dc;
    }
    const w = Wave{ .pcm = floats };
    var list: std.ArrayList(Mark) = .empty;
    try list.ensureTotalCapacity(a, idx(f(pcm.len) * frequency.typical / f(rate) * 1.15) + 8);
    var last = f(rate) / frequency.typical;
    var pos: usize = 0;
    var tick: usize = 0;
    var fallback: f32 = 0;
    var prev: f32 = 0;
    while (pos < pcm.len - 2) {
        if (frequency.n == 0 and pos >= tick) {
            fallback = w.estimate(pos, rate);
            tick = pos + rate / 75;
        }
        const hz = if (frequency.n != 0) frequency.frequency(pos) else fallback;
        const predicted = if (hz > 0) f(rate) / hz else last;
        const guess = s.clamp(predicted, f(rate) / 1500, f(rate) / 52);
        const reach = @max(2, idx(guess * 0.18));
        const target = pos + idx(@round(guess));
        const radius = @max(6, idx(guess * 0.52));
        const rms = w.amplitude(pos, radius);
        var best = target;
        var score: f32 = -2;
        if (target + reach < pcm.len and rms > 0.00065) {
            var i = target - reach;
            while (i <= target + reach) : (i += 2) {
                const detune = @abs(f(i - pos) / guess - 1);
                const val = w.corr(pos, i, radius, 4) - 3.1 * detune * detune;
                if (val > score) {
                    score = val;
                    best = i;
                }
            }
            const coarse = best;
            score = -2;
            for (coarse -| 2..@min(pcm.len, coarse + 3)) |j| {
                const detune = @abs(f(j - pos) / guess - 1);
                const val = w.corr(pos, j, radius, 1) - 2 * detune * detune;
                if (val > score) {
                    score = val;
                    best = j;
                }
            }
        }
        const periodicity = s.smooth((score - 0.29) / 0.59) * s.smooth((rms - 0.0006) / 0.006);
        const voiced = if (hz > 0) periodicity else periodicity * 0.25;
        const width = if (score > 0.42 and best > pos) f(best - pos) else guess;
        try list.append(a, .{ .center = f(pos), .period = width, .voiced = 0.78 * voiced + 0.22 * prev, .rms = rms });
        prev = voiced;
        last = if (hz > 0) guess else 0.9 * last + 0.1 * f(rate) / frequency.typical;
        pos = if (best > pos and score > 0.4) best else target;
    }
    if (list.items.len < 2) return error.NoCycles;
    return list.toOwnedSlice(a);
}
