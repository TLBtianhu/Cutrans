// Integration fixture for one fixed 40 s vowel. The independently maintained
// pitch sources are staged next to this file only while packaging the test.
const std = @import("std");
const ct = @import("cutrans");
const pitch = @import("pitch/root.zig");
const melody = pitch.melody;
const repair = pitch.repair;
const V = ct.Value;
const fs = 48000;
const origin = 576001;
const total = 40 * fs;
const header = 32;
const kind = "test.pitch32.playback";

// The SDK builds without a Zig libc import. Use the platform allocator behind
// a normal Zig allocator, with no shared arena or host-owned pointers.
extern fn posix_memalign(ptr: *?[*]u8, alignment: usize, len: usize) c_int;
extern fn free(ptr: [*]u8) void;

fn allocAligned(_: *anyopaque, size: usize, alignment: std.mem.Alignment, _: usize) ?[*]u8 {
    var out: ?[*]u8 = null;
    if (posix_memalign(&out, @max(@sizeOf(usize), alignment.toByteUnits()), size) != 0) return null;
    return out;
}
fn releaseAligned(_: *anyopaque, data: []u8, _: std.mem.Alignment, _: usize) void {
    free(data.ptr);
}
const alloc = std.mem.Allocator{ .ptr = undefined, .vtable = &.{
    .alloc = allocAligned,
    .resize = std.mem.Allocator.noResize,
    .remap = std.mem.Allocator.noRemap,
    .free = releaseAligned,
} };

fn bytes(c: ct.Call, value: V) ![]const u8 {
    var n: usize = 0;
    const p: [*]const u8 = @ptrCast(c.raw.data.?(value, &n) orelse return error.MissingBytes);
    return p[0..n];
}

fn readMono(c: ct.Call, source: u64, start: i64, frames: usize) ![]f32 {
    if (frames == 0) return &.{};
    const request = c.object() orelse return error.NoRequest;
    if (!c.putNumber(request, "t", @as(f64, @floatFromInt(start)) / fs) or
        !c.putNumber(request, "rate", fs) or !c.putNumber(request, "frames", @floatFromInt(frames)))
        return error.NoRequest;
    const audio = c.raw.read.?(c.raw, source, request) orelse return error.MissingSource;
    if (c.number(audio, "channels") != 1 or c.number(audio, "latency") != 0) return error.ExpectedZeroLatencyMono;
    const raw = try bytes(c, c.get(audio, "pcm"));
    if (raw.len != 4 * frames) return error.WrongFrameCount;
    const mono = try alloc.alloc(f32, frames);
    @memcpy(std.mem.sliceAsBytes(mono), raw);
    return mono;
}

fn analyze(c: ct.Call, values: V) !V {
    const pcm = try readMono(c, @intFromFloat(c.number(values, "source")), origin, total);
    defer alloc.free(pcm);
    if (c.raw.progress.?(c.raw, 0.1, "检测连续元音") == 0) return error.Cancelled;
    var a = try repair.analyze(alloc, pcm, fs, .{});
    defer a.deinit();
    if (c.raw.progress.?(c.raw, 0.85, "核对连音并保存音高帧") == 0) return error.Cancelled;
    const detected = try melody.detect(alloc, &a, .{});
    defer alloc.free(detected);
    if (detected.len != 1 or detected[0].source[1] - detected[0].source[0] < total - fs / 10)
        return error.ExpectedOneLongVowel;
    const notes = try melody.split(alloc, &a, detected, 0, a.frames.len / 2);
    defer alloc.free(notes);
    const packed_frames = try repair.pack.encode(alloc, a.frames);
    defer alloc.free(packed_frames);
    const stored = c.buffer(header + packed_frames.len) orelse return error.NoBuffer;
    // Fixed-size little-endian metadata, followed by the kernel's packed pitch frames.
    const fields = [_]u32{ fs, origin, total, notes[0].first, notes[1].first, notes[1].last, @bitCast(notes[0].center), @bitCast(notes[1].center) };
    for (fields, 0..) |v, i| std.mem.writeInt(u32, stored.bytes[4 * i ..][0..4], v, .little);
    @memcpy(stored.bytes[header..], packed_frames);
    const id = c.raw.store.?(c.raw, "连续元音 · 音高帧", stored.value);
    if (id == 0) return error.StoreFailed;
    const next = c.clone(values) orelse return error.NoValues;
    if (!c.putNumber(next, "analysis", @floatFromInt(id))) return error.NoValues;
    return next;
}

export fn ct_action(raw: *ct.CT, name: ct.String, values: V, _: V) V {
    const c = ct.Call{ .raw = raw };
    if (!ct.equal(name, "analyze")) return c.fail("调音试验不支持该动作");
    return analyze(c, values) catch |e| c.fail(@errorName(e));
}

const Key = struct {
    source: u64,
    asset: u64,
    rate: usize,
    engine: melody.Engine,
    shifts: [2]f32,
    boundary: i64,
};

const Playback = struct {
    tables: pitch.Tables,
    frames: []repair.Frame,
    play: melody.Playback,
    key: Key,

    fn release(handle: ?*anyopaque) callconv(.c) void {
        const self: *Playback = @ptrCast(@alignCast(handle.?));
        self.play.deinit();
        alloc.free(self.frames);
        alloc.destroy(self);
    }

    fn get(c: ct.Call, key: Key) !*Playback {
        if (c.get(c.raw.state, "stream")) |value| {
            const ptr = c.raw.handle.?(c.raw, value, kind) orelse return error.NoHandle;
            const self: *Playback = @ptrCast(@alignCast(ptr));
            if (std.meta.eql(self.key, key)) return self;
        }
        const input = c.raw.asset.?(c.raw, key.asset) orelse return error.MissingAnalysis;
        const stored = try bytes(c, input);
        if (stored.len < header) return error.BadAnalysis;
        var fields: [8]u32 = undefined;
        for (&fields, 0..) |*v, i| v.* = std.mem.readInt(u32, stored[4 * i ..][0..4], .little);
        if (fields[0] != fs or fields[1] != origin or fields[2] != total) return error.WrongInterval;
        const self = try alloc.create(Playback);
        errdefer alloc.destroy(self);
        self.key = key;
        self.frames = try repair.pack.decode(alloc, stored[header..]);
        errdefer alloc.free(self.frames);
        const clip = try melody.Clip.init(self.frames, fields[2], fields[0]);
        var notes: [2]melody.Note = undefined;
        for (&notes, 0..) |*n, i| {
            const first = fields[3 + i];
            const last = fields[4 + i];
            if (first >= last or last > clip.frames.len) return error.InvalidNote;
            const span = [2]u32{ @intCast(first * clip.hop), @intCast(@min(total, last * clip.hop)) };
            n.* = .{ .first = first, .last = last, .center = @bitCast(fields[6 + i]), .source = span, .target = span, .joined = i != 0, .edit = .{ .shift = key.shifts[i] } };
        }
        if (melody.moveTime(&notes, total, &.{ true, false }, .stop, key.boundary) != key.boundary)
            return error.BadBoundary;
        self.tables = .init();
        self.play = try melody.Playback.init(alloc, &self.tables, clip, &notes, .{ .engine = key.engine }, .{ .rate = key.rate, .origin = fields[1] });
        errdefer self.play.deinit();
        const cost = @sizeOf(Playback) + self.frames.len * @sizeOf(repair.Frame) +
            total * @as(usize, if (key.engine == .model) 20 else 8);
        const resource = c.raw.resource.?(c.raw, kind, self, cost, release, null) orelse return error.NoResource;
        c.put(c.raw.state, "stream", resource);
        return self;
    }
};

fn render(c: ct.Call, values: V) !V {
    const rate = c.number(c.raw.request, "rate");
    const start = @round(c.number(c.raw.request, "t") * rate);
    const frames = c.number(c.raw.request, "frames");
    if (!(start >= -0x1p51 and start + frames <= 0x1p51 and rate >= 8000 and rate <= 384000 and
        frames >= 1 and frames <= 2147483647)) return error.BadOutputWindow;
    const first: i64 = @intFromFloat(start);
    const count: usize = @intFromFloat(frames);
    const rows = c.get(values, "notes");
    var shifts: [2]f32 = undefined;
    for (&shifts, 0..) |*v, i| v.* = @floatCast(c.number(c.raw.at.?(rows, i), "shift"));
    if (c.number(values, "analysis") == 0) return c.raw.read.?(c.raw, @intFromFloat(c.number(values, "source")), null);
    const key = Key{
        .source = @intFromFloat(c.number(values, "source")),
        .asset = @intFromFloat(c.number(values, "analysis")),
        .rate = @intFromFloat(rate),
        .engine = if (c.matches(values, "engine", "model")) .model else .waveform,
        .shifts = shifts,
        .boundary = @intFromFloat(c.number(values, "boundary")),
    };
    const stream = try Playback.get(c, key);
    const lo, const hi = try stream.play.need(first, count);
    const mono = try readMono(c, key.source, lo, @intCast(hi - lo));
    defer alloc.free(mono);
    const out = try alloc.alloc(f32, count);
    defer alloc.free(out);
    try stream.play.read(first, lo, mono, out);
    const dst = c.buffer(count * 4) orelse return error.NoBuffer;
    @memcpy(dst.bytes, std.mem.sliceAsBytes(out));
    const audio = c.object() orelse return error.NoAudio;
    if (!c.putNumber(audio, "channels", 1) or !c.putNumber(audio, "latency", 0)) return error.NoAudio;
    c.put(audio, "pcm", dst.value);
    return audio;
}

export fn ct_render(raw: *ct.CT, values: V) V {
    const c = ct.Call{ .raw = raw };
    return render(c, values) catch |e| c.fail(@errorName(e));
}
