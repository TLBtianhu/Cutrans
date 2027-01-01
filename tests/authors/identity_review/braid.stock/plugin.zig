const ct = @import("cutrans");

export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const stock = c.get(values, "stock");
    const keys = c.selectKeys("/stock", c.request()) orelse return null;
    const lengths = c.array() orelse return null;
    for (0..c.count(keys)) |i| {
        const key = c.at(keys, i);
        const roll = c.byKey(stock, c.text(key) orelse return null) orelse return null;
        const row = c.object() orelse return null;
        c.put(row, "$id", key);
        c.put(row, "mm", c.get(roll, "length"));
        c.append(lengths, row);
    }
    return lengths;
}
