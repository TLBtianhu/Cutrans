const std = @import("std");
const a = @import("cutrans").audio;
const Settings = @import("duck").Settings;
extern "c" fn calloc(usize, usize) ?*anyopaque;
extern "c" fn free(?*anyopaque) void;

export fn ct_duck_gain(peak: f64, threshold: f64, ratio: f64) f64 {
    if (!std.math.isFinite(peak) or peak < 0 or !std.math.isFinite(threshold) or threshold <= 0 or !std.math.isFinite(ratio) or ratio < 1)
        return std.math.nan(f64);
    if (peak <= threshold or ratio == 1) return 1;
    const excess = peak / threshold;
    const slope = 1 / ratio - 1;
    return if (std.math.isFinite(excess)) std.math.pow(f64, excess, slope) else @exp((@log(peak) - @log(threshold)) * slope);
}

fn duration(ms: f64, rate: u32) u32 {
    return @intFromFloat(@max(1, @round(ms * @as(f64, @floatFromInt(rate)) / 1000)));
}

export fn ct_duck_history(s: Settings, rate: u32, history: ?*u32) i32 {
    const result = history orelse return 0;
    if (rate == 0 or rate > std.math.maxInt(i32) or !(s.depth >= 0 and s.depth <= 1 and s.threshold >= 0 and s.threshold <= 0.99 and
        s.attack >= 0 and s.attack <= 100 and s.release >= 0 and s.release <= 1000)) return 0;
    // Both smoothing windows include the current frame.
    const frames = duration(s.release, rate) - 1 + duration(s.attack, rate) - 1;
    if (frames >= std.math.maxInt(i32)) return 0;
    result.* = frames;
    return 1;
}

export fn ct_duck_envelope(s: Settings, side: a.PCM, target: a.Window, gain: ?[*]align(1) f32) i32 {
    var history: u32 = undefined;
    if (ct_duck_history(s, target.rate, &history) == 0) return 0;
    const window = target.expand(history, 0) orelse return 0;
    if (!side.window.valid() or side.window.rate != target.rate or side.window.first > window.first or
        side.window.first + side.window.frames < window.first + window.frames) return 0;
    const bytes = a.size(side.window.frames, side.channels);
    const input = side.samples orelse return 0;
    const output = gain orelse return 0;
    if (bytes == 0 or @intFromPtr(output) % 4 != 0 or @intFromPtr(input) % 4 != 0 or !a.disjoint(input, bytes, output, a.size(target.frames, 1))) return 0;

    const attack = duration(s.attack, target.rate);
    const release = duration(s.release, target.rate);
    const ring: [*]u64 = @ptrCast(@alignCast(calloc(attack, @sizeOf(u64)) orelse return 0));
    defer free(ring);
    const offset: usize = @intCast(window.first - side.window.first);
    var samples = input + offset * side.channels;
    // Q32 keeps removing an old frame exact. The peak is scaled by release
    // so each decay step is independent of the starting point of this call.
    const unit: u64 = 1 << 32;
    var peak: u64 = 0;
    var sum: u64 = 0;
    for (0..window.frames) |i| {
        var level: f64 = 0;
        for (samples[0..side.channels]) |v| {
            if (!std.math.isFinite(v)) return 0;
            level = @max(level, @abs(v));
        }
        samples += side.channels;
        const amount = std.math.clamp((level - s.threshold) / (1 - s.threshold), 0, 1);
        const next: u64 = @intFromFloat(amount * unit + 0.5);
        peak = @max(peak -| unit, next * release);
        const pos = i % attack;
        sum -= ring[pos];
        ring[pos] = (peak + release / 2) / release;
        sum += ring[pos];
        if (i >= history)
            output[i - history] = @floatCast(1 - s.depth * (@as(f64, @floatFromInt(sum)) / @as(f64, @floatFromInt(unit * attack))));
    }
    return 1;
}

test "detector uses the same finite history across block boundaries" {
    const check = std.testing.expect;
    const s = Settings{ .depth = 0.75, .threshold = 0.25, .attack = 2, .release = 4 };
    var history: u32 = 0;
    try check(ct_duck_history(s, 1000, &history) == 1 and history == 4);
    const samples = [_]f32{ 0, 0, 1, 0, 0, 0.625, 0, 0.25, 0, 0, 0, 0 };
    const side = a.PCM{ .samples = &samples, .channels = 1, .window = .{ .first = -4, .frames = samples.len, .rate = 1000 } };
    var whole: [8]f32 = undefined;
    var split: [8]f32 = undefined;
    try check(ct_duck_envelope(s, side, .{ .first = 0, .frames = 8, .rate = 1000 }, &whole) == 1);
    try check(ct_duck_envelope(s, side, .{ .first = 0, .frames = 3, .rate = 1000 }, &split) == 1);
    try check(ct_duck_envelope(s, side, .{ .first = 3, .frames = 5, .rate = 1000 }, split[3..].ptr) == 1);
    try std.testing.expectEqualSlices(f32, &whole, &split);
    try check(whole[0] == 1 - 0.75 * ((0.75 + 0.5) / 2.0) and whole[7] == 1);
    try check(ct_duck_envelope(s, side, .{ .first = -1, .frames = 8, .rate = 1000 }, &whole) == 0);
    try check(ct_duck_envelope(s, side, .{ .first = 0, .frames = 8, .rate = 48000 }, &whole) == 0);
    try check(std.math.isNan(ct_duck_gain(1, 0, 2)) and ct_duck_gain(1, 0.25, 2) == 0.5);
}
