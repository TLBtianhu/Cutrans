const ct = @import("cutrans");

// 空表没有重心。只有至少一颗星时才交付坐标。
export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const stars = c.get(values, "stars") orelse return null;
    const out = c.object() orelse return null;
    var flux: f64 = 0;
    var x: f64 = 0;
    var y: f64 = 0;
    for (0..c.count(stars)) |i| {
        const star = c.at(stars, i) orelse return null;
        const weight = c.number(star, "flux");
        flux += weight;
        x += weight * c.number(star, "x");
        y += weight * c.number(star, "y");
    }
    if (!c.putNumber(out, "flux", flux)) return null;
    if (flux > 0) {
        if (!c.putNumber(out, "x", x / flux) or !c.putNumber(out, "y", y / flux)) return null;
    }
    return out;
}
