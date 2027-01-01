//! A display plane never mutates the straight RGBA used by the graph.
const std = @import("std");

fn premultiply(channel: u8, alpha: u8) u8 {
    return @intCast((@as(u16, channel) * alpha + 127) / 255);
}

fn tail(dst: []u8, src: []const u8) void {
    for (std.mem.bytesAsSlice([4]u8, dst), std.mem.bytesAsSlice([4]u8, src)) |*out, p| {
        const a = p[3];
        out.* = if (a == 255) .{ p[2], p[1], p[0], a } else .{
            premultiply(p[2], a), premultiply(p[1], a), premultiply(p[0], a), a,
        };
    }
}

const Bytes = @Vector(16, u8);
const Wide = @Vector(16, u16);

fn swap(p: Bytes) Bytes {
    return @shuffle(u8, p, undefined, [16]i32{ 2, 1, 0, 3, 6, 5, 4, 7, 10, 9, 8, 11, 14, 13, 12, 15 });
}

fn multiply(p: Bytes) Bytes {
    // Keep alpha unchanged by multiplying it by 255. For products <= 65025
    // this shift and add equals floor((product + 127) / 255) exactly.
    const factors = @shuffle(u8, p, @as(Bytes, @splat(255)), [16]i32{
        3, 3, 3, -1, 7, 7, 7, -1, 11, 11, 11, -1, 15, 15, 15, -1,
    });
    const biased = @as(Wide, @intCast(p)) * @as(Wide, @intCast(factors)) + @as(Wide, @splat(128));
    return @intCast((biased + (biased >> @splat(8))) >> @splat(8));
}

/// Pack straight RGBA8 into NanoUI premultiplied BGRA8. Check opacity
/// once per 16 pixels. Both paths accept arbitrary row lengths/alignment.
pub fn convert(dst: []u8, src: []const u8) void {
    std.debug.assert(dst.len == src.len and src.len % 4 == 0);
    var i: usize = 0;
    while (i + 64 <= src.len) : (i += 64) {
        var block: [4]Bytes = undefined;
        inline for (0..4) |k| block[k] = src[i + 16 * k ..][0..16].*;
        const mask = @as(u32, @bitCast([4]u8{ 0, 0, 0, 255 }));
        const lanes: @Vector(4, u32) = @bitCast(block[0] & block[1] & block[2] & block[3]);
        const is_opaque = @reduce(.And, lanes) & mask == mask;
        inline for (0..4) |k| {
            const bgra = swap(block[k]);
            dst[i + 16 * k ..][0..16].* = if (is_opaque) bgra else multiply(bgra);
        }
    }
    tail(dst[i..], src[i..]);
}

test "unaligned rows, every alpha and channel, mixed transparency and opaque blocks" {
    const len = 256 * 256 * 4 + 60;
    const src = try std.testing.allocator.alloc(u8, len + 1);
    defer std.testing.allocator.free(src);
    const dst = try std.testing.allocator.alloc(u8, len + 3);
    defer std.testing.allocator.free(dst);
    const expected = try std.testing.allocator.alloc(u8, len);
    defer std.testing.allocator.free(expected);
    for (std.mem.bytesAsSlice([4]u8, src[1..]), 0..) |*p, k| {
        const n: u8 = @truncate(k);
        p.* = .{ n, n ^ 0xAA, 255 - n, @truncate(k / 256) };
    }
    for ([_]usize{ 0, 4, 60, 64, 68, 108, 128, len }) |size| {
        tail(expected[0..size], src[1..][0..size]);
        convert(dst[3..][0..size], src[1..][0..size]);
        try std.testing.expectEqualSlices(u8, expected[0..size], dst[3..][0..size]);
    }
    @memset(src[1..129], 255);
    src[1 + 15 * 4 + 3] = 47;
    tail(expected[0..128], src[1..129]);
    convert(dst[3..131], src[1..129]);
    try std.testing.expectEqualSlices(u8, expected[0..128], dst[3..131]);
}

test "4K display planes (optional)" {
    if (!@import("builtin").link_libc or std.c.getenv("CUTRANS_BENCH_BGRA") == null) return error.SkipZigTest;
    const io = std.testing.io;
    const len = 3840 * 2160 * 4;
    const src = try std.testing.allocator.alloc(u8, len);
    defer std.testing.allocator.free(src);
    const dst = try std.testing.allocator.alloc(u8, len);
    defer std.testing.allocator.free(dst);
    const expected = try std.testing.allocator.alloc(u8, len);
    defer std.testing.allocator.free(expected);
    for ([_]bool{ true, false }) |is_opaque| {
        for (std.mem.bytesAsSlice([4]u8, src), 0..) |*p, k| {
            const n: u8 = @truncate(k);
            p.* = .{ n, n ^ 0xAA, 255 - n, if (is_opaque) 255 else @truncate(k / 256) };
        }
        tail(expected, src);
        convert(dst, src);
        try std.testing.expectEqualSlices(u8, expected, dst);
        var samples: [2][24]u64 = undefined;
        for (0..24) |trial| {
            for (0..2) |j| {
                const kind = (trial + j) % 2;
                const start = std.Io.Timestamp.now(io, .awake).toNanoseconds();
                if (kind == 0) tail(expected, src) else convert(dst, src);
                std.mem.doNotOptimizeAway(if (kind == 0) expected.ptr else dst.ptr);
                const end = std.Io.Timestamp.now(io, .awake).toNanoseconds();
                samples[kind][trial] = @intCast(end - start);
            }
        }
        try std.testing.expectEqualSlices(u8, expected, dst);
        std.debug.print("BGRA is_opaque={} scalar_ns={any} vector_ns={any}\n", .{ is_opaque, samples[0], samples[1] });
    }
}
