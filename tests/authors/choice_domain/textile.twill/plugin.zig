const ct = @import("cutrans");

export fn weave_grid(raw: *ct.CT, request: ct.Value, options: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const n: usize = @intFromFloat(c.number(options, "floatLength"));
    const offset: usize = @intFromFloat(c.number(request, "offset"));
    if (offset >= 24 or n < 1 or n > 6) return c.fail("起织位置或浮长越界");
    var grid: [24 * 24:0]u8 = undefined;
    for (0..24) |y| {
        for (0..24) |x| {
            const warp = (x + 24 - offset) % 24;
            const slope = @min(warp, 23 - warp);
            grid[y * 24 + x] = if ((slope + y) % (2 * n) < n) '1' else '0';
        }
    }
    const out = c.object() orelse return null;
    if (!c.putText(out, "grid", &grid)) return null;
    c.put(out, "setting", c.get(options, "floatLength"));
    return out;
}
