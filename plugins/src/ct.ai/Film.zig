//! The generator writes bottom-up BGR24 rows in a BMP or a single-stream,
//! uncompressed AVI. Decode only this layout, including the row padding.
const std = @import("std");
const Film = @This();

width: u32,
height: u32,
frames: u32 = 1,
fps: u32 = 1,

pub fn valid(f: Film, movie: bool) bool {
    return f.width >= 64 and f.width <= 1280 and f.height >= 64 and f.height <= 720 and
        f.fps >= 1 and f.fps <= 30 and f.frames >= @as(u32, if (movie) 2 else 1) and
        f.frames <= 120 and f.width * f.height * f.frames <= 24_000_000;
}

pub fn stride(f: Film) u32 {
    return std.mem.alignForward(u32, 3 * f.width, 4);
}

fn frameBytes(f: Film) u32 {
    return f.stride() * f.height;
}

pub fn fileBytes(f: Film) u32 {
    if (f.frames == 1) return 54 + f.frameBytes();
    // Per frame, the 8-byte chunk header and a 16-byte index entry.
    return 224 + f.frames * (8 + f.frameBytes()) + 8 + 16 * f.frames;
}

pub fn offset(f: Film, i: u32) u32 {
    return if (f.frames == 1) 54 else 232 + i * (8 + f.frameBytes());
}

fn get(bytes: []const u8, at: usize) u32 {
    return std.mem.readInt(u32, bytes[at..][0..4], .little);
}

fn put(bytes: []u8, at: usize, value: u32) void {
    std.mem.writeInt(u32, bytes[at..][0..4], value, .little);
}

fn bitmapInfo(f: Film, bytes: []u8) void {
    put(bytes, 0, 40);
    put(bytes, 4, f.width);
    put(bytes, 8, f.height);
    bytes[12] = 1;
    bytes[14] = 24;
    put(bytes, 20, f.frameBytes());
}

// Unspecified fields and row padding remain zero in the SDK output buffer.
fn header(f: Film, bytes: []u8) void {
    if (f.frames == 1) {
        @memcpy(bytes[0..2], "BM");
        put(bytes, 2, f.fileBytes());
        put(bytes, 10, 54);
        return f.bitmapInfo(bytes[14..54]);
    }
    const size = f.frameBytes();
    @memcpy(bytes[0..4], "RIFF");
    put(bytes, 4, f.fileBytes() - 8);
    @memcpy(bytes[8..16], "AVI LIST");
    put(bytes, 16, 192);
    @memcpy(bytes[20..28], "hdrlavih");
    put(bytes, 28, 56);
    put(bytes, 32, 1_000_000 / f.fps);
    put(bytes, 36, (size + 8) * f.fps);
    put(bytes, 44, 16); // AVIF_HASINDEX
    put(bytes, 48, f.frames);
    put(bytes, 56, 1);
    put(bytes, 60, size);
    put(bytes, 64, f.width);
    put(bytes, 68, f.height);

    @memcpy(bytes[88..92], "LIST");
    put(bytes, 92, 116);
    @memcpy(bytes[96..104], "strlstrh");
    put(bytes, 104, 56);
    @memcpy(bytes[108..116], "vidsDIB ");
    put(bytes, 128, 1);
    put(bytes, 132, f.fps);
    put(bytes, 140, f.frames);
    put(bytes, 144, size);
    put(bytes, 148, std.math.maxInt(u32));
    put(bytes, 160, f.width | (f.height << 16));
    @memcpy(bytes[164..168], "strf");
    put(bytes, 168, 40);
    f.bitmapInfo(bytes[172..212]);

    @memcpy(bytes[212..216], "LIST");
    put(bytes, 216, 4 + f.frames * (size + 8));
    @memcpy(bytes[220..224], "movi");
}

pub fn begin(f: Film, bytes: []u8) void {
    f.header(bytes);
    if (f.frames == 1) return;
    const index = bytes[f.offset(f.frames) - 8 ..];
    @memcpy(index[0..4], "idx1");
    put(index, 4, 16 * f.frames);
    for (0..f.frames) |i| {
        const at = f.offset(@intCast(i)) - 8;
        @memcpy(bytes[at..][0..4], "00db");
        put(bytes, at + 4, f.frameBytes());
        const entry = index[8 + i * 16 ..][0..16];
        @memcpy(entry[0..4], "00db");
        put(entry, 4, 16);
        put(entry, 8, at - 220);
        put(entry, 12, f.frameBytes());
    }
}

pub fn parse(bytes: []const u8, movie: bool) ?Film {
    const length: usize = if (movie) 224 else 54;
    if (bytes.len < length) return null;
    const f: Film = if (movie) .{
        .width = get(bytes, 64),
        .height = get(bytes, 68),
        .frames = get(bytes, 48),
        .fps = get(bytes, 132),
    } else .{ .width = get(bytes, 18), .height = get(bytes, 22) };
    if (!f.valid(movie) or f.fileBytes() != bytes.len) return null;
    var expected: [224]u8 = @splat(0);
    f.header(&expected);
    if (!std.mem.eql(u8, expected[0..length], bytes[0..length])) return null;
    if (movie) {
        for (0..f.frames) |i| {
            const chunk = bytes[f.offset(@intCast(i)) - 8 ..][0..8];
            if (!std.mem.eql(u8, chunk[0..4], "00db") or get(chunk, 4) != f.frameBytes()) return null;
        }
    }
    return f;
}

pub fn sample(f: Film, bytes: []const u8, index: u32, rgba: []u8, width: usize, height: usize) void {
    const start = bytes[f.offset(index)..];
    for (0..height) |y| {
        const row = start[(f.height - 1 - y * f.height / height) * f.stride() ..];
        const output = rgba[y * width * 4 ..];
        for (0..width) |x| {
            const pixel = row[3 * (x * f.width / width) ..][0..3];
            output[x * 4 ..][0..4].* = .{ pixel[2], pixel[1], pixel[0], 255 };
        }
    }
}
