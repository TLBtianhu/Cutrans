const ct = @import("cutrans");

export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const upstream = c.read(@intFromFloat(c.number(values, "input")), null) orelse return null;
    const spots = c.get(upstream, "spots") orelse return c.fail("缺少灯阵投影");
    const key = c.slice(c.get(values, "spot")) orelse return c.fail("尚未选定灯位");
    for (0..c.count(spots)) |i| {
        const lamp = c.at(spots, i);
        if (!c.matches(lamp, "key", key)) continue;
        const adjusted = c.clone(lamp) orelse return null;
        const percent = c.number(lamp, "percent") * c.number(values, "trim") / 100;
        if (!c.putNumber(adjusted, "percent", percent)) return null;
        const result = c.clone(spots) orelse return null;
        c.set(result, i, adjusted);
        const out = c.object() orelse return null;
        c.put(out, "spots", result);
        return out;
    }
    return upstream;
}
