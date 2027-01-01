const ct = @import("cutrans");
extern fn sheet_open(raw: *ct.CT, tone: u8, ticket: *?*anyopaque) ?[*]const u8;
extern fn sheet_close(raw: *ct.CT, pixels: [*]const u8, ticket: ?*anyopaque) void;

export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const provider = c.linked("glass.sheet") orelse return null;
    const w: usize = @intFromFloat(c.number(c.request(), "width"));
    const h: usize = @intFromFloat(c.number(c.request(), "height"));
    const tone: u8 = @intFromFloat(c.number(values, "tint"));
    var token: ?*anyopaque = null;
    const sheet = sheet_open(provider.raw, tone, &token) orelse return c.fail("色表不可用");
    defer sheet_close(provider.raw, sheet, token);
    const output = c.buffer(w * h * 4) orelse return null;
    for (0..h) |y| {
        if (c.cancelled()) return null;
        const v = y * 255 / @max(1, h - 1);
        for (0..w) |x| {
            const u = x * 255 / @max(1, w - 1);
            const source = (v * 256 + u) * 4;
            const base = (y * w + x) * 4;
            @memcpy(output.bytes[base..][0..4], sheet[source..][0..4]);
        }
    }
    return output.value;
}
