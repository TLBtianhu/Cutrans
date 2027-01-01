//! Plain interleaved RIFF PCM needs no track discovery. Only claim the
//! canonical two-chunk layout. Leave extensions, metadata, multiple data
//! ranges and malformed headers to the normal media backend.
const std = @import("std");
const Wave = @This();

rate: u32,
channels: u32,
frames: u32,
pub const header = 44;

pub fn parse(bytes: []const u8) ?Wave {
    if (bytes.len <= header or !std.mem.eql(u8, bytes[0..4], "RIFF") or
        !std.mem.eql(u8, bytes[8..16], "WAVEfmt ") or !std.mem.eql(u8, bytes[36..40], "data")) return null;
    const size = std.mem.readInt(u32, bytes[40..44], .little);
    if (std.mem.readInt(u32, bytes[4..8], .little) != bytes.len - 8 or size != bytes.len - header or
        std.mem.readInt(u32, bytes[16..20], .little) != 16 or
        std.mem.readInt(u16, bytes[20..22], .little) != 1 or
        std.mem.readInt(u16, bytes[34..36], .little) != 16) return null;
    const channels: u32 = std.mem.readInt(u16, bytes[22..24], .little);
    const rate = std.mem.readInt(u32, bytes[24..28], .little);
    const stride = 2 * channels;
    if ((channels != 1 and channels != 2) or rate < 8000 or rate > 192000 or
        std.mem.readInt(u16, bytes[32..34], .little) != stride or size % stride != 0 or
        std.mem.readInt(u32, bytes[28..32], .little) != rate * stride) return null;
    return .{ .channels = channels, .rate = rate, .frames = size / stride };
}

test "plain PCM requires complete, consistent sizes and a supported format" {
    const t = std.testing;
    const stereo = "RIFF\x28\x00\x00\x00WAVEfmt \x10\x00\x00\x00\x01\x00\x02\x00" ++
        "\x80\xbb\x00\x00\x00\xee\x02\x00\x04\x00\x10\x00data\x04\x00\x00\x00\x00\x80\xff\x7f";
    const unaligned = "x" ++ stereo;
    try t.expectEqual(Wave{ .rate = 48000, .channels = 2, .frames = 1 }, parse(unaligned[1..]).?);
    for (0..stereo.len) |n| try t.expect(parse(stereo[0..n]) == null);
    for (0..header) |i| {
        var altered = stereo.*;
        altered[i] ^= 0xff;
        try t.expect(parse(&altered) == null);
    }
    var partial = stereo.*;
    partial[4] -= 1;
    partial[40] -= 1;
    try t.expect(parse(partial[0 .. partial.len - 1]) == null);
}
