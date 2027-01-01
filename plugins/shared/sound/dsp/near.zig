//! Reduce late room sound on a speech track. Look back at band power on
//! the signal itself. A continuous note, a fresh onset, and an exponential
//! tail can have the same instantaneous level. Treat them differently.
const std = @import("std");
const d = @import("core.zig");
const mask = @import("mask.zig");
const c = @import("catalog.zig");
const n = mask.n;
const T = mask.transform;
const hop = n / 4;
const fp = d.fp;
const Bands = [44]f64;
// 120 ms × 384 kHz = 90 hops. One extra slot for linear interpolation.
const delay_slots = 92;
const Weights = struct { first: u8, right: f32 };

pub const State = struct {
    input: T.Samples = @splat(d.zero),
    work: T.Samples = undefined,
    out: T.Samples = @splat(d.zero),
    power: T.Curve = undefined,
    attenuation: T.Curve = @splat(0),
    index: usize = 0,
    map: [T.bins]Weights = undefined,
    rate: f64 = 0,
    pos: usize = 0,
    level: [delay_slots]Bands = @splat(@splat(0)),
    loss: Bands = @splat(0),
    probe: @import("decay.zig").Probe = .{},

    // Broad, overlapping channels prevent single FFT bins from randomly
    // opening and closing on diffuse tails. At least one bin per band.
    fn prepare(s: *State, sr: f64) void {
        for (&s.map, 0..) |*w, i| {
            const u = 5 * @log2(1 + fp(i) / (7.5 + 175 * n / sr));
            w.* = .{ .first = @intFromFloat(u), .right = @floatCast(u - @floor(u)) };
        }
        s.rate = sr;
        s.probe = .{};
    }

    fn detect(s: *State, v: *const c.Values, sr: f64) void {
        const rate = sr / hop;
        const gap = @max(1.0, v[4] * 0.001 * rate);
        const index = d.index(@floor(gap));
        const phase = gap - fp(index);
        const old = &s.level[(s.pos + delay_slots - index) % delay_slots];
        const older = &s.level[(s.pos + delay_slots - index - 1) % delay_slots];
        const prev = &s.level[(s.pos + delay_slots - 1) % delay_slots];
        const now = &s.level[s.pos];
        s.pos = (s.pos + 1) % delay_slots;
        var power: Bands = @splat(0);
        for (s.power, &s.map) |p, w| {
            const weight: f64 = w.right;
            power[w.first] += p * (1 - weight);
            power[w.first + 1] += p * weight;
        }
        // For a room with decay time RT60, the expected loss after t
        // seconds is 60 * t / RT60 dB. Measure changes between smoothed
        // observations with the same time constant in both directions.
        const predicted = 60.0 * gap / (rate * v[0]);
        const memory = d.delay(@min(21, v[4] * 0.37), rate);
        const floor = d.lin(2 * v[11]);
        const attack = d.delay(v[5], rate);
        const recover = d.delay(v[6], rate);
        for (&s.loss, power, 0..) |*loss, p, j| {
            const mean = d.track(prev[j], p, memory);
            now[j] = if (mean < 1e-25) 0 else mean;
            const past = old[j] + phase * (older[j] - old[j]);
            const fall = 0.5 * d.db((past + floor) / (mean + floor));
            const onset = mask.curve(0.5 * d.db((p + floor) / (prev[j] + floor)) / 7.0) * v[12] * 0.01;
            // A steeper fall than predicted is common right after a
            // direct sound stops. A stable band should never fade away.
            const confidence = mask.curve((fall - 0.85) / @max(2, predicted - 0.35)) *
                mask.curve((fall - predicted + 6) / 6);
            const active = mask.curve(0.5 * d.db((mean + floor) / floor) / 10);
            const wanted = v[1] * confidence * active;
            const smooth = d.track(loss.*, wanted, if (wanted > loss.*) attack else recover);
            const actual = @min(v[1], smooth) * (1 - onset);
            loss.* = if (actual < 1e-8) 0 else actual;
        }
    }

    pub fn solve(s: *State, v: *const c.Values, sr: f64) f64 {
        if (s.rate != sr) s.prepare(sr);
        const offset = (s.index + n - hop) % n;
        s.probe.push(s.input[offset..][0..hop], sr, v[7]);
        T.load(&s.work, &s.input, s.index);
        T.energy(&s.work, &s.power);
        s.detect(v, sr);
        var peak: f64 = 0;
        for (&s.attenuation, &s.map, 0..) |*a, w, k| {
            const l = s.loss[w.first];
            const r = s.loss[w.first + 1];
            a.* = (l + (r - l) * @as(f64, w.right)) * mask.span(v, fp(k) * sr / n);
            peak = @max(peak, a.*);
            T.weight(&s.work, k, 1 - d.lin(-a.*));
        }
        if (peak > 0) T.add(&s.work, &s.out, s.index);
        return peak;
    }
};

const P = d.Pair;
fn probe(t: f64) P {
    if (t < 0) return d.zero;
    const e = if (t < 0.18) @as(f64, 0.24) else if (t < 0.49) 0.08 * d.lin(-60 * (t - 0.18) / 0.58) else @as(f64, 0.014);
    const x = e * (@sin(2 * d.pi * 720 * t) + 0.37 * @sin(2 * d.pi * 1780 * t));
    const y = 0.028 * @sin(2 * d.pi * 3130 * t);
    return .{ x + y, x - y };
}

test "Near distinguishes room decay from a quiet steady voice and keeps the rejected signal complementary" {
    const t = std.testing;
    const a = t.allocator;
    const s = try a.create(State);
    defer a.destroy(s);
    const rejected = try a.create(State);
    defer a.destroy(rejected);
    var v = c.spec(.near).defaults();
    v[7] = 1;
    var u = v;
    u[8] = 1;
    var r: f64 = 0;
    for ([_]f64{ 44100, 48000, 96000, 192000 }) |sr| {
        s.* = .{};
        rejected.* = .{};
        var ref: [4]f64 = @splat(0);
        var out: [4]f64 = @splat(0);
        for (0..d.index(sr * 0.79) + n) |i| {
            const now = probe(fp(i) / sr);
            const at = (fp(i) - n) / sr;
            const dry = probe(at);
            const clean = mask.process(s, &v, sr, now, dry, &r);
            const removed = mask.process(rejected, &u, sr, now, dry, &r);
            if (d.amp(clean + removed - dry) > 1e-12 or d.amp(d.side(clean) - d.side(dry)) > 1e-12) return error.NotComplementary;
            if (!(r >= 0 and r <= v[1] + 1e-8)) return error.OutOfBounds;
            if (at < 0) continue;
            const zone: usize = if (at < 0.04) 0 else if (at < 0.15) 1 else if (at >= 0.229 and at < 0.388) 2 else if (at > 0.66) 3 else continue;
            ref[zone] += d.mid(dry)[0] * d.mid(dry)[0];
            out[zone] += d.mid(clean)[0] * d.mid(clean)[0];
        }
        var gain: [4]f64 = undefined;
        for (&gain, ref, out) |*x, before, after| x.* = d.db(@sqrt(after / before));
        if (@abs(gain[0]) > 0.1 or @abs(gain[1]) > 0.12 or gain[2] > -4 or gain[2] < -v[1] - 0.1 or @abs(gain[3]) > 0.18) {
            std.debug.print("rate {d} gain (attack, hold, room, quiet): {any}\n", .{ sr, gain });
            return error.BadTail;
        }
    }
}

test "Near uses a bounded history at automation endpoints and preserves the input at zero depth" {
    const t = std.testing;
    const s = try t.allocator.create(State);
    defer t.allocator.destroy(s);
    try t.expect(@sizeOf(State) < 180 * 1024);
    for ([_]f64{ 8000, 44100, 48000, 384000 }) |sr| {
        s.* = .{};
        var v = c.spec(.near).defaults();
        v[1] = 0;
        var r: f64 = 0;
        for (0..hop * (delay_slots + 7)) |i| {
            v[4] = if (i % 1024 < hop) 20 else 120;
            const input = probe(fp(i) / sr);
            const dry = probe((fp(i) - n) / sr);
            const out = mask.process(s, &v, sr, input, dry, &r);
            if (d.amp(dry - out) > 0 or r != 0) return error.NonTransparent;
        }
    }
}
