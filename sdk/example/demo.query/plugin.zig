const ct = @import("cutrans");
const Lookup = *const fn (*ct.CT, u8) callconv(.c) ct.Value;

export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const library = c.bind("demo.lookup", "lookup") orelse return null;
    const index: u8 = @intFromFloat(c.number(values, "index"));
    return library.invoke(Lookup, .{index});
}
