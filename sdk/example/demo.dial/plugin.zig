const ct = @import("cutrans");
const Value = ct.Value;

extern fn dial_scale(value: f64, factor: f64) f64;

export fn ct_render(raw: *ct.CT, values: Value) Value {
    const c = ct.Call{ .raw = raw };
    const amount = c.number(values, "amount");
    const percent = c.matches(c.request(), "unit", "percent");
    const out = c.object() orelse return null;
    if (!c.putNumber(out, "fraction", amount)) return null;
    if (!c.putNumber(out, "reading", dial_scale(amount, if (percent) 100 else 1))) return null;
    return out;
}

fn withAmount(c: ct.Call, values: Value, amount: f64) Value {
    const next = c.clone(values) orelse return null;
    if (!c.putNumber(next, "amount", amount)) return null;
    return next;
}

export fn ct_action(raw: *ct.CT, name: ct.String, values: Value, args: Value) Value {
    const c = ct.Call{ .raw = raw };
    if (!ct.equal(name, "set")) return c.fail("未知动作");
    return withAmount(c, values, c.number(args, "value"));
}

fn paint(c: ct.Call, projection: Value, guides: bool) Value {
    const width = c.number(c.request(), "width");
    const w: usize = @intFromFloat(width);
    const h: usize = @intFromFloat(c.number(c.request(), "height"));
    const edge: usize = @intFromFloat(width * c.number(projection, "fraction"));
    const out = c.buffer(w * h * 4) orelse return null;
    for (0..h) |y| {
        for (0..w) |x| {
            const color: [4]u8 = if (guides and x == w / 2)
                .{ 255, 216, 99, 255 }
            else if (x < edge)
                .{ 22, 188, 153, 255 }
            else
                .{ 33, 42, 58, 255 };
            out.bytes[(y * w + x) * 4 ..][0..4].* = color;
        }
    }
    return out.value;
}

export fn ct_play(raw: *ct.CT, projection: Value) Value {
    return paint(.{ .raw = raw }, projection, false);
}

export fn ct_draw(raw: *ct.CT, _: Value, view: Value) Value {
    const c = ct.Call{ .raw = raw };
    const projection = c.preview() orelse return null;
    return paint(c, projection, c.number(view, "guides") != 0);
}

export fn ct_interact(raw: *ct.CT, values: Value, _: Value, event: Value, gesture: Value) Value {
    const c = ct.Call{ .raw = raw };
    const reply = c.object() orelse return null;
    var start = gesture;
    if (c.matches(event, "phase", "down")) {
        start = c.object() orelse return null;
        c.put(start, "span", c.get(event, "width"));
        c.put(reply, "gesture", start);
    }
    const span = c.number(start, "span");
    if (span <= 0) return c.fail("缺少按下时的画幅");
    const next = withAmount(c, values, c.number(event, "x") / span) orelse return null;
    c.put(reply, "values", next);
    return reply;
}
