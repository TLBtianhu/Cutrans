const ct = @import("cutrans");

// Rule 30 on a 24-cell ring, with the first column in the low bit.
fn advance(row: u32) u32 {
    const left = (row << 1) | (row >> 23);
    const right = (row >> 1) | (row << 23);
    return (left ^ (row | right)) & 0xffffff;
}

export fn weave_grid(raw: *ct.CT, request: ct.Value, options: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const start: u32 = @intFromFloat(c.number(options, "generation"));
    const offset: u32 = @intFromFloat(c.number(request, "offset"));
    if (offset >= 24) return c.fail("起织位置越界");
    var row = @as(u32, 1) << @intCast(offset);
    var step: u32 = 0;
    while (step < start) {
        if (!c.progress(@as(f64, @floatFromInt(step)) / @as(f64, @floatFromInt(start)), "演算交织点"))
            return c.fail("已取消");
        const stop = @min(step + 1_000_000, start);
        while (step < stop) : (step += 1) row = advance(row);
    }
    var grid: [24 * 24:0]u8 = undefined;
    for (0..24) |y| {
        for (0..24) |x| {
            grid[y * 24 + x] = if (((row >> @intCast(x)) & 1) != 0) '1' else '0';
        }
        row = advance(row);
    }
    const out = c.object() orelse return null;
    if (!c.putText(out, "grid", &grid)) return null;
    c.put(out, "setting", c.get(options, "generation"));
    return out;
}
