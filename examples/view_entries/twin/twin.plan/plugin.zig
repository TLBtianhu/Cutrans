const ct = @import("cutrans");
const Canvas = ct.Canvas;
const Value = ct.Value;

export fn ct_draw(raw: *ct.CT, values: Value, view: Value) Value {
    const c = ct.Call{ .raw = raw };
    const b = Canvas.init(c) orelse return null;
    const extent = c.get(view, "extent");
    const first = c.number(extent, "first");
    const plot = Canvas.Plot{
        .rect = .{ .y = b.h / 4, .w = b.w, .h = b.h / 2 },
        .a = first,
        .b = first + c.number(extent, "width"),
    };
    const axis = plot.axis() orelse return null;
    const x0 = axis.map(0);
    const x1 = axis.map(c.number(values, "span"));
    const center = b.h / 2;
    const meter = axis.map(1) - x0;
    const pan = c.number(view, "pan") != 0;
    const rail = if (pan) b.ink.muted else b.ink.accent;
    b.ruler(.{ .w = b.w, .y = 3 * b.h / 4, .h = @min(12, b.h / 4) }, x0, meter, 4);
    b.panel(.{ .x = x0, .y = b.h / 4, .w = x1 - x0, .h = b.h / 2 }, 3, rail, 0.14, 0);
    for ([_]f64{ b.h / 4, 3 * b.h / 4 }) |y| {
        b.stroke(.{ .x = x0, .y = y }, .{ .x = x1, .y = y }, rail, 1, 4);
    }
    for ([_]f64{ x0, x1 }) |x| {
        b.panel(.{ .x = x - 5, .y = b.h / 5, .w = 10, .h = 0.6 * b.h }, 3, b.ink.text, 0.85, 0);
    }
    if (c.number(view, "guides") != 0) {
        b.grid(plot.rect, .{ .x = x0, .y = center }, meter * 2, 0);
        b.stroke(.{ .x = x0, .y = center }, .{ .x = x1, .y = center }, b.ink.muted, 1, 1);
    }
    b.node(.{ .x = x1, .y = center }, 7, !pan);
    const targets = b.targets(c) orelse return null;
    if (!targets.add(.{
        .key = if (pan) "/extent/first" else "/span",
        .action = "drag", .rect = plot.rect,
        .label = if (pan) "左端里程" else "跨度",
        .value = if (pan) c.get(extent, "first") else c.get(values, "span"), .unit = "m",
    })) return null;
    return targets.withPlot(plot);
}

export fn ct_interact(raw: *ct.CT, values: Value, view: Value, event: Value, gesture: Value) Value {
    const c = ct.Call{ .raw = raw };
    const out = c.object() orelse return null;
    const plot = Canvas.Plot.read(c, event) orelse return out;
    const axis = plot.axis() orelse return out;
    const p = Canvas.point(c, event);
    const distance = axis.unmap(p.x);
    if (c.matches(event, "phase", "down")) {
        if (!Canvas.hitRect(p, plot.rect)) return out;
        const g = c.object() orelse return null;
        if (!c.putNumber(g, "anchor", distance)) return null;
        c.put(out, "gesture", g);
        if (c.number(view, "pan") != 0) return out;
    } else if (c.get(gesture, "anchor") == null) return out;

    if (c.number(view, "pan") != 0) {
        const first = plot.a + (c.number(gesture, "anchor") - distance);
        const next = c.clone(view) orelse return null;
        const extent = c.clone(c.get(view, "extent")) orelse return null;
        if (!c.putNumber(extent, "first", @max(-48, @min(48, first)))) return null;
        c.put(next, "extent", extent);
        c.put(out, "view", next);
    } else {
        const next = c.clone(values) orelse return null;
        if (!c.putNumber(next, "span", @max(2, @min(48, distance)))) return null;
        c.put(out, "values", next);
    }
    return out;
}
