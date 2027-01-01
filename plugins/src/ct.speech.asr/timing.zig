//! Timestamp repair compatible with mlx-audio's Qwen3 ForcedAligner
//! (MIT, Prince Canuma, see ../gs_asr/LICENSE-mlx-audio).
const std = @import("std");
const A = std.mem.Allocator;
const Level = struct { head: usize, last: usize, min: u32 };

// The longest nondecreasing sequence identifies usable boundaries.
// Keep the earliest endpoint, then the earliest valid predecessor at
// each level. Repeated timestamps and short anomalies are intentional.
pub fn repair(a: A, ms: []u32) !void {
    if (ms.len < 2 or std.sort.isSorted(u32, ms, {}, std.sort.asc(u32))) return;
    const levels = try a.alloc(Level, ms.len);
    defer a.free(levels);
    const next = try a.alloc(usize, ms.len);
    defer a.free(next);
    const valid = try a.alloc(bool, ms.len);
    defer a.free(valid);
    @memset(valid, false);
    var count: usize = 0;
    for (ms, 0..) |value, i| {
        var lo: usize = 0;
        var hi = count;
        while (lo < hi) {
            const mid = (lo + hi) / 2;
            if (levels[mid].min <= value) lo = mid + 1 else hi = mid;
        }
        if (lo == count) {
            levels[lo] = .{ .head = i, .last = i, .min = value };
            count += 1;
        } else {
            next[levels[lo].last] = i;
            levels[lo].last = i;
            levels[lo].min = value;
        }
    }
    var ceiling: u32 = std.math.maxInt(u32);
    while (count > 0) {
        count -= 1;
        var idx = levels[count].head;
        while (ms[idx] > ceiling) idx = next[idx];
        valid[idx] = true;
        ceiling = ms[idx];
    }

    var i: usize = 0;
    while (i < ms.len) {
        if (valid[i]) {
            i += 1;
            continue;
        }
        const start = i;
        while (i < ms.len and !valid[i]) i += 1;
        const gap = ms[start..i];
        if (start == 0) {
            @memset(gap, ms[i]);
        } else if (i == ms.len) {
            @memset(gap, ms[start - 1]);
        } else if (gap.len <= 2) {
            gap[0] = ms[start - 1];
            if (gap.len == 2) gap[1] = ms[i];
        } else {
            const left = ms[start - 1];
            const step = @as(f64, @floatFromInt(ms[i] - left)) / @as(f64, @floatFromInt(gap.len + 1));
            for (gap, 1..) |*value, j| value.* = @intFromFloat(@as(f64, @floatFromInt(left)) + step * @as(f64, @floatFromInt(j)));
        }
    }
}

pub const pads16 = [_]usize{ 1280, 1600, 1920, 2240 };
pub const Estimate = struct {
    min: f64 = std.math.inf(f64),
    max: f64 = -std.math.inf(f64),
    total: i32 = 0,

    pub fn add(self: *Estimate, ms: u32, pad: usize) void {
        // The old review threshold was measured in double-precision
        // seconds. Keep this conversion for borderline 100 ms spreads,
        // while the measured sample positions stay exact integers.
        const seconds = @as(f64, @floatFromInt(ms)) / 1000 - @as(f64, @floatFromInt(pad)) / 16000;
        self.min = @min(self.min, seconds);
        self.max = @max(self.max, seconds);
        self.total += @as(i32, @intCast(ms)) - @as(i32, @intCast(pad / 16));
    }
    pub fn sample(self: Estimate, duration: usize) usize {
        // Quarter milliseconds are exactly 12 samples at 48 kHz.
        return @min(duration, @as(usize, @intCast(@max(0, self.total))) * (48 / pads16.len));
    }
    pub fn spreadSeconds(self: Estimate) f64 {
        return self.max - self.min;
    }
};

test "repair ties, nearest neighbor, interpolation and edges" {
    const a = std.testing.allocator;
    var xs = [_]u32{ 300, 80, 80, 160, 1000, 240, 320, 960, 940, 400, 480, 560, 0 };
    try repair(a, &xs);
    try std.testing.expectEqualSlices(u32, &.{ 80, 80, 80, 160, 160, 240, 320, 320, 400, 400, 480, 560, 560 }, &xs);
    var ys = [_]u32{ 0, 80, 800, 720, 640, 240, 320 };
    try repair(a, &ys);
    try std.testing.expectEqualSlices(u32, &.{ 0, 80, 120, 160, 200, 240, 320 }, &ys);
    var zs = [_]u32{ 160, 80, 240 };
    try repair(a, &zs);
    try std.testing.expectEqualSlices(u32, &.{ 160, 160, 240 }, &zs);
}
test "four offset correction preserves exact sample positions" {
    var t: Estimate = .{};
    for (pads16) |pad| t.add(480, pad);
    try std.testing.expectApproxEqAbs(0.06, t.spreadSeconds(), 1e-10);
    try std.testing.expectEqual(370 * 48, t.sample(48000));
    try std.testing.expectEqual(17751, t.sample(17751));
}
