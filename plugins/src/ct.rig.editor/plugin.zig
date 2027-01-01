const ct = @import("cutrans");
const V = ct.Value;
const stage = @import("stage.zig");

export fn ct_draw(raw: *ct.CT, v: V, view: V) V {
    return stage.draw(.{ .raw = raw }, v, view);
}
export fn ct_interact(raw: *ct.CT, v: V, view: V, event: V, gesture: V) V {
    return stage.interact(.{ .raw = raw }, v, view, event, gesture);
}
