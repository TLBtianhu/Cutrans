const ct = @import("cutrans");

// The gauge reports its planar distance to a sample in local metres.
export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const dx = c.number(c.request(), "east") - c.number(values, "east");
    const dy = c.number(c.request(), "north") - c.number(values, "north");
    const out = c.object() orelse return null;
    if (!c.putNumber(out, "metres", @sqrt(dx * dx + dy * dy))) return null;
    return out;
}
