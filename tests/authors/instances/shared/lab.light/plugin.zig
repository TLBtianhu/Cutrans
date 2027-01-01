const ct = @import("cutrans");
const table = @import("table");

fn brightness(grid: table.Reader, x: u32, y: u32) i32 {
    return @intCast(grid.sum(x, y, 8, 8));
}

export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    return table.render(raw, values, brightness);
}

export fn ct_play(raw: *ct.CT, projection: ct.Value) ct.Value {
    return table.paint(raw, projection, false);
}
