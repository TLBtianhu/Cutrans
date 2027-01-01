const ct = @import("cutrans");
const Value = ct.Value;

fn distance(c: ct.Call, row: Value, position: Value, reverse: bool) Value {
    const p = c.object() orelse return null;
    const start = c.number(row, "start");
    if (!c.putNumber(p, "metres", c.number(position, "metres") + (if (reverse) start else -start))) return null;
    return p;
}

export fn ct_render(raw: *ct.CT, values: Value) Value {
    const c = ct.Call{ .raw = raw };
    const q = c.request();
    if (c.count(c.get(values, "arms")) == 0) {
        const sample = c.object() orelse return null;
        c.put(sample, "code", c.get(values, "code"));
        c.put(sample, "metres", c.get(q, "metres"));
        return sample;
    }
    const key = c.text(c.get(q, "arm")) orelse return null;
    const row = c.byKey(c.get(values, "arms"), key) orelse return c.fail("missing arm");
    return c.read(@intFromFloat(c.number(row, "source")), distance(c, row, q, false));
}

export fn ct_locate(raw: *ct.CT, values: Value) Value {
    const c = ct.Call{ .raw = raw };
    const q = c.request();
    var path = raw.text.?(c.get(q, "path"));
    const row = c.pathRow(values, &path, "arms") orelse return c.fail("missing arm");
    if (!ct.equal(path, "/source")) return c.fail("unknown reference");
    const result = c.array() orelse return null;
    const p = c.get(q, "position");
    if (c.get(p, "metres") != null and c.get(q, "branch") == null) {
        const next = distance(c, row, p, c.number(q, "reverse") != 0) orelse return null;
        c.append(result, c.locationHit(next));
    }
    return result;
}
