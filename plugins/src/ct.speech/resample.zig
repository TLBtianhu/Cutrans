// 48 kHz → 16 kHz. Same 61 taps, cutoff and zero extension as the speech
// reader's resample_poly(1, 3, window=("kaiser", 8.6)). No group delay.
const std = @import("std");
const radius = 30;

fn besselI0(x: f64) f64 {
    var term: f64 = 1;
    var sum = term;
    for (1..32) |n| {
        const ratio = (x / 2) / @as(f64, @floatFromInt(n));
        term *= ratio * ratio;
        sum += term;
    }
    return sum;
}

const filter = blk: {
    @setEvalBranchQuota(20000);
    var taps: [2 * radius + 1]f64 = undefined;
    var total: f64 = 0;
    for (&taps, 0..) |*h, i| {
        const x = @as(f64, @floatFromInt(i)) - radius;
        const omega = std.math.pi * (x / 3.0);
        const w = besselI0(8.6 * @sqrt(1 - x * x / (radius * radius)));
        h.* = w * (if (x == 0) 1 else @sin(omega) / omega);
        total += h.*;
    }
    var kernel: [taps.len]f32 = undefined;
    for (&kernel, taps) |*k, h| k.* = @floatCast(h / total);
    break :blk kernel;
};

pub fn downsample(pcm48: []const f32, pcm16: []f32) void {
    std.debug.assert(pcm16.len == (pcm48.len + 2) / 3);
    for (pcm16, 0..) |*y, i| {
        const center = 3 * i;
        const begin = center -| radius;
        const end = @min(pcm48.len, center + radius + 1);
        const taps = filter[radius -| center..][0 .. end - begin];
        // Match the reference arm64 polyphase kernel: the 61 coefficients
        // are padded with 3 zeros. Its full 16-wide groups round multiply
        // and sum separately. The left remainder and right extension use FMA.
        const plain = if (center + radius + 3 >= pcm48.len) 0 else @min(taps.len, (taps.len + 3) / 16 * 16);
        var sum: f32 = 0;
        for (taps[0..plain], pcm48[begin..][0..plain]) |k, x| sum += k * x;
        for (taps[plain..], pcm48[begin + plain .. end]) |k, x| sum = @mulAdd(f32, k, x, sum);
        y.* = sum;
    }
}

test "decimate centered impulse, fractional last sample and DC" {
    var x: [121]f32 = @splat(0);
    var y: [41]f32 = undefined;
    x[60] = 1;
    downsample(&x, &y);
    try std.testing.expectApproxEqAbs(@as(f32, 1.0 / 3.0), y[20], 0.00001);
    try std.testing.expect(@abs(y[19]) < 1e-6);
    @memset(&x, 1);
    downsample(&x, &y);
    try std.testing.expectApproxEqAbs(@as(f32, 1), y[20], 0.000001);
    try std.testing.expectApproxEqAbs(y[0], y[40], 0.000001);
}

test "48 kHz Kaiser edge taps match the previous reader on arm64" {
    var x: [139]f32 = undefined;
    for (&x, 0..) |*v, i| v.* = (@as(f32, @floatFromInt(i * 37 % 101)) - 50) / 59;
    var y: [47]f32 = undefined;
    downsample(&x, &y);
    const indices = [_]usize{ 0, 1, 3, 8, 9, 10, 26, 35, 36, 39, 45, 46 };
    const expected = [_]u32{ 0xbe912616, 0xbe0c1258, 0x3d3a840b, 0xbdf41d18, 0x3e0468f6, 0x3e8dbdb4, 0x3e44dd79, 0xbd4ed48b, 0x3e324a53, 0x3dbd614f, 0xbe013c1a, 0x3c62ad55 };
    for (indices, expected) |i, bits| try std.testing.expectEqual(bits, @as(u32, @bitCast(y[i])));
}
