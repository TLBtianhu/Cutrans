const ct = @import("cutrans");
const V = ct.Value;

pub fn text(c: ct.Call, o: V, k: ct.String) []const u8 {
    return c.slice(c.get(o, k)) orelse "";
}

/// The part of the request this source understands. Only ct.av has a signal.
pub fn read(c: ct.Call, id: u64, part: [*:0]const u8) V {
    const format = c.format(id) orelse return null;
    const av = ct.equal(format, "ct.av");
    const ask = c.clone(c.request());
    if (ask == null) return null;
    // Distortions and neighbourhood effects can sample anywhere in the frame.
    c.put(ask, "region", null);
    c.put(ask, "signal", if (av) c.str(part) else null);
    const value = c.read(id, ask);
    return if (av) c.get(value, part) else value;
}
pub fn bytes(c: ct.Call, v: V, size: usize) ?[]const u8 {
    const data = c.data(v) orelse return null;
    return if (data.len == size) data else null;
}
