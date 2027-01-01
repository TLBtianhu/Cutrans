const ct = @import("cutrans");
const Weave = ct.Function("textile.grid", "weave_grid", fn (*ct.CT, ct.Value, ct.Value) callconv(.c) ct.Value);

fn validGrid(grid: []const u8) bool {
    if (grid.len != 24 * 24) return false;
    for (grid) |bit| if (bit != '0' and bit != '1') return false;
    return true;
}

export fn ct_action(raw: *ct.CT, name: ct.String, values: ct.Value, args: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    if (!ct.equal(name, "weave")) return c.fail("未知动作");
    const weaver = Weave.selected(c) orelse return c.fail("请选择生成器");
    const request = c.object() orelse return null;
    c.put(request, "offset", c.get(args, "offset"));
    const tile = weaver.invoke(.{ request, c.get(args, "options") }) orelse return null;
    const grid = c.get(tile, "grid");
    if (!validGrid(c.slice(grid) orelse "")) return c.fail("织样应包含 576 个交织点");
    const next = c.clone(values) orelse return null;
    c.put(next, "grid", grid);
    c.put(next, "setting", c.get(tile, "setting"));
    c.put(next, "source", c.get(args, "provider"));
    c.put(next, "offset", c.get(args, "offset"));
    return next;
}

export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const w: usize = @intFromFloat(c.number(c.request(), "width"));
    const h: usize = @intFromFloat(c.number(c.request(), "height"));
    const grid = c.slice(c.get(values, "grid")) orelse "";
    if (grid.len != 0 and !validGrid(grid)) return c.fail("交织点必须为 24 × 24 的二进制图样");
    const reverse = c.number(values, "reverse") != 0;
    const out = c.buffer(w * h * 4) orelse return null;
    for (0..h) |y| {
        for (0..w) |x| {
            const bit = grid.len > 0 and grid[(24 * y / h) * 24 + (24 * x / w)] == '1';
            const color: [4]u8 = if (bit != reverse) .{ 21, 79, 89, 255 } else .{ 249, 219, 166, 255 };
            out.bytes[(y * w + x) * 4 ..][0..4].* = color;
        }
    }
    return out.value;
}
