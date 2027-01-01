const ct = @import("cutrans");

export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const rows = c.get(values, "rolls");
    const keys = c.selectKeys("/rolls", c.request()) orelse return null;
    const out = c.array() orelse return null;
    for (0..c.count(keys)) |i| {
        const key = c.at(keys, i);
        const row = c.byKey(rows, c.text(key) orelse return null) orelse return null;
        const n = c.number(row, "count");
        if (n < 0) return c.fail("所选纸张还未盘点");
        const lot = c.object() orelse return null;
        c.put(lot, "key", key);
        if (!c.putNumber(lot, "sheets", n)) return null;
        c.append(out, lot);
    }
    return out;
}
