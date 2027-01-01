//! Symmetric half-band filters for the nonlinear branches. Interpolation
//! produces exact original samples at even times. Decimation evaluates only
//! the retained phase. Two shorter inner filters operate at 4x and 8x.
const std = @import("std");
const d = @import("core.zig");
const P = d.Pair;
const B = d.both;
const pi = d.pi;
const fp = d.fp;
const outer = 24;
const middle = 8;
const inner = 8;
pub const factor = 8;
const half = outer + middle / 2 + inner / 4;
pub const latency = half * 2;

fn Stage(comptime length: usize) type {
    const n = 2 * length;
    return struct {
        const Self = @This();
        const PairBuffer = struct {
            buf: [2 * n]P = @splat(d.zero),
            pos: usize = 0,
            inline fn write(s: *PairBuffer, x: P) *const [n]P {
                s.buf[s.pos] = x;
                s.buf[s.pos + n] = x;
                const history = s.buf[s.pos + 1 ..][0..n];
                s.pos += 1;
                if (s.pos == n) s.pos = 0;
                return history;
            }
        };
        source: PairBuffer = .{},
        fraction: PairBuffer = .{},
        center: [length]P = @splat(d.zero),
        head: usize = 0,
        fn weights() [length]f64 {
            @setEvalBranchQuota(40000);
            var h: [length]f64 = undefined;
            var total: f64 = 0;
            for (&h, 0..) |*a, i| {
                const x = (fp(length - i) - 0.5) * pi;
                const p = x / fp(length);
                a.* = @sin(x) / x * (0.42 + 0.5 * @cos(p) + 0.08 * @cos(2 * p));
                total += 2 * a.*;
            }
            for (&h) |*a| a.* /= total;
            return h;
        }
        inline fn convolve(x: *const [n]P) P {
            const coef = comptime weights();
            var y: [4]P = @splat(d.zero);
            inline for (0..length) |i| {
                const sample = x[i] + x[n - 1 - i];
                y[i % 4] = @mulAdd(P, B(coef[i]), sample, y[i % 4]);
            }
            return (y[0] + y[1]) + (y[2] + y[3]);
        }
        fn up(s: *Self, x: P) [2]P {
            const hist = s.source.write(x);
            return .{ hist[length - 1], convolve(hist) };
        }
        fn down(s: *Self, a: P, b: P) P {
            const odd = convolve(s.fraction.buf[s.fraction.pos..][0..n]);
            _ = s.fraction.write(b);
            const even = s.center[s.head];
            s.center[s.head] = a;
            s.head += 1;
            if (s.head == length) s.head = 0;
            return (odd + even) * B(0.5);
        }
    };
}

/// Preserve a delayed copy of the dry band. By adding back only the nonlinear
/// residual, a clipper operating below threshold remains sample-exact even
/// above the cutoff of the interpolation filter.
pub const Bank = struct {
    a: Stage(outer) = .{},
    b: Stage(middle) = .{},
    c: Stage(inner) = .{},
    original: [latency]P = @splat(d.zero),
    index: usize = 0,
    initialized: bool = false,
    // Only the shaper settings have to travel to the nonlinear stage.
    controls: [half][3]f64 = @splat(@splat(0)),
    pub fn referenceBand(s: *Bank, x: P) P {
        const old = s.original[s.index];
        s.original[s.index] = x;
        return old;
    }
    pub fn parameters(s: *Bank, values: [3]f64) [3]f64 {
        const slot = s.index % half;
        const prev = s.controls[slot];
        s.controls[slot] = values;
        // At startup, extend the first settings across the silent pre-roll.
        if (s.index == 0 and !s.initialized) {
            @memset(&s.controls, values);
            s.initialized = true;
            return values;
        }
        return prev;
    }
    pub fn expand(s: *Bank, x: P) [factor]P {
        var result: [factor]P = undefined;
        for (s.a.up(x), 0..) |a, i| {
            for (s.b.up(a), 0..) |b, j| {
                result[4 * i + 2 * j ..][0..2].* = s.c.up(b);
            }
        }
        return result;
    }
    pub fn collapse(s: *Bank, x: [factor]P) P {
        var pair: [2]P = undefined;
        for (&pair, 0..) |*a, i| {
            const b = s.c.down(x[4 * i], x[4 * i + 1]);
            const c = s.c.down(x[4 * i + 2], x[4 * i + 3]);
            a.* = s.b.down(b, c);
        }
        s.index += 1;
        if (s.index == latency) s.index = 0;
        return s.a.down(pair[0], pair[1]);
    }
};

test "round trip delay, pass band, stop band and constant levels" {
    var bank = Bank{};
    var impulse: [2 * latency + 1]f64 = undefined;
    var total: f64 = 0;
    for (&impulse, 0..) |*v, i| {
        const y = bank.collapse(bank.expand(if (i == 0) P{ 1, 0 } else d.zero));
        v.* = y[0];
        try std.testing.expectEqual(@as(f64, 0), y[1]);
        total += v.*;
    }
    try std.testing.expectApproxEqAbs(@as(f64, 1), total, 1e-12);
    for (impulse, 0..) |v, i| {
        try std.testing.expectApproxEqAbs(v, impulse[2 * latency - i], 1e-12);
        try std.testing.expect(v <= impulse[latency]);
    }
    for ([_]f64{ 100, 1000, 12500, 20000 }) |hz| {
        bank = .{};
        var error2: f64 = 0;
        for (0..1600) |t| {
            const ph = 2 * pi * hz / 48000;
            const in = B(@sin(ph * fp(t)));
            const reference = bank.referenceBand(in);
            const out = bank.collapse(bank.expand(in));
            if (t >= 160) error2 += std.math.pow(f64, out[0] - reference[0], 2);
        }
        try std.testing.expect(error2 / 1440 < 0.000001);
    }
    bank = .{};
    for (0..300) |t| {
        var high: [factor]P = undefined;
        for (&high, 0..) |*v, k| v.* = .{ @sin(2 * pi * 39000 * fp(t * 8 + k) / (48000 * 8)), 0.7 };
        const out = bank.collapse(high);
        if (t > 120) {
            try std.testing.expect(@abs(out[0]) < 0.0001);
            try std.testing.expectApproxEqAbs(@as(f64, 0.7), out[1], 1e-12);
        }
    }
}
