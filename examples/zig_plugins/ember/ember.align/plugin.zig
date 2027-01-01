const ct = @import("cutrans");
const Value = ct.Value;
const Canvas = ct.Canvas;

extern fn ember_xcorr(x: [*]const f64, y: [*]const f64, n: u64, radius: u32, curve: [*]f64) i32;

export fn ct_validate(raw: *ct.CT, values: Value) Value {
    const c = ct.Call{ .raw = raw };
    if (c.count(c.get(values, "a")) != c.count(c.get(values, "b")))
        return c.str("请一次提交 A、B 两路等长的样本。");
    return null;
}

export fn ct_render(raw: *ct.CT, values: Value) Value {
    const c = ct.Call{ .raw = raw };
    const a = c.get(values, "a");
    const b = c.get(values, "b");
    const n = c.count(a);
    if (n != c.count(b) or n < 8 or n > 512) return c.fail("需要两路等长样本，每路 8 至 512 帧。");
    var x: [512]f64 = undefined;
    var y: [512]f64 = undefined;
    for (0..n) |i| {
        x[i] = c.scalar(c.at(a, i));
        y[i] = c.scalar(c.at(b, i));
    }
    const swap = c.number(values, "swap") != 0;
    const limit: u32 = @intFromFloat(c.number(values, "radius"));
    const radius: u32 = @intCast(@min(n / 2, limit));
    var r: [129]f64 = undefined;
    const peak = ember_xcorr(if (swap) &y else &x, if (swap) &x else &y, n, radius, &r);
    const out = c.object() orelse return null;
    const curve = c.array() orelse return null;
    for (r[0 .. radius * 2 + 1]) |v| {
        // A non-numeric point cannot be confused with a genuine zero.
        c.append(curve, (if (v == 2) c.boolean(false) else c.num(v)) orelse return null);
    }
    c.put(out, "curve", curve);
    if (!c.putText(out, "reference", if (swap) "B" else "A") or
        !c.putNumber(out, "radius", @floatFromInt(radius)) or
        !c.putBool(out, "valid", peak >= 0)) return null;
    if (peak >= 0) {
        const lag: f64 = @floatFromInt(peak - @as(i32, @intCast(radius)));
        const coefficient = r[@intCast(peak)];
        if (!c.putNumber(out, "lag", lag) or
            !c.putNumber(out, "microseconds", lag * 1e6 / c.number(values, "rateHz")) or
            !c.putNumber(out, "coefficient", coefficient) or
            !c.putBool(out, "inverted", coefficient < 0)) return null;
    }
    return out;
}

// A small seven-segment readout for the peak lag in samples.
fn readout(b: Canvas, lag: f64, valid: bool, size: f64) void {
    const segments = [_]u8{ 63, 6, 91, 79, 102, 109, 125, 7, 127, 111 };
    const digits: usize = @intFromFloat(@abs(lag));
    const w = size * 0.55;
    const gap = w * 0.32;
    const right = 0.5 * (b.w + (if (digits >= 10) @as(f64, 3) else 2) * (w + gap) - gap);
    const top = 0.06 * b.h;
    const mid = top + size / 2;
    const bottom = top + size;
    const pen = @max(1, size * 0.085);
    var x = right - w;
    for (0..2) |i| {
        if (i == 1 and digits < 10) break;
        const bits = if (valid) segments[if (i == 0) digits % 10 else digits / 10] else @as(u8, 64);
        const points = [_]Canvas.Point{
            .{ .x = x, .y = top }, .{ .x = x + w, .y = top }, .{ .x = x + w, .y = mid },
            .{ .x = x + w, .y = bottom }, .{ .x = x, .y = bottom }, .{ .x = x, .y = mid },
            .{ .x = x, .y = top },
        };
        for (0..6) |j| {
            if ((bits >> @intCast(j)) & 1 != 0) b.stroke(points[j], points[j + 1], b.ink.text, 1, pen);
        }
        if (bits & 64 != 0) b.stroke(points[2], points[5], b.ink.text, 1, pen);
        x -= w + gap;
    }
    if (lag != 0 or !valid) b.stroke(.{ .x = x, .y = mid }, .{ .x = x + w, .y = mid }, b.ink.accent, 1, pen);
    if (lag > 0) b.stroke(.{ .x = x + w / 2, .y = mid - w / 2 }, .{ .x = x + w / 2, .y = mid + w / 2 }, b.ink.accent, 1, pen);
}

export fn ct_draw(raw: *ct.CT, _: Value, view: Value) Value {
    const c = ct.Call{ .raw = raw };
    const projection = c.preview() orelse return null;
    const b = Canvas.init(c) orelse return null;
    const curve = c.get(projection, "curve");
    const n = c.count(curve);
    const valid = c.number(projection, "valid") != 0;
    const lag = c.number(projection, "lag");
    const area = Canvas.Rect{ .x = b.w * 0.06, .y = b.h * 0.28, .w = b.w * 0.88, .h = b.h * 0.64 };
    const step = area.w / @as(f64, @floatFromInt(n));
    const zero = area.y + area.h / 2;
    if (c.number(view, "grid") != 0)
        b.grid(area, .{ .x = b.w / 2, .y = zero }, step, area.h / 4);
    b.stroke(.{ .x = area.x, .y = zero }, .{ .x = area.x + area.w, .y = zero }, b.ink.major, 1, 1);
    b.tick(area, b.w / 2, true);
    for (0..n) |i| {
        const x = area.x + (@as(f64, @floatFromInt(i)) + 0.5) * step;
        const coefficient = c.scalar(c.at(curve, i));
        const y = zero - coefficient * area.h / 2;
        const peak = valid and @as(f64, @floatFromInt(i)) == lag + c.number(projection, "radius");
        const w = @min(44, step * 0.66);
        b.panel(.{ .x = x - w / 2, .y = @min(zero, y), .w = w, .h = @abs(zero - y) }, @min(4, w / 4), if (peak) b.ink.accent else b.ink.trace, if (peak) 1 else 0.65, 0);
        if (peak) b.node(.{ .x = x, .y = y }, @min(6, step / 3), true);
    }
    readout(b, lag, valid, @min(b.h * 0.13, b.w * 0.22));
    return b.image;
}
