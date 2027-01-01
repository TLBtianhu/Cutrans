const ct = @import("cutrans");
const Value = ct.Value;

// The same similarity transform serves projection queries and navigation.
fn transform(c: ct.Call, row: Value, p: Value, reverse: bool) Value {
    const q = c.object() orelse return null;
    const k = c.number(row, "ratio");
    inline for (.{ "east", "north" }, .{ "dx", "dy" }) |axis, offset| {
        const a = c.number(p, axis);
        const t = c.number(row, offset);
        if (!c.putNumber(q, axis, if (reverse) (a - t) / k else a * k + t)) return null;
    }
    return q;
}

export fn ct_render(raw: *ct.CT, values: Value) Value {
    const c = ct.Call{ .raw = raw };
    const tiles = c.get(values, "tiles");
    var best: ?f64 = null;
    for (0..c.count(tiles)) |i| {
        const tile = c.at(tiles, i);
        const id: u64 = @intFromFloat(c.number(tile, "source"));
        if (id == 0) continue;
        const q = transform(c, tile, c.request(), false) orelse return null;
        const sample = c.read(id, q) orelse return null;
        if (c.get(sample, "metres") != null) {
            const d = c.number(sample, "metres") / c.number(tile, "ratio");
            if (best == null or d < best.?) best = d;
        }
    }
    const out = c.object() orelse return null;
    if (best) |d| {
        if (!c.putNumber(out, "metres", d)) return null;
    }
    return out;
}

export fn ct_locate(raw: *ct.CT, values: Value) Value {
    const c = ct.Call{ .raw = raw };
    const request = c.request();
    var path = raw.text.?(c.get(request, "path"));
    const row = c.pathRow(values, &path, "tiles");
    if (row == null or !ct.equal(path, "/source")) return c.fail("图幅引用已失效");
    const hits = c.array() orelse return null;
    const pos = c.get(request, "position");
    if (c.get(request, "branch") != null or c.kind(c.get(pos, "east")) != ct.abi.CT_NUMBER or
        c.kind(c.get(pos, "north")) != ct.abi.CT_NUMBER) return hits;
    const point = transform(c, row, pos, c.number(request, "reverse") != 0) orelse return null;
    c.append(hits, c.locationHit(point) orelse return null);
    return hits;
}
