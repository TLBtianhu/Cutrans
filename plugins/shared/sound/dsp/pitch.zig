//! Voiced-note tracking on a decimated copy of mid. Two delay heads are
//! separated by an integral number of pitch periods to suppress beating.
//! Detection drives pitch correction, never changes the transport clock.
const std = @import("std");
const d = @import("core.zig");
const book = @import("catalog.zig");
const P = d.Pair;
const B = d.both;
const fp = d.fp;
const scale = [_]u12{
    0xfff, // chromatic
    (1 << 0) | (1 << 2) | (1 << 4) | (1 << 5) | (1 << 7) | (1 << 9) | (1 << 11),
    (1 << 0) | (1 << 2) | (1 << 3) | (1 << 5) | (1 << 7) | (1 << 8) | (1 << 10),
    (1 << 0) | (1 << 2) | (1 << 4) | (1 << 7) | (1 << 9),
    (1 << 0) | (1 << 3) | (1 << 5) | (1 << 7) | (1 << 10),
};
fn quantize(note: f64, root: f64, key: f64) f64 {
    const bits = scale[d.index(key)];
    const i: i32 = @intFromFloat(@round(note - root));
    var err: f64 = 100;
    for (0..9) |j| {
        const t = i + @as(i32, @intCast(j)) - 4;
        if ((bits >> @intCast(@mod(t, 12))) & 1 == 0) continue;
        const delta = fp(t) + root - note;
        if (@abs(delta) < @abs(err)) err = delta;
    }
    return err;
}
/// Grain phase 0.5 reads exactly the dry delay.
pub fn shift(r: *const d.Ring, phase: *f64, ratio: f64, base: f64, width: f64) P {
    const a = phase.*;
    const b = if (a >= 0.5) a - 0.5 else a + 0.5;
    const wet = 0.5 - 0.5 * @cos(2 * d.pi * a);
    const x = r.cubic(base + (a - 0.5) * width);
    const y = r.cubic(base + (b - 0.5) * width);
    const next = a + (1 - ratio) / width;
    phase.* = next - @floor(next);
    return y + B(wet) * (x - y);
}
pub const Tracker = struct {
    // Greatest decimated rate < 12 kHz. 45 Hz needs fewer than 268 lags.
    history: [1024]f64 = @splat(0),
    head: usize = 0,
    total: usize = 0,
    div: usize = 0,
    count: usize = 0,
    acc: f64 = 0,
    rate: f64 = 0,
    hz: f64 = 0,
    target: f64 = 0,
    current: f64 = 0,
    width: f64 = 0,
    next: f64 = 0,
    phase: f64 = 0.5,
    confidence: f64 = 0,
    fn at(s: *const Tracker, k: usize) f64 {
        return s.history[(s.head + 1023 - k) % 1024];
    }
    fn detect(s: *Tracker, low: f64) void {
        s.hz = 0;
        s.confidence = 0;
        const lo = @max(3, d.index(s.rate / 1300));
        const hi = @min(300, d.index(@ceil(s.rate / low)) + 1);
        const length = @max(128, hi);
        if (s.total < length + hi + 1) return;
        var base: f64 = 0;
        for (0..length) |i| base += s.at(i) * s.at(i);
        if (base < fp(length) * 1e-8) return;
        var scores: [303]f64 = undefined;
        for (lo - 1..hi + 1) |lag| {
            var sum: f64 = 0;
            var energy: f64 = 0;
            for (0..length) |i| {
                const b = s.at(i + lag);
                energy += b * b;
                sum += s.at(i) * b;
            }
            scores[lag] = 2 * sum / (base + energy);
        }
        var k: usize = 0;
        for (lo..hi) |lag| {
            const c = scores[lag];
            if (c > 0.65 and c > scores[lag - 1] and c >= scores[lag + 1] and c > s.confidence + 0.045) {
                s.confidence = c;
                k = lag;
            }
        }
        if (k == 0) return;
        const a = scores[k - 1];
        const b = scores[k];
        const c = scores[k + 1];
        const t = std.math.clamp((a - c) / (2 * (a - 2 * b + c)), -0.5, 0.5);
        s.hz = s.rate / (fp(k) + t);
        if (s.hz < low * 0.98 or s.hz > 1300) s.hz = 0;
    }
    pub fn tick(s: *Tracker, ring: *d.Ring, sr: f64, v: *const book.Values, x: P, latency: usize) P {
        if (s.div == 0) {
            s.div = @max(1, d.index(@round(sr / 8000)));
            s.rate = sr / fp(s.div);
            s.width = sr * 0.034;
            s.next = s.width;
        }
        s.acc += (x[0] + x[1]) * 0.5;
        s.count += 1;
        if (s.count == s.div) {
            s.history[s.head] = s.acc / fp(s.div);
            s.head = (s.head + 1) % 1024;
            s.total += 1;
            s.acc = 0;
            s.count = 0;
            if (s.total % 64 == 0) {
                s.detect(v[5]);
                s.target = 0;
                if (s.hz > 0) {
                    const note = 69 + 12 * @log2(s.hz / v[6]);
                    s.target = quantize(note, v[0], v[1]) * v[2] * 0.01 * std.math.clamp((s.confidence - 0.65) * 5, 0, 1);
                    const periods = @max(1, @round(s.hz * 0.017));
                    s.next = 2 * periods * sr / s.hz;
                }
            }
        }
        s.width = d.track(s.width, s.next, d.delay(42, sr));
        s.current = d.track(s.current, s.target + v[4], d.delay(v[3], sr));
        const dry = ring.read(latency);
        const wet = shift(ring, &s.phase, @exp2(s.current / 12), fp(latency), s.width);
        ring.put(x);
        return d.mix(dry, wet, v[7]);
    }
};
test "note tracker tunes a 225Hz sustained tone to A3 and leaves silence unvoiced" {
    var ring = d.Ring{};
    var buf: [4000]P = undefined;
    ring.bind(&buf);
    var t = Tracker{};
    var v = book.spec(.pitch).defaults();
    v[2] = 100;
    v[3] = 5;
    var crosses: f64 = 0;
    var prev: f64 = 0;
    for (0..72000) |i| {
        const x = B(0.1 * @sin(fp(i) * 2.0 * d.pi * 225.0 / 48000.0));
        const y = t.tick(&ring, 48000, &v, x, 1680);
        if (i >= 24000 and y[0] >= 0 and prev < 0) crosses += 1;
        prev = y[0];
    }
    try std.testing.expectApproxEqAbs(@as(f64, 225), t.hz, 0.15);
    try std.testing.expectApproxEqAbs(@as(f64, 220), crosses, 1);
    for (0..4800) |_| _ = t.tick(&ring, 48000, &v, d.zero, 1680);
    try std.testing.expect(t.hz == 0);
}
