const ct = @import("cutrans");

// The whole scene, in world units. No camera or selection enters the projection.
export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const scene = c.object() orelse return null;
    c.put(scene, "bodies", c.get(values, "bodies"));
    return scene;
}
