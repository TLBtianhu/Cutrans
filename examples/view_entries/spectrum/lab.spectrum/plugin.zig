const ct = @import("cutrans");
const Canvas = ct.Canvas;
const Value = ct.Value;

fn geometry(c: ct.Call, b: Canvas, view: Value) Canvas.Plot {
    const pad = c.number(view, "inset");
    const left = @min(42 + pad, 0.26 * b.w);
    const right = @min(16 + pad, 0.18 * b.w);
    const top = @min(40 + pad * 0.5, 0.25 * b.h);
    const bottom = @min(32 + pad * 0.5, 0.22 * b.h);
    const reverse = c.number(view, "reverse") != 0;
    const low = c.number(view, "low");
    const high = c.number(view, "high");
    return .{
        .rect = .{ .x = left, .y = top, .w = b.w - left - right, .h = b.h - top - bottom },
        .mapping = .log,
        .a = if (reverse) high else low,
        .b = if (reverse) low else high,
    };
}

fn dbAxis(r: Canvas.Rect) Canvas.Axis {
    return .{ .a = -84, .b = 0, .start = r.y + r.h, .end = r.y };
}

export fn ct_interact(raw: *ct.CT, values: Value, view: Value, event: Value, gesture: Value) Value {
    const c = ct.Call{ .raw = raw };
    const reply = c.object() orelse return null;
    const plot = Canvas.Plot.read(c, event) orelse return reply;
    const hz = plot.axis() orelse return reply;
    const p = Canvas.point(c, event);
    if (c.matches(event, "phase", "down")) {
        if (!Canvas.hitRect(p, plot.rect)) return reply;
        const g = c.object() orelse return null;
        c.put(g, "mode", c.get(view, "mode") orelse return null);
        c.put(reply, "gesture", g);
    } else if (c.get(gesture, "mode") == null) return reply;
    if (!Canvas.hitRect(p, plot.rect)) return reply;
    const freq = @max(20, @min(20000, hz.unmap(p.x)));
    const state = c.clone(view) orelse return null;
    if (!c.putNumber(state, "probe", freq)) return null;
    c.put(reply, "view", state);
    if (c.matches(if (c.matches(event, "phase", "down")) view else gesture, "mode", "tune")) {
        const updated = c.clone(values) orelse return null;
        if (!c.putNumber(updated, "frequency", freq) or
            !c.putNumber(updated, "level", @max(-84, @min(0, dbAxis(plot.rect).unmap(p.y))))) return null;
        c.put(reply, "values", updated);
    }
    return reply;
}

fn readDb(c: ct.Call, db: Value, step: f64, freq: f64) f64 {
    const idx = freq / step;
    const i: usize = @intFromFloat(idx);
    const u = idx - @floor(idx);
    return (1 - u) * c.scalar(c.at(db, i)) + u * c.scalar(c.at(db, i + 1));
}

export fn ct_draw(raw: *ct.CT, values: Value, view: Value) Value {
    const c = ct.Call{ .raw = raw };
    const b = Canvas.init(c) orelse return null;
    const plot = geometry(c, b, view);
    const r = plot.rect;
    const hz = plot.axis() orelse return null;
    const db = dbAxis(r);
    const source = c.preview() orelse return null;
    const levels = c.get(source, "db") orelse return null;
    const step = c.number(source, "stepHz");
    if (step != 23.4375 or c.count(levels) != 1025) return c.fail("需要 48 kHz 的 2048 点单边谱");
    const probe = c.number(view, "probe");
    const tuning = c.matches(view, "mode", "tune");
    b.panel(r, 3, b.ink.lane, 1, 0);
    for (0..8) |i| b.tickAt(r, db, @as(f64, @floatFromInt(i)) * -12, .y, false);
    for ([_]f64{ 20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000 }) |tick| {
        b.tickAt(r, hz, tick, .x, tick == 1000);
    }
    var trace: [4096]f32 = undefined;
    const n: usize = @intFromFloat(@min(trace.len, @ceil(r.w * b.k)));
    const dx = r.w / @as(f64, @floatFromInt(n));
    for (0..n) |i| {
        const f = hz.unmap(r.x + (@as(f64, @floatFromInt(i)) + 0.5) * dx);
        trace[i] = @floatCast(db.map(@max(-84, @min(0, readDb(c, levels, step, f)))));
    }
    b.plot(r.x, dx, trace[0..n], r.y + r.h, b.ink.accent, 1.5, 0.15);
    const t = b.targets(c) orelse return null;
    if (!t.add(.{
        .key = if (tuning) "/frequency" else "/probe",
        .action = if (tuning) "tune" else "inspect",
        .rect = r,
        .unit = "Hz",
        .value = if (tuning) c.get(values, "frequency") else c.get(view, "probe"),
    })) return null;
    const point = Canvas.Point{
        .x = hz.map(probe),
        .y = db.map(@max(-84, @min(0, readDb(c, levels, step, probe)))),
    };
    if (point.x >= r.x and point.x <= r.x + r.w) {
        b.stroke(.{ .x = point.x, .y = r.y }, .{ .x = point.x, .y = r.y + r.h }, b.ink.selected, 0.85, 1.5);
        b.node(point, 5, true);
    }
    if (tuning) {
        const drive = Canvas.Point{ .x = hz.map(c.number(values, "frequency")), .y = db.map(c.number(values, "level")) };
        if (Canvas.hitRect(drive, r)) b.node(drive, 6, false);
    }
    @import("labels.zig").draw(b, r, hz, db, probe, readDb(c, levels, step, probe));
    return t.withPlot(plot);
}
