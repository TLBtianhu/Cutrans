//! ct.speech takes mono 48 kHz, UTF-8 strings and returns times in seconds.
const ct = @import("cutrans");
const S = ct.String;
pub const Lines = *const fn (*ct.CT, [*]const f32, usize, f64, S, c_int, c_int, c_int, ct.Value) callconv(.c) ct.Value;
/// The caller frees the returned PCM through the same call allocator.
pub const Say = *const fn (*ct.CT, [*]const f32, usize, S, S, S, S, f64, u32, c_int, f64, f64, *usize, S, S) callconv(.c) ?[*]f32;
pub fn entry(c: ct.Call, comptime T: type, comptime name: []const u8) ?T {
    return @ptrCast(@alignCast(c.symbol("ct.speech", "ct_speech_" ++ name) orelse return null));
}
