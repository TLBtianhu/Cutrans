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
extern "c" fn AudioUnitGetProperty(Handle, u32, u32, u32, *anyopaque, *u32) i32;
extern "c" fn AudioUnitInitialize(Handle) i32;
extern "c" fn AudioUnitUninitialize(Handle) i32;
extern "c" fn AudioOutputUnitStart(Handle) i32;
extern "c" fn AudioOutputUnitStop(Handle) i32;

fn render(m: *output.Mixer, _: *u32, _: *const anyopaque, _: u32, n: u32, data: ?*BufferList) callconv(.c) i32 {
    const list = data orelse return m.reject(-50);
    if (list.count != 1 or list.buffer.channels != 2 or list.buffer.bytes / @sizeOf(audio.Frame) < n) return m.reject(-50);
    const samples = list.buffer.data orelse return m.reject(-50);
    if (n > m.scratch.len) return m.reject(-10874); // kAudioUnitErr_TooManyFramesToProcess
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
    errdefer _ = AudioUnitUninitialize(unit);
    // Global scope, MaximumFramesPerSlice = 14. Read the driver's limit,
    // without changing device latency or the amount of PCM rendered ahead.
    var frames: u32 = 0;
    var size: u32 = @sizeOf(u32);
    try s.checked(AudioUnitGetProperty(unit, 14, 0, 0, &frames, &size), error.AudioOutputFormat);
    try s.mixer.prepare(frames);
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
