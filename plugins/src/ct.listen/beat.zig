//! Estimate a steady beat from attacks, not waveform periodicity. Search
//! lag families first, refine both phase and period against the whole clip.
//! A silent or aperiodic input is a valid empty result.
const std = @import("std");
const sig = @import("signals.zig");
const A = std.mem.Allocator;
const f = sig.f;
const d = sig.d;
const idx = sig.idx;
const rate = 200;
pub const Config = struct { low: f32 = 75, high: f32 = 200, bias: f32 = 120 };
fn attacks(a: A, x: []const f32) ![]f32 {
    const stride = 240;
    const count = x.len / stride;
    const out = try a.alloc(f32, count);
    var past: [4]f32 = @splat(0);
    var avg: [4]f32 = @splat(0);
    var bass: f32 = 0;
    var low: f32 = 0;
    var high: f32 = 0;
    for (out, 0..) |*point, i| {
        @setFloatMode(.optimized);
        var energy: [4]f32 = @splat(0);
        const buf = x[i * stride ..][0..stride];
        for (buf) |v| {
            bass += 0.016 * (v - bass);
            low += 0.074 * (v - low);
            high += 0.31 * (v - high);
            const levels = [_]f32{ bass, low - bass, high - low, v - high };
            inline for (&energy, levels) |*e, l| e.* += l * l;
        }
        var sum: f32 = 0;
        inline for (energy, [_]f32{ 1.55, 1.15, 0.92, 0.84 }, 0..) |e, w, k| {
            const rms = @sqrt(e / 240.0);
            avg[k] = @max(rms, 0.984 * avg[k]);
            const delta = @max(0, rms - past[k]);
            sum += w * @min(1, delta / (0.003 + avg[k]));
            past[k] = @max(rms, 0.79 * past[k]);
        }
        point.* = sum;
    }
    // Adaptive floor, then local peak isolation. Keep a narrow shoulder so
    // noninteger periods and slightly early/late performers still correlate.
    var slow: f32 = 0;
    var peak: f32 = 0;
    for (out) |*v| {
        slow += 0.035 * (v.* - slow);
        const hit = @max(0, v.* - 1.32 * slow - 0.025);
        const value = @max(hit, peak * 0.65);
        v.* = value;
        peak = value;
    }
    return out;
}
fn lagCost(v: []const f32, lag: usize) f32 {
    @setFloatMode(.optimized);
    if (lag >= v.len) return 0;
    var xy: f32 = 0;
    var xx: f32 = 0;
    var yy: f32 = 0;
    for (v[lag..], v[0 .. v.len - lag]) |x, y| {
        xy += x * y;
        xx += x * x;
        yy += y * y;
    }
    return xy / @max(1e-12, @sqrt(xx * yy));
}
fn sample(ac: []const f32, lag: f32) f32 {
    const i = idx(lag);
    if (i + 1 >= ac.len) return 0;
    return ac[i] + (ac[i + 1] - ac[i]) * (lag - f(i));
}
const Fit = struct { period: f64 = 0, phase: f64 = 0, score: f32 = 0 };
fn alignPeaks(x: []const f32, period: f64) Fit {
    @setFloatMode(.optimized);
    var hist: [404]f32 = @splat(0);
    const bins = idx(@round(period));
    if (bins < 2 or bins >= hist.len) return .{};
    var cursor: f64 = 0;
    const step = d(bins) / period;
    for (x) |v| {
        const i = idx(cursor);
        const frac: f32 = @floatCast(cursor - d(i));
        hist[i] += v * (1 - frac);
        hist[if (i + 1 == bins) 0 else i + 1] += v * frac;
        cursor += step;
        if (cursor >= d(bins)) cursor -= d(bins);
    }
    var best: f32 = 0;
    var index: usize = 0;
    for (0..bins) |j| {
        var value = hist[j];
        inline for (1..5) |k| {
            const scale = (1.0 - @as(f32, k) * 0.2);
            value += scale * (hist[(j + bins - k) % bins] + hist[(j + k) % bins]);
        }
        if (value > best) {
            best = value;
            index = j;
        }
    }
    return .{ .score = best * @as(f32, @floatCast(@sqrt(period) / d(x.len))), .period = period, .phase = d(index) / step };
}
/// A steady pulse: beats per minute and the time of the first beat.
pub const Beat = extern struct { bpm: f64, first: f64, confidence: f64 };
pub fn estimate(a: A, input: []const f32, opts: Config) !?Beat {
    if (!(opts.low >= 36 and opts.high <= 320 and opts.high > opts.low and opts.bias > 0)) return error.InvalidTempoRange;
    const span = d(input.len) / 48000;
    if (span < 1.5) return null;
    const x = try attacks(a, input);
    defer a.free(x);
    const lo = 60.0 * rate / opts.high;
    const hi = 60.0 * rate / opts.low;
    var ac: [1350]f32 = @splat(0);
    var power: f32 = 0;
    var mean: f32 = 0;
    for (x) |v| {
        power += v * v;
        mean += v;
    }
    const noise = mean * mean / @max(1e-9, power * f(x.len));
    if (power < 0.02 or noise > 0.85) return null;
    const limit = @min(idx(@ceil(hi * 4)) + 3, x.len * 2 / 3);
    for (1..limit) |k| ac[k] = @max(0, lagCost(x, k) - noise);
    var top: f32 = 0;
    var lag: f32 = lo;
    var best: f32 = 0;
    while (lag <= hi + 0.001) : (lag += 0.25) {
        const bpm = 60.0 * rate / lag;
        const score = (sample(&ac, lag) + 0.52 * sample(&ac, 2 * lag) + 0.23 * sample(&ac, 3 * lag) + 0.16 * sample(&ac, 4 * lag) - 0.22 * sample(&ac, 0.5 * lag)) * (1 - @min(0.24, 0.16 * @abs(@log2(bpm / opts.bias))));
        if (score > top) {
            best = lag;
            top = score;
        }
    }
    if (top < 0.078) return null;
    var fit = Fit{};
    const beats = d(x.len) / best;
    const radius: f64 = @min(2.25, 0.024 * best + 0.25);
    const inc: f64 = @max(0.012, @min(0.15, 2.2 / beats));
    var t: f64 = @max(lo, best - radius);
    while (t <= @min(hi, best + radius)) : (t += inc) {
        const candidate = alignPeaks(x, t);
        if (candidate.score > fit.score) fit = candidate;
    }
    if (fit.period == 0) return null;
    const middle = fit.period;
    for (0..31) |i| {
        const period = middle + inc * (d(i) / 15 - 1);
        if (period < lo or period > hi) continue;
        const candidate = alignPeaks(x, period);
        if (candidate.score > fit.score) fit = candidate;
    }
    const bpm = 60.0 * rate / fit.period;
    var pos = fit.phase - 1;
    if (pos > fit.period - 2) pos -= fit.period;
    const first = @max(0, pos / rate);
    var support: usize = 0;
    var count: usize = 0;
    while (pos < d(x.len)) : (pos += fit.period) {
        const p = idx(@round(pos));
        var strength: f32 = 0;
        for (x[p -| 4..@min(x.len, p + 6)]) |v| strength = @max(strength, v);
        if (strength > 0.14) support += 1;
        count += 1;
    }
    if (support < 3 or support * 6 < count) return null;
    return .{ .bpm = bpm, .first = first, .confidence = sig.clamp(top, 0, 1) };
}
