const ct = @import("cutrans");
const Value = ct.Value;

// Compare samples at the centers of equally spaced bins. The GUI supplies time markings.
export fn ct_draw(raw: *ct.CT, values: Value, view: Value) Value {
    const c = ct.Call{ .raw = raw };
    const b = ct.Canvas.init(c) orelse return null;
    const window = c.get(view, "window");
    const start = c.number(window, "offset");
    const duration = c.number(window, "duration");
    const peak = c.number(values, "peak");
    const fade = c.number(values, "fade");
    const power = c.number(values, "power") / 100;
    const dense = c.number(view, "dense") != 0;
    const bins: f64 = @max(1, @floor(b.w / @as(f64, if (dense) 12 else 25)));
    const step = b.w / bins;
    b.grid(b.bounds(), .{}, 0, b.h / 5);
    for (0..@as(usize, @intFromFloat(bins))) |i| {
        const index: f64 = @floatFromInt(i);
        const t = start + duration * (index + 0.5) / bins;
        const level = power * @max(0, 1 - @abs(t - peak) / fade);
        const x = index * step + step * 0.1;
        const w = 0.8 * step;
        const h = b.h * level;
        b.panel(.{ .x = x, .w = w, .h = b.h }, 3, b.ink.line, 0.22, 0);
        if (h > 0) {
            b.panel(.{ .x = x, .w = w, .y = b.h - h, .h = h }, 3, b.ink.accent, 0.84, 0);
            b.panel(.{ .x = x, .w = w, .y = b.h - h, .h = @min(h, 6) }, 2, b.ink.trace, 1, 0);
        }
    }
    const pos = c.get(c.request(), "position");
    if (c.get(pos, "t")) |cursor| {
        const x = (c.scalar(cursor) - start) * b.w / duration;
        b.stroke(.{ .x = x }, .{ .x = x, .y = b.h }, b.ink.selected, 1, 2);
    }
    const limit = b.h * (1 - power);
    b.stroke(.{ .y = limit }, .{ .x = b.w, .y = limit }, b.ink.trace, 1, 2);
    const targets = b.targets(c) orelse return null;
    if (!targets.add(.{ .key = "/power", .action = "set", .rect = b.bounds(), .label = "峰值亮度", .unit = "%", .value = c.get(values, "power") })) return null;
    return targets.withPlot(.{ .rect = b.bounds(), .a = start, .b = start + duration });
}

export fn ct_interact(raw: *ct.CT, values: Value, _: Value, event: Value, gesture: Value) Value {
    const c = ct.Call{ .raw = raw };
    const reply = c.object() orelse return null;
    var g = gesture;
    if (c.matches(event, "phase", "down")) {
        g = c.object() orelse return null;
        c.put(g, "height", c.get(event, "height"));
        c.put(reply, "gesture", g);
    }
    const next = c.clone(values) orelse return null;
    const fraction = 1 - c.number(event, "y") / c.number(g, "height");
    if (!c.putNumber(next, "power", 100 * @max(0, @min(1, fraction)))) return null;
    c.put(reply, "values", next);
    return reply;
}
