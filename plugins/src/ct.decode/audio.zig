const std = @import("std");
const ct = @import("cutrans");
const pcm = ct.audio;
const io = @import("backend.zig");
const Wave = @import("wave.zig");

const Window = struct {
    call: ct.Call,
    request: pcm.Window,
    channels: u32,
    out: []f32,
    origin: f64,
    offset: f64,
    begin: f64,
    end: f64,
    compressed: bool,
    previous_end: f64 = 0,
    previous_rate: f64 = 0,
    previous: [64]f32 = undefined,

    // Position every sample on the same absolute source clock, even after
    // a seek or a split request. Adjacent packets can each contribute one
    // side of an interpolated sample.
    fn add(ctx: *anyopaque, data: [*]align(1) const f32, frames: u32, hz: f64, start: f64, from_origin: f64) callconv(.c) bool {
        const w: *Window = @ptrCast(@alignCast(ctx));
        if (frames == 0) return true;
        if (!w.mix(data, frames, hz, start, from_origin)) return false;
        if (!w.compressed) {
            w.previous_end = @round(from_origin * hz) + @as(f64, @floatFromInt(frames));
            w.previous_rate = hz;
            const last = @as(usize, frames - 1) * w.channels;
            @memcpy(w.previous[0..w.channels], data[last..][0..w.channels]);
        }
        return true;
    }

    fn sample(data: anytype, i: usize) f32 {
        if (@TypeOf(data[i]) == f32) return data[i];
        return @as(f32, @floatFromInt(std.mem.littleToNative(i16, data[i]))) * (1.0 / 32768.0);
    }

    // The full PCM file is one packet. Read only the two neighbours of
    // each requested sample, with exactly the same clock and rounding as
    // a packet supplied by the platform decoder.
    fn mix(w: *const Window, data: anytype, frames: u32, hz: f64, start: f64, from_origin: f64) bool {
        const rate: f64 = @floatFromInt(w.request.rate);
        const count: f64 = @floatFromInt(w.request.frames);
        const t = @as(f64, @floatFromInt(w.request.first)) / rate + w.offset;
        const packet = @round(from_origin * hz);
        if (!(hz > 0) or !std.math.isFinite(packet) or !std.math.isFinite(t) or !std.math.isFinite(start)) return false;
        const adjacent = @TypeOf(data[0]) == f32 and packet == w.previous_end and hz == w.previous_rate;
        const n: f64 = @floatFromInt(frames);
        const first: u32 = @intFromFloat(std.math.clamp(@floor((start - t - 1 / hz) * rate), 0, count));
        const limit: u32 = @intFromFloat(std.math.clamp(@ceil((start - t + n / hz) * rate) + 1, 0, count));
        var i = first;
        while (i < limit) : (i += 1) {
            if (@TypeOf(data[0]) == i16 and i % 4096 == 0 and w.call.cancelled()) return false;
            const time = @as(f64, @floatFromInt(w.request.first + i)) / rate;
            const when = time + w.offset;
            if (when < w.begin or when >= w.end) continue;
            var frame = (when - w.origin) * hz;
            const eps = 8 * std.math.floatEps(f64) * @mulAdd(f64, @abs(time) + @abs(w.offset) + @abs(w.origin), hz, 1);
            if (@abs(frame - @round(frame)) <= eps) frame = @round(frame);
            const x = frame - packet;
            if (x <= -1 or x >= n) continue;
            const fraction: f32 = @floatCast(x - @floor(x));
            const next: usize = @intFromFloat(@floor(x) + 1);
            for (0..w.channels) |ch| {
                const target = &w.out[i * w.channels + ch];
                const join = next == 0 and adjacent;
                if (join) {
                    // A PCM packet boundary depends on the seek. Replace
                    // the partial sample using the same single rounding as
                    // two neighbours in one packet.
                    target.* = 0;
                }
                const left = if (next != 0) sample(data, (next - 1) * w.channels + ch) else if (join) w.previous[ch] else 0;
                const right = if (next < frames) sample(data, next * w.channels + ch) else 0;
                // Keep one rounding of the left contribution and sum, including
                // when both neighbours carry non-zero compressed samples.
                target.* += @mulAdd(f32, left, 1 - fraction, right * fraction);
            }
        }
        return true;
    }
};

pub fn sound(c: ct.Call, source: anytype, offset: f64) ct.Value {
    const request = pcm.window(c, c.request()) orelse return c.fail("音频采样窗口无效");
    const present = source != null and source.?.info.channels != 0;
    const channels = if (present) source.?.info.channels else 2;
    const bytes = pcm.size(request.frames, channels);
    if (bytes == 0 or channels > 64 or request.frames > std.math.maxInt(i32) / channels)
        return c.fail("不支持的声道数或采样窗口");
    const out = c.buffer(bytes) orelse return c.fail("无法分配音频");
    if (@intFromPtr(out.bytes.ptr) % @alignOf(f32) != 0) return c.fail("音频缓冲区未对齐");
    const samples: []f32 = std.mem.bytesAsSlice(f32, @as([]align(4) u8, @alignCast(out.bytes)));
    if (present) {
        const src = source.?;
        const rate: f64 = @floatFromInt(request.rate);
        const t = @as(f64, @floatFromInt(request.first)) / rate + offset;
        const stop = @as(f64, @floatFromInt(request.first + request.frames)) / rate + offset;
        const compressed = src.info.compressed;
        const begin = @max(0, src.info.audio_start);
        const end = src.info.audio_end;
        // Use fixed compressed ranges and deterministic preroll. Starting
        // at arbitrary packet boundaries would change decoder history.
        var start = if (compressed) @floor(@max(t, begin) * 4) * 0.25 else t;
        while (t < end and stop > begin and start < @min(stop, end)) {
            if (c.cancelled()) return null;
            const next = if (compressed) start + 0.25 else stop;
            if (!(next > start)) return c.fail("音轨时间范围无效");
            var window = Window{
                .call = c,
                .request = request,
                .channels = channels,
                .out = samples,
                .origin = src.info.audio_start,
                .offset = offset,
                .begin = if (compressed) @max(start, begin) else begin,
                .end = if (compressed) @min(next, end) else end,
                .compressed = compressed,
            };
            if (src.wave) |wave| {
                const data: [*]align(1) const i16 = @ptrCast(src.info.bytes.? + Wave.header);
                if (!window.mix(data, wave.frames, @floatFromInt(wave.rate), 0, 0)) {
                    if (c.cancelled()) return null;
                    return c.fail("无法读取 WAV 采样");
                }
                break;
            }
            const preroll: f64 = if (compressed) 0.1 else 0.01;
            var issue: io.Issue = .{};
            if (!io.dec_audio(src.media, @max(begin, start - preroll), @min(end, next + 0.01), &window, Window.add, &issue))
                return c.fail(issue.reason("无法解码音轨"));
            start = next;
        }
    }
    if (!pcm.finite(samples)) return c.fail("音频采样包含非有限值");
    return pcm.value(c, out.value, channels, 0) orelse c.fail("无法创建音频对象");
}
