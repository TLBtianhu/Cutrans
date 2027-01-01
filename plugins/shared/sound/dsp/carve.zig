//! Stereo-preserving unmasking. A second bus drives a smooth attenuation
//! surface over time and frequency. Only the rejected component is
//! reconstructed. Thus silence on the key leaves the original samples
//! exactly unchanged, including all channels outside the chosen routing.
const std = @import("std");
const d = @import("core.zig");
const c = @import("catalog.zig");
const P = d.Pair;
const B = d.both;
const fp = d.fp;
const V = c.Values;
const mask = @import("mask.zig");
pub const n = mask.n;
const hop = n / 4;
const transform = mask.transform;
const bins = transform.bins;
const Frame = transform.Samples;
const Curve = transform.Curve;
const curve = mask.curve;
const span = mask.span;
pub const State = struct {
    signal: Frame = @splat(d.zero),
    key: Frame = @splat(d.zero),
    work: Frame = undefined,
    out: Frame = @splat(d.zero),
    attenuation: Curve = @splat(0),
    weight: Curve = @splat(0),
    key_power: Curve = undefined,
    signal_power: Curve = undefined,
    sweep: Curve = undefined,
    index: usize = 0,
    maximum: f64 = 0,
    active: bool = false,

    // Forward and backward sweeps spread a key's influence in semitones.
    // No quadratic scan across the rest of the bins, or heap scratch.
    fn solve(s: *State, v: *const V, sr: f64, side: bool) void {
        if (side) {
            transform.load(&s.work, &s.key, s.index);
            transform.energy(&s.work, &s.key_power);
        }
        transform.load(&s.work, &s.signal, s.index);
        transform.energy(&s.work, &s.signal_power);
        const floor = d.lin(v[0] * 2);
        const up = d.delay(v[5], sr / hop);
        const down = d.delay(v[6], sr / hop);
        for (0..bins) |j| {
            const k = fp(j);
            const freq = k * sr / n;
            const r = if (side) s.key_power[j] / floor else 0;
            const strength = curve((0.5 * d.db(r) + 9) / 18);
            const overlap = curve((0.5 * d.db(s.signal_power[j] / floor) + 43) / 16);
            // More than a semitone wide at low frequencies would require
            // sub-bin resolution. Impose at least one physical FFT bin.
            s.weight[j] = @exp(-1.3 / @max(1, k * (v[4] * 0.058)));
            s.signal_power[j] = overlap;
            s.sweep[j] = strength * span(v, freq);
            if (j > 0) s.sweep[j] = @max(s.sweep[j], s.sweep[j - 1] * s.weight[j]);
        }
        var j = bins - 1;
        while (j > 0) : (j -= 1) s.sweep[j - 1] = @max(s.sweep[j - 1], s.sweep[j] * s.weight[j]);
        s.maximum = 0;
        for (0..bins) |k| {
            const local = (s.sweep[k -| 1] + 2 * s.sweep[k] + s.sweep[@min(k + 1, bins - 1)]) * 0.25;
            const target = v[1] * local * span(v, fp(k) * sr / n) * s.signal_power[k];
            const a = d.follow(&s.attenuation[k], target, up, down);
            if (a < 1e-9) s.attenuation[k] = 0;
            s.maximum = @max(s.maximum, s.attenuation[k]);
            transform.weight(&s.work, k, 1 - d.lin(-s.attenuation[k]));
        }
        if (s.maximum > 0) transform.add(&s.work, &s.out, s.index);
        s.active = side;
    }
    pub fn tick(s: *State, v: *const V, sr: f64, x: P, dry: P, key: P, side: bool, r: *f64) P {
        const i = s.index;
        const removed = s.out[i] * B(v[9] * 0.01);
        const audition = s.key[i];
        s.signal[i] = d.select(x, v[7]);
        s.key[i] = if (side) key else d.zero;
        s.out[i] = d.zero;
        s.index = (s.index + 1) % n;
        if (s.index % hop == 0) {
            s.solve(v, sr, side);
            r.* = s.maximum;
        }
        return if (v[8] == 1) removed else if (v[8] == 2) audition else (dry - removed) * B(d.lin(v[10]));
    }
};
test "static or absent key, picked channels, frequency separation and exact difference" {
    const sr: f64 = 48000;
    const t = std.testing;
    const a = t.allocator;
    const s = try a.create(State);
    defer a.destroy(s);
    s.* = .{};
    const delta = try a.create(State);
    defer a.destroy(delta);
    delta.* = .{};
    var v = c.spec(.carve).defaults();
    v[1] = 10;
    v[4] = 3;
    v[7] = 2; // side
    var u = v;
    u[8] = 1;
    var r: f64 = 0;
    var totals: P = d.zero;
    var count: f64 = 0;
    for (0..72000) |i| {
        const x = probe(i, sr);
        const dry = if (i >= n) probe(i - n, sr) else d.zero;
        const key = B(0.4 * @sin(2 * d.pi * 1500 * fp(i) / sr));
        const y = s.tick(&v, sr, x, dry, key, i > 16000, &r);
        const z = delta.tick(&u, sr, x, dry, key, i > 16000, &r);
        if (i < 16000) try t.expect(d.amp(dry - y) == 0);
        try t.expect(d.amp(d.mid(dry) - d.mid(y)) < 1e-13);
        try t.expect(d.amp(y + z - dry) < 1e-13);
        if (i >= 48000) {
            const p = 2 * d.pi * fp(i - n) / sr;
            const side = d.side(y)[0];
            totals += P{ side * @sin(1500 * p), side * @sin(9000 * p) };
            count += 1;
        }
    }
    const near = d.db(totals[0] * 2 / count / 0.1);
    const far = d.db(totals[1] * 2 / count / 0.1);
    try t.expect(near < -6 and near > -10.01);
    try t.expect(@abs(far) < 0.01);
    try t.expect(r > 9);
}
fn probe(i: usize, sr: f64) P {
    const t = 2 * d.pi * fp(i) / sr;
    const m = 0.16 * @sin(t * 1500);
    const a = 0.1 * (@sin(t * 1500) + @sin(t * 9000));
    return .{ m + a, m - a };
}
