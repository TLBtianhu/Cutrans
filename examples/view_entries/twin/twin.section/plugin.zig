const ct = @import("cutrans");
const Canvas = ct.Canvas;
const Value = ct.Value;

export fn ct_draw(raw: *ct.CT, values: Value, view: Value) Value {
    const c = ct.Call{ .raw = raw };
    const b = Canvas.init(c) orelse return null;
    const window = c.get(view, "distance");
    const first = c.number(window, "first");
    const margin = b.h * 0.1;
    const plot = Canvas.Plot{
        .rect = .{ .y = margin, .w = b.w, .h = b.h - 2 * margin },
        .a = first,
        .b = first + c.number(window, "width"),
    };
    const axis = plot.axis() orelse return null;
    const base = margin + plot.rect.h;
    const ceiling = c.number(view, "ceiling");
    const span = c.number(values, "span");
    const rise = c.number(values, "rise");
    const x0 = axis.map(0);
    const x1 = axis.map(span);
    const height = plot.rect.h * rise / ceiling;
    const meter = axis.map(1) - x0;
    if (c.number(view, "guides") != 0) {
        b.grid(plot.rect, .{ .x = x0, .y = base }, 2 * meter, 2 * plot.rect.h / ceiling);
        b.tickAt(plot.rect, axis, span / 2, .x, true);
    }
    b.ruler(.{ .w = b.w, .y = base, .h = @min(12, margin) }, x0, meter, 4);
    var arch: [129]Canvas.Point = undefined;
    for (&arch, 0..) |*point, index| {
        const u = @as(f64, @floatFromInt(index)) / 128;
        point.* = .{ .x = axis.map(u * span), .y = base - 4 * height * u * (1 - u) };
        if (index % 8 == 0) {
            b.stroke(point.*, .{ .x = point.x, .y = base }, b.ink.accent, 0.5, 1.5);
        }
    }
    b.stroke(.{ .x = x0, .y = base }, .{ .x = x1, .y = base }, b.ink.text, 0.9, 4);
    for ([_]f64{ x0, x1 }) |x| {
        b.panel(.{ .x = x - 8, .y = base, .w = 16, .h = 10 }, 2, b.ink.muted, 1, 0);
    }
    b.curve(&arch, b.ink.accent, 4);
    b.node(arch[64], 7, true);
    const targets = b.targets(c) orelse return null;
    if (!targets.add(.{
        .key = "/rise", .action = "drag", .rect = plot.rect,
        .label = "拱高", .value = c.get(values, "rise"), .unit = "m",
    })) return null;
    return targets.withPlot(plot);
}

export fn ct_interact(raw: *ct.CT, values: Value, view: Value, event: Value, gesture: Value) Value {
    const c = ct.Call{ .raw = raw };
    const out = c.object() orelse return null;
    const plot = Canvas.Plot.read(c, event) orelse return out;
    const p = Canvas.point(c, event);
    const down = c.matches(event, "phase", "down");
    const ceiling = if (down) c.number(view, "ceiling") else c.number(gesture, "ceiling");
    if (down) {
        if (!Canvas.hitRect(p, plot.rect)) return out;
        const g = c.object() orelse return null;
        if (!c.putNumber(g, "ceiling", ceiling)) return null;
        c.put(out, "gesture", g);
    } else if (ceiling <= 0) return out;
    const rise = ceiling * (1 - (p.y - plot.rect.y) / plot.rect.h);
    const next = c.clone(values) orelse return null;
    if (!c.putNumber(next, "rise", @min(12, @max(0, rise)))) return null;
    c.put(out, "values", next);
    return out;
}
