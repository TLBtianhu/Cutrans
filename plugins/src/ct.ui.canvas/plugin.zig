const ct = @import("cutrans");

export fn ct_service(raw: *ct.CT, input: ct.Value) ct.Value {
    const c = ct.Call{ .raw = raw };
    const w = c.number(input, "width");
    const h = c.number(input, "height");
    const aspect = c.number(input, "aspect");
    if (!(w > 0 and h > 0 and aspect > 0)) return c.fail("画布尺寸和宽高比必须为正");

    const width = @min(w, h * aspect);
    const height = @min(h, w / aspect);
    const rect = c.object() orelse return null;
    if (!c.putNumber(rect, "x", (w - width) / 2) or
        !c.putNumber(rect, "y", (h - height) / 2) or
        !c.putNumber(rect, "width", width) or
        !c.putNumber(rect, "height", height)) return null;
    return rect;
}
