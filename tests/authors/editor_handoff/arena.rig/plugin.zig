const ct = @import("cutrans");

fn emit(c: ct.Call, spots: ct.Value, row: ct.Value) bool {
    const lamp = c.object() orelse return false;
    c.put(lamp, "key", c.get(row, "$id"));
    c.put(lamp, "percent", c.get(row, "percent"));
    c.append(spots, lamp);
    return true;
}

export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const lamps = c.get(values, "lamps");
    const key = c.text(c.get(c.request(), "spot")) orelse "";
    const out = c.object() orelse return null;
    const spots = c.array() orelse return null;
    if (ct.equal(key, "")) {
        for (0..c.count(lamps)) |i| {
            if (!emit(c, spots, c.at(lamps, i))) return null;
        }
    } else {
        const lamp = c.byKey(lamps, key) orelse return c.fail("找不到这个灯位");
        if (!emit(c, spots, lamp)) return null;
    }
    c.put(out, "spots", spots);
    return out;
}
