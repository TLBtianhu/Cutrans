//! Per-editor visibility. The empty key selects no filter. An explicit
//! hide wins if the same object is also the only one being shown.
const ct = @import("cutrans");
const C = ct.Call;
const V = ct.Value;

pub fn filtered(c: C, view: V) bool {
    return !c.matches(view, "hidden", "") or !c.matches(view, "solo", "");
}

pub fn shown(c: C, view: V, key: V) bool {
    const id = c.slice(key) orelse return false;
    return !c.matches(view, "hidden", id) and (c.matches(view, "solo", "") or c.matches(view, "solo", id));
}

/// Keep the original order and effective alpha for clipped neighbours.
/// Borrow pixels and masks, and never modify an upstream projection.
pub fn layers(c: C, view: V, projection: V) V {
    if (projection == null or !filtered(c, view)) return projection;
    const result = c.clone(projection) orelse return null;
    const source = c.get(projection, "layers");
    const rows = c.clone(source) orelse return null;
    for (0..c.count(source)) |i| {
        const layer = c.at(source, i);
        if (c.number(layer, "dependency") != 0 or shown(c, view, c.get(layer, "$id"))) continue;
        const row = c.clone(layer) orelse return null;
        if (!c.putBool(row, "dependency", true)) return null;
        c.set(rows, i, row);
    }
    c.put(result, "layers", rows);
    return result;
}
