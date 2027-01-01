const ct = @import("cutrans");

extern fn landscape_generate(raw: *ct.CT, values: ct.Value, movie: bool) ct.Value;
extern fn landscape_render(raw: *ct.CT, values: ct.Value, movie: bool) ct.Value;

export fn ct_action(raw: *ct.CT, name: ct.String, values: ct.Value, _: ct.Value) ct.Value {
    if (!ct.equal(name, "generate")) return (ct.Call{ .raw = raw }).fail("未知生成动作");
    const ai = (ct.Call{ .raw = raw }).linked("ct.ai") orelse return null;
    return landscape_generate(ai.raw, values, false);
}

export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const ai = (ct.Call{ .raw = raw }).linked("ct.ai") orelse return null;
    return landscape_render(ai.raw, values, false);
}
