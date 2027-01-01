//! Unit-gain summing, optional row-major channel matrix, and aligned
//! intersections. Time is in content frames, so latency is not added here.
const std = @import("std");
const a = @import("cutrans").audio;
const Map = ?[*]align(1) const f32;
const Destination = ?[*]align(1) f32;

fn supported(out: u32, in: u32, map: Map) bool {
    const matrix = map orelse return out == in or (out <= 2 and in <= 2);
    const bytes = a.size(out, in);
    if (bytes == 0 or @intFromPtr(matrix) % @alignOf(f32) != 0) return false;
    const aligned: [*]const f32 = @alignCast(matrix);
    return a.finite(aligned[0 .. bytes / @sizeOf(f32)]);
}

export fn ct_mix_add(destination: Destination, out: u32, source: Map, in: u32, frames: u32, gain: f32, map: Map) c_int {
    const bytes = a.size(frames, out);
    const read_bytes = a.size(frames, in);
    const output = destination orelse return 0;
    const input = source orelse return 0;
    if (bytes == 0 or read_bytes == 0 or @intFromPtr(output) % @alignOf(f32) != 0 or @intFromPtr(input) % @alignOf(f32) != 0 or
        !std.math.isFinite(gain) or !supported(out, in, map) or !a.disjoint(output, bytes, input, read_bytes) or
        (map != null and !a.disjoint(output, bytes, map.?, a.size(out, in)))) return 0;
    const dst: []f32 = @alignCast(output[0 .. bytes / @sizeOf(f32)]);
    const src: []const f32 = @alignCast(input[0 .. read_bytes / @sizeOf(f32)]);
    if (map) |ptr| {
        const matrix: [*]const f32 = @alignCast(ptr);
        for (0..frames) |i| {
            for (0..out) |d| {
                var sum: f64 = 0;
                for (0..in) |s| sum += @as(f64, src[i * in + s]) * matrix[d * in + s];
                dst[i * out + d] += @floatCast(gain * sum);
            }
        }
    } else if (in == out) {
        for (dst, src) |*y, x| y.* = @mulAdd(f32, x, gain, y.*);
    } else if (in == 1) {
        for (src, 0..) |x, i| {
            const sample = x * gain;
            dst[2 * i] += sample;
            dst[2 * i + 1] += sample;
        }
    } else {
        for (dst, 0..) |*y, i| y.* += @floatCast(0.5 * @as(f64, gain) * (@as(f64, src[2 * i]) + src[2 * i + 1]));
    }
    return @intFromBool(a.finite(dst));
}

export fn ct_mix_aligned(destination: Destination, w: a.Window, channels: u32, src: a.PCM, gain: f32, map: Map) c_int {
    const dst = destination orelse return 0;
    const data = src.samples orelse return 0;
    const s = src.window;
    if (!w.valid() or !s.valid() or w.rate != s.rate or a.size(w.frames, channels) == 0 or a.size(s.frames, src.channels) == 0 or
        !std.math.isFinite(gain) or !supported(channels, src.channels, map)) return 0;
    const begin = @max(w.first, s.first);
    const end = @min(w.first + w.frames, s.first + s.frames);
    if (begin >= end) return 1;
    return ct_mix_add(dst + @as(usize, @intCast(begin - w.first)) * channels, channels, data + @as(usize, @intCast(begin - s.first)) * src.channels, src.channels, @intCast(end - begin), gain, map);
}

test "aligned mono contributions, matrix swap, and overlapping writes" {
    const mono = [_]f32{ 0.25, 0.5, 0.75 };
    const src = a.PCM{ .samples = &mono, .window = .{ .first = -1, .frames = 3, .rate = 48000 }, .channels = 1, .latency = 17 };
    var dst: [6]f32 = @splat(0);
    try std.testing.expectEqual(1, ct_mix_aligned(&dst, .{ .first = 0, .frames = 3, .rate = 48000 }, 2, src, 2, null));
    try std.testing.expectEqualSlices(f32, &.{ 1, 1, 1.5, 1.5, 0, 0 }, &dst);
    try std.testing.expectEqual(1, ct_mix_add(&dst, 2, &.{ 1, 2 }, 2, 1, 1, &.{ 0, 1, 1, 0 }));
    try std.testing.expectEqualSlices(f32, &.{ 3, 2 }, dst[0..2]);
    try std.testing.expectEqual(0, ct_mix_add(&dst, 2, &dst, 2, 1, 1, null));
}
