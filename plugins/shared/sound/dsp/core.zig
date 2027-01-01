//! Small DSP primitives shared by native compositions and audio plug-ins.
//! Memory is sized at prepare time. No allocator, lock or I/O in tick paths.
const std = @import("std");
const book = @import("table.zig");
const base = @import("../core.zig");
pub const pi = base.pi;
pub const Pair = base.Pair;
pub const zero = base.zero;
pub const both = base.both;
pub const fp = base.fp;
pub const index = base.index;
pub const lin = base.lin;
pub const db = base.db;
pub const amp = base.amp;

pub inline fn mix(a: Pair, b: Pair, pct: f64) Pair {
    return a + both(pct * 0.01) * (b - a);
}
pub inline fn delay(ms: f64, sr: f64) f64 {
    return @exp(-1000.0 / (@max(ms, 0.001) * sr));
}
pub inline fn track(now: f64, target: f64, pole: f64) f64 {
    return target + (now - target) * pole;
}
pub inline fn follow(x: *f64, target: f64, up: f64, down: f64) f64 {
    x.* = track(x.*, target, if (target > x.*) up else down);
    return x.*;
}
pub inline fn side(x: Pair) Pair {
    const v = (x[0] - x[1]) * 0.5;
    return .{ v, -v };
}
pub inline fn mid(x: Pair) Pair {
    return both((x[0] + x[1]) * 0.5);
}
pub inline fn swap(x: Pair) Pair {
    return .{ x[1], x[0] };
}
pub inline fn select(x: Pair, mode: f64) Pair {
    return switch (index(mode)) {
        1 => mid(x),
        2 => side(x),
        3 => .{ x[0], 0 },
        4 => .{ 0, x[1] },
        else => x,
    };
}
pub inline fn pan(x: Pair, balance: f64) Pair {
    return x * Pair{ @min(1, 1 - balance * 0.01), @min(1, 1 + balance * 0.01) };
}
pub inline fn ratio(dbAbove: f64, r: f64, knee: f64) f64 {
    const slope = 1 - 1 / r;
    if (dbAbove <= -0.5 * knee) return 0;
    if (dbAbove >= 0.5 * knee) return dbAbove * slope;
    const x = dbAbove + 0.5 * knee;
    return slope * x * x / (2 * knee);
}

pub const Ring = struct {
    data: []Pair = &.{},
    head: usize = 0,
    pub fn bind(self: *Ring, memory: []Pair) void {
        self.* = .{ .data = memory };
        @memset(memory, zero);
    }
    pub inline fn put(self: *Ring, x: Pair) void {
        self.data[self.head] = x;
        self.head += 1;
        if (self.head == self.data.len) self.head = 0;
    }
    pub inline fn read(self: *const Ring, n: usize) Pair {
        const k = if (self.head < n) self.head + self.data.len else self.head;
        return self.data[k - n];
    }
    pub inline fn tap(self: *const Ring, n: f64) Pair {
        const x = @min(fp(self.data.len - 1), @max(1, n));
        const k = index(x);
        const a = self.read(k);
        return a + both(x - fp(k)) * (self.read(k + 1) - a);
    }
    pub inline fn cubic(self: *const Ring, n: f64) Pair {
        const x = @min(fp(self.data.len - 2), @max(2, n));
        const i = index(x);
        const f = both(x - fp(i));
        const a = self.read(i - 1);
        const b = self.read(i);
        const c = self.read(i + 1);
        const d = self.read(i + 2);
        return b + both(0.5) * f * (c - a + f * (both(2) * a - both(5) * b + both(4) * c - d + f * (both(3) * (b - c) + d - a)));
    }
};
pub const Shape = enum { low, high, band, peak, shelf_l, shelf_h, notch, pass };
/// Topology-preserving state-variable section. The two integrators do not
/// change interpretation when a centre frequency or gain is automated.
pub const Filter = struct {
    i1: Pair = zero,
    i2: Pair = zero,
    a: f64 = 1,
    b: f64 = 0,
    c: f64 = 0,
    m0: f64 = 1,
    m1: f64 = 0,
    m2: f64 = 0,
    pub fn set(f: *Filter, kind: Shape, rate: f64, freq: f64, q: f64, gain: f64) void {
        var g = @tan(pi * @min(0.479, @max(freq, 1) / rate));
        const A = lin(gain * 0.5);
        var k = 1 / @max(0.08, q);
        if (kind == .peak) k /= A;
        if (kind == .shelf_l) g /= @sqrt(A);
        if (kind == .shelf_h) g *= @sqrt(A);
        f.a = 1 / (1 + g * (g + k));
        f.b = g * f.a;
        f.c = g * f.b;
        const m: [3]f64 = switch (kind) {
            .low => .{ 0, 0, 1 },
            .high => .{ 1, -k, -1 },
            .band => .{ 0, k, 0 },
            .notch => .{ 1, -k, 0 },
            .peak => .{ 1, k * (A * A - 1), 0 },
            .shelf_l => .{ 1, k * (A - 1), A * A - 1 },
            .shelf_h => .{ A * A, k * A * (1 - A), 1 - A * A },
            .pass => .{ 1, 0, 0 },
        };
        f.m0 = m[0];
        f.m1 = m[1];
        f.m2 = m[2];
    }
    pub inline fn tick(f: *Filter, x: Pair) Pair {
        const v = x - f.i2;
        const p = both(f.a) * f.i1 + both(f.b) * v;
        const r = f.i2 + both(f.b) * f.i1 + both(f.c) * v;
        f.i1 = p + p - f.i1;
        f.i2 = r + r - f.i2;
        return both(f.m0) * x + both(f.m1) * p + both(f.m2) * r;
    }
    /// Evaluate this exact discrete section at angular frequency w.
    pub fn complexGain(f: Filter, w: f64) Pair {
        const x = @cos(w);
        const y = @sin(w);
        const a = 2 * f.a - 1;
        const b = 2 * f.b;
        const d = 1 - 2 * f.c;
        // (zI - state matrix)^-1 [b, 2c], then add feedthrough.
        const re = (x - a) * (x - d) - y * y + b * b;
        const im = y * (2 * x - a - d);
        const den = @max(1e-32, re * re + im * im);
        const p = f.m1 * f.a + f.m2 * f.b;
        const q = -f.m1 * f.b + f.m2 * (1 - f.c);
        const nr = p * (b * (x - d) - 2 * b * f.c) + q * (b * b + (x - a) * 2 * f.c);
        const ni = y * (p * b + q * 2 * f.c);
        const dr = f.m0 + f.m1 * f.b + f.m2 * f.c + (nr * re + ni * im) / den;
        const di = (ni * re - nr * im) / den;
        return .{ dr, di };
    }
    pub fn power(f: Filter, w: f64) f64 {
        const h = f.complexGain(w);
        return @reduce(.Add, h * h);
    }
};
pub fn eqFilters(filters: []Filter, rate: f64, v: *const book.Values) void {
    filters[0].set(if (v[0] <= 10.000001) .pass else .high, rate, v[0], 0.70710678, 0);
    filters[1].set(if (v[1] >= 21999.999) .pass else .low, rate, v[1], 0.70710678, 0);
    filters[2].set(.shelf_l, rate, v[2], 0.70710678, v[3]);
    filters[3].set(.shelf_h, rate, v[4], 0.70710678, v[5]);
    for (0..6) |j| {
        const ix = 6 + j * 3;
        filters[j + 4].set(.peak, rate, v[ix], v[ix + 2], v[ix + 1]);
    }
}
pub fn equalize(filters: []Filter, v: *const book.Values, x: Pair) Pair {
    const selected = select(x, v[24]);
    var y = selected;
    for (filters[0..10]) |*f| y = f.tick(y);
    return (x + (y - selected)) * both(lin(v[25]));
}
pub fn stereoField(filter: *Filter, v: *const book.Values, x: Pair) Pair {
    const m = mid(x) * both(lin(v[2]));
    const s = filter.tick(side(x)) * both(lin(v[3]) * v[0] * 0.01);
    var y = switch (index(v[6])) {
        1 => m,
        2 => s,
        3 => Pair{ m[0], s[0] },
        else => m + s,
    };
    if (v[5] != 0) {
        const a = pi * v[5] / 180;
        y = y * both(@cos(a)) + Pair{ -y[1], y[0] } * both(@sin(a));
    }
    return pan(y, v[4]) * both(lin(v[7]));
}
pub fn eqDb(filters: []const Filter, rate: f64, hz: f64) f64 {
    var p: f64 = 1;
    for (filters[0..10]) |f| p *= f.power(2 * pi * hz / rate);
    return 0.5 * db(p);
}
test "analytical EQ transfer matches the causal filter, including slopes" {
    for ([_]Shape{ .pass, .low, .high, .peak, .band, .shelf_h, .shelf_l, .notch }) |shape| {
        var f = Filter{};
        f.set(shape, 48000, 2400, 0.8, 7);
        for ([_]f64{ 150, 1800, 2400, 11200 }) |freq| {
            const w = 2 * pi * freq / 48000;
            const expected = f.power(w);
            var ec: f64 = 0;
            for (0..5600) |n| {
                const x = f.tick(both(@sin(w * fp(n))));
                if (n >= 800) ec += x[0] * x[0];
            }
            try std.testing.expectApproxEqAbs(expected, ec / 2400, 1e-9);
        }
    }
}
test "analytic dynamic bell has the declared centre gain" {
    var f = Filter{};
    f.set(.peak, 48000, 6100, 1.2, -9);
    try std.testing.expectApproxEqAbs(-9, 0.5 * db(f.power(2 * pi * 6100 / 48000.0)), 1e-8);
}
