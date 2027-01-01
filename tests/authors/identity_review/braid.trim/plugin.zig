const ct = @import("cutrans");

export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const loss = c.number(values, "loss");
    const rows = c.read(@intFromFloat(c.number(values, "input")), c.request()) orelse return null;
    const out = c.array() orelse return null;
    for (0..c.count(rows)) |i| {
        const src = c.at(rows, i);
        const row = c.object() orelse return null;
        c.put(row, "$id", c.get(src, "$id") orelse return c.fail("带卷缺少键"));
        const mm = c.get(src, "mm") orelse return c.fail("带卷缺少长度");
        if (!c.putNumber(row, "mm", @max(0, c.scalar(mm) - loss))) return null;
        c.append(out, row);
    }
    return out;
}
