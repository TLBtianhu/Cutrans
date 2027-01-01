const ct = @import("cutrans");

export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const ticket = c.object() orelse return null;
    const key = c.get(values, "roll");
    c.put(ticket, "roll", key);
    if (c.matches(values, "roll", "")) return ticket;

    // Only the selected roll is needed. Never infer its identity from the pattern or order.
    const query = c.object() orelse return null;
    const keys = c.array() orelse return null;
    c.append(keys, key);
    c.put(query, "keys", keys);
    const rows = c.read(@intFromFloat(c.number(values, "input")), query) orelse return null;
    const selected = c.byKey(rows, c.text(key) orelse return null) orelse return c.fail("找不到选用的带卷");
    const mm = c.scalar(c.get(selected, "mm") orelse return c.fail("带卷缺少长度"));
    const piece = c.number(values, "piece");
    const count = @floor(mm / piece);
    if (!c.putNumber(ticket, "usableMm", mm) or
        !c.putNumber(ticket, "pieces", count) or
        !c.putNumber(ticket, "scrapMm", mm - count * piece)) return null;
    return ticket;
}
