const ct = @import("cutrans");
const palette = @import("palette");

export fn ct_draw(raw: *ct.CT, values: ct.Value, view: ct.Value) ct.Value {
    return palette.draw(.{ .raw = raw }, values, view, .tiles);
}

export fn ct_interact(raw: *ct.CT, values: ct.Value, view: ct.Value, event: ct.Value, gesture: ct.Value) ct.Value {
    return palette.interact(.{ .raw = raw }, values, view, event, gesture, .tiles);
}
