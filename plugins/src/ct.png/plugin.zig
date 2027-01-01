//! PNG wire encoder. Input is a borrowed, tightly packed straight-alpha image.
const std = @import("std");
const ct = @import("cutrans");
const stream = @import("png_stream.zig");

fn dimension(c: ct.Call, input: ct.Value, key: ct.String) !u32 {
    const x = c.number(input, key);
    if (!(x >= 1 and x <= std.math.maxInt(i32) and @floor(x) == x)) return error.InvalidImageSize;
    return @intFromFloat(x);
}

pub export fn ct_service(raw: *ct.CT, input: ct.Value) callconv(.c) ct.Value {
    const c = ct.Call{ .raw = raw };
    return encode(c, input) catch |err| c.fail(@errorName(err));
}

fn encode(c: ct.Call, input: ct.Value) !ct.Value {
    const width = try dimension(c, input, "width");
    const height = try dimension(c, input, "height");
    const count = @as(usize, width) * height;
    if (count > std.math.maxInt(i32) / 4) return error.InvalidImageSize;
    const rgba = c.data(c.get(input, "rgba")) orelse return error.ExpectedRGBA;
    if (rgba.len != count * 4) return error.InvalidRGBALength;
    var blocks: stream.Compressed = .{};
    defer blocks.deinit();
    try blocks.prepare(rgba, @as(usize, width) * 4);
    // Signature, three 12-byte chunk wrappers, and the IHDR fields.
    const file_len = 8 + 3 * 12 + 13 + blocks.len;
    const output = c.buffer(file_len) orelse return error.OutOfMemory;
    var file = std.Io.Writer.fixed(output.bytes);
    const w = &file;
    try w.writeAll("\x89PNG\r\n\x1a\n");
    const header = try chunkStart(w, "IHDR");
    try w.writeInt(u32, width, .big);
    try w.writeInt(u32, height, .big);
    try w.writeAll(&.{ 8, 6, 0, 0, 0 });
    try chunkEnd(w, header);

    const data = try chunkStart(w, "IDAT");
    try blocks.write(w);
    try chunkEnd(w, data);
    try chunkEnd(w, try chunkStart(w, "IEND"));
    if (w.end != file_len) return error.InvalidPNGLength;
    return output.value;
}

// A chunk starts with its length, followed by its type, payload and CRC.
// The writer can reallocate as it grows, so keep offsets instead of pointers.
fn chunkStart(w: *std.Io.Writer, name: *const [4]u8) !usize {
    const start = w.end;
    try w.writeInt(u32, 0, .big);
    try w.writeAll(name);
    return start;
}

fn chunkEnd(w: *std.Io.Writer, start: usize) !void {
    const length = w.end - start - 8;
    if (length > std.math.maxInt(i32)) return error.PngChunkTooLarge;
    std.mem.writeInt(u32, w.buffer[start..][0..4], @intCast(length), .big);
    const crc = stream.checksum(w.buffer[start + 4 .. w.end]);
    try w.writeInt(u32, crc, .big);
}
