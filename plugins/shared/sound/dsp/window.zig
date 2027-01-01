//! Stereo analysis and resynthesis shared by noise learning, spectral
//! sidechains and the live pre/post meter. Tables are built at compile time.
const std = @import("std");
const d = @import("core.zig");
const fp = d.fp;
const P = d.Pair;
const B = d.both;
pub fn Transform(comptime n: usize) type {
    if (!std.math.isPowerOfTwo(n) or n < 8) @compileError("FFT size must be power of 2");
    return struct {
        pub const bins = n / 2 + 1;
        pub const Samples = [n]P;
        pub const Curve = [bins]f64;
        fn tables() struct { [n / 2]P, [n]f64 } {
            @setEvalBranchQuota(160000 * n / 1024);
            var roots: [n / 2]P = undefined;
            var window: [n]f64 = undefined;
            for (0..n) |i| {
                const a = 2.0 * d.pi * fp(i) / fp(n);
                if (i < n / 2) roots[i] = .{ @cos(a), -@sin(a) };
                window[i] = 0.5 - 0.5 * @cos(a);
            }
            return .{ roots, window };
        }
        pub const table = tables();
        pub fn fft(buf: *Samples, inverse: bool) void {
            for (0..n) |i| {
                const j = @bitReverse(i) >> (comptime @intCast(@bitSizeOf(usize) - @as(usize, std.math.log2_int(usize, n))));
                if (i < j) std.mem.swap(P, &buf[i], &buf[j]);
            }
            var w: usize = 1;
            while (w < n) : (w *= 2) {
                const step = n / (2 * w);
                var i: usize = 0;
                while (i < n) : (i += w * 2) {
                    for (0..w) |j| {
                        const p = buf[i + j];
                        const q = buf[i + j + w];
                        const tw = table[0][j * step];
                        const v = if (inverse) -tw[1] else tw[1];
                        const r = q * B(tw[0]) + P{ -q[1], q[0] } * B(v);
                        buf[i + j] = p + r;
                        buf[i + j + w] = p - r;
                    }
                }
            }
        }
        pub fn load(dst: *Samples, src: *const Samples, offset: usize) void {
            for (0..n) |j| dst[j] = src[(offset + j) % n] * B(table[1][j]);
            fft(dst, false);
        }
        pub fn energy(buf: *const Samples, arr: *Curve) void {
            for (arr, 0..) |*e, k| {
                const a = buf[k];
                const b = buf[(n - k) % n];
                e.* = @reduce(.Add, a * a + b * b) * (4.0 / fp(n * n));
            }
        }

        pub fn add(buf: *Samples, dst: *Samples, offset: usize) void {
            fft(buf, true);
            for (0..n) |i| dst[(offset + i) % n] += buf[i] * B(table[1][i] * (2.0 / (3.0 * fp(n))));
        }
        pub inline fn weight(buf: *Samples, k: usize, gain: f64) void {
            buf[k] *= B(gain);
            if (k != 0 and k != n / 2) buf[n - k] *= B(gain);
        }
    };
}
