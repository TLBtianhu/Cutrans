//! Baseline JPEG for non-Apple targets. Interleaved 4:4:4 YCbCr with
//! explicit quantization and canonical Huffman tables in each frame.
const std = @import("std");
const Encoder = @This();
const order = [_]u8{
    0,  1,  8,  16, 9,  2,  3,  10, 17, 24, 32, 25, 18, 11, 4,  5,
    12, 19, 26, 33, 40, 48, 41, 34, 27, 20, 13, 6,  7,  14, 21, 28,
    35, 42, 49, 56, 57, 50, 43, 36, 29, 22, 15, 23, 30, 37, 44, 51,
    58, 59, 52, 45, 38, 31, 39, 46, 53, 60, 61, 54, 47, 55, 62, 63,
};
const quantum = [_]u8{
    3,  2,  2,  3,  4,  6,  8,  10,
    2,  2,  2,  3,  4,  9,  10, 9,
    2,  2,  3,  4,  6,  9,  11, 9,
    2,  3,  4,  5,  8,  14, 13, 10,
    3,  4,  6,  9,  11, 17, 16, 12,
    4,  6,  9,  10, 13, 17, 18, 15,
    8,  10, 12, 14, 16, 19, 19, 16,
    11, 15, 15, 16, 18, 16, 16, 16,
};

const basis = blk: {
    @setEvalBranchQuota(5000);
    var m: [8][8]f32 = undefined;
    for (0..8) |u| {
        for (0..8) |x| {
            const index: f64 = @floatFromInt((2 * x + 1) * u);
            m[u][x] = @floatCast(if (u == 0) @sqrt(0.125) else 0.5 * @cos(index * std.math.pi / 16.0));
        }
    }
    break :blk m;
};

// 12 DC categories, all four bits. AC codes 0 and 1 end a block or
// encode sixteen zeroes. Each other code represents a run and a bit count.
const tables = blk: {
    var buf: [2 * 17 + 12 + 162]u8 = @splat(0);
    buf[4] = 12;
    for (0..12) |i| buf[17 + i] = i;
    buf[29] = 0x10;
    buf[29 + 8] = 162;
    buf[46] = 0;
    buf[47] = 0xf0;
    for (0..160) |i| buf[48 + i] = (i / 10) * 16 + i % 10 + 1;
    break :blk buf;
};

fn dct(block: [64]f32) [64]i16 {
    var tmp: [64]f32 = undefined;
    var result: [64]i16 = undefined;
    for (0..8) |y| {
        for (0..8) |u| {
            var sum: f32 = 0;
            inline for (0..8) |x| sum = @mulAdd(f32, block[y * 8 + x], basis[u][x], sum);
            tmp[y * 8 + u] = sum;
        }
    }
    for (0..8) |v| {
        for (0..8) |u| {
            var sum: f32 = 0;
            inline for (0..8) |y| sum = @mulAdd(f32, tmp[y * 8 + u], basis[v][y], sum);
            const k = v * 8 + u;
            result[k] = @intFromFloat(@round(sum / @as(f32, @floatFromInt(quantum[k]))));
        }
    }
    return result;
}

const Bits = struct {
    bytes: [512]u8 = undefined,
    used: usize = 0,
    word: u32 = 0,
    count: u5 = 0,
    fn push(b: *Bits, value: u32, n: u5) void {
        b.word = (b.word << n) | value;
        b.count += n;
        while (b.count >= 8) {
            b.count -= 8;
            const x: u8 = @truncate(b.word >> b.count);
            b.bytes[b.used] = x;
            b.used += 1;
            if (x == 0xff) {
                b.bytes[b.used] = 0;
                b.used += 1;
            }
        }
    }
    fn amplitude(b: *Bits, value: i16, n: u5) void {
        if (n == 0) return;
        const bits: u32 = @bitCast(@as(i32, value) - @as(i32, @intFromBool(value < 0)));
        b.push(bits & ((@as(u32, 1) << n) - 1), n);
    }
    fn block(b: *Bits, data: [64]i16, previous: *i16) void {
        const diff = data[0] - previous.*;
        previous.* = data[0];
        const dc = 16 - @clz(@abs(diff));
        b.push(dc, 4);
        b.amplitude(diff, dc);
        var run: u32 = 0;
        for (order[1..]) |index| {
            const value = data[index];
            if (value == 0) {
                run += 1;
                continue;
            }
            while (run >= 16) : (run -= 16) b.push(1, 8);
            const n = 16 - @clz(@abs(value));
            b.push(1 + 10 * run + n, 8);
            b.amplitude(value, n);
            run = 0;
        }
        if (run != 0) b.push(0, 8);
    }
    fn flush(b: *Bits, sink: anytype) void {
        sink.bytes(b.bytes[0..b.used]);
        b.used = 0;
    }
};
pub fn init() ?Encoder {
    return .{};
}
pub fn deinit(_: Encoder) void {}

pub fn encode(_: Encoder, sink: anytype, w: usize, h: usize, rgbx: []const u8) bool {
    if (w == 0 or h == 0 or w > 65535 or h > 65535 or rgbx.len != 4 * w * h) return false;
    sink.bytes("\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00");
    sink.bytes("\xff\xdb\x00\x43\x00");
    var q: [64]u8 = undefined;
    for (order, 0..) |idx, i| q[i] = quantum[idx];
    sink.bytes(&q);
    sink.bytes("\xff\xc0\x00\x11\x08");
    sink.bytes(&.{ @truncate(h >> 8), @truncate(h), @truncate(w >> 8), @truncate(w) });
    sink.bytes("\x03\x01\x11\x00\x02\x11\x00\x03\x11\x00");
    sink.bytes(&.{ 0xff, 0xc4, 0, tables.len + 2 });
    sink.bytes(&tables);
    sink.bytes("\xff\xda\x00\x0c\x03\x01\x00\x02\x00\x03\x00\x00\x3f\x00");
    var previous: [3]i16 = @splat(0);
    var bits: Bits = .{};
    var j: usize = 0;
    while (j < h) : (j += 8) {
        var i: usize = 0;
        while (i < w) : (i += 8) {
            var channels: [3][64]f32 = undefined;
            for (0..64) |k| {
                const y = @min(h - 1, j + k / 8);
                const x = @min(w - 1, i + k % 8);
                const px = rgbx[4 * (y * w + x) ..];
                const r: f32 = @floatFromInt(px[0]);
                const g: f32 = @floatFromInt(px[1]);
                const b: f32 = @floatFromInt(px[2]);
                channels[0][k] = 0.299 * r + 0.587 * g + 0.114 * b - 128;
                channels[1][k] = -0.168736 * r - 0.331264 * g + 0.5 * b;
                channels[2][k] = 0.5 * r - 0.418688 * g - 0.081312 * b;
            }
            for (0..3) |ch| {
                bits.block(dct(channels[ch]), &previous[ch]);
                bits.flush(sink);
            }
            if (sink.failed) return false;
        }
    }
    if (bits.count != 0) {
        const n = 8 - bits.count;
        bits.push((@as(u32, 1) << n) - 1, n);
        bits.flush(sink);
    }
    sink.bytes("\xff\xd9");
    return !sink.failed;
}
