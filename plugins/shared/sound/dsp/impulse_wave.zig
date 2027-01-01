//! Portable, metadata-free impulse responses. Loading an IR never asks
//! CoreAudio, a codec or a file system to operate on the audio thread.
const std = @import("std");
const mem = std.mem;
const d = @import("core.zig");
const P = d.Pair;
const A = mem.Allocator;
const S = []const u8;
pub const max_seconds = 4;
pub const maximum = 44 + 384000 * max_seconds * 2 * 4;
pub const import_limit = 32 * 1024 * 1024;
pub const Meta = struct {
    rate: u32,
    channels: u16,
    frames: u32,
    fn length(m: Meta) usize {
        return @as(usize, m.frames) * m.channels * 4 + 44;
    }
};
const Encoding = enum { pcm8, pcm16, pcm24, pcm32, float32, float64 };
fn int(comptime T: type, bytes: S, pos: usize) T {
    return mem.readInt(T, bytes[pos..][0..@sizeOf(T)], .little);
}
fn u16le(bytes: S, pos: usize) u16 {
    return int(u16, bytes, pos);
}
fn u32le(bytes: S, pos: usize) u32 {
    return int(u32, bytes, pos);
}
fn put(out: []u8, i: usize, comptime T: type, v: T) void {
    mem.writeInt(T, out[i..][0..@sizeOf(T)], v, .little);
}
pub const Source = struct {
    meta: Meta,
    pcm: S,
    sample_width: usize,
    enc: Encoding,
    fn sample(w: Source, i: usize) !f64 {
        const pos = i * w.sample_width;
        const x: f64 = switch (w.enc) {
            .pcm8 => (d.fp(w.pcm[pos]) - 128.0) / 128.0,
            .pcm16 => d.fp(int(i16, w.pcm, pos)) / 32768.0,
            .pcm24 => d.fp(mem.readInt(i24, w.pcm[pos..][0..3], .little)) / 8388608.0,
            .pcm32 => d.fp(int(i32, w.pcm, pos)) / 2147483648.0,
            .float32 => @as(f32, @bitCast(u32le(w.pcm, pos))),
            .float64 => @bitCast(int(u64, w.pcm, pos)),
        };
        if (!std.math.isFinite(x) or @abs(x) > 64) return error.BadImpulseSample;
        return x;
    }
    pub fn read(w: Source, i: usize) !P {
        const j = i * w.meta.channels;
        const a = try w.sample(j);
        return .{ a, if (w.meta.channels == 1) a else try w.sample(j + 1) };
    }
};
pub fn parse(bytes: S) !Source {
    if (bytes.len < 44 or bytes.len > import_limit or !mem.eql(u8, bytes[0..4], "RIFF") or !mem.eql(u8, bytes[8..12], "WAVE")) return error.ExpectedImpulseWAV;
    const size = @as(usize, u32le(bytes, 4)) + 8;
    if (size < 44 or size > bytes.len) return error.TruncatedImpulse;
    var format: ?S = null;
    var data: ?S = null;
    var off: usize = 12;
    while (off < size) {
        if (size - off < 8) return error.TruncatedImpulse;
        const label = bytes[off..][0..4];
        const length = @as(usize, u32le(bytes, off + 4));
        off += 8;
        if (size - off < length) return error.TruncatedImpulse;
        const chunk = bytes[off..][0..length];
        if (mem.eql(u8, label, "fmt ")) {
            if (format != null or length < 16) return error.BadImpulseFormat;
            format = chunk;
        } else if (mem.eql(u8, label, "data")) {
            if (data != null or length == 0) return error.BadImpulseData;
            data = chunk;
        }
        off += length + length % 2;
    }
    const hdr = format orelse return error.BadImpulseFormat;
    const raw = data orelse return error.BadImpulseData;
    var tag = u16le(hdr, 0);
    const channels = u16le(hdr, 2);
    const rate = u32le(hdr, 4);
    const stride = u16le(hdr, 12);
    const bits = u16le(hdr, 14);
    if (tag == 0xfffe) {
        if (hdr.len < 40 or u16le(hdr, 16) < 22 or u16le(hdr, 18) > bits or !mem.eql(u8, hdr[26..40], "\x00\x00\x00\x00\x10\x00\x80\x00\x00\xaa\x00\x38\x9b\x71")) return error.BadImpulseFormat;
        tag = u16le(hdr, 24);
    }
    if (channels < 1 or channels > 2) return error.ImpulseChannels;
    if (rate < 8000 or rate > 384000) return error.ImpulseSampleRate;
    const fmt: Encoding = switch (tag) {
        1 => switch (bits) {
            8 => .pcm8,
            16 => .pcm16,
            24 => .pcm24,
            32 => .pcm32,
            else => return error.BadImpulseFormat,
        },
        3 => switch (bits) {
            32 => .float32,
            64 => .float64,
            else => return error.BadImpulseFormat,
        },
        else => return error.BadImpulseFormat,
    };
    if (stride != channels * (bits / 8) or u32le(hdr, 8) != rate * stride or raw.len % stride != 0) return error.BadImpulseData;
    const frames = raw.len / stride;
    if (frames > max_seconds * rate) return error.ImpulseTooLong;
    return .{ .meta = .{ .rate = rate, .channels = channels, .frames = @intCast(frames) }, .enc = fmt, .pcm = raw, .sample_width = bits / 8 };
}
fn header(out: []u8, m: Meta) void {
    @memcpy(out[0..4], "RIFF");
    put(out, 4, u32, @intCast(m.length() - 8));
    @memcpy(out[8..16], "WAVEfmt ");
    put(out, 16, u32, 16);
    put(out, 20, u16, 3);
    put(out, 22, u16, m.channels);
    put(out, 24, u32, m.rate);
    put(out, 28, u32, m.rate * m.channels * 4);
    put(out, 32, u16, m.channels * 4);
    put(out, 34, u16, 32);
    @memcpy(out[36..40], "data");
    put(out, 40, u32, @intCast(m.length() - 44));
}
pub fn canonical(a: A, bytes: S) ![]u8 {
    const w = try parse(bytes);
    const out = try a.alloc(u8, w.meta.length());
    errdefer a.free(out);
    header(out, w.meta);
    var peak: f64 = 0;
    for (0..w.meta.frames * w.meta.channels) |i| {
        const val = try w.sample(i);
        put(out, 44 + i * 4, u32, @bitCast(@as(f32, @floatCast(val))));
        peak = @max(peak, @abs(val));
    }
    if (peak < 1e-10) return error.SilentImpulse;
    return out;
}
pub fn checkCanonical(bytes: S) !Source {
    const w = try parse(bytes);
    var h: [44]u8 = undefined;
    header(&h, w.meta);
    if (!mem.eql(u8, &h, bytes[0..44]) or w.meta.length() != bytes.len) return error.BadImpulseFormat;
    return w;
}
/// Band-limited resampling. An impulse is a filter coefficient sequence.
/// Account for the change in tap density to preserve passband gain.
pub fn load(a: A, w: Source, sr: f64) ![]P {
    const source = try a.alloc(P, w.meta.frames);
    var keep = false;
    defer if (!keep) a.free(source);
    for (source, 0..) |*sample, i| sample.* = try w.read(i);
    const ratio = d.fp(w.meta.rate) / sr;
    if (ratio == 1) {
        keep = true;
        return source;
    }
    const len = @max(1, d.index(@round(d.fp(source.len) / ratio)));
    const result = try a.alloc(P, len);
    errdefer a.free(result);
    // A 1024-phase windowed-sinc table avoids per-sample transcendental work.
    const factor = @max(1.0, ratio);
    const half = d.index(@ceil(16 * factor));
    const taps = half * 2;
    const phases: usize = 1024;
    const lut = try a.alloc(f64, taps * (phases + 1));
    defer a.free(lut);
    for (0..phases + 1) |p| {
        const table = lut[p * taps ..][0..taps];
        var sum: f64 = 0;
        for (table, 0..) |*value, i| {
            const offset = d.fp(i + 1) - d.fp(half) - d.fp(p) / d.fp(phases);
            const z = offset * d.pi / factor;
            const win = offset * d.pi / d.fp(half);
            const weight = 0.42 + 0.5 * @cos(win) + 0.08 * @cos(2 * win);
            value.* = weight * if (@abs(z) < 1e-12) @as(f64, 1) else @sin(z) / z;
            sum += value.*;
        }
        for (table) |*value| value.* *= ratio / sum;
    }
    for (result, 0..) |*y, i| {
        const x = d.fp(i) * ratio;
        const k = d.index(x);
        const p = d.index(@round((x - d.fp(k)) * d.fp(phases)));
        const low = k + 1 -| half;
        const high = @min(source.len, k + half + 1);
        var s = d.zero;
        for (low..high) |j| s += source[j] * d.both(lut[p * taps + (j + half - 1 - k)]);
        y.* = s;
    }
    return result;
}
test "wave parser separates payload, enforces length and validates float data" {
    const a = std.testing.allocator;
    var file: [52]u8 = @splat(0);
    header(&file, .{ .frames = 2, .channels = 1, .rate = 44100 });
    try std.testing.expectError(error.SilentImpulse, canonical(a, &file));
    put(&file, 44, u32, @bitCast(@as(f32, -0.5)));
    const normalized = try canonical(a, &file);
    defer a.free(normalized);
    try std.testing.expectEqualSlices(u8, &file, normalized);
    const src = try checkCanonical(normalized);
    try std.testing.expectEqual(d.both(-0.5), try src.read(0));
    const output = try load(a, src, 48000);
    defer a.free(output);
    try std.testing.expect(output.len == 2);
    put(&file, 48, u32, @bitCast(std.math.nan(f32)));
    try std.testing.expectError(error.BadImpulseSample, canonical(a, &file));
    try std.testing.expectError(error.TruncatedImpulse, parse(file[0..51]));
    put(&file, 32, u16, 0);
    try std.testing.expectError(error.BadImpulseData, parse(&file));
}

pub fn stereo(a: A, pcm: []const P, sr: f64) ![]u8 {
    const m = Meta{ .channels = 2, .rate = @intFromFloat(sr), .frames = @intCast(pcm.len) };
    const out = try a.alloc(u8, m.length());
    header(out, m);
    for (pcm, 0..) |p, i| {
        inline for (0..2) |ch| put(out, 44 + i * 8 + 4 * ch, u32, @bitCast(@as(f32, @floatCast(p[ch]))));
    }
    return out;
}
