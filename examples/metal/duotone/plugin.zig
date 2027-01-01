const ct = @import("cutrans");

extern fn atelierTone(raw: *ct.CT, input: ct.Value, strength: u32) ct.Value;

export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const source: u64 = @intFromFloat(c.number(values, "source"));
    if (source == 0) return c.fail("请先选择晚霞或冷暖对调的来源");
    const input = c.read(source, null) orelse return null;
    return atelierTone(raw, input, @intFromFloat(c.number(values, "strength")));
}
