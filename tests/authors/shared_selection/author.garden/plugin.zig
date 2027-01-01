const ct = @import("cutrans");
const Canvas = ct.Canvas;
const Value = ct.Value;

export fn ct_render(raw: *ct.CT, values: Value) Value {
    const c = ct.Call{ .raw = raw };
    const beds = c.get(values, "beds");
    const levels = c.object() orelse return null;
    for (0..c.count(beds)) |i| {
        const bed = c.at(beds, i);
        const id = c.text(c.get(bed, "$id")) orelse return null;
        c.put(levels, id, c.get(bed, "water"));
    }
    return levels;
}

fn tank(w: f64, h: f64, n: usize, i: usize) Canvas.Rect {
    const step = w / @as(f64, @floatFromInt(n));
    const gap = @min(6, step / 8, h / 8);
    return .{ .x = step * @as(f64, @floatFromInt(i)) + gap, .y = gap, .w = step - 2 * gap, .h = h - 2 * gap };
}

export fn ct_draw(raw: *ct.CT, values: Value, view: Value) Value {
    const c = ct.Call{ .raw = raw };
    const b = Canvas.init(c) orelse return null;
    const targets = b.targets(c) orelse return null;
    const beds = c.get(values, "beds");
    const n = c.count(beds);
    for (0..n) |i| {
        const bed = c.at(beds, i);
        const id = c.get(bed, "$id");
        const selected = c.matches(view, "bed", c.slice(id) orelse return null);
        const r = tank(b.w, b.h, n, i);
        b.panel(r, 3, b.ink.lane, 1, 0);
        const level = c.number(bed, "water") * r.h / 100;
        if (level > 0) b.panel(.{ .x = r.x, .y = r.y + r.h - level, .w = r.w, .h = level }, 3, b.ink.info, 0.65, 0);
        if (c.number(view, "grid") != 0) {
            for (1..4) |j| {
                const y = r.y + r.h * @as(f64, @floatFromInt(j)) / 4;
                b.stroke(.{ .x = r.x, .y = y }, .{ .x = r.x + r.w, .y = y }, b.ink.major, 1, 1);
            }
        }
        b.panel(r, 3, if (selected) b.ink.selected else b.ink.line, 1, if (selected) 3 else 1);
        if (!targets.add(.{
            .key = c.text(id) orelse return null,
            .action = "select",
            .rect = r,
            .value = c.boolean(selected) orelse return null,
        })) return null;
    }
    return targets.output();
}

export fn ct_interact(raw: *ct.CT, values: Value, view: Value, event: Value, _: Value) Value {
    const c = ct.Call{ .raw = raw };
    const reply = c.object() orelse return null;
    // Only down chooses a bed. Dragging across a neighbour never retargets the draft.
    if (!c.matches(event, "phase", "down")) return reply;
    const p = Canvas.point(c, event);
    const beds = c.get(values, "beds");
    const n = c.count(beds);
    const w = c.number(event, "width") / c.scale();
    const h = c.number(event, "height") / c.scale();
    for (0..n) |i| {
        if (!Canvas.hitRect(p, tank(w, h, n, i))) continue;
        const id = c.get(c.at(beds, i), "$id") orelse return null;
        if (c.matches(view, "bed", c.slice(id) orelse return null)) return reply;
        const next = c.clone(view) orelse return null;
        c.put(next, "bed", id);
        if (!c.putText(next, "plant", "")) return null;
        c.put(reply, "view", next);
        break;
    }
    return reply;
}
