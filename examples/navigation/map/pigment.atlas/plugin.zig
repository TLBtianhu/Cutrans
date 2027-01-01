const ct = @import("cutrans");
const palette = @import("palette");

export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const colors = palette.sample(c.number(values, "hue"), c.number(values, "light"));
    const reply = c.object() orelse return null;
    for (colors, [_]ct.String{ "paper", "base", "shadow", "accent" }) |rgb, field| {
        const code = palette.hex(rgb);
        if (!c.putText(reply, field, &code)) return null;
    }
    return reply;
}

fn mode(c: ct.Call) palette.Mode {
    return if (ct.equal(c.editor() orelse return .mix, "pigment.atlas/overview")) .overview else .mix;
}

export fn ct_draw(raw: *ct.CT, values: ct.Value, view: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    return palette.draw(c, values, view, mode(c));
}

export fn ct_interact(raw: *ct.CT, values: ct.Value, view: ct.Value, event: ct.Value, gesture: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    return palette.interact(c, values, view, event, gesture, mode(c));
}
