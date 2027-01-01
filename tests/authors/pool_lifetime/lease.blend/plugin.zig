const ct = @import("cutrans");
const std = @import("std");
const input = @import("input");

export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const s = input.sample(c, values) orelse return null;
    const v = (s.linear[0] + s.linear[1]) / 2;
    const mixed = if (v <= 0.0031308) 12.92 * v else 1.055 * std.math.pow(f64, v, 1.0 / 2.4) - 0.055;
    return input.result(c, s, "mixed16", @round(65535 * mixed));
}

export fn ct_play(raw: *ct.CT, projection: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    return input.swatch(c, projection, c.number(projection, "mixed16") / 65535);
}
