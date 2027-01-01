//! Audio windows use sample frames. PCM always denotes interleaved, latency-
//! compensated f32 samples, borrowed for this call. See Audio.md.
const std = @import("std");
const ct = @import("../Cutrans.zig");
const chains = @import("processor.zig");
const tracks = @import("tracks.zig");

pub const Block = chains.Block;
pub const Processor = chains.Processor;
pub const Slot = chains.Slot;
pub const side_none = chains.side_none;
pub const side_optional = chains.side_optional;
pub const side_required = chains.side_required;
pub const publish = chains.publish;
pub const handle = chains.handle;
pub const processorRead = chains.processorRead;
pub const plan = chains.plan;
pub const process = chains.process;
pub const chainAudio = chains.chainAudio;
pub const recall = @import("recall.zig").recall;
pub const takeAudio = @import("recall.zig").takeAudio;
pub const tracksSelect = tracks.tracksSelect;
pub const trackKeysValid = tracks.trackKeysValid;
pub const trackRequested = tracks.trackRequested;
pub const trackValue = tracks.trackValue;
pub const multitrackValue = tracks.multitrackValue;
pub const multitrackRead = tracks.multitrackRead;
pub const multitrackValid = tracks.multitrackValid;
pub const multitrackMix = tracks.multitrackMix;
pub const mixAdd = tracks.mixAdd;
pub const mixAligned = tracks.mixAligned;

const max_count = std.math.maxInt(i32);
const max_position: i64 = 1 << 51;

pub const Window = extern struct {
    first: i64 = 0,
    frames: u32 = 0,
    rate: u32 = 0,

    pub fn valid(w: Window) bool {
        return w.frames != 0 and w.frames <= max_count and w.rate != 0 and w.rate <= max_count and
            w.first >= -max_position and w.first <= max_position - w.frames;
    }

    pub fn expand(w: Window, history: u32, ahead: u32) ?Window {
        if (!w.valid() or @as(u64, history) + w.frames + ahead > max_count) return null;
        const next = Window{ .first = w.first - history, .frames = w.frames + history + ahead, .rate = w.rate };
        return if (next.valid()) next else null;
    }

    /// Extra format fields must be chosen explicitly by the caller.
    pub fn request(w: Window, c: ct.Call) ct.Value {
        if (!w.valid()) return null;
        const q = c.object() orelse return null;
        if (!c.putNumber(q, "t", @as(f64, @floatFromInt(w.first)) / @as(f64, @floatFromInt(w.rate))) or
            !c.putNumber(q, "frames", @floatFromInt(w.frames)) or
            !c.putNumber(q, "rate", @floatFromInt(w.rate))) return null;
        return q;
    }
};

pub const PCM = extern struct {
    samples: ?[*]const f32 = null,
    window: Window = .{},
    channels: u32 = 0,
    latency: u32 = 0,

    pub fn matches(p: PCM, w: Window) bool {
        if (!w.valid() or !std.meta.eql(p.window, w)) return false;
        const count = size(w.frames, p.channels) / @sizeOf(f32);
        const ptr = p.samples orelse return false;
        return count > 0 and finite(ptr[0..count]);
    }
};

pub fn uint(n: f64, limit: u32) bool {
    return n >= 0 and n <= @as(f64, @floatFromInt(limit)) and @trunc(n) == n;
}

pub fn window(c: ct.Call, q: ct.Value) ?Window {
    const t = c.get(q, "t");
    const rate = c.get(q, "rate");
    const frames = c.get(q, "frames");
    if (c.kind(t) != ct.abi.CT_NUMBER or c.kind(rate) != ct.abi.CT_NUMBER or c.kind(frames) != ct.abi.CT_NUMBER) return null;
    const r = c.scalar(rate);
    const n = c.scalar(frames);
    const start = @round(c.scalar(t) * r);
    if (!uint(r, max_count) or !uint(n, max_count) or !(@abs(start) <= 0x1p51)) return null;
    const w = Window{ .first = @intFromFloat(start), .rate = @intFromFloat(r), .frames = @intFromFloat(n) };
    return if (w.valid()) w else null;
}

/// Byte count, or zero on invalid dimensions or pointer arithmetic overflow.
pub fn size(frames: u32, channels: u32) usize {
    if (frames == 0 or channels == 0 or frames > max_count or channels > max_count) return 0;
    const samples = @as(usize, frames) * channels;
    return if (samples <= std.math.maxInt(isize) / @sizeOf(f32)) samples * @sizeOf(f32) else 0;
}

pub fn disjoint(x: *const anyopaque, x_bytes: usize, y: *const anyopaque, y_bytes: usize) bool {
    const a = @intFromPtr(x);
    const b = @intFromPtr(y);
    return if (a < b) b - a >= x_bytes else a - b >= y_bytes;
}

pub fn finite(samples: []const f32) bool {
    for (samples) |sample| if (!std.math.isFinite(sample)) return false;
    return true;
}

/// Validate a ct.audio value or multitrack row. Copy only unaligned input.
pub fn read(c: ct.Call, audio: ct.Value, w: Window) ?PCM {
    const ch = c.get(audio, "channels");
    const lag = c.get(audio, "latency");
    if (!w.valid() or c.kind(ch) != ct.abi.CT_NUMBER or c.kind(lag) != ct.abi.CT_NUMBER or
        !uint(c.scalar(ch), max_count) or !uint(c.scalar(lag), std.math.maxInt(u32))) return null;
    const channels: u32 = @intFromFloat(c.scalar(ch));
    const needed = size(w.frames, channels);
    var bytes = c.data(c.get(audio, "pcm")) orelse return null;
    if (needed == 0 or bytes.len != needed) return null;
    if (@intFromPtr(bytes.ptr) % @alignOf(f32) != 0) {
        const copy = c.buffer(needed) orelse return null;
        if (@intFromPtr(copy.bytes.ptr) % @alignOf(f32) != 0) return null;
        @memcpy(copy.bytes, bytes);
        bytes = copy.bytes;
    }
    const samples: [*]const f32 = @ptrCast(@alignCast(bytes.ptr));
    if (!finite(samples[0 .. needed / @sizeOf(f32)])) return null;
    return .{ .samples = samples, .window = w, .channels = channels, .latency = @intFromFloat(c.scalar(lag)) };
}

pub fn value(c: ct.Call, pcm: ct.Value, channels: u32, latency: u32) ct.Value {
    if (c.kind(pcm) != ct.abi.CT_BYTES or channels == 0 or channels > max_count) return null;
    const result = c.object() orelse return null;
    c.put(result, "pcm", pcm);
    if (!c.putNumber(result, "channels", @floatFromInt(channels)) or !c.putNumber(result, "latency", @floatFromInt(latency))) return null;
    return result;
}

// Linked functions from ct.curve. Unknown modes are linear.
pub const CurveEase = enum(c_uint) { linear, hold, in, out, smooth, smoother, _ };
pub const CurveKey = extern struct { t: f64, value: f64, ease: CurveEase = .linear };

extern fn ct_curve_sample(points: [*]const CurveKey, count: usize, seconds: f64, fallback: f64) f64;
extern fn ct_curve_value(raw: *ct.CT, points: ct.Value, field: ct.String, seconds: f64, fallback: f64) f64;

pub fn curveSample(points: []const CurveKey, seconds: f64, fallback: f64) f64 {
    return ct_curve_sample(points.ptr, points.len, seconds, fallback);
}

pub fn curveValue(c: ct.Call, points: ct.Value, field: ct.String, seconds: f64, fallback: f64) f64 {
    return ct_curve_value(c.raw, points, field, seconds, fallback);
}

test "negative frame starts, exact endpoints and overflow limits" {
    const w: Window = .{ .first = -3, .rate = 44100, .frames = 8 };
    try std.testing.expectEqual(Window{ .first = -11, .rate = 44100, .frames = 19 }, w.expand(8, 3).?);
    try std.testing.expect(w.expand(std.math.maxInt(u32), 0) == null);
    const left: Window = .{ .first = -max_position, .rate = 1, .frames = 1 };
    try std.testing.expect(left.valid() and left.expand(1, 0) == null);
    const right: Window = .{ .first = max_position - 1, .rate = 1, .frames = 1 };
    try std.testing.expect(right.valid() and right.expand(0, 1) == null);
    try std.testing.expectEqual(0, size(max_count, max_count));
    try std.testing.expectEqual(64, size(8, 2));
    try std.testing.expect(!uint(std.math.nan(f64), max_count) and !uint(1.5, max_count));
}
