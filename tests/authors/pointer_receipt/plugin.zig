const ct = @import("cutrans");
const Value = ct.Value;

export fn ct_render(raw: *ct.CT, values: Value) Value {
    const c = ct.Call{ .raw = raw };
    const out = c.object() orelse return null;
    if (!c.putNumber(out, "percent", c.number(values, "position") * 100)) return null;
    return out;
}

export fn ct_draw(raw: *ct.CT, values: Value, _: Value) Value {
    const c = ct.Call{ .raw = raw };
    const width = c.number(c.request(), "width");
    const w: usize = @intFromFloat(width);
    const h: usize = @intFromFloat(c.number(c.request(), "height"));
    const edge: usize = @intFromFloat(width * c.number(values, "position"));
    const pixels = c.buffer(w * h * 4) orelse return null;
    for (0..w * h) |i| {
        pixels.bytes[4 * i ..][0..4].* = if (i % w < edge) .{ 0, 180, 140, 255 } else .{ 20, 30, 40, 255 };
    }
    return pixels.value;
}

export fn ct_interact(raw: *ct.CT, values: Value, _: Value, event: Value, _: Value) Value {
    const c = ct.Call{ .raw = raw };
    const out = c.object() orelse return null;
    const next = c.clone(values) orelse return null;
    if (!c.putNumber(next, "position", c.number(event, "x") / c.number(event, "width"))) return null;
    c.put(out, "values", next);
    return out;
}
