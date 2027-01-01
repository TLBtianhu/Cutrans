//! The input and output track collections have independent stable keys.
const ct = @import("cutrans");

pub fn track(c: ct.Call, values: ct.Value) ct.Value {
    var path: [*c]const u8 = c.text(c.get(c.request(), "path")) orelse return null;
    const row = c.pathRow(values, &path, "tracks") orelse return null;
    return if (ct.equal(path, "/source")) row else null;
}

pub fn position(c: ct.Call, t: f64, published: ct.Value, selected: ct.Value) ct.Value {
    const q = c.request();
    const back = c.number(q, "reverse") != 0;
    const items = c.array() orelse return null;
    // This mapping has one unnamed branch.
    if ((c.slice(c.get(q, "branch")) orelse @as([]const u8, "")).len != 0) return items;
    if (c.get(q, "member") != null) {
        const expected = c.slice(c.locationKey(q, "tracks")) orelse return items;
        const input = c.text(if (back) selected else published) orelse return items;
        if (!ct.equal(input, expected)) return items;
    }
    const output = if (back) published else selected;
    const pos = ct.MediaLocation.at(c, t) orelse return null;
    if ((c.slice(output) orelse @as([]const u8, "")).len != 0)
        c.put(pos, "member", c.locationMember("tracks", output) orelse return null);
    c.append(items, pos);
    return items;
}
