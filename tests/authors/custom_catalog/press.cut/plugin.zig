const ct = @import("cutrans");

export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const rows = c.read(@intFromFloat(c.number(values, "supply")), c.request()) orelse return null;
    const factor = c.number(values, "yield");
    const out = c.array() orelse return null;
    for (0..c.count(rows)) |i| {
        const row = c.at(rows, i);
        const next = c.clone(row) orelse return null;
        const total = c.number(row, "sheets") * factor;
        if (total > 9007199254740991) return c.fail("裁切数量超出精确计数范围");
        if (!c.putNumber(next, "sheets", total)) return null;
        c.append(out, next);
    }
    return out;
}
