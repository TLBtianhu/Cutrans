const ct = @import("cutrans");

export fn ct_draw(raw: *ct.CT, _: ct.Value, view: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const q = c.request();
    const w: usize = @intFromFloat(c.number(q, "width"));
    const h: usize = @intFromFloat(c.number(q, "height"));
    const out = c.buffer(w * h * 4) orelse return null;
    const extent = c.get(view, "extent");
    const point = c.number(c.get(q, "position"), "metres");
    const offset = (point - c.number(extent, "start")) / c.number(extent, "length");
    const pixel = @floor(offset * c.number(q, "width"));
    for (0..w * h) |i| {
        const x = i % w;
        const colour: [4]u8 = if (pixel == @as(f64, @floatFromInt(x)))
            .{ 255, 112, 21, 255 }
        else if (c.number(view, "lines") != 0 and x % 10 == 0)
            .{ 223, 236, 239, 255 }
        else
            .{ 31, 74, 90, 255 };
        out.bytes[i * 4 ..][0..4].* = colour;
    }
    return out.value;
}
