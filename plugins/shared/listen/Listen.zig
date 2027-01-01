//! Shared calls for ct.listen and the audio analysis actions.
const std = @import("std");
const ct = @import("cutrans");
const heap = std.heap.c_allocator;

/// One hundredth of a second of the overview.
pub const Cell = extern struct { low: f32 = 0, high: f32 = 0, rms: f32 = 0, midi: f32 = 0, sure: f32 = 0 };
pub const Options = extern struct {
    low_hz: f32,
    high_hz: f32,
    gate_db: f32,
    slow_bpm: f32,
    fast_bpm: f32,
    /// Shortest note in milliseconds, and how sure a pitch must be.
    shortest: f32,
    sure: f32,
};

pub const Study = *const fn (*ct.CT, [*]const f32, usize, *const Options) callconv(.c) ct.Value;
pub const Pitch = *const fn ([*]const f32, usize, f32, f32, f32, u32, [*]f32, [*]f32, usize) callconv(.c) usize;

pub fn study(c: ct.Call) ?Study {
    return @ptrCast(@alignCast(c.symbol("ct.listen", "ct_listen_study") orelse return null));
}
pub fn pitch(c: ct.Call) ?Pitch {
    return @ptrCast(@alignCast(c.symbol("ct.listen", "ct_listen_pitch") orelse return null));
}

pub const rate = 48000;
pub fn block(c: ct.Call, source: u64, first: i64, count: usize) ?ct.audio.PCM {
    const w = ct.audio.Window{ .first = first, .frames = @intCast(count), .rate = rate };
    const audio = c.read(source, w.request(c) orelse return null) orelse return null;
    return ct.audio.read(c, audio, w);
}
pub const Samples = struct {
    list: std.ArrayList(f32) = .empty,
    pub fn deinit(self: *Samples) void {
        self.list.deinit(heap);
    }
};

/// Mono averages every channel. Stereo takes the first two and duplicates
/// mono sources. Only an open interval trims the last minute of silence.
pub fn read(c: ct.Call, source: u64, start: f64, end: f64, comptime mode: enum { mono, stereo }, out: *Samples) ?ct.String {
    const stereo = mode == .stereo;
    const channels = if (stereo) 2 else 1;
    const most = if (stereo) rate * 1800 else rate * 3600;
    const open = end <= start;
    const want: usize = if (open) most else @intFromFloat(@round((end - start) * rate));
    if (source == 0) return if (stereo) "请先选择要分析的声音" else "请先选择音频来源";
    if (want > most or (!stereo and want < rate / 10)) return if (stereo) "一次最多分析半小时" else "一次最多处理一小时，至少 0.1 秒";
    const first: i64 = @intFromFloat(@round(start * rate));
    var quiet: usize = 0;
    var heard: usize = 0;
    var have: usize = 0;
    while (have < want) {
        const n: usize = @min(want - have, rate * 10);
        const pcm = block(c, source, first + @as(i64, @intCast(have)), n) orelse return if (stereo) "无法读取声音" else "无法读取音频来源";
        const data = out.list.addManyAsSlice(heap, n * channels) catch return "内存不足，请缩短范围";
        for (0..n) |i| {
            const frame = pcm.samples.?[i * pcm.channels ..][0..pcm.channels];
            if (stereo) {
                data[i * 2] = frame[0];
                data[i * 2 + 1] = frame[@intFromBool(frame.len > 1)];
            } else {
                var sum: f32 = 0;
                for (frame) |value| sum += value;
                data[i] = sum / @as(f32, @floatFromInt(frame.len));
            }
            for (data[i * channels ..][0..channels]) |value| if (@abs(value) > 1e-5) {
                heard = have + i + 1;
                break;
            };
        }
        quiet = if (heard > have) 0 else quiet + 1;
        have += n;
        if (open and quiet >= 6) break;
        const progress: f64 = if (stereo) @min(0.45, @as(f64, @floatFromInt(have)) / @as(f64, @floatFromInt(want))) else 0.01;
        if (!c.progress(progress, "正在读取声音")) return "已取消";
    }
    if (open) out.list.shrinkRetainingCapacity(heard * channels);
    if (out.list.items.len / channels < (if (stereo) rate / 2 else rate / 10)) return if (stereo) "这段时间没有声音，或者不到半秒" else "这段时间没有声音";
    return null;
}

/// A 10 ms RMS cell spans all source channels, using content time.
pub fn levels(c: ct.Call, audio: u64, begin: f64, env: []f32) bool {
    const step = rate / 100;
    const first = @round(begin * rate);
    if (!(@abs(first) <= 0x1p51)) return false;
    var pos: usize = 0;
    while (pos < env.len) {
        const n: usize = @min(env.len - pos, 100);
        const pcm = block(c, audio, @as(i64, @intFromFloat(first)) + @as(i64, @intCast(pos * step)), n * step) orelse return false;
        const samples = step * @as(usize, pcm.channels);
        for (env[pos..][0..n], 0..) |*cell, i| {
            var square: f64 = 0;
            for (pcm.samples.?[i * samples ..][0..samples]) |x| square += @as(f64, x) * x;
            cell.* = @floatCast(@sqrt(square / @as(f64, @floatFromInt(samples))));
        }
        pos += n;
    }
    return true;
}
