//! AudioToolbox output only. Never changes the hardware format, device,
//! volume or mute state. CoreAudio converts to the default output rate.
const std = @import("std");
const audio = @import("../playback/playback.zig");
const output = @import("audio_output.zig");
const Handle = *anyopaque;
const Description = extern struct {
    kind: u32 = std.mem.readInt(u32, "auou", .big),
    subtype: u32 = std.mem.readInt(u32, "def ", .big),
    manufacturer: u32 = std.mem.readInt(u32, "appl", .big),
    flags: u32 = 0,
    mask: u32 = 0,
};
const Format = extern struct {
    rate: f64 = audio.rate,
    format: u32 = std.mem.readInt(u32, "lpcm", .big),
    flags: u32 = 1 | 8, // packed interleaved Float32
    packet_bytes: u32 = @sizeOf(audio.Frame),
    packet_frames: u32 = 1,
    frame_bytes: u32 = @sizeOf(audio.Frame),
    channels: u32 = 2,
    bits: u32 = 32,
    reserved: u32 = 0,
};
const BufferList = extern struct {
    count: u32,
    buffer: extern struct { channels: u32, bytes: u32, data: ?[*]audio.Frame },
};
const Callback = extern struct { function: *const @TypeOf(render), context: *output.Mixer };

extern "c" fn AudioComponentFindNext(?Handle, *const Description) ?Handle;
extern "c" fn AudioComponentInstanceNew(Handle, *?Handle) i32;
extern "c" fn AudioComponentInstanceDispose(Handle) i32;
extern "c" fn AudioUnitSetProperty(Handle, u32, u32, u32, *const anyopaque, u32) i32;
extern "c" fn AudioUnitInitialize(Handle) i32;
extern "c" fn AudioUnitUninitialize(Handle) i32;
extern "c" fn AudioOutputUnitStart(Handle) i32;
extern "c" fn AudioOutputUnitStop(Handle) i32;

fn render(m: *output.Mixer, _: *u32, _: *const anyopaque, _: u32, n: u32, data: ?*BufferList) callconv(.c) i32 {
    const list = data orelse return m.reject(-50);
    if (list.count != 1 or list.buffer.channels != 2 or list.buffer.bytes / @sizeOf(audio.Frame) < n) return m.reject(-50);
    const samples = list.buffer.data orelse return m.reject(-50);
    if (n != 0) m.pull(samples[0..n]);
    list.buffer.bytes = n * @sizeOf(audio.Frame);
    return 0;
}

pub fn open(s: *output.Service) !Handle {
    const component = AudioComponentFindNext(null, &.{}) orelse return error.AudioOutputUnavailable;
    var result: ?Handle = null;
    try s.checked(AudioComponentInstanceNew(component, &result), error.AudioOutputUnavailable);
    const unit = result orelse return error.AudioOutputUnavailable;
    errdefer {
        _ = AudioComponentInstanceDispose(unit);
        s.mark("closedNs");
    }
    s.mark("createdNs");
    const format: Format = .{};
    const callback: Callback = .{ .function = &render, .context = &s.mixer };
    // Input scope, output bus 0. StreamFormat = 8, SetRenderCallback = 23.
    try s.checked(AudioUnitSetProperty(unit, 8, 1, 0, &format, @sizeOf(Format)), error.AudioOutputFormat);
    try s.checked(AudioUnitSetProperty(unit, 23, 1, 0, &callback, @sizeOf(Callback)), error.AudioOutputCallback);
    s.mark("initNs");
    try s.checked(AudioUnitInitialize(unit), error.AudioOutputInit);
    return unit;
}

pub fn start(s: *output.Service, unit: Handle) !void {
    try s.checked(AudioOutputUnitStart(unit), error.AudioOutputStart);
}

pub fn close(_: *output.Service, unit: Handle) void {
    _ = AudioOutputUnitStop(unit);
    _ = AudioUnitUninitialize(unit);
    _ = AudioComponentInstanceDispose(unit);
}

test "variable callback sizes use the actual interleaved buffer, including after detach" {
    const t = std.testing;
    var mixer: output.Mixer = .{ .io = t.io };
    var q: audio.Queue = .{ .io = t.io, .started_ns = audio.now(t.io), .end_frame = 13, .meter = true };
    q.block(0).* = .{ .first = 0, .valid_from = 0, .seek = 0, .blend_frames = 0, .samples = @splat(.{ 0.5, -0.25 }) };
    q.tail.publish();
    mixer.ports[0].store(&q, .seq_cst);
    var storage: [16386]audio.Frame = undefined;
    const guard: audio.Frame = .{ 1, 2 };
    var list = BufferList{ .count = 1, .buffer = .{ .channels = 2, .bytes = 0, .data = &storage } };
    var flags: u32 = 0;
    for ([_]u32{ 9, 8193, 16385, 1 }, 0..) |frames, index| {
        if (index == 2) mixer.ports[0].store(null, .seq_cst);
        @memset(&storage, guard);
        list.buffer.bytes = @sizeOf(@TypeOf(storage));
        try t.expectEqual(0, render(&mixer, &flags, &list, 0, frames, &list));
        try t.expectEqual(frames * @sizeOf(audio.Frame), list.buffer.bytes);
        const sounding: usize = switch (index) {
            0 => 9,
            1 => 4,
            else => 0,
        };
        for (storage[0..sounding]) |pair| try t.expectEqual(audio.Frame{ 0.5, -0.25 }, pair);
        for (storage[sounding..frames]) |pair| try t.expectEqual(audio.Frame{ 0, 0 }, pair);
        try t.expectEqual(guard, storage[frames]);
    }
    try t.expectEqual(4, mixer.callbacks.load(.acquire));
    try t.expectEqual(2, q.report.callbacks);
    try t.expectEqual(13, q.report.output_frames);
    try t.expectEqual(0, q.report.underruns);
    try t.expectEqual(0, mixer.callback_error.load(.acquire));
    // The last callback advertised just one frame. Reject a request for two
    // without touching its guard or registering an extra physical callback.
    try t.expectEqual(-50, render(&mixer, &flags, &list, 0, 2, &list));
    try t.expectEqual(guard, storage[1]);
    try t.expectEqual(4, mixer.callbacks.load(.acquire));
}
