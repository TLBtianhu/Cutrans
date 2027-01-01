const ct = @import("cutrans");
const graph = @import("graph");
const V = ct.Value;

export fn ct_draw(c: *ct.CT, values: V, _: V) V {
    return graph.draw(.equalizer, c, values);
}

export fn ct_interact(c: *ct.CT, values: V, _: V, event: V, gesture: V) V {
    return graph.interact(.equalizer, c, values, event, gesture);
}
