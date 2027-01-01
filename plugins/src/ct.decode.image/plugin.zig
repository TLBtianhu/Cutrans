const ct = @import("cutrans");
const Decode = *const fn (*ct.CT, ct.Value) callconv(.c) ct.Value;

export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const render: Decode = @ptrCast(@alignCast(c.symbol("ct.decode", "ct_decode_image") orelse
        return c.fail("无法加载 ct.decode 解码入口")));
    return render(raw, values);
}
