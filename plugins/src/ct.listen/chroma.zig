//! 48 kHz mono -> 6 kHz -> Hann STFT -> weight of the twelve pitch classes.
//! One reusable FFT plan per invocation, no allocations in the hop loop.
const std = @import("std");
const A = std.mem.Allocator;
const decimation = 8;
const rate = 48000 / decimation;
const max_voices = 12;
pub const Config = struct {
    low: f32 = 35,
    high: f32 = 1500,
    hop: u32 = 50,
    voices: u32 = 6,
    gate: f32 = -60,
    window_ms: u32 = 171,
    bass_high: f32 = 220,
    suppress: f32 = 0.85,
    threshold: f32 = 0.08,
};

fn f(i: usize) f32 {
    return @floatFromInt(i);
}
pub fn midi(hz: f32) f32 {
    return 69 + 12 * @log2(hz / 440);
}

// Symmetric Blackman-windowed low-pass, centred on each retained sample.
// 2.8 kHz cutoff leaves a transition band above the 2 kHz analysis limit.
const radius = 48;
const kernel = blk: {
    @setEvalBranchQuota(20000);
    var out: [radius * 2 + 1]f32 = undefined;
    var sum: f32 = 0;
    const cutoff = 2800.0 / 24000.0;
    for (&out, 0..) |*v, k| {
        const x = (f(k) - radius) * std.math.pi;
        const win = 0.42 + 0.5 * @cos(x / radius) + 0.08 * @cos(2 * x / radius);
        v.* = win * if (k == radius) @as(f32, cutoff) else @sin(x * cutoff) / x;
        sum += v.*;
    }
    for (&out) |*v| v.* /= sum;
    break :blk out;
};
fn reduce(a: A, pcm: []const f32) ![]f32 {
    const n = pcm.len;
    const result = try a.alloc(f32, (n + decimation - 1) / decimation);
    for (result, 0..) |*v, i| {
        @setFloatMode(.optimized);
        const at = i * decimation;
        var sum: f32 = 0;
        if (at >= radius and at + radius < n) {
            const samples = pcm[at - radius ..][0..kernel.len];
            inline for (kernel, 0..) |h, k| sum += h * samples[k];
        } else for (kernel, 0..) |h, k| {
            if (at + k >= radius and at + k < n + radius) sum += h * pcm[at + k - radius];
        }
        v.* = sum;
    }
    return result;
}

pub const Peak = struct { hz: f32, midi: f32, weight: f32 };
pub const Frame = struct {
    rms: f32 = 0,
    bass: f32 = 0,
    chroma: [12]f32 = @splat(0),
    peaks: []const Peak = &.{},
};
const Candidate = struct {
    hz: f32,
    amplitude: f32,
    residual: f32,
    salience: f32 = 0,
};
const Plan = struct {
    re: []f32,
    im: []f32,
    cosine: []f32,
    sine: []f32,
    reverse: []u16,
    hann: []f32,
    candidates: []Candidate,

    fn init(a: A, size: usize) !Plan {
        // At least 1.5x zero padding for sub-bin peak interpolation.
        var n: usize = 1;
        var bits: u4 = 0;
        while (n < size + size / 2) : (n *= 2) bits += 1;
        const plan = Plan{
            .re = try a.alloc(f32, n),
            .im = try a.alloc(f32, n),
            .cosine = try a.alloc(f32, n),
            .sine = try a.alloc(f32, n),
            .reverse = try a.alloc(u16, size),
            .hann = try a.alloc(f32, size),
            .candidates = try a.alloc(Candidate, n / 2),
        };
        for (plan.reverse, 0..) |*r, i| {
            r.* = @bitReverse(@as(u16, @intCast(i))) >> (15 - (bits - 1));
            plan.hann[i] = 0.5 - 0.5 * @cos(std.math.tau * (f(i) + 0.5) / f(size));
        }
        var half: usize = 1;
        while (half < n) : (half *= 2) {
            for (0..half) |j| {
                const phi = -std.math.pi * f(j) / f(half);
                plan.cosine[half + j] = @cos(phi);
                plan.sine[half + j] = @sin(phi);
            }
        }
        return plan;
    }

    fn spectrum(plan: Plan, x: []const f32) void {
        @setFloatMode(.optimized);
        const re = plan.re;
        const im = plan.im;
        const n = re.len;
        @memset(re, 0);
        @memset(im, 0);
        var mean: f32 = 0;
        for (x) |sample| mean += sample;
        mean /= f(x.len);
        for (x, 0..) |sample, i| {
            const window = if (x.len == plan.hann.len) plan.hann[i] else 0.5 - 0.5 * @cos(std.math.tau * (f(i) + 0.5) / f(x.len));
            re[plan.reverse[i]] = (sample - mean) * window;
        }

        // First two butterfly stages for real input.
        var base: usize = 0;
        while (base < n) : (base += 4) {
            const a = re[base] + re[base + 1];
            const b = re[base] - re[base + 1];
            const c = re[base + 2] + re[base + 3];
            const d = re[base + 2] - re[base + 3];
            re[base] = a + c;
            re[base + 2] = a - c;
            re[base + 1] = b;
            re[base + 3] = b;
            im[base + 1] = -d;
            im[base + 3] = d;
        }
        const V = @Vector(4, f32);
        var half: usize = 4;
        while (half < n) : (half *= 2) {
            base = 0;
            while (base < n) : (base += half * 2) {
                var j: usize = 0;
                while (j < half) : (j += 4) {
                    const k = base + j;
                    const s = k + half;
                    const wr: V = plan.cosine[half + j ..][0..4].*;
                    const wi: V = plan.sine[half + j ..][0..4].*;
                    const ar: V = re[k..][0..4].*;
                    const ai: V = im[k..][0..4].*;
                    const br: V = re[s..][0..4].*;
                    const bi: V = im[s..][0..4].*;
                    const tr = wr * br - wi * bi;
                    const ti = wr * bi + wi * br;
                    re[k..][0..4].* = ar + tr;
                    im[k..][0..4].* = ai + ti;
                    re[s..][0..4].* = ar - tr;
                    im[s..][0..4].* = ai - ti;
                }
            }
        }
        for (0..n / 2 + 1) |i| re[i] = re[i] * re[i] + im[i] * im[i];
    }

    fn detect(plan: Plan, x: []const f32, cfg: Config, frame: *Frame, out: []Peak) void {
        if (x.len < 24) return;
        plan.spectrum(x);
        const power = plan.re;
        const bin = rate / f(power.len);
        const end = power.len / 2;
        var max_power: f32 = 0;
        for (power[1..end]) |p| max_power = @max(max_power, p);
        if (!(max_power > 0)) return;

        // Fit a parabola to log-power around each local maximum. A conservative
        // floor also discards the Hann sidelobes of much louder partials.
        var count: usize = 0;
        const floor = max_power * 0.00085;
        for (1..end) |k| {
            const mid = power[k];
            if (mid < floor or mid <= power[k - 1] or mid < power[k + 1]) continue;
            const l = @log2(@max(1e-24, power[k - 1]));
            const r = @log2(@max(1e-24, power[k + 1]));
            const m = @log2(@max(1e-24, mid));
            const delta = std.math.clamp((r - l) * 0.5 / @max(1e-8, 2 * m - l - r), -0.5, 0.5);
            const hz = (f(k) + delta) * bin;
            if (hz < 20 or hz > 2550) continue;
            const amp = @exp2((m + (r - l) * delta * 0.25) * 0.5);
            plan.candidates[count] = .{ .hz = hz, .amplitude = amp, .residual = amp };
            count += 1;
        }

        // Lower peaks can account for energy at integer multiples. Match only
        // measured peaks, never invent a missing fundamental. Cap each
        // subtraction so an independently loud octave can remain visible.
        const candidates = plan.candidates[0..count];
        var best: f32 = 0;
        for (candidates, 0..) |*c, i| {
            if (c.hz > cfg.high) break;
            if (c.residual <= 0) continue;
            const strength = c.residual;
            var support: f32 = 0;
            var j = i + 1;
            for (2..11) |h| {
                const target = c.hz * f(h);
                if (target > 2550 or j >= count) break;
                const tol = @max(bin * 0.65, @min(9, target * 0.011));
                while (j < count and candidates[j].hz < target - tol) j += 1;
                if (j == count or candidates[j].hz > target + tol) continue;
                if (j + 1 < count and @abs(candidates[j + 1].hz - target) < @abs(candidates[j].hz - target)) j += 1;
                const partial = &candidates[j];
                const drift = (partial.hz - target) / tol;
                const match = 1 - drift * drift;
                support += match * @min(strength, partial.amplitude) / @sqrt(f(h));
                const explained = match * cfg.suppress * strength * 1.55 / f(h);
                partial.residual = @max(0, partial.residual - explained);
            }
            if (c.hz < cfg.low) continue;
            c.salience = strength + cfg.suppress * support;
            best = @max(best, c.salience);
        }
        if (!(best > 0)) return;
        var kept: usize = 0;
        var bass_strength: f32 = 0;
        var total: f32 = 0;
        for (candidates) |c| {
            if (c.salience < best * cfg.threshold or c.salience <= 0) continue;
            const p = Peak{ .hz = c.hz, .midi = midi(c.hz), .weight = c.salience / best };
            if (c.hz <= cfg.bass_high and p.weight > bass_strength) {
                frame.bass = p.midi;
                bass_strength = p.weight;
            }
            frame.chroma[@as(usize, @intFromFloat(@round(p.midi))) % 12] += p.weight;
            total += p.weight;
            var pos = kept;
            while (pos > 0 and out[pos - 1].weight < p.weight) : (pos -= 1) {
                if (pos < out.len) out[pos] = out[pos - 1];
            }
            if (pos < out.len) {
                out[pos] = p;
                kept = @min(kept + 1, out.len);
            }
        }
        if (total > 0) for (&frame.chroma) |*v| {
            v.* /= total;
        };
        frame.peaks = out[0..kept];
    }
};

pub fn analyze(a: A, pcm: []const f32, cfg: Config) ![]Frame {
    if (pcm.len < 48) return error.EmptyAudioWindow;
    const hop = cfg.hop * 48;
    const size = cfg.window_ms * (rate / 1000);
    const signal = try reduce(a, pcm);
    const n = pcm.len;
    const frames = try a.alloc(Frame, (n + hop - 1) / hop);
    const peaks = try a.alloc(Peak, frames.len * cfg.voices);
    const fft = try Plan.init(a, size);
    const gate = @exp2(cfg.gate / 6.0205999);
    var used: usize = 0;
    for (frames, 0..) |*frame, i| {
        const first = i * hop;
        const last = @min(first + hop, n);
        frame.* = .{};
        const part = signal[first / decimation .. (last + decimation - 1) / decimation];
        var energy: f32 = 0;
        for (part) |v| energy += v * v;
        frame.rms = @sqrt(energy / f(part.len));
        if (!(frame.rms > gate)) continue;
        const center = (first + last) / (2 * decimation);
        const left = center -| size / 2;
        const right = @min(center + size / 2, signal.len);
        fft.detect(signal[left..right], cfg, frame, peaks[used .. used + cfg.voices]);
        used += frame.peaks.len;
    }
    return frames;
}

/// Major 0 to 11 from C, minor 12 to 23. Null when no triad stands out.
pub fn chord(chroma: [12]f32) ?u8 {
    var total: f32 = 0;
    for (chroma) |v| total += v;
    if (total <= 0) return null;
    var best: f32 = 0;
    var second: f32 = 0;
    var name: u8 = 0;
    for (0..24) |i| {
        const root = i % 12;
        const third: usize = if (i < 12) 4 else 3;
        const score = (chroma[root] * 1.05 + chroma[(root + third) % 12] + chroma[(root + 7) % 12] * 0.95) / total;
        if (score > best) {
            second = best;
            best = score;
            name = @intCast(i);
        } else second = @max(second, score);
    }
    return if (best > 0.55 and best > second * 1.02) name else null;
}
/// Krumhansl's key profiles, compared by correlation. Same numbering.
pub fn key(chroma: [12]f32) ?u8 {
    const major = [12]f32{ 6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88 };
    const minor = [12]f32{ 6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17 };
    var best: f32 = 0.3;
    var name: ?u8 = null;
    for (0..24) |i| {
        var turned: [12]f32 = undefined;
        for (&turned, 0..) |*v, k| v.* = chroma[(i + k) % 12];
        const r = correlation(turned, if (i < 12) major else minor);
        if (r > best) {
            best = r;
            name = @intCast(i);
        }
    }
    return name;
}
fn correlation(x: [12]f32, y: [12]f32) f32 {
    const V = @Vector(12, f32);
    const a = @as(V, x) - @as(V, @splat(@reduce(.Add, @as(V, x)) / 12));
    const b = @as(V, y) - @as(V, @splat(@reduce(.Add, @as(V, y)) / 12));
    return @reduce(.Add, a * b) / @max(1e-9, @sqrt(@reduce(.Add, a * a) * @reduce(.Add, b * b)));
}
test "triads and keys" {
    var c: [12]f32 = @splat(0.02);
    for ([_]usize{ 9, 0, 4 }) |k| c[k] = 0.3;
    try std.testing.expectEqual(@as(?u8, 21), chord(c));
    try std.testing.expectEqual(@as(?u8, null), chord(@splat(0)));
    const scale = [12]f32{ 3, 0, 2, 0, 2.5, 2, 0, 3, 0, 2, 0, 1 };
    try std.testing.expectEqual(@as(?u8, 0), key(scale));
}
