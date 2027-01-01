const ct = @import("cutrans");

// y = 4 H (x/L) (1 - x/L). Report the complete profile and its integral.
export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const span = c.number(values, "span");
    const rise = c.number(values, "rise");
    const profile = c.object() orelse return null;
    if (!c.putNumber(profile, "span", span) or
        !c.putNumber(profile, "rise", rise) or
        !c.putNumber(profile, "area", 2 * span * rise / 3) or
        !c.putNumber(profile, "slopeAtStart", 4 * rise / span)) return null;
    return profile;
}
