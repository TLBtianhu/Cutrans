const std = @import("std");
const ct = @import("cutrans");

fn dimension(c: ct.Call, input: ct.Value, field: ct.String) ?u32 {
    const v = c.get(input, field);
    if (c.kind(v) != ct.abi.CT_NUMBER) return null;
    const n = c.scalar(v);
    if (!(n >= 1 and n <= std.math.maxInt(u32) and @floor(n) == n)) return null;
    return @intFromFloat(n);
}

export fn ct_service(raw: *ct.CT, input: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const invalid = "Invalid WAV dimensions";
    const rate = dimension(c, input, "rate") orelse return c.fail(invalid);
    const channels = dimension(c, input, "channels") orelse return c.fail(invalid);
    const frames = dimension(c, input, "frames") orelse return c.fail(invalid);
    if (channels > std.math.maxInt(u16) / 4) return c.fail(invalid);
    const stride = channels * 4;
    const pcm = c.data(c.get(input, "pcm")) orelse return c.fail("Invalid PCM byte length");
    if (pcm.len != @as(usize, frames) * stride) return c.fail("Invalid PCM byte length");
    if (rate > std.math.maxInt(u32) / stride or pcm.len > std.math.maxInt(u32) - 50)
        return c.fail("WAV file exceeds RIFF size limits");

    const file = c.buffer(58 + pcm.len) orelse return c.fail("Cannot allocate WAV output");
    writeHeader(file.bytes[0..58], rate, @intCast(channels), frames, @intCast(pcm.len)) catch
        return c.fail("Invalid WAV header");
    @memcpy(file.bytes[58..], pcm);
    return file.value;
}

fn writeHeader(header: *[58]u8, rate: u32, channels: u16, frames: u32, bytes: u32) !void {
    var w = std.Io.Writer.fixed(header);
    try w.writeAll("RIFF");
    try w.writeInt(u32, bytes + 50, .little);
    try w.writeAll("WAVEfmt ");
    try w.writeInt(u32, 18, .little);
    try w.writeInt(u16, 3, .little); // WAVE_FORMAT_IEEE_FLOAT
    try w.writeInt(u16, channels, .little);
    try w.writeInt(u32, rate, .little);
    try w.writeInt(u32, rate * channels * 4, .little);
    try w.writeInt(u16, channels * 4, .little);
    try w.writeInt(u16, 32, .little);
    try w.writeInt(u16, 0, .little);
    try w.writeAll("fact");
    try w.writeInt(u32, 4, .little);
    try w.writeInt(u32, frames, .little);
    try w.writeAll("data");
    try w.writeInt(u32, bytes, .little);
}
