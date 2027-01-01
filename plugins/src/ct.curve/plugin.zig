//! Shared numerical interpolation. The left key determines the easing.
//! Unsorted object rows and dense sorted arrays share exactly one evaluator.
const std = @import("std");
const ct = @import("cutrans");
const Key = ct.audio.CurveKey;
const Ease = ct.audio.CurveEase;
const finite = std.math.isFinite;

fn mode(c: ct.Call, row: ct.Value) Ease {
    const text = c.text(c.get(row, "ease")) orelse return .linear;
    inline for (.{ Ease.hold, Ease.in, Ease.out, Ease.smooth, Ease.smoother }) |e| {
        if (ct.equal(text, @tagName(e))) return e;
    }
    return .linear;
}

fn between(left: Key, right: Key, t: f64) f64 {
    if (left.ease == .hold) return left.value;
    const span = right.t - left.t;
    const x = if (finite(span)) (t - left.t) / span else (t * 0.5 - left.t * 0.5) / (right.t * 0.5 - left.t * 0.5);
    const u = switch (left.ease) {
        .in => x * x,
        .out => x * (2 - x),
        .smooth => x * x * @mulAdd(f64, -2, x, 3),
        .smoother => x * x * x * @mulAdd(f64, x, @mulAdd(f64, 6, x, -15), 10),
        else => x,
    };
    if (u <= 0) return left.value;
    if (u >= 1) return right.value;
    // Avoid overflow at opposite signs, preserve constant curves exactly.
    if ((left.value < 0) == (right.value < 0)) return @mulAdd(f64, u, right.value - left.value, left.value);
    return @mulAdd(f64, 1 - u, left.value, u * right.value);
}

export fn ct_curve_sample(points: ?[*]const Key, count: usize, seconds: f64, fallback: f64) f64 {
    const sorted = points orelse return fallback;
    if (count == 0 or !finite(seconds)) return fallback;
    var lo: usize = 0;
    var hi = count;
    while (lo < hi) {
        const mid = lo + (hi - lo) / 2;
        if (sorted[mid].t <= seconds) lo = mid + 1 else hi = mid;
    }
    if (lo == 0) return sorted[0].value;
    if (lo == count) return sorted[count - 1].value;
    return between(sorted[lo - 1], sorted[lo], seconds);
}

export fn ct_curve_value(raw: ?*ct.CT, points: ct.Value, field: ?ct.String, seconds: f64, fallback: f64) f64 {
    const c = ct.Call{ .raw = raw orelse return fallback };
    const column = field orelse return fallback;
    if (!finite(seconds) or c.kind(points) != ct.abi.CT_ARRAY) return fallback;
    var left = Key{ .t = -std.math.inf(f64), .value = 0 };
    var right = Key{ .t = std.math.inf(f64), .value = 0 };
    var before: ct.Value = null;
    for (0..c.count(points)) |i| {
        const row = c.at(points, i);
        const time = c.get(row, "t");
        const value = c.get(row, column);
        if (c.kind(time) != ct.abi.CT_NUMBER or c.kind(value) != ct.abi.CT_NUMBER) continue;
        const t = c.scalar(time);
        const v = c.scalar(value);
        if (!finite(t) or !finite(v)) continue;
        if (t <= seconds and t >= left.t) {
            left = .{ .t = t, .value = v };
            before = row;
        } else if (t > seconds and t <= right.t) right = .{ .t = t, .value = v };
    }
    if (before == null) return if (finite(right.t)) right.value else fallback;
    if (!finite(right.t)) return left.value;
    left.ease = mode(c, before);
    return between(left, right, seconds);
}

test "shape, endpoint and opposite-sign extremes" {
    var keys = [_]Key{ .{ .t = 0, .value = 10, .ease = .in }, .{ .t = 2, .value = 30 } };
    try std.testing.expectEqual(15, ct_curve_sample(&keys, 2, 1, 0));
    try std.testing.expectEqual(10, ct_curve_sample(&keys, 2, -1, 0));
    keys[0] = .{ .t = -std.math.floatMax(f64), .value = -std.math.floatMax(f64) };
    keys[1] = .{ .t = std.math.floatMax(f64), .value = std.math.floatMax(f64) };
    try std.testing.expectEqual(0, ct_curve_sample(&keys, 2, 0, 1));
}
