//! Per-frame constant-power panning. All arrays belong to the caller.
const std = @import("std");

fn valid(p: [*]const f64) bool {
    return @abs(p[0]) <= 1 and @abs(p[1]) <= 1 and @abs(p[2]) <= 1;
}

pub export fn ct_pan_speaker(channel: i32, channels: i32, out: ?[*]f64) i32 {
    const p = out orelse return 0;
    if (channels < 1 or channels > 1024 or channel < 0 or channel >= channels) return 0;
    p[0..3].* = switch (channels) {
        1 => .{ 0, 0, 0 },
        2 => .{ if (channel == 0) -1 else 1, 0, 0 },
        else => blk: {
            const angle = (2 * std.math.pi) * @as(f64, @floatFromInt(channel)) / @as(f64, @floatFromInt(channels));
            break :blk .{ @sin(angle), @cos(angle), 0 };
        },
    };
    return 1;
}

pub export fn ct_pan_weights(weights: ?[*]f64, point: ?[*]const f64, speakers: ?[*]const f64, channels: i32, stereo: i32) i32 {
    const p = point orelse return 0;
    if (channels < 1 or channels > 1024 or !valid(p)) return 0;
    const output = (weights orelse return 0)[0..@intCast(channels)];
    if (stereo != 0) {
        if (channels != 2) return 0;
        output[0] = @sqrt((1 - p[0]) * 0.5);
        output[1] = @sqrt((1 + p[0]) * 0.5);
        return 1;
    }

    const layout = speakers orelse return 0;
    var energy: f64 = 0;
    for (output, 0..) |*weight, i| {
        const s = layout + 3 * i;
        if (!valid(s)) return 0;
        const x = p[0] - s[0];
        const y = p[1] - s[1];
        const z = p[2] - s[2];
        // The floor lets coincident speakers share power even at the source.
        weight.* = 1 / @max(1e-12, x * x + y * y + z * z);
        energy += weight.* * weight.*;
    }
    if (channels == 1) {
        output[0] = 1;
    } else {
        const norm = 1 / @sqrt(energy);
        for (output) |*weight| weight.* *= norm;
    }
    return 1;
}

test "endpoints, duplicate speakers, normalized rings and rejected requests" {
    const check = std.testing.expect;
    var layout: [1024 * 3]f64 = undefined;
    var gains: [1024]f64 = undefined;
    try check(ct_pan_weights(&gains, &.{ -1, 0, 0 }, null, 2, 1) == 1 and gains[0] == 1 and gains[1] == 0);
    try check(ct_pan_weights(&gains, &.{ 1, 0, 0 }, null, 2, 1) == 1 and gains[0] == 0 and gains[1] == 1);
    try check(ct_pan_weights(&gains, &.{ 0, 0, 0 }, &.{ 0, 0, 0, 0, 0, 0 }, 2, 0) == 1 and gains[0] == gains[1]);
    for ([_]usize{ 1, 2, 5, 16, 1024 }) |n| {
        for (0..n) |i| try check(ct_pan_speaker(@intCast(i), @intCast(n), layout[i * 3 ..].ptr) == 1);
        try check(ct_pan_weights(&gains, &.{ 0.17, 0.62, -0.13 }, &layout, @intCast(n), 0) == 1);
        var energy: f64 = 0;
        for (gains[0..n]) |value| energy += value * value;
        try check(@abs(energy - 1) < 1e-13);
    }
    try check(ct_pan_speaker(0, 1025, &layout) == 0 and ct_pan_speaker(1, 1, &layout) == 0);
    try check(ct_pan_weights(&gains, null, &layout, 2, 1) == 0);
    try check(ct_pan_weights(&gains, &.{ std.math.nan(f64), 0, 0 }, null, 2, 1) == 0);
    try check(ct_pan_weights(&gains, &.{ 0, 0, 0 }, &layout, 3, 1) == 0);
    try check(ct_pan_weights(&gains, &.{ 0, 0, 0 }, null, 2, 0) == 0);
}
