//! Convert the GSV5 engine's 48 kHz output to the public mono PCM16 format.
const std = @import("std");
const ct = @import("cutrans");

extern "c" fn lrintf(f32) c_long;
pub fn normalized(c: ct.Call, pcm: []const f32) ct.Value {
    var peak: f32 = 0;
    for (pcm) |x| peak = @max(peak, @abs(x));
    var first: usize = 0;
    var last = pcm.len;
    while (first < last and @abs(pcm[first]) < peak * 0.004) first += 1;
    while (last > first and @abs(pcm[last - 1]) < peak * 0.004) last -= 1;
    // Keep 30 ms at the beginning and 75 ms at the end.
    first -|= 1440;
    last = @min(pcm.len, last + 3600);
    const gain: f32 = if (peak > 1e-4) @min(4, 0.85 / peak) else 1;
    if (first == last or last - first > 48000 * 600) return c.fail("GSV5 未生成音频或单段超过 600 秒");
    const out = c.buffer((last - first) * 2) orelse return c.fail("分配配音素材失败");
    const samples = std.mem.bytesAsSlice(i16, out.bytes);
    for (samples, pcm[first..last]) |*dest, x| dest.* = @intCast(lrintf(32767 * std.math.clamp(x * gain, -1, 1)));
    return out.value;
}

test "mono PCM16 output keeps the original gain, 30 ms lead and 75 ms tail without a WAV header" {
    const Sink = struct {
        var bytes: [16000]u8 align(2) = undefined;
        var length: usize = 0;
        fn buffer(_: [*c]ct.CT, n: usize, writable: [*c]?*anyopaque) callconv(.c) ct.Value {
            std.debug.assert(n <= bytes.len);
            length = n;
            writable.* = &bytes;
            return &bytes;
        }
    };
    var raw = ct.CT{ .buffer = Sink.buffer };
    const c = ct.Call{ .raw = &raw };
    var input: [8000]f32 = @splat(0);
    input[2000] = -0.5;
    input[2001] = 1.0;
    try std.testing.expect(normalized(c, &input) != null);
    try std.testing.expectEqual(2 * (1440 + 2 + 3600), Sink.length);
    const samples = std.mem.bytesAsSlice(i16, Sink.bytes[0..Sink.length]);
    try std.testing.expect(std.mem.allEqual(i16, samples[0..1440], 0));
    try std.testing.expectEqual(-13926, samples[1440]);
    try std.testing.expectEqual(27852, samples[1441]);
    try std.testing.expect(std.mem.allEqual(i16, samples[1442..], 0));

    try std.testing.expect(normalized(c, &.{ 0.125, -0.125 }) != null);
    try std.testing.expectEqual(4, Sink.length);
    try std.testing.expectEqualSlices(u8, &.{ 0x00, 0x40, 0x00, 0xc0 }, Sink.bytes[0..4]);
}
