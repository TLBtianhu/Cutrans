const ct = @import("cutrans");
const api = @import("luma");

export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const source = api.Luma.dynamic(c) orelse return c.fail("找不到亮度库");
    return @import("profile").measure(c, values, source, false);
}
