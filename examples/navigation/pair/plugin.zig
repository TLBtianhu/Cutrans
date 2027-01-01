const ct = @import("cutrans");
const V = ct.Value;
const area = 0.8;

export fn ct_render(raw: *ct.CT, values: V) V {
    const c = ct.Call{ .raw = raw };
    const out = c.object() orelse return null;
    c.put(out, "rgb", c.get(values, "ink"));
    return out;
}

fn chips(c: ct.Call) bool {
    return ct.equal(c.editor() orelse return false, "pair.ink/chips");
}

fn point(v: f64, cells: f64, snap: bool) f64 {
    if (snap) return (@min(@floor(v * cells), cells - 1) + 0.5) / cells;
    return v;
}

fn gradient(x: f64, y: f64) u32 {
    const r: u32 = @intFromFloat(@round(32 + 208 * x));
    const g: u32 = @intFromFloat(@round(213 - 170 * y));
    const b: u32 = @intFromFloat(@round(225 - 160 * x + 20 * y));
    return (r << 16) | (g << 8) | b;
}

export fn ct_draw(raw: *ct.CT, values: V, view: V) V {
    const c = ct.Call{ .raw = raw };
    const b = ct.Canvas.init(c) orelse return null;
    const pin = c.get(view, "pin");
    const sample = c.get(view, "paint");
    const snap = chips(c);
    const width: f64 = @floatFromInt(b.width);
    const height: f64 = @floatFromInt(b.height);
    for (0..b.height) |row| {
        const y = @as(f64, @floatFromInt(row)) / (height * area);
        if (y >= 1) break;
        for (0..b.width) |col| {
            const x = @as(f64, @floatFromInt(col)) / width;
            const rgb = gradient(point(x, 8, snap), point(y, 4, snap));
            b.pixels[(row * b.width + col) * 4 ..][0..4].* = .{
                @truncate(rgb >> 16), @truncate(rgb >> 8), @truncate(rgb), 255,
            };
        }
    }
    const center = ct.Canvas.Point{ .x = b.w * c.number(pin, "x"), .y = b.h * area * c.number(pin, "y") };
    b.node(center, 8, true);
    const y = b.h * area;
    const h = b.h - y;
    const apply = ct.Canvas.Rect{ .x = 0, .y = y, .w = b.w * 0.45, .h = h };
    b.panel(apply, 4, @intFromFloat(c.number(sample, "rgb")), 1, 0);
    b.panel(.{ .x = b.w * 0.55, .y = y, .w = b.w * 0.45, .h = h }, 4, @intFromFloat(c.number(values, "ink")), 1, 0);
    const radius = @min(b.w * 0.025, h * 0.25);
    const from = ct.Canvas.Point{ .x = b.w * 0.5 - radius, .y = y + h * 0.5 };
    const to = ct.Canvas.Point{ .x = from.x + 2 * radius, .y = from.y };
    b.stroke(from, to, b.ink.text, 1, 2);
    b.stroke(to, .{ .x = to.x - radius, .y = to.y - radius }, b.ink.text, 1, 2);
    b.stroke(to, .{ .x = to.x - radius, .y = to.y + radius }, b.ink.text, 1, 2);
    const targets = b.targets(c) orelse return null;
    if (!targets.add(.{ .key = "probe", .action = "sample", .label = "拖动取色", .rect = .{ .w = b.w, .h = y } })) return null;
    if (!targets.add(.{ .key = "trial", .action = "apply", .label = "采用试色", .rect = apply, .value = c.get(sample, "rgb") })) return null;
    return targets.output();
}

export fn ct_interact(raw: *ct.CT, values: V, view: V, event: V, gesture: V) V {
    const c = ct.Call{ .raw = raw };
    const out = c.object() orelse return null;
    var g = gesture;
    if (c.matches(event, "phase", "down")) {
        g = c.object() orelse return null;
        c.put(g, "width", c.get(event, "width"));
        c.put(g, "height", c.get(event, "height"));
        const take = c.number(event, "y") < c.number(event, "height") * area;
        const apply = c.number(event, "x") < c.number(event, "width") * 0.45;
        if (!c.putText(g, "mode", if (take) "sample" else if (apply) "apply" else "none")) return null;
        c.put(out, "gesture", g);
    }
    if (c.matches(g, "mode", "apply")) {
        const next = c.clone(values) orelse return null;
        c.put(next, "ink", c.get(c.get(view, "paint"), "rgb"));
        c.put(out, "values", next);
    } else if (c.matches(g, "mode", "sample")) {
        const y = c.number(event, "y") / (c.number(g, "height") * area);
        if (y >= 1) return out;
        const u = point(c.number(event, "x") / c.number(g, "width"), 8, chips(c));
        const v = point(y, 4, chips(c));
        const pin = c.object() orelse return null;
        const paint = c.object() orelse return null;
        if (!c.putNumber(pin, "x", u) or !c.putNumber(pin, "y", v)) return null;
        if (!c.putNumber(paint, "rgb", @floatFromInt(gradient(u, v)))) return null;
        const next = c.clone(view) orelse return null;
        c.put(next, "pin", pin);
        c.put(next, "paint", paint);
        c.put(out, "view", next);
    }
    return out;
}
