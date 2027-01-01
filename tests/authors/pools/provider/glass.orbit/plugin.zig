const ct = @import("cutrans");
extern fn sheet_open(raw: *ct.CT, tone: u8, ticket: *?*anyopaque) ?[*]const u8;
extern fn sheet_close(raw: *ct.CT, pixels: [*]const u8, ticket: ?*anyopaque) void;

fn axis(point: usize, extent: usize) usize {
    const here = 2 * point + 1;
    const distance = @max(here, extent) - @min(here, extent);
    return distance * 256 / extent;
}

export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const provider = c.linked("glass.sheet") orelse return null;
    const width: usize = @intFromFloat(c.number(c.request(), "width"));
    const height: usize = @intFromFloat(c.number(c.request(), "height"));
    const shade: u8 = @intFromFloat(c.number(values, "shade"));
    var loan: ?*anyopaque = null;
    const palette = sheet_open(provider.raw, shade, &loan) orelse return c.fail("无法取调色板");
    defer sheet_close(provider.raw, palette, loan);
    const image = c.buffer(4 * width * height) orelse return null;
    var offset: usize = 0;
    for (0..height) |row| {
        if (c.cancelled()) return null;
        const dy = axis(row, height);
        for (0..width) |column| {
            const dx = axis(column, width);
            const ring = (dx * dx + dy * dy) / 32 % 512;
            const intensity = @min(ring, 511 - ring);
            const p = 4 * ((255 - dy) * 256 + intensity);
            image.bytes[offset..][0..4].* = palette[p..][0..4].*;
            offset += 4;
        }
    }
    return image.value;
}
