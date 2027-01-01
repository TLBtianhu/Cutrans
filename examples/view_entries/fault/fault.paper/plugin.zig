const ct = @import("cutrans");
const Canvas = ct.Canvas;
const V = ct.Value;

// Each boundary is a folded bed. Only the right block is lifted by slip.
fn beds(b: *const Canvas, r: Canvas.Rect, slip: f64) void {
    const colors = [_]u32{ 0x16364a, 0x285762, 0x51a69a, 0xc7ca97, 0xf1b665, 0xe27045, 0xb84936, 0x753e41, 0x453744 };
    const top = r.y;
    const bottom = top + r.h;
    const n: usize = @intFromFloat(@ceil(r.w * b.k));
    for (0..n) |i| {
        const t = (@as(f64, @floatFromInt(i)) + 0.5) / @as(f64, @floatFromInt(n));
        const fold = 0.058 * @sin(11 * t) + 0.015 * @sin(22 * t + 0.6);
        const shift = if (t > 0.5) slip / 160 else 0;
        const px = r.x + @as(f64, @floatFromInt(i)) / b.k;
        var start = top;
        for (colors, 0..) |rgb, j| {
            const f: f64 = @floatFromInt(j);
            const edge = top + r.h * (0.14 + f * 0.1 + fold + 0.017 * @cos(f * 2 + 8 * t) - shift);
            const end = if (j + 1 == colors.len) bottom else @max(top, @min(bottom, edge));
            if (end > start) b.panel(.{ .x = px, .y = start, .w = 1 / b.k, .h = end - start }, 0, rgb, 1, 0);
            start = end;
        }
    }
}

export fn ct_draw(raw: *ct.CT, values: V, view: V) V {
    const c = ct.Call{ .raw = raw };
    const b = Canvas.init(c) orelse return null;
    const pad = @min(20, b.w / 12, b.h / 12);
    const r = Canvas.Rect{ .x = pad, .y = pad, .w = b.w - pad * 2, .h = b.h - pad * 3 };
    const limit = c.number(c.get(view, "scale"), "limit");
    const plot = Canvas.Plot{ .rect = r, .a = -limit, .b = limit };
    const axis = plot.axis() orelse return null;
    const slip = c.number(values, "slip");
    beds(&b, r, slip);
    if (c.number(view, "grid") != 0 and r.w >= 120) b.grid(r, .{ .x = r.x, .y = r.y }, r.w / 8, r.h / 8);
    const foot = r.y + r.h;
    const ruler = Canvas.Rect{ .x = r.x, .y = foot, .w = r.w, .h = pad };
    if (r.w >= 80) b.ruler(ruler, r.x, r.w / 16, 4);
    const x = axis.map(@max(-limit, @min(limit, slip)));
    b.stroke(.{ .x = x, .y = r.y }, .{ .x = x, .y = foot }, 0x092233, 0.7, 4);
    b.stroke(.{ .x = x, .y = r.y }, .{ .x = x, .y = foot }, 0xfff3da, 1, 1.5);
    b.node(.{ .x = x, .y = foot }, @min(6, pad / 2), true);
    const targets = b.targets(c) orelse return null;
    if (!targets.add(.{ .rect = r, .key = "/slip", .action = "set", .label = "垂直位移", .unit = "m", .value = c.get(values, "slip") })) return null;
    return targets.withPlot(plot);
}

export fn ct_interact(raw: *ct.CT, values: V, _: V, event: V, gesture: V) V {
    const c = ct.Call{ .raw = raw };
    const reply = c.object() orelse return null;
    const plot = Canvas.Plot.read(c, event) orelse return reply;
    const at = Canvas.point(c, event);
    if (c.matches(event, "phase", "down")) {
        if (!Canvas.hitRect(at, plot.rect)) return reply;
        const stroke = c.object() orelse return null;
        if (!c.putBool(stroke, "adjust", true)) return null;
        c.put(reply, "gesture", stroke);
    } else if (gesture == null or c.number(gesture, "adjust") == 0) return reply;
    const axis = plot.axis() orelse return reply;
    const next = c.clone(values) orelse return null;
    if (!c.putNumber(next, "slip", @max(plot.a, @min(plot.b, axis.unmap(at.x))))) return null;
    c.put(reply, "values", next);
    return reply;
}
