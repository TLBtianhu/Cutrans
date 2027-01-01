extern fn apple_decode([*]const u8, usize, [*]f32, u32, *u32) c_int;
pub fn decode(bytes: []const u8, buffer: []f32) ?[]f32 {
    var frames: u32 = 0;
    if (apple_decode(bytes.ptr, bytes.len, buffer.ptr, @intCast(buffer.len), &frames) == 0) return null;
    return buffer[0..frames];
}
