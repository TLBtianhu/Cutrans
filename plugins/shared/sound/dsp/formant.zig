//! Change a voice's spectral envelope without moving its excitation.
//! Dry stays at host rate. The two channels share a real weight per
//! conjugate bin pair, including when only one M/S component is selected.
const std = @import("std");
const d = @import("core.zig");
const c = @import("catalog.zig");
const mask = @import("mask.zig");
const n = mask.n;
const T = mask.transform;
const last = T.bins - 1;
const hop = n / 4;
const fp = d.fp;
const clamp = std.math.clamp;

// A 2048-sample bin grid is useful for the filter, but at 96 kHz it only
// spans two periods of a 100 Hz vowel. Keep a *separate* decimated history
// for detection so raising the sample rate doesn't turn low notes into noise.
// This never resamples the path heard by the listener.
const det = 1024;
const D = @import("window.zig").Transform(det);
const Analysis = struct {
    past: D.Samples = @splat(d.zero),
    work: D.Samples = undefined,
    sum: d.Pair = d.zero,
    head: usize = 0,
    count: usize = 0,
    rate: f64 = 0,
    channel: f64 = -1,
    fn push(a: *Analysis, x: []const d.Pair, sr: f64, channel: f64) void {
        if (a.rate != sr or a.channel != channel) a.* = .{ .rate = sr, .channel = channel };
        const div = @max(1, d.index(@ceil(sr / 17000)));
        for (x) |v| {
            a.sum += v;
            a.count += 1;
            if (a.count != div) continue;
            a.past[a.head] = a.sum / d.both(fp(div));
            a.sum = d.zero;
            a.count = 0;
            a.head = (a.head + 1) % det;
        }
    }
    fn note(a: *Analysis) Voice {
        var power: D.Curve = undefined;
        D.load(&a.work, &a.past, a.head);
        D.energy(&a.work, &power);
        const rate = a.rate / @max(1, @ceil(a.rate / 17000));
        return Voice.find(&power, &a.work, rate);
    }
};
const Voice = struct {
    hz: f64,
    strength: f64,
    // A lag in the inverse transform of the magnitude approximates the
    // spacing of a harmonic comb. Taking magnitude, not power, lets weak
    // upper harmonics help before a single strong resonance dominates.
    fn find(power: *const D.Curve, temp: *D.Samples, rate: f64) Voice {
        temp[0] = d.zero;
        temp[det / 2] = d.zero;
        for (1..det / 2) |i| {
            const hz = fp(i) * rate / det;
            const level = @sqrt(power[i]) * @min(1, hz / 95) * @min(1, 5200 / hz);
            temp[i] = .{ level, 0 };
            temp[det - i] = temp[i];
        }
        D.fft(temp, true);
        const denom = @max(temp[0][0], 1e-13);
        const lo = @max(2, d.index(rate / 840));
        const hi: usize = @min(det / 3, d.index(rate / 55));
        const unpitched = Voice{ .hz = 210, .strength = 0 };
        if (lo >= hi) return unpitched;
        // Counteract the finite analysis window at longer lags. Prefer the
        // earliest good peak, not a second or third multiple of the period.
        var best: f64 = 0;
        for (lo..hi + 1) |i| {
            const corr = temp[i][0] / (denom * (1 - D.table[1][i]));
            if (temp[i][0] >= temp[i - 1][0] and temp[i][0] > temp[i + 1][0]) best = @max(best, corr);
        }
        if (best < 0.13) return unpitched;
        for (lo..hi + 1) |i| {
            const a = temp[i - 1][0];
            const b = temp[i][0];
            const e = temp[i + 1][0];
            const corr = b / (denom * (1 - D.table[1][i]));
            if (b < a or b <= e or corr < best * 0.80) continue;
            const lag = fp(i) + clamp(0.5 * (a - e) / (a + e - 2 * b), -0.5, 0.5);
            return .{ .hz = rate / lag, .strength = mask.curve((corr - 0.14) / 0.50) };
        }
        return unpitched;
    }
};

fn integral(sums: *const T.Curve, pos: f64) f64 {
    const x = clamp(pos, 0, fp(last));
    const i: usize = @min(last - 1, d.index(x));
    return sums[i] + (x - fp(i)) * (sums[i + 1] - sums[i]);
}

// A box spanning one harmonic interval nulls the periodic ripple. Repeat
// once, with fractional bin boundaries, to interpolate across the gaps.
// Prefix sums keep the cost independent of note or smoothing width.
fn smooth(a: *T.Curve, sums: *T.Curve, width: f64) void {
    sums[0] = 0;
    for (1..T.bins) |i| sums[i] = sums[i - 1] + (a[i - 1] + a[i]) * 0.5;
    const radius = width * 0.5;
    for (a, 0..) |*y, i| {
        const l = @max(0, fp(i) - radius);
        const r = @min(fp(last), fp(i) + radius);
        y.* = (integral(sums, r) - integral(sums, l)) / (r - l);
    }
}

// At 192 kHz a fixed 2048 bin FFT has 93.75 Hz spacing, too coarse to
// move a low vowel. Oversampled hosts use a bandlimited difference path;
// the original, delay-compensated audio never goes through a rate converter.
const taps_radius = 12;
const filter_len = 2 * taps_radius;
const biggest = 4;
fn factor(sr: f64) usize {
    return if (sr <= 96000) 1 else if (sr <= 192000) 2 else if (sr <= 288000) 3 else 4;
}
pub fn latency(sr: f64) usize {
    const q = factor(sr);
    return if (q == 1) n else (n + filter_len) * q;
}
pub fn spectralRate(sr: f64) f64 {
    return sr / fp(factor(sr));
}
fn taps(comptime q: usize) [q * filter_len + 1]f64 {
    @setEvalBranchQuota(400000);
    const edge = q * taps_radius;
    var h: [q * filter_len + 1]f64 = undefined;
    const cutoff = 0.396 / fp(q);
    var total: f64 = 0;
    for (&h, 0..) |*tap, k| {
        const t = fp(k) - fp(edge);
        const a = d.pi * t / fp(edge);
        const sinc = if (k == edge) 2 * cutoff else @sin(2 * cutoff * d.pi * t) / (d.pi * t);
        tap.* = sinc * (0.42 + 0.5 * @cos(a) + 0.08 * @cos(2 * a));
        total += tap.*;
    }
    for (&h) |*tap| tap.* /= total;
    return h;
}
const Band = struct {
    raw: [128]d.Pair = @splat(d.zero),
    delta: [32]d.Pair = @splat(d.zero),
    head: usize = 0,
    writer: usize = 0,
    phase: usize = 0,
    fn step(b: *Band, comptime q: usize, s: *State, v: *const c.Values, sr: f64, x: d.Pair, reduction: *f64) d.Pair {
        comptime std.debug.assert(1 < q and q <= biggest and q * filter_len < 128);
        const h = comptime taps(q);
        b.head = (b.head + 127) % 128;
        b.raw[b.head] = x;
        if (b.phase == 0) {
            var low = d.zero;
            for (h, 0..) |co, k| low += b.raw[(b.head + k) % 128] * d.both(co);
            b.writer = (b.writer + 31) % 32;
            b.delta[b.writer] = mask.change(s, v, sr / fp(q), low, reduction);
        }
        var residual = d.zero;
        var j: usize = 0;
        var k = b.phase;
        while (k < h.len) : (k += q) {
            residual += b.delta[(b.writer + j) % 32] * d.both(fp(q) * h[k]);
            j += 1;
        }
        b.phase = (b.phase + 1) % q;
        return residual;
    }
};
pub const State = struct {
    band: Band = .{},
    input: T.Samples = @splat(d.zero),
    work: T.Samples = undefined,
    analysis: Analysis = .{},
    out: T.Samples = @splat(d.zero),
    power: T.Curve = undefined,
    curve: T.Curve = undefined,
    prefix: T.Curve = undefined,
    history: T.Curve = @splat(0),
    attenuation: T.Curve = @splat(0),
    index: usize = 0,
    period_hz: f64 = 0,
    strength: f64 = 0,

    pub fn tick(s: *State, v: *const c.Values, sr: f64, x: d.Pair, dry: d.Pair, reduction: *f64) d.Pair {
        const residual = switch (factor(sr)) {
            inline 2, 3, 4 => |q| s.band.step(q, s, v, sr, x, reduction),
            else => mask.change(s, v, sr, x, reduction),
        };
        return mask.finish(v, dry, residual);
    }
    fn clear(s: *State) f64 {
        @memset(&s.attenuation, 0);
        @memset(&s.history, 0);
        s.period_hz = 0;
        s.strength = 0;
        return 0;
    }

    pub fn solve(s: *State, v: *const c.Values, sr: f64) f64 {
        const offset = (s.index + n - hop) % n;
        s.analysis.push(s.input[offset..][0..hop], sr, v[7]);
        if (v[0] == 0 or v[1] == 0) return s.clear();
        T.load(&s.work, &s.input, s.index);
        T.energy(&s.work, &s.power);
        var power: f64 = 0;
        var top: f64 = 0;
        for (&s.power) |x| {
            power += x;
            top = @max(top, x);
        }
        const active = mask.curve((0.5 * d.db(power) - v[11]) / 10.0);
        if (active <= 0 or top < 1e-20) return s.clear();
        const voice = s.analysis.note();
        // The longer pitch history can carry a previous vowel into a short
        // hiss. Guard the current block separately using its own top end.
        var hiss: f64 = 0;
        for (s.power[@min(T.bins, d.index(5500 * n / sr))..]) |p| hiss += p;
        const strength = voice.strength * mask.curve((0.72 - hiss / power) / 0.49);
        const certainty = active * (1 - v[12] * 0.01 * (1 - strength));
        if (certainty <= 1e-5) return s.clear();
        s.strength = strength;
        s.period_hz = if (strength > 0) voice.hz else 0;
        for (&s.curve, &s.power) |*x, y| x.* = @sqrt(y);
        const width = @max(1.65, voice.hz * n / sr);
        smooth(&s.curve, &s.prefix, width);
        smooth(&s.curve, &s.prefix, width * (1 + v[4] * 0.012));
        const floor = @sqrt(top) * 0.0006;
        for (&s.curve) |*x| x.* = d.db(x.* + floor);

        // Evaluating the old envelope lower on the axis moves it up in
        // the output. Keep the original bin, phase, and harmonic index.
        const warp = @exp2(-v[0] / 1200);
        const pole = d.delay(v[5], sr / hop);
        var before: f64 = 0;
        var after: f64 = 0;
        for (&s.prefix, &s.power, 0..) |*weight, p, k| {
            const source = fp(k) * warp;
            const hz = fp(k) * sr / n;
            // No extrapolation above Nyquist. Taper before the source or
            // destination leaves the measurable part of the spectrum.
            weight.* = mask.span(v, hz) * mask.curve((fp(last) - @max(fp(k), source)) / (0.12 * fp(last)));
            if (weight.* == 0) {
                s.history[k] = 0;
                continue;
            }
            const target = integral(&s.curve, source) - s.curve[k];
            const change = clamp(target, -v[1], v[1]);
            s.history[k] = d.track(s.history[k], change, pole);
            before += p * weight.*;
            after += p * weight.* * d.lin(2 * s.history[k]);
        }
        const match = if (before > 1e-16) clamp(0.5 * d.db(after / before), -12, 12) * 0.01 * v[6] else 0;
        var peak: f64 = 0;
        for (&s.attenuation, &s.prefix, &s.history, 0..) |*loss, region, desired, k| {
            loss.* = certainty * region * clamp(match - desired, -v[1], v[1]);
            peak = @max(peak, @abs(loss.*));
            T.weight(&s.work, k, 1 - d.lin(-loss.*));
        }
        if (peak > 0) T.add(&s.work, &s.out, s.index);
        return peak;
    }
};

fn resonance(hz: f64, center: f64, spread: f64) f64 {
    const delta = (hz - center) / spread;
    return @exp(-0.5 * delta * delta);
}

test "Formant changes both vocal resonances without moving a partial or the untouched Side" {
    const t = std.testing;
    const sr = 48000;
    const period = 480;
    const harmonics = 50;
    var cycle: [period]d.Pair = undefined;
    for (&cycle, 0..) |*y, i| {
        var mid: f64 = 0;
        for (1..harmonics + 1) |k| {
            const hz = fp(k) * 100;
            const amp = (0.04 + resonance(hz, 600, 130) + 0.78 * resonance(hz, 1500, 180) + 0.3 * resonance(hz, 3100, 245));
            mid += 0.024 * amp * @sin((2 * d.pi * fp(k * i) / period) + 0.43 * fp(k * k));
        }
        const side = 0.04 * @sin(2 * d.pi * 37 * fp(i) / period);
        y.* = .{ mid + side, mid - side };
    }
    const state = try t.allocator.create(State);
    defer t.allocator.destroy(state);
    for ([_]f64{ 0, 300, -450 }) |cents| {
        state.* = .{};
        var v = c.spec(.formant).defaults();
        v[0] = cents;
        v[7] = 1;
        var r: f64 = 0;
        var acc: [period]f64 = @splat(0);
        var input: f64 = 0;
        var power: f64 = 0;
        var drift: f64 = 0;
        const rounds = 60;
        for (0..period * rounds + n) |i| {
            const x = cycle[i % period];
            const dry = if (i < n) d.zero else cycle[(i - n) % period];
            const out = mask.process(state, &v, sr, x, dry, &r);
            if (d.amp(d.side(dry) - d.side(out)) > 1e-11 or !std.math.isFinite(r) or r > v[1] + 1e-10) return error.InvalidReconstruction;
            if (cents == 0 and d.amp(dry - out) != 0) return error.Changed;
            if (i < n + period * 20) continue;
            const j = (i - n) % period;
            const value = d.mid(out)[0];
            if (i >= n + period * 21) drift += @abs(value - acc[j]);
            acc[j] = value;
            power += value * value;
            input += d.mid(dry)[0] * d.mid(dry)[0];
        }
        // Demodulate each fixed harmonic within the first two vowel bands.
        var loudest = [_]f64{ 0, 0 };
        var band = [_]usize{ 0, 0 };
        for (1..23) |k| {
            var sum: d.Pair = d.zero;
            for (acc, 0..) |y, i| {
                const angle = 2 * d.pi * fp(i * k) / period;
                sum += d.both(y) * d.Pair{ @sin(angle), @cos(angle) };
            }
            const index: usize = if (k < 10) 0 else 1;
            const level = @reduce(.Add, sum * sum);
            if (level > loudest[index]) {
                band[index] = k * 100;
                loudest[index] = level;
            }
        }
        if (cents != 0 and @abs(state.period_hz - 100) > 1) return error.Fundamental;
        if (drift / (period * (rounds - 21)) > 0.002 or @abs(0.5 * d.db(power / input)) > 1.5) return error.Ripple;
        for (band, [_]f64{ 600, 1500 }) |found, original| {
            const target = original * @exp2(cents / 1200);
            if (@abs(fp(found) - target) > 100) {
                std.debug.print("shift {d} peaks {any}, wanted {d:.1} Hz\n", .{ cents, band, target });
                return error.Unshifted;
            }
        }
    }
}

test "Formant stays finite at every rate and handles unvoiced noise without a new pitch" {
    const t = std.testing;
    const s = try t.allocator.create(State);
    defer t.allocator.destroy(s);
    try t.expect(@sizeOf(State) < 200 * 1024);
    var rng = std.Random.DefaultPrng.init(0x9a42cf34);
    var r: f64 = 0;
    for ([_]f64{ 8000, 44100, 48000, 96000, 192000, 384000 }) |sr| {
        s.* = .{};
        var v = c.spec(.formant).defaults();
        for (0..n * 8) |i| {
            v[0] = if (i % (n * 2) < n) -2400 else 2400;
            v[12] = if (i < n * 4) 100 else 0;
            const x = d.both((rng.random().float(f64) - 0.5) * 0.28);
            const dry = s.input[s.index];
            const out = mask.process(s, &v, sr, x, dry, &r);
            if (!std.math.isFinite(out[0]) or r > v[1]) return error.NonFinite;
            if (sr == 48000 and i > 2 * n and i < 4 * n and d.amp(out - dry) > 1e-7) return error.FakePitch;
        }
    }
}
