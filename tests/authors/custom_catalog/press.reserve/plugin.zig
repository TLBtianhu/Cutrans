const ct = @import("cutrans");

export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const rows = c.read(@intFromFloat(c.number(values, "rack")), c.request()) orelse return null;
    const hold = c.number(values, "hold");
    const out = c.array() orelse return null;
    for (0..c.count(rows)) |i| {
        const row = c.at(rows, i);
        const next = c.clone(row) orelse return null;
        if (!c.putNumber(next, "sheets", @max(0, c.number(row, "sheets") - hold))) return null;
        c.append(out, next);
    }
    return out;
}
