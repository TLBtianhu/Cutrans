//! Match torch.randn's CPU f32 sampling stream, including consumption at
//! chunk boundaries. Use separate state for each synthesis request.
const std = @import("std");

pub const Noise = struct {
    const Random = @import("../semantic/sample.zig").Random;
    source: Random,

    pub fn init(seed: u32) Noise {
        return .{ .source = Random.init(seed) };
    }
    fn uniform(self: *Noise) f32 {
        return @as(f32, @floatFromInt(self.source.next() & 0xffffff)) * 0x1.0p-24;
    }
    fn normal16(values: *[16]f32) void {
        for (0..8) |i| {
            const r = @sqrt(-2 * @log(1 - values[i]));
            const phase: f32 = @floatCast(@as(f64, values[8 + i]) * (2 * std.math.pi));
            values[i] = r * @cos(phase);
            values[8 + i] = r * @sin(phase);
        }
    }
    pub fn fill(self: *Noise, values: []f32) void {
        std.debug.assert(values.len >= 16);
        for (values) |*v| v.* = self.uniform();
        for (0..values.len / 16) |i| normal16(values[i * 16 ..][0..16]);
        if (values.len % 16 != 0) {
            const tail = values[values.len - 16 ..][0..16];
            for (tail) |*v| v.* = self.uniform();
            normal16(tail);
        }
    }
};

test "PyTorch CPU 的非整批正态噪声及下一个分片" {
    var rng = Noise.init(42);
    var first: [19]f32 = undefined;
    var second: [16]f32 = undefined;
    rng.fill(&first);
    rng.fill(&second);
    try std.testing.expectApproxEqAbs(@as(f32, 1.92691505), first[0], 1e-6);
    try std.testing.expectApproxEqAbs(@as(f32, 0.43958923), first[3], 1e-6);
    try std.testing.expectApproxEqAbs(@as(f32, 0.80340934), first[18], 1e-6);
    try std.testing.expectApproxEqAbs(@as(f32, 1.7173611), second[0], 1e-6);
}
