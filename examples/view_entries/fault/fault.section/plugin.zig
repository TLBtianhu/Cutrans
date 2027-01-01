const ct = @import("cutrans");

// Upward displacement is positive. Only the public upstream elevation is needed.
export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const base: u64 = @intFromFloat(c.number(values, "base"));
    var altitude = c.number(values, "slip");
    if (base != 0) altitude += c.number(c.read(base, null) orelse return null, "meters");
    const result = c.object() orelse return null;
    if (!c.putNumber(result, "meters", altitude)) return null;
    return result;
}
