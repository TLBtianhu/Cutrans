//! Synchronous macOS speech bridge. The poll callback is valid only while
//! apple_voice runs. The take owns the borrowed bytes and UTF-8 names.
const ct = @import("cutrans");
pub const Take = extern struct {
    owner: ?*const anyopaque = null,
    name: ct.String = undefined,
    identifier: ct.String = undefined,
    samples: [*]const u8 = undefined,
    size: usize = 0,
    pub fn deinit(self: *Take) void {
        apple_take_release(self);
    }
};
pub const Progress = struct {
    call: ct.Call,
    fraction: f64,
    message: ct.String,
    fn poll(raw: *const Progress) callconv(.c) c_int {
        return @intFromBool(raw.call.progress(raw.fraction, raw.message));
    }
};
extern fn apple_voice(ct.String, ct.String, ct.String, f64, f64, *const fn (*const Progress) callconv(.c) c_int, *const Progress, *Take) ?ct.String;
extern fn apple_take_release(*Take) void;
extern fn apple_decode([*]const u8, usize, [*]f32, u32, *u32) c_int;
pub fn speak(language: ct.String, voice: ct.String, line: ct.String, pitch: f64, speed: f64, progress: *const Progress, take: *Take) ?ct.String {
    return apple_voice(language, voice, line, pitch, speed, Progress.poll, progress, take);
}
pub fn decode(bytes: []const u8, buffer: []f32) ?[]f32 {
    var frames: u32 = 0;
    if (apple_decode(bytes.ptr, bytes.len, buffer.ptr, @intCast(buffer.len), &frames) == 0) return null;
    return buffer[0..frames];
}
