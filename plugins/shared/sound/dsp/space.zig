//! Orthogonal eight-line feedback delay network. Delay times and T60 use
//! seconds. Each line has a separate frequency-dependent decay.
const std = @import("std");
const d = @import("core.zig");
const P = d.Pair;
const B = d.both;
const vType = @import("catalog.zig").Values;
const times = [8]f64{ 0.01917, 0.02253, 0.02671, 0.03127, 0.03487, 0.03941, 0.04391, 0.04879 };
const diffuse = [4]f64{ 0.00277, 0.00419, 0.00773, 0.01139 };
pub const Room = struct {
    pre: d.Ring = .{},
    taps: [4]d.Ring = @splat(.{}),
    filters: [4]d.Ring = @splat(.{}),
    lengths: [8]f64 = @splat(0),
    decay: [8]f64 = @splat(0),
    positions: [4]usize = @splat(0),
    smooth: [8]f64 = @splat(0),
    hp: d.Filter = .{},
    damp: f64 = 0,
    pretime: f64 = 0,
    fn part(r: *d.Ring, mem: []P, i: *usize, len: usize) void {
        r.bind(mem[i.*..][0..len]);
        i.* += len;
    }
    pub fn init(r: *Room, mem: []P, sr: f64) void {
        var i: usize = 0;
        part(&r.pre, mem, &i, d.index(@ceil(sr * 0.202)) + 4);
        for (0..4) |k| {
            part(&r.taps[k], mem, &i, d.index(@ceil(sr * 0.081)) + 4);
            part(&r.filters[k], mem, &i, d.index(@ceil(sr * 0.020)) + 4);
        }
    }
    pub fn setup(r: *Room, sr: f64, v: *const vType) void {
        r.pretime = v[0] * sr * 0.001;
        r.damp = @exp(-2 * d.pi * v[4] / sr);
        r.hp.set(.high, sr, v[5], 0.707, 0);
        for (times, 0..) |t, k| {
            r.lengths[k] = sr * t * v[2] * 0.01;
            r.decay[k] = d.lin(-60 * t * v[2] * 0.01 / v[1]);
        }
        for (diffuse, 0..) |t, k| r.positions[k] = d.index(@round(sr * t * v[2] * 0.01));
    }
    pub fn tick(r: *Room, x: P, v: *const vType) P {
        const src = r.hp.tick(x);
        var input = if (r.pretime >= 1) r.pre.tap(r.pretime) else src;
        r.pre.put(src);
        const g = B(0.75 * v[3] * 0.01);
        for (0..4) |i| {
            const tap = r.filters[i].read(r.positions[i]);
            const y = tap - g * input;
            r.filters[i].put(input + y * g);
            input = y;
        }
        var p: [8]f64 = undefined;
        var output = d.zero;
        for (0..4) |i| {
            const a = r.taps[i].tap(r.lengths[i * 2])[0];
            const b = r.taps[i].tap(r.lengths[i * 2 + 1])[1];
            // Different sign patterns in the two output rows decorrelate
            // even a mono input. Each input column has unit norm.
            const l = if (i == 1 or i == 3) -a else a;
            const rr = if (i >= 2) -b else b;
            output += P{ l, rr } * B(0.5);
            p[i * 2] = a;
            p[i * 2 + 1] = b;
        }
        inline for (.{ 1, 2, 4 }) |step| {
            inline for (0..8) |i| {
                if ((i & step) == 0) {
                    const j = i + step;
                    const a = p[i];
                    const b = p[j];
                    p[i] = a + b;
                    p[j] = a - b;
                }
            }
        }
        inline for (0..8) |k| {
            const y = d.track(r.smooth[k], p[k] * 0.3535533905932738, r.damp);
            r.smooth[k] = y;
            p[k] = y * r.decay[k] + input[k % 2] * 0.5;
        }
        for (0..4) |k| r.taps[k].put(.{ p[2 * k], p[2 * k + 1] });
        return d.mid(output) + B(v[6] * 0.01) * d.side(output);
    }
};
test "FDN reverb starts after pre-delay and decays on a bounded, decorrelated tail" {
    const sr: f64 = 48000;
    var mem = try std.testing.allocator.alloc(P, 32000);
    defer std.testing.allocator.free(mem);
    var r = Room{};
    r.init(mem[0..], sr);
    var v = @import("catalog.zig").spec(.room).defaults();
    v[0] = 50;
    v[1] = 0.4;
    r.setup(sr, &v);
    var a: f64 = 0;
    var b: f64 = 0;
    var c: f64 = 0;
    for (0..60000) |i| {
        const x = r.tick(if (i == 0) B(0.7) else d.zero, &v);
        if (i < 2400) try std.testing.expectEqual(@as(f64, 0), d.amp(x));
        if (i < 18000) a += d.amp(x) * d.amp(x);
        if (i > 40000) b += d.amp(x) * d.amp(x);
        c += @abs(x[0] - x[1]);
    }
    try std.testing.expect(a > 0.05 and b > 0 and b < 1e-7 * a and c > 0.5);
}
