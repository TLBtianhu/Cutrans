const ct = @import("cutrans");
const std = @import("std");
const n = 2048;
const fs: f64 = 48000;
const tau = 2 * std.math.pi;
const Complex = struct { re: f64, im: f64 };

/// Real, damped modes driven by a single impulse plus a deterministic noise floor.
fn impulse(hz: f64, amplitude: f64, i: usize, seed: *u32) f64 {
    const t = @as(f64, @floatFromInt(i)) / fs;
    seed.* = seed.* *% 1664525 +% 1013904223;
    const noise = @as(f64, @floatFromInt(seed.* >> 8)) / 8388608 - 1;
    return amplitude * @exp(-100 * t) * @sin(tau * hz * t) +
        0.15 * @exp(-130 * t) * @sin(tau * 211 * t) +
        0.12 * @exp(-270 * t) * @sin(tau * 4820 * t) + 0.024 * noise;
}

fn spectrum(hz: f64, level: f64, bins: *[n]Complex) void {
    const amplitude = @exp(level * @log(10.0) / 20.0);
    var seed: u32 = 42;
    for (0..n) |i| {
        const j = @bitReverse(@as(u11, @intCast(i)));
        bins[j] = .{ .re = impulse(hz, amplitude, i, &seed), .im = 0 };
    }
    var span: usize = 2;
    while (span <= n) : (span *= 2) {
        const half = span / 2;
        for (0..half) |offset| {
            const angle = -tau * @as(f64, @floatFromInt(offset)) / @as(f64, @floatFromInt(span));
            const co = @cos(angle);
            const si = @sin(angle);
            var j = offset;
            while (j < n) : (j += span) {
                const a = bins[j];
                const b = bins[j + half];
                const re = b.re * co - b.im * si;
                const im = b.im * co + b.re * si;
                bins[j] = .{ .re = a.re + re, .im = a.im + im };
                bins[j + half] = .{ .re = a.re - re, .im = a.im - im };
            }
        }
    }
}

export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    var bins: [n]Complex = undefined;
    spectrum(c.number(values, "frequency"), c.number(values, "level"), &bins);
    const out = c.object() orelse return null;
    const db = c.array() orelse return null;
    for (bins[0 .. n / 2 + 1], 0..) |z, i| {
        const gain: f64 = if (i == 0 or i == n / 2) 1 else 2;
        const mag = @sqrt(z.re * z.re + z.im * z.im) * gain / n;
        c.append(db, c.num(20 * @log10(@max(mag, 1e-9))) orelse return null);
    }
    if (!c.putNumber(out, "stepHz", fs / n)) return null;
    c.put(out, "db", db);
    return out;
}
