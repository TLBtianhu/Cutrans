//! Stereo WOLA denoiser. Pack two real channels in a single complex
//! transform. A shared real, symmetric mask preserves the stereo image.
const std = @import("std");
const d = @import("core.zig");
const book = @import("catalog.zig");
const fp = d.fp;
const P = d.Pair;
const B = d.both;
pub const n = 1024;
const hop = n / 4;
const Op = @import("window.zig").Transform(n);
const bins = Op.bins;
const Samples = Op.Samples;
const Curve = Op.Curve;
const load = Op.load;
const energy = Op.energy;
pub const Clean = struct {
    signal: Samples = @splat(d.zero),
    key: Samples = @splat(d.zero),
    out: Samples = @splat(d.zero),
    work: Samples = undefined,
    noise: Curve = @splat(0),
    gain: Curve = @splat(1),
    pos: usize = 0,
    learned: usize = 0,
    prev: f64 = 0,
    fn block(s: *Clean, v: *const book.Values, sr: f64, sc: bool) void {
        var env: Curve = undefined;
        var ref: Curve = undefined;
        var want: Curve = undefined;
        if (sc) {
            load(&s.work, &s.key, s.pos);
            energy(&s.work, &ref);
        }
        load(&s.work, &s.signal, s.pos);
        energy(&s.work, &env);
        const floor = d.lin(v[0] * 2);
        if (v[3] == 2 and s.prev != 2) {
            @memset(&s.noise, 0);
            s.learned = 0;
        }
        s.prev = v[3];
        const min_gain = d.lin(-v[1]);
        const drift = @exp(2.0 * hop / sr);
        const up = @exp(-hop / (sr * 0.007));
        const down = @exp(-hop / (sr * (0.004 + 0.0013 * v[2])));
        for (0..bins) |i| {
            const x = if (sc) ref[i] else env[i];
            if (v[3] == 2) {
                s.noise[i] += (x - s.noise[i]) / fp(s.learned + 1);
            } else if (v[3] == 1) {
                // Follow noise minima. Do not teach the automatic profile
                // that a steady voiced harmonic is the floor.
                const old = s.noise[i];
                const next = if (x < old) d.track(old, x, 0.77) else old * drift + floor * 0.012;
                s.noise[i] = if (sc) d.track(old, x, 0.7) else @min(next, floor * 12);
            }
            const noise = if (v[3] == 0) (if (sc) @max(ref[i], floor) else floor) else @max(floor, s.noise[i] * 1.6);
            const gain = env[i] / (env[i] + noise * 2 + 1e-30);
            want[i] = min_gain + (1 - min_gain) * gain * gain;
        }
        if (v[3] == 2) s.learned +|= 1;
        for (0..bins) |k| {
            const avg = (want[k -| 1] + 2 * want[k] + want[@min(k + 1, bins - 1)]) * 0.25;
            const target = want[k] + (avg - want[k]) * v[2] * 0.01;
            const g = d.follow(&s.gain[k], target, up, down);
            Op.weight(&s.work, k, g);
        }
        Op.add(&s.work, &s.out, s.pos);
    }
    pub fn tick(s: *Clean, v: *const book.Values, sr: f64, x: P, key: P, sc: bool) P {
        const dry = s.signal[s.pos];
        const wet = s.out[s.pos];
        s.out[s.pos] = d.zero;
        s.signal[s.pos] = x;
        s.key[s.pos] = key;
        s.pos = (s.pos + 1) % n;
        if (s.pos % hop == 0) s.block(v, sr, sc);
        const res = d.mix(dry, wet, v[4]);
        return if (v[5] == 1) dry - res else res;
    }
};
test "stereo overlap reconstruction is sample-aligned through silence and impulses" {
    var clean = Clean{};
    var v = book.spec(.cleanup).defaults();
    v[1] = 0;
    const x = P{ 0.4, -0.9 };
    for (0..8100) |i| {
        const y = clean.tick(&v, 48000, if (i % 911 == 0) x else d.zero, d.zero, false);
        const wanted = if (i >= n and (i - n) % 911 == 0) x else d.zero;
        try std.testing.expect(d.amp(y - wanted) < 1e-11);
    }
}
test "quiet floor is attenuated while a loud line survives" {
    var clean = Clean{};
    var v = book.spec(.cleanup).defaults();
    v[3] = 0;
    v[0] = -45;
    v[2] = 5;
    var qq: f64 = 0;
    var hh: f64 = 0;
    for (0..48000) |i| {
        const xx = d.both(@sin(2 * d.pi * fp(i) / 16.0) * (if (i < 24000) @as(f64, 0.0002) else 0.4));
        const x = clean.tick(&v, 48000, xx, xx, false);
        if (i > 16000 and i < 24000) qq = @max(qq, d.amp(x));
        if (i >= 42000) hh = @max(hh, d.amp(x));
    }
    try std.testing.expect(qq > 0 and qq < 0.00007 and hh > 0.39);
}
