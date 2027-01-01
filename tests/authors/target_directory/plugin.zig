const ct = @import("cutrans");
const Canvas = ct.Canvas;
const V = ct.Value;

// 24 seats per row, aisles between banks of eight. Both draw and hit-test use points.
fn seat(w: f64, h: f64, i: usize) Canvas.Rect {
    const col = i % 24;
    const x: f64 = @floatFromInt(col + col / 8);
    const y: f64 = @floatFromInt(i / 24);
    const dx = w / 27;
    const dy = h / 22;
    return .{ .x = (x + 0.62) * dx, .y = (y + 1.48) * dy, .w = 0.76 * dx, .h = 0.75 * dy };
}

export fn ct_render(raw: *ct.CT, values: V) V {
    const c = ct.Call{ .raw = raw };
    const slots = c.get(values, "seats");
    const size = c.count(slots);
    var free = size;
    for (0..size) |i| {
        if (c.number(c.at(slots, i), "taken") != 0) free -= 1;
    }
    const out = c.object() orelse return null;
    if (!c.putNumber(out, "free", @floatFromInt(free))) return null;
    return out;
}

export fn ct_draw(raw: *ct.CT, values: V, _: V) V {
    const c = ct.Call{ .raw = raw };
    const b = Canvas.init(c) orelse return null;
    const t = b.targets(c) orelse return null;
    const slots = c.get(values, "seats");
    b.panel(.{ .x = b.w * 0.24, .y = b.h * 0.02, .w = b.w * 0.52, .h = b.h * 0.02 }, 2, 0x687994, 1, 0);
    for (0..c.count(slots)) |i| {
        const row = c.at(slots, i);
        const r = seat(b.w, b.h, i);
        const taken = c.number(row, "taken") != 0;
        b.panel(r, @min(r.w, r.h) * 0.22, if (taken) 0xd05b34 else 0x279c91, 1, 0);
        if (taken) b.stroke(.{ .x = r.x + r.w * 0.25, .y = r.y + r.h * 0.5 }, .{ .x = r.x + r.w * 0.75, .y = r.y + r.h * 0.5 }, 0xffffff, 1, 1.5);
        if (!t.add(.{
            .key = c.text(c.get(row, "$id")) orelse return null,
            .action = "toggle",
            .rect = r,
            .value = c.get(row, "taken"),
        })) return null;
    }
    return t.output();
}

export fn ct_interact(raw: *ct.CT, values: V, _: V, event: V, gesture: V) V {
    const c = ct.Call{ .raw = raw };
    const out = c.object() orelse return null;
    const slots = c.get(values, "seats");
    if (c.matches(event, "phase", "down")) {
        const p = Canvas.point(c, event);
        const w = c.number(event, "width") / c.scale();
        const h = c.number(event, "height") / c.scale();
        for (0..c.count(slots)) |i| {
            if (!Canvas.hitRect(p, seat(w, h, i))) continue;
            const start = c.object() orelse return null;
            c.put(start, "seat", c.get(c.at(slots, i), "$id"));
            c.put(out, "gesture", start);
            break;
        }
    } else if (c.matches(event, "phase", "up")) {
        const key = c.text(c.get(gesture, "seat")) orelse return out;
        const prev = c.byKey(slots, key) orelse return c.fail("座位已移除");
        const changed = c.clone(prev) orelse return null;
        if (!c.putBool(changed, "taken", c.number(prev, "taken") == 0)) return null;
        const rows = c.clone(slots) orelse return null;
        c.setByKey(rows, key, changed);
        const next = c.clone(values) orelse return null;
        c.put(next, "seats", rows);
        c.put(out, "values", next);
    }
    return out;
}
