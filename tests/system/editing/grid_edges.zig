//! Standalone tests of the ruler used by both timeline editors.
//! Run with tests/system/editing/grid_edges.py inside a managed task.
const std = @import("std");
const Grid = @import("clockgrid");
const tempo = @import("tempo");
const expect = std.testing.expect;
const equal = std.testing.expectEqual;

fn f(i: anytype) f64 {
    return @floatFromInt(i);
}

fn after(s: f64) f64 {
    return std.math.nextAfter(f64, s, std.math.inf(f64));
}

fn before(s: f64) f64 {
    return std.math.nextAfter(f64, s, -std.math.inf(f64));
}

fn tie(g: Grid, index: i32, t: f64) !void {
    const a = g.time(f(index) / f(g.division));
    const b = g.time(f(index + 1) / f(g.division));
    try equal(@as(f128, a) + b, 2 * @as(f128, t));
    try equal(b, g.nearest(t));
    try equal(a, g.nearest(before(t)));
    try equal(b, g.nearest(after(t)));
    try equal(a, g.nearest(a));
    try equal(b, g.nearest(b));
}

test "a true tie goes forward, including before bar one" {
    try tie(.{ .origin = 0.016, .division = 6 }, 1, 0.141);
    try tie(.{ .origin = 0.75, .bpm = 140, .division = 5 }, -3, 0.5357142857142857);
    try tie(.{ .origin = -0.178, .bpm = 137.88, .division = 3 }, -15, -2.2812782129387874);
    try tie(.{ .origin = 0.125, .division = 2 }, -1, 0);
    try tie(.{}, 0, 0.25);
}

test "the nearest mark is measured in seconds, even when the midpoint rounds" {
    for ([_]f64{ -0.085, -0.178, 0.016, 0.75 }) |origin| {
        for ([_]f64{ 20, 120, 137.88, 400 }) |bpm| {
            for (1..17) |d| {
                const g = Grid{ .bpm = bpm, .division = @intCast(d), .origin = origin, .snap_enabled = true };
                for (0..80) |i| {
                    const a = g.time((f(i) - 40) / f(d));
                    const b = g.time((f(i) - 39) / f(d));
                    const mid = (a + b) / 2;
                    // Widen only the reference calculation. The marks are the
                    // two f64 values actually drawn, even for triplets.
                    for ([_]f64{ before(mid), mid, after(mid) }) |t| {
                        const later = 2 * @as(f128, t) >= @as(f128, a) + b;
                        try equal(if (later) b else a, g.snap(t));
                    }
                }
            }
        }
    }
}

test "the tick at the left edge survives a one-float view" {
    const g = Grid{ .origin = 0.75, .bpm = 140, .division = 5, .visible = true };
    const t = g.time(-6.0 / 5.0);
    try equal(g.beat(t), g.beat(after(t)));
    var window = g.ticks(t, after(t), 1000);
    try equal(t, (window.next() orelse return error.MissingLeftEdge).time);
    try expect(window.next() == null);
    var previous = g.ticks(before(t), t, 1000);
    var following = g.ticks(after(t), t + g.step() / 2, 1000);
    try expect(previous.next() == null and following.next() == null);
}

test "bar labels, actions and snapping agree across negative and positive bars" {
    for ([_]u32{ 1, 3, 5, 7, 32 }) |meter| {
        for (1..17) |d| {
            const g = Grid{ .origin = if (meter == 3) 0.75 else -0.125, .beats_per_bar = meter, .bpm = 138, .division = @intCast(d), .visible = true, .snap_enabled = true };
            var it = g.ticks(g.at(-2, 1).?, g.at(4, 1).?, 1e8);
            for ([_]i64{ -2, -1, 0, 1, 2, 3 }) |bar| {
                for (1..meter + 1) |beat| {
                    for (0..d) |sub| {
                        const tick = it.next() orelse return error.MissingTick;
                        try equal(bar, tick.bar);
                        try equal(beat, tick.beat);
                        try equal(beat == 1 and sub == 0, tick.major);
                        try equal(sub != 0, tick.sub);
                        try equal(tick.time, g.nearest(tick.time));
                        const action = g.at(f(bar), f(beat) + f(sub) / f(d)).?;
                        if (sub == 0) {
                            try equal(tick.time, action);
                        } else {
                            // Non-binary subdivisions arrive as a rounded
                            // within-bar beat, not an integer grid index.
                            try std.testing.expectApproxEqAbs(tick.time, action, 2e-14);
                        }
                        try equal(tick.time, g.snap(action));
                    }
                }
            }
            try expect(it.next() == null);
            try expect(g.at(0, f(meter + 1)) == null and g.at(1.5, 1) == null);
        }
    }
}

test "display density and snapping are independent" {
    var g = Grid{ .origin = 0.25, .bpm = 400, .division = 16, .beats_per_bar = 7, .visible = true };
    const t = g.time(1.0 / 16.0);
    const x = t - g.step() / 4;
    var beats = g.ticks(g.origin, g.time(7), 72);
    for (1..8) |beat| {
        const mark = beats.next() orelse return error.MissingBeat;
        try expect(!mark.sub and mark.beat == beat);
    }
    try expect(beats.next() == null);
    for ([_]f64{ 1, 64, 840, 1e12 }) |width| {
        var it = g.ticks(-1e9, 1e9, width);
        var count: usize = 0;
        var last: f64 = -1e9;
        while (it.next()) |tick| {
            try expect(tick.major and tick.time >= -1e9 and tick.time < 1e9);
            if (count > 0) try expect(tick.time > last);
            count += 1;
            last = tick.time;
        }
        try expect(count > 0 and count <= 4096);
        try equal(x, g.snap(x));
        try equal(t, g.nearest(x));
    }
    g.visible = false;
    g.snap_enabled = true;
    var hidden = g.ticks(0, 1, 840);
    try expect(hidden.next() == null);
    try equal(t, g.snap(x));
}

test "an offset fixed ruler stays regular across fractional score tempo changes" {
    const clock = tempo.Clock{ .segments = &.{
        .{ .beat = 0, .second = 0, .bpm = 120 },
        .{ .beat = 1.5, .second = 0.75, .bpm = 60 },
        .{ .beat = 3.75, .second = 3, .bpm = 240 },
    } };
    const g = Grid{ .origin = 0.375, .division = 4, .snap_enabled = true };
    for ([_]f64{ -0.5, 1.25, 1.5, 1.75, 3.5, 3.75, 4.25 }, [_]f64{ -0.25, 0.625, 0.75, 1, 2.75, 3, 3.125 }) |b, seconds| {
        try equal(seconds, clock.seconds(b));
        try equal(b, clock.beats(seconds));
        try equal(g.origin + b / 2, g.snap(g.time(b)));
    }
    try equal(120.0, clock.atTime(before(0.75)).bpm);
    try equal(60.0, clock.atTime(0.75).bpm);
    try equal(60.0, clock.atTime(before(3)).bpm);
    try equal(240.0, clock.atTime(3).bpm);
    try equal(0.875, clock.seconds(1.75) - clock.seconds(0.25));
    try equal(0.75, g.time(1.75) - g.time(0.25));
}
