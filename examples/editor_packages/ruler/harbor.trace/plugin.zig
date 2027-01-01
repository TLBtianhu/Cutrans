const ct = @import("cutrans");
const Canvas = ct.Canvas;
const Value = ct.Value;
const band = 34;

fn axis(c: ct.Call, view: Value, width: f64) Canvas.Axis {
    const win = c.get(view, "window");
    const start = c.number(win, "offset");
    return .{ .a = start, .b = start + c.number(win, "duration"), .start = 0, .end = width };
}

// Seven-segment numerals in logical points. The ruler supports marks every 0.0001 s.
fn label(b: Canvas, x: f64, units: i64, decimals: usize) void {
    const masks = [_]u8{ 0x3f, 0x06, 0x5b, 0x4f, 0x66, 0x6d, 0x7d, 0x07, 0x7f, 0x6f };
    const lines = [_][4]f64{
        .{ 0, 0, 6, 0 }, .{ 6, 0, 6, 5 }, .{ 6, 5, 6, 10 }, .{ 0, 10, 6, 10 },
        .{ 0, 5, 0, 10 }, .{ 0, 0, 0, 5 }, .{ 0, 5, 6, 5 },
    };
    var left = x + 5;
    if (units < 0) {
        b.stroke(.{ .x = left, .y = 12 }, .{ .x = left + 5, .y = 12 }, b.ink.muted, 1, 1.5);
        left += 8;
    }
    var divisor: u64 = 10000;
    const n = @abs(units);
    while (n / divisor >= 10) divisor *= 10;
    var last: u64 = 10000;
    for (0..decimals) |_| last /= 10;
    while (divisor >= last) : (divisor /= 10) {
        if (divisor == 1000) {
            b.panel(.{ .x = left, .y = 15, .w = 2, .h = 2 }, 1, b.ink.text, 1, 0);
            left += 5;
        }
        const mask = masks[n / divisor % 10];
        for (lines, 0..) |s, i| {
            if (mask & (@as(u8, 1) << @intCast(i)) == 0) continue;
            b.stroke(.{ .x = left + s[0], .y = 7 + s[1] }, .{ .x = left + s[2], .y = 7 + s[3] }, b.ink.text, 1, 1.45);
        }
        left += 9;
    }
}

fn ruler(b: Canvas, time: Canvas.Axis, guides: bool) void {
    // Choose the interval from the width before stepping. Keep the time axis continuous.
    var step: i64 = 1;
    var decimals: usize = 4;
    const needed = 10000 * (time.b - time.a) * 114 / @max(b.w, 1);
    while (@as(f64, @floatFromInt(step)) * 5 < needed) {
        step *= 10;
        decimals -|= 1;
    }
    if (@as(f64, @floatFromInt(step)) * 2 < needed) {
        step *= 5;
    } else if (@as(f64, @floatFromInt(step)) < needed) step *= 2;

    const width = @as(f64, @floatFromInt(step)) / 10000;
    const dx = width * b.w / (time.b - time.a);
    var tick: i64 = @intFromFloat(@ceil(time.a / width));
    const first = time.map(@as(f64, @floatFromInt(tick)) * width);
    b.panel(.{ .w = b.w, .h = band }, 0, b.ink.stripe, 1, 0);
    b.ruler(.{ .y = 21, .w = b.w, .h = 13 }, first, dx / 5, 5);
    if (guides) b.grid(.{ .y = band, .w = b.w, .h = b.h - band }, .{ .x = first, .y = band }, dx, (b.h - band) / 5);
    var x = first;
    while (x < b.w) : (x += dx) {
        if (x + 20 < b.w) label(b, x, tick * step, decimals);
        tick += 1;
    }
}

export fn ct_draw(raw: *ct.CT, values: Value, view: Value) Value {
    const c = ct.Call{ .raw = raw };
    const b = Canvas.init(c) orelse return null;
    const t = axis(c, view, b.w);
    const peak = c.number(values, "peak");
    const fade = c.number(values, "fade");
    const strength = c.number(values, "power") / 100;
    const y0 = b.h - 12;
    const height = @max(0, b.h - band - 24);
    const peak_x = t.map(peak);
    const peak_y = y0 - height * strength;
    ruler(b, t, c.number(view, "guides") != 0);
    if (height > 0) {
        const delta = (t.b - t.a) / b.w;
        var x: f64 = 0;
        while (x < b.w) : (x += 2) {
            const amplitude = @max(0, 1 - @abs(t.a + delta * (x + 1) - peak) / fade);
            const h = height * strength * amplitude;
            b.panel(.{ .x = x, .w = 2, .y = y0 - h, .h = h }, 0, b.ink.accent, 0.1 + 0.24 * amplitude, 0);
        }
        b.curve(&.{ .{ .x = 0, .y = y0 }, .{ .x = t.map(peak - fade), .y = y0 },
            .{ .x = peak_x, .y = peak_y }, .{ .x = t.map(peak + fade), .y = y0 },
            .{ .x = b.w, .y = y0 } }, b.ink.accent, 2.5);
        b.node(.{ .x = peak_x, .y = peak_y }, 7, true);
    }
    const pos = c.get(c.request(), "position");
    if (c.get(pos, "t")) |cursor| {
        const at = t.map(c.scalar(cursor));
        b.stroke(.{ .x = at, .y = 18 }, .{ .x = at, .y = b.h }, b.ink.selected, 1, 2);
    }
    const targets = b.targets(c) orelse return null;
    if (!targets.add(.{ .key = "clock", .action = "seek", .label = "定位", .rect = .{ .w = b.w, .h = band } })) return null;
    if (b.h > band and !targets.add(.{ .key = "/peak", .action = "set", .label = "最亮时刻", .unit = "s", .value = c.get(values, "peak"), .rect = .{ .w = b.w, .y = band, .h = b.h - band } })) return null;
    return targets.withPlot(.{ .rect = b.bounds(), .a = t.a, .b = t.b });
}

export fn ct_interact(raw: *ct.CT, values: Value, view: Value, event: Value, gesture: Value) Value {
    const c = ct.Call{ .raw = raw };
    const p = Canvas.point(c, event);
    const reply = c.object() orelse return null;
    var g = gesture;
    if (c.matches(event, "phase", "down")) {
        g = c.object() orelse return null;
        const t = axis(c, view, c.number(event, "width") / c.scale());
        if (!c.putBool(g, "seek", p.y < band) or !c.putNumber(g, "start", t.a) or !c.putNumber(g, "secondsPerPoint", (t.b - t.a) / t.end)) return null;
        c.put(reply, "gesture", g);
    }
    const at = c.number(g, "start") + p.x * c.number(g, "secondsPerPoint");
    if (c.number(g, "seek") != 0) {
        if (c.matches(event, "phase", "up")) {
            const pos = c.clone(c.get(c.request(), "position")) orelse return null;
            if (!c.putNumber(pos, "t", at)) return null;
            c.put(reply, "position", pos);
        }
    } else {
        const next = c.clone(values) orelse return null;
        if (!c.putNumber(next, "peak", @min(120, @max(-120, at)))) return null;
        c.put(reply, "values", next);
    }
    return reply;
}
