const ct = @import("cutrans");
const Canvas = ct.Canvas;
const Value = ct.Value;

const columns = 48;
const rows = 28;

export fn ct_render(raw: *ct.CT, values: Value) Value {
    const c = ct.Call{ .raw = raw };
    const out = c.object() orelse return null;
    if (!c.putNumber(out, "columns", columns)) return null;
    c.put(out, "knots", c.get(values, "knots"));
    return out;
}

// The seed is a recipe for ordinary editable knots. No view state enters the pattern.
fn dyeAt(x: f64, y: f64) f64 {
    const ripple = @sin(x * 0.20 + y * 0.14) * 1.7 + @sin(x * 0.38) * 0.75;
    const depth = y - ripple;
    const dx = x - 32;
    const dy = y - 8;
    if (depth < 13) {
        if (dx * dx + dy * dy < 24) return 98 - y;
        return 51 + y * 1.4;
    }
    if (depth < 14) return 74;
    if (depth < 18) return 38;
    if (depth < 19) return 60;
    if (depth < 23) return 24;
    if (depth < 24) return 51;
    return 8;
}

export fn ct_action(raw: *ct.CT, name: ct.String, values: Value, _: Value) Value {
    const c = ct.Call{ .raw = raw };
    if (!ct.equal(name, "weave")) return c.fail("未知动作");
    if (c.count(c.get(values, "knots")) != 0) return c.fail("只能在空织机上生成图案");
    const knots = c.array() orelse return null;
    for (0..rows) |y| {
        for (0..columns) |x| {
            const knot = c.object() orelse return null;
            const tone = dyeAt(@floatFromInt(x), @floatFromInt(y));
            const grain: f64 = @floatFromInt((x * 29 + y * 7 + x * y) % 7);
            if (!c.putBool(knot, "warp", (x + y) % 2 == 0) or
                !c.putNumber(knot, "dye", @round(tone) + grain - 3)) return null;
            c.append(knots, knot);
        }
    }
    const next = c.clone(values) orelse return null;
    c.put(next, "knots", knots);
    return next;
}

// Boundaries overlap by 1/4 pitch. Every target center hits only its own knot.
fn rect(w: f64, h: f64, index: usize) Canvas.Rect {
    const pitch = @min(w / (columns + 1), h / (rows + 1));
    const col: f64 = @floatFromInt(index % columns);
    const row: f64 = @floatFromInt(index / columns);
    return .{
        .x = (w - (columns + 1) * pitch) / 2 + (col + 0.375) * pitch,
        .y = (h - (rows + 1) * pitch) / 2 + (row + 0.375) * pitch,
        .w = 1.25 * pitch,
        .h = 1.25 * pitch,
    };
}

fn shade(dye: f64) u32 {
    const colors = [_]u32{ 0x13294b, 0x155985, 0x178b9a, 0x51c1b4, 0xc5e4bd, 0xffda84, 0xef7b39, 0xb72d4e };
    const t = dye * 0.07;
    const i = @min(6, @as(usize, @intFromFloat(t)));
    const k: u32 = @intFromFloat((t - @as(f64, @floatFromInt(i))) * 256);
    var color: u32 = 0;
    inline for (.{ 0, 8, 16 }) |s| {
        const a = (colors[i] >> s) & 255;
        const b = (colors[i + 1] >> s) & 255;
        color |= ((a * (256 - k) + b * k) / 256) << s;
    }
    return color;
}

export fn ct_draw(raw: *ct.CT, values: Value, view: Value) Value {
    const c = ct.Call{ .raw = raw };
    const b = Canvas.init(c) orelse return null;
    const targets = b.targets(c) orelse return null;
    const knots = c.get(values, "knots");
    var selected: ?Canvas.Rect = null;
    for (0..c.count(knots)) |i| {
        const knot = c.at(knots, i) orelse return null;
        const key = c.text(c.get(knot, "$id")) orelse return null;
        const warp = c.number(knot, "warp") != 0;
        const r = rect(b.w, b.h, i);
        const w = r.w * @as(f64, if (warp) 0.62 else 0.81);
        const h = r.h * @as(f64, if (warp) 0.81 else 0.62);
        const inset = Canvas.Rect{ .x = r.x + (r.w - w) / 2, .y = r.y + (r.h - h) / 2, .w = w, .h = h };
        b.panel(inset, @min(w, h) * 0.32, shade(c.number(knot, "dye")), 1, 0);
        if (c.matches(knot, "$id", c.slice(c.get(view, "knot")) orelse "")) selected = r;
        if (!targets.add(.{
            .key = key,
            .action = if (warp) "dyeWarp" else "dyeWeft",
            .label = if (warp) "经线" else "纬线",
            .unit = "%",
            .value = c.get(knot, "dye"),
            .rect = r,
        })) return null;
    }
    if (selected) |r| {
        const edge = @min(r.w / 8, 3);
        b.panel(r, edge, 0x101829, 1, edge);
        b.panel(r, edge, 0xffffff, 1, edge * 0.48);
    }
    return targets.output();
}

export fn ct_interact(raw: *ct.CT, values: Value, view: Value, event: Value, gesture: Value) Value {
    const c = ct.Call{ .raw = raw };
    const out = c.object() orelse return null;
    const knots = c.get(values, "knots");
    const p = Canvas.point(c, event);
    if (c.matches(event, "phase", "down")) {
        const w = c.number(event, "width") / c.scale();
        const h = c.number(event, "height") / c.scale();
        // Later knots are on top. Never hand a press off to a neighbor during a drag.
        var i = c.count(knots);
        while (i > 0) {
            i -= 1;
            if (!Canvas.hitRect(p, rect(w, h, i))) continue;
            const row = c.at(knots, i) orelse return null;
            const key = c.get(row, "$id") orelse return null;
            const next = c.clone(view) orelse return null;
            c.put(next, "knot", key);
            c.put(out, "view", next);
            const start = c.object() orelse return null;
            c.put(start, "key", key);
            c.put(start, "dye", c.get(row, "dye"));
            if (!c.putNumber(start, "y", p.y)) return null;
            c.put(out, "gesture", start);
            break;
        }
    } else if (c.text(c.get(gesture, "key"))) |key| {
        const row = c.byKey(knots, key) orelse return c.fail("线结已移除");
        const dye = @max(0, @min(100, c.number(gesture, "dye") + @round(c.number(gesture, "y") - p.y)));
        if (dye == c.number(row, "dye")) return out;
        const copy = c.clone(row) orelse return null;
        if (!c.putNumber(copy, "dye", dye)) return null;
        const changed = c.clone(knots) orelse return null;
        c.setByKey(changed, key, copy);
        const next = c.clone(values) orelse return null;
        c.put(next, "knots", changed);
        c.put(out, "values", next);
    }
    return out;
}
