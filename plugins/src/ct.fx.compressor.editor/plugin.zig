const ct = @import("cutrans");
const graph = @import("graph");
const V = ct.Value;

export fn ct_draw(c: *ct.CT, values: V, _: V) V {
    return graph.draw(.compressor, c, values);
}
