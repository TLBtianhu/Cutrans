const ct = @import("cutrans");
const common = @import("common");

export fn ct_draw(raw: *ct.CT, values: ct.Value, view: ct.Value) ct.Value {
    return common.draw(.{ .raw = raw }, values, view, false);
}

export fn ct_interact(raw: *ct.CT, _: ct.Value, view: ct.Value, event: ct.Value, gesture: ct.Value) ct.Value {
    return common.interact(.{ .raw = raw }, view, event, gesture);
}
