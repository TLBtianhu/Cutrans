const ct = @import("cutrans");

// A single sweep of the beacon. The public output is instantaneous brightness in percent.
export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const dt = c.number(c.request(), "t") - c.number(values, "peak");
    const fraction = @max(0, 1 - @abs(dt) / c.number(values, "fade"));
    const result = c.object() orelse return null;
    if (!c.putNumber(result, "light", fraction * c.number(values, "power"))) return null;
    return result;
}
