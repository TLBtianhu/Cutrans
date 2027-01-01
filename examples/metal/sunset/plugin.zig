const ct = @import("cutrans");

extern fn atelierSky(raw: *ct.CT, sun: u32) ct.Value;

export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    return atelierSky(raw, @intFromFloat(c.number(values, "sun")));
}
