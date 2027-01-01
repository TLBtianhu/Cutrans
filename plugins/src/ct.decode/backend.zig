//! Backend boundary. The read-only index owns a copy of the encoded bytes.
//! The backend holds storage tokens for the encoded buffer and the opaque
//! framework graph. It never keeps a call, allocator or lease.
const std = @import("std");

pub const Index = opaque {};
pub const Media = opaque {};
pub const Image = opaque {};
pub const Sample = opaque {};
pub const Type = enum(c_int) { mov, mp4, wav, raw };
pub const Time = extern struct {
    value: i64 = 0,
    scale: i32 = 0,

    pub fn seconds(t: Time) f64 {
        return @as(f64, @floatFromInt(t.value)) / @as(f64, @floatFromInt(t.scale));
    }

    pub fn order(t: Time, other: Time) std.math.Order {
        return std.math.order(@as(i128, t.value) * other.scale, @as(i128, other.value) * t.scale);
    }
};

pub const Info = extern struct {
    still: ?*Image,
    still_bytes: usize,
    frame_bytes: usize,
    segments: usize,
    video_scale: i32,
    channels: u32,
    audio_start: f64,
    audio_end: f64,
    direct: bool,
    compressed: bool,
    // For a file already parsed by the portable kernel, borrow the
    // backend's immutable copy. It lives as long as this Media.
    bytes: ?[*]const u8,
};

pub const Segment = extern struct {
    start: Time,
    until: Time,
    empty: bool,
};

pub const Issue = extern struct {
    text: [512]u8 = @splat(0),

    pub fn reason(e: *const Issue, fallback: [*:0]const u8) [*:0]const u8 {
        return if (e.text[0] != 0) @ptrCast(&e.text) else fallback;
    }
};

pub extern fn dec_index([*]const u8, usize, Type, *@import("cutrans").Memory, *anyopaque, *anyopaque, *bool, *Issue) ?*Index;
// Each decoder owns its dependencies independently after dec_open returns.
pub extern fn dec_open(*const Index, bool, bool, *Info, *Issue) ?*Media;
pub extern fn dec_close(*anyopaque) void;
pub extern fn dec_segment(*Media, usize, *Segment) bool;
pub extern fn dec_time(*const Time, i64, i32, *Time) bool;
// seek and image hand out owned images. The initial still belongs to Media.
pub extern fn dec_seek(*Media, *const Time, *Time, *Issue) ?*Image;
pub extern fn dec_release(*Image) void;
pub extern fn dec_begin(*Media, *const Time) bool;
pub extern fn dec_end(*Media) void;
// One sample per pull. On end of stream a null result has failed=false.
pub extern fn dec_pull(*Media, *Time, *bool) ?*Sample;
pub extern fn dec_drop(*Sample) void;
pub extern fn dec_image(*Sample) ?*Image;
pub extern fn dec_opaque(*Image, usize, usize) bool;
pub extern fn dec_blit(*Image, [*]u8, usize, usize, usize, usize, usize, usize, bool) bool;
pub extern fn dec_parallel(usize, *anyopaque, *const fn (*anyopaque, usize) callconv(.c) void) void;
pub const Sink = *const fn (*anyopaque, [*]align(1) const f32, u32, f64, f64, f64) callconv(.c) bool;
pub extern fn dec_audio(*Media, f64, f64, *anyopaque, Sink, *Issue) bool;
