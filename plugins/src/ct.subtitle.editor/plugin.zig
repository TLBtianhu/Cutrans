const ct = @import("cutrans");
const V = ct.Value;
const Call = ct.Call;
const caption = @import("timeline.zig");
const interaction = @import("interaction.zig");

export fn ct_draw(raw: *ct.CT, v: V, view: V) V {
    const c = Call{ .raw = raw };
    return if (c.number(view, "timeline") != 0) caption.paint(c, v, view) else c.preview();
}
export fn ct_interact(raw: *ct.CT, v: V, view: V, event: V, gesture: V) V {
    return interaction.interact(.{ .raw = raw }, v, view, event, gesture);
}
