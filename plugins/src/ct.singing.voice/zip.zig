//! The parts of a ZIP a voicebank uses, read from memory. Nothing is ever
//! written to disk, so a file name cannot point outside.
const std = @import("std");
const flate = std.compress.flate;
const S = []const u8;
const A = std.mem.Allocator;

pub fn int(comptime T: type, raw: S, at: usize) T {
    return std.mem.readInt(T, raw[at..][0..@sizeOf(T)], .little);
}
pub const Entry = struct {
    name: S,
    unicode: bool,
    method: u16,
    crc: u32,
    packed_size: usize,
    size: usize,
    offset: usize,
};
pub const Archive = struct {
    raw: S,
    at: usize,
    left: usize,

    pub fn open(raw: S) !Archive {
        if (raw.len < 22) return error.NotAnArchive;
        var i = raw.len - 22;
        const lowest = raw.len -| (22 + 65535);
        while (int(u32, raw, i) != 0x06054b50) : (i -= 1) if (i == lowest) return error.NotAnArchive;
        const at: usize = int(u32, raw, i + 16);
        if (at >= raw.len) return error.NotAnArchive;
        return .{ .raw = raw, .at = at, .left = int(u16, raw, i + 10) };
    }
    pub fn next(z: *Archive) !?Entry {
        if (z.left == 0) return null;
        z.left -= 1;
        const h = z.raw[z.at..];
        if (h.len < 46 or int(u32, h, 0) != 0x02014b50) return error.BrokenArchive;
        const n: usize = int(u16, h, 28);
        const total = 46 + n + int(u16, h, 30) + int(u16, h, 32);
        if (h.len < total) return error.BrokenArchive;
        z.at += total;
        return .{
            .name = h[46..][0..n],
            .unicode = int(u16, h, 8) & 0x800 != 0,
            .method = int(u16, h, 10),
            .crc = int(u32, h, 16),
            .packed_size = int(u32, h, 20),
            .size = int(u32, h, 24),
            .offset = int(u32, h, 42),
        };
    }
};
pub fn unpack(a: A, raw: S, e: Entry) ![]u8 {
    if (e.size > 64 << 20) return error.SampleTooLarge;
    if (e.offset + 30 > raw.len or int(u32, raw, e.offset) != 0x04034b50) return error.BrokenArchive;
    const from = e.offset + 30 + @as(usize, int(u16, raw, e.offset + 26)) + int(u16, raw, e.offset + 28);
    if (from > raw.len or e.packed_size > raw.len - from) return error.BrokenArchive;
    const body = raw[from..][0..e.packed_size];
    const out = try a.alloc(u8, e.size);
    switch (e.method) {
        0 => {
            if (body.len != out.len) return error.BrokenArchive;
            @memcpy(out, body);
        },
        8 => {
            var in: std.Io.Reader = .fixed(body);
            const window = try a.alloc(u8, flate.max_window_len);
            defer a.free(window);
            var z = flate.Decompress.init(&in, .raw, window);
            z.reader.readSliceAll(out) catch return error.BrokenArchive;
        },
        else => return error.UnknownCompression,
    }
    if (std.hash.Crc32.hash(out) != e.crc) return error.BrokenArchive;
    return out;
}

const table = @embedFile("cp932.bin");
/// Old Japanese archives store Shift JIS. Anything that is valid UTF-8 stays.
pub fn utf8(a: A, text: S) !S {
    if (std.unicode.utf8ValidateSlice(text)) return a.dupe(u8, std.mem.trimStart(u8, text, "\xef\xbb\xbf"));
    var out: std.ArrayList(u8) = .empty;
    var i: usize = 0;
    while (i < text.len) : (i += 1) {
        const b = text[i];
        var code: u21 = b;
        if (b >= 0xa1 and b <= 0xdf) {
            code = 0xff61 + @as(u21, b - 0xa1);
        } else if (b >= 0x80) {
            const lead: usize = if (b >= 0x81 and b <= 0x9f) b - 0x81 else if (b >= 0xe0 and b <= 0xfc) b - 0xe0 + 31 else return error.UnknownEncoding;
            i += 1;
            if (i == text.len or text[i] < 0x40 or text[i] > 0xfc) return error.UnknownEncoding;
            code = int(u16, table, 2 * (lead * 189 + text[i] - 0x40));
            if (code == 0) return error.UnknownEncoding;
        }
        var buf: [4]u8 = undefined;
        const n = std.unicode.utf8Encode(code, &buf) catch return error.UnknownEncoding;
        try out.appendSlice(a, buf[0..n]);
    }
    return out.toOwnedSlice(a);
}
test "names in Shift JIS" {
    const a = std.testing.allocator;
    const s = try utf8(a, "\x82\xa9\x8e\xe3_\xb1.wav");
    defer a.free(s);
    try std.testing.expectEqualStrings("か弱_ｱ.wav", s);
    try std.testing.expectError(error.UnknownEncoding, utf8(a, "\x82"));
}
