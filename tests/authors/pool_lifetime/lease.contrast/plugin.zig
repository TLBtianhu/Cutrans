const ct = @import("cutrans");
const input = @import("input");

export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const s = input.sample(c, values) orelse return null;
    const sum = s.linear[0] + s.linear[1];
    const contrast = if (sum == 0) 0 else @abs(s.linear[0] - s.linear[1]) / sum;
    return input.result(c, s, "michelson", contrast);
}

export fn ct_play(raw: *ct.CT, projection: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    return input.swatch(c, projection, c.number(projection, "michelson"));
}
