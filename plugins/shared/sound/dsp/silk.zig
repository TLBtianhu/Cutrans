//! Adaptive resonance reduction. A peak has to stand above other peaks,
//! not just above the troughs between harmonics in voiced material. Measure
//! in the selected stereo basis and subtract only the reconstructed residue.
const std = @import("std");
const d = @import("core.zig");
const c = @import("catalog.zig");
const mask = @import("mask.zig");
const fp = d.fp;
const B = d.both;
const T = mask.transform;
const n = mask.n;
const bins = T.bins;
const hop = n / 4;
const P = d.Pair;
const V = c.Values;

pub const State = struct {
    input: T.Samples = @splat(d.zero),
    work: T.Samples = undefined,
    out: T.Samples = @splat(d.zero),
    power: T.Curve = undefined,
    reference: T.Curve = undefined,
    weight: T.Curve = undefined,
    target: T.Curve = undefined,
    recent: T.Curve = @splat(0),
    attenuation: T.Curve = @splat(0),
    index: usize = 0,

    /// Two max-decay sweeps find the nearest competing partials in O(n).
    /// Skip the Hann main lobe on each side. A competitor a context-width
    /// away counts 4 dB less. Cap the slope for low notes and low FFT bins.
    fn envelope(s: *State, reach: f64, sr: f64) void {
        const step = @exp2(reach / 12) - 1;
        var left: f64 = 0;
        for (0..bins) |j| {
            s.weight[j] = @exp2(-@log2(@as(f64, 10)) * 0.4 / @max(1.6, 215 * n / sr, fp(j) * step));
            left = @max(left * s.weight[j], if (j >= 3) s.power[j - 3] else 0);
            s.reference[j] = left;
        }
        var right: f64 = 0;
        var j: usize = bins;
        while (j > 0) {
            j -= 1;
            right = @max(right * s.weight[j], if (j + 3 < bins) s.power[j + 3] else 0);
            s.reference[j] = @max(right, s.reference[j]);
        }
    }

    pub fn solve(s: *State, v: *const V, sr: f64) f64 {
        T.load(&s.work, &s.input, s.index);
        T.energy(&s.work, &s.power);
        s.envelope(v[4], sr);
        const min_power = d.lin(2 * v[11]);
        const memory = d.delay(48, sr / hop);
        s.target = @splat(0);
        for (1..bins - 1) |j| {
            const e = s.power[j];
            const previous = s.recent[j];
            // Remember a few bins around a peak so that a moving vowel
            // does not keep triggering the protection on every hop.
            s.recent[j] = @max(previous * memory, s.power[j - 1], e, s.power[j + 1]);
            if (e <= min_power or e < s.power[j - 1] or e <= s.power[j + 1]) continue;
            const contrast = 0.5 * d.db(e / (s.reference[j] + min_power)) - v[0];
            if (contrast <= 0) continue;
            const flux = mask.curve((0.5 * d.db(e / (previous + min_power)) - 3.0) / 12.0);
            const gate = mask.curve(0.5 * d.db(e / min_power) / 10);
            const loss = @min(v[1], 0.72 * contrast * mask.curve(contrast)) * gate * (1 - flux * v[12] * 0.01);
            // Cover adjacent Hann bins, including half-bin displacement.
            // Overlapping notches take the deeper value, never the sum.
            s.target[j] = @max(s.target[j], loss);
            inline for (.{ 1, 2 }) |w| {
                const side = loss * @as(f64, if (w == 1) 0.98 else 0.7);
                if (j >= w) s.target[j - w] = @max(s.target[j - w], side);
                if (j + w < bins) s.target[j + w] = @max(s.target[j + w], side);
            }
        }
        const attack = d.delay(v[5], sr / hop);
        const release = d.delay(v[6], sr / hop);
        var maximum: f64 = 0;
        for (0..bins) |k| {
            const cap = v[1] * mask.span(v, fp(k) * sr / n);
            const current = d.follow(&s.attenuation[k], @min(s.target[k], cap), attack, release);
            const a = if (current < 1e-9) 0 else @min(cap, current);
            s.attenuation[k] = a;
            maximum = @max(maximum, a);
            T.weight(&s.work, k, 1 - d.lin(-a));
        }
        if (maximum > 0) T.add(&s.work, &s.out, s.index);
        return maximum;
    }
};

test "Silk follows a moving upper partial, leaves bass and Side intact, removed gives an exact null" {
    const t = std.testing;
    const a = t.allocator;
    const s = try a.create(State);
    defer a.destroy(s);
    const delta = try a.create(State);
    defer a.destroy(delta);
    var v = c.spec(.silk).defaults();
    v[7] = 1;
    var u = v;
    u[8] = 1;
    var r: f64 = 0;
    for ([_]f64{ 44100, 48000, 96000, 192000 }) |sr| {
        s.* = .{};
        delta.* = .{};
        var sum: P = d.zero;
        var raw: P = d.zero;
        for (0..d.index(sr * 0.5) + n) |i| {
            const now = probe(fp(i) / sr);
            const phase = probe(fp(i -| n) / sr);
            const carrier = d.mid(now) + P{ 0.1, -0.1 } * B(now[1]);
            const dry = if (i >= n) d.mid(phase) + P{ 0.1, -0.1 } * B(phase[1]) else d.zero;
            const changed = mask.process(s, &v, sr, carrier, dry, &r);
            const rejected = mask.process(delta, &u, sr, carrier, dry, &r);
            if (d.amp(d.side(dry) - d.side(changed)) > 1e-13 or d.amp(changed + rejected - dry) > 1e-13) return error.Difference;
            if (fp(i) > sr * 0.2 + n) {
                sum += d.mid(changed) * phase;
                raw += d.mid(dry) * phase;
            }
        }
        const ratios = sum / raw;
        const low = d.db(ratios[0]);
        const high = d.db(ratios[1]);
        if (@abs(low) > 0.025 or high > -4.3 or high < -v[1] - 0.1) {
            std.debug.print("sr {d} Hz, low {d} dB, moving {d} dB\n", .{ sr, low, high });
            return error.MovingPeak;
        }
    }
}
fn probe(t: f64) P {
    return .{ 0.3 * @sin(2 * d.pi * 330 * t), 0.1 * @sin(2 * d.pi * (3920 * t + 500 * t * t)) };
}
test "Silk leaves evenly spaced harmonics and noise below floor, limits the first attack" {
    const t = std.testing;
    const s = try t.allocator.create(State);
    defer t.allocator.destroy(s);
    const sr: f64 = 48000;
    var v = c.spec(.silk).defaults();
    for (0..4) |pass| {
        s.* = .{};
        var r: f64 = 0;
        var maximum: f64 = 0;
        v[12] = if (pass == 2) 100 else 0;
        v[5] = 0.2;
        for (0..n * 4) |i| {
            const k = fp(i) * 2 * d.pi / sr;
            var x: f64 = 0;
            if (pass == 0) {
                for (1..45) |j| x += 0.011 * @sin(k * fp(j) * 300);
            } else if (pass == 1) {
                x = 1e-5 * @sin(k * 4200);
            } else if (i < n / 2) x = 0.2 * @sin(k * 3960);
            _ = mask.process(s, &v, sr, B(x), d.zero, &r);
            maximum = @max(maximum, r);
            if ((pass == 2 or pass == 3) and i >= 2 * hop - 1) break;
        }
        if ((pass == 0 and r > 0.01) or (pass == 1 and maximum != 0) or (pass == 2 and maximum > 0.02) or (pass == 3 and maximum < 1)) {
            std.debug.print("pass {} last {d} peak {d}\n", .{ pass, r, maximum });
            return error.Onset;
        }
    }
}
