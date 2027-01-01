//! The ct.singing.voice exports operate on the caller's ct.singing values.
const ct = @import("cutrans");
const V = ct.Value;

// State 0 means covered by another note, 1 rest, 2 no recording, 3 sung.
pub const Sung = extern struct { start: f64, end: f64, lead: f32, state: c_int };

pub const Render = *const fn (*ct.CT, V, i64, usize, f64, [*]f32) callconv(.c) c_int;
pub const Notes = *const fn (*ct.CT, V, [*]Sung, usize) callconv(.c) c_int;
pub const Pitch = *const fn (*ct.CT, V, f64, f64, [*]f32, usize) callconv(.c) c_int;
pub const Lyrics = *const fn (*ct.CT, ct.String) callconv(.c) V;
pub const Import = *const fn (*ct.CT, [*]const u8, usize, [*]usize) callconv(.c) V;

pub fn entry(c: ct.Call, comptime T: type, comptime name: []const u8) ?T {
    return @ptrCast(@alignCast(c.symbol("ct.singing.voice", "ct_singing_" ++ name) orelse return null));
}
