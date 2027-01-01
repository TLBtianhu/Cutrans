const ct = @import("cutrans");
const table = @import("table");

fn horizontalEdge(grid: table.Reader, x: u32, y: u32) i32 {
    const left: i32 = @intCast(grid.sum(x, y, 4, 8));
    const right: i32 = @intCast(grid.sum(x + 4, y, 4, 8));
    return right - left;
}

export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    return table.render(raw, values, horizontalEdge);
}

export fn ct_play(raw: *ct.CT, projection: ct.Value) ct.Value {
    return table.paint(raw, projection, true);
}
