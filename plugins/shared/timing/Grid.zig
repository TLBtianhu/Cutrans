//! A view's regular musical ruler. No clock, audio input, selection or storage.
//! Beat zero is the downbeat of bar 1 in this composition's seconds.
const std = @import("std");
const Grid = @This();
visible: bool = false,
snap_enabled: bool = false,
bpm: f64 = 120,
origin: f64 = 0,
beats_per_bar: u32 = 4,
division: u32 = 1,

pub fn fromView(c: anytype, view: anytype) Grid {
    const bpm = c.number(view, "bpm");
    const per = c.number(view, "beatsPerBar");
    const div = c.number(view, "division");
    return .{
        .visible = c.number(view, "showBeats") != 0,
        .snap_enabled = c.number(view, "snapBeats") != 0,
        .bpm = if (bpm >= 20 and bpm <= 400) bpm else 120,
        .origin = c.number(view, "origin"),
        .beats_per_bar = if (per >= 1 and per <= 32) @intFromFloat(per) else 4,
        .division = if (div >= 1 and div <= 16) @intFromFloat(div) else 1,
    };
}
pub fn beat(g: Grid, seconds: f64) f64 {
    return (seconds - g.origin) / (60 / g.bpm);
}
pub fn time(g: Grid, b: f64) f64 {
    return g.origin + b * (60 / g.bpm);
}
pub fn at(g: Grid, bar: f64, within: f64) ?f64 {
    const per: f64 = @floatFromInt(g.beats_per_bar);
    if (!std.math.isFinite(bar) or bar != @trunc(bar) or !(within >= 1 and within < per + 1)) return null;
    const t = g.time((bar - 1) * per + (within - 1));
    return if (std.math.isFinite(t)) t else null;
}
pub fn step(g: Grid) f64 {
    return (60 / g.bpm) / @as(f64, @floatFromInt(g.division));
}
pub fn nearest(g: Grid, seconds: f64) f64 {
    const div: f64 = @floatFromInt(g.division);
    // Locate the pair in beats, then compare in the seconds actually drawn.
    // Converting a midpoint to beats can round it to either side of the grid.
    const index = @floor(g.beat(seconds) * div);
    const a = g.time(index / div);
    const b = g.time((index + 1) / div);
    const sum = a + b;
    const twice = seconds * 2;
    if (twice != sum) return if (twice < sum) a else b;
    // FastTwoSum: subtract the larger magnitude first to detect a sum
    // rounded down to twice the pointer time. Only a true tie goes later.
    const rounded_down = if (@abs(a) > @abs(b)) sum - a < b else sum - b < a;
    return if (rounded_down) a else b;
}
pub fn snap(g: Grid, seconds: f64) f64 {
    return if (g.snap_enabled) g.nearest(seconds) else seconds;
}
pub const Tick = struct {
    time: f64,
    bar: i64,
    beat: u32,
    major: bool,
    sub: bool,
};
pub const Iterator = struct {
    grid: Grid = .{},
    first: f64 = 0,
    end: f64 = 0,
    index: i64 = 0,
    step: i64 = 1,
    left: usize = 0,

    pub fn next(it: *Iterator) ?Tick {
        const g = it.grid;
        const div: i64 = g.division;
        const per: i64 = g.beats_per_bar;
        while (it.left != 0) {
            it.left -= 1;
            const idx = it.index;
            it.index += it.step;
            const t = g.time(@as(f64, @floatFromInt(idx)) / @as(f64, @floatFromInt(div)));
            if (t >= it.end) {
                it.left = 0;
                return null;
            }
            if (t < it.first) continue;
            const b = @divFloor(idx, div);
            return .{ .time = t, .bar = @divFloor(b, per) + 1, .beat = @intCast(@mod(b, per) + 1), .major = @mod(idx, div * per) == 0, .sub = @mod(idx, div) != 0 };
        }
        return null;
    }
};
/// Choose density by size on screen. Generate absolute indices rather than
/// adding a duration per tick. One earlier candidate avoids losing the left
/// edge when conversion to beats rounds the first visible beat upward.
pub fn ticks(g: Grid, first: f64, end: f64, width: f64) Iterator {
    if (!g.visible or !(end > first and width > 0) or !std.math.isFinite(width)) return .{};
    const div: f64 = @floatFromInt(g.division);
    const lo = g.beat(first) * div;
    const hi = g.beat(end) * div;
    // Distinct seconds can map to the same beat. Iterator.next checks the
    // original half-open interval, including a mark exactly at first.
    if (!(@abs(lo) < 0x1p51 and @abs(hi) < 0x1p51)) return .{};
    const budget = @min(4096.0, @max(1.0, width / 9.0));
    const required = (hi - lo) / budget;
    var stride: i64 = 1;
    if (required > 1) stride = g.division;
    if (required > div) stride *= g.beats_per_bar;
    while (@as(f64, @floatFromInt(stride)) < required) stride *= 2;
    const start = @divFloor(@as(i64, @intFromFloat(@floor(lo))), stride) * stride;
    return .{ .grid = g, .first = first, .end = end, .index = start, .step = stride, .left = @as(usize, @intFromFloat(@ceil(budget))) + 3 };
}

test "grid changes only a deliberate snap; negative pickup and arbitrary meter" {
    const g = Grid{ .bpm = 120, .origin = 0.25, .beats_per_bar = 3, .division = 2, .visible = true };
    try std.testing.expectEqual(0.123, g.snap(0.123));
    try std.testing.expectEqual(0.0, g.nearest(-0.125));
    try std.testing.expectEqual(1.75, g.at(2, 1).?);
    try std.testing.expectEqual(0.0, g.at(0, 3.5).?);
    try std.testing.expect(g.at(1, 4) == null);
    var it = g.ticks(-0.25, 0.5, 200);
    const b = it.next().?;
    try std.testing.expect(b.bar == 0 and b.beat == 3 and b.time == -0.25);
    try std.testing.expect(it.next().?.sub);
    try std.testing.expect(it.next().?.major);
    try std.testing.expect(it.next() == null);
}
test "first edge on a fractional beat is included without cumulative drift" {
    const g = Grid{ .bpm = 137.88, .origin = -0.178, .division = 4, .visible = true, .snap_enabled = true };
    const t = g.time(513.25);
    var it = g.ticks(t, g.time(517.25), 1024);
    var n: usize = 0;
    while (it.next()) |tick| : (n += 1) {
        try std.testing.expectEqual(g.time(513.25 + 0.25 * @as(f64, @floatFromInt(n))), tick.time);
        try std.testing.expectEqual(tick.time, g.snap(tick.time));
    }
    try std.testing.expectEqual(16, n);
    var sparse = g.ticks(-1e9, 1e9, 95);
    n = 0;
    while (sparse.next()) |tick| : (n += 1) try std.testing.expect(tick.major);
    try std.testing.expect(n <= 12 and n > 0);
}
