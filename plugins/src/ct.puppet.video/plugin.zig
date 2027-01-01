const ct = @import("cutrans");
const V = ct.Value;

export fn ct_locate(raw: *ct.CT, _: V) V {
    const c: ct.Call = .{ .raw = raw };
    const q = c.request();
    const from = ct.MediaLocation.input(c) orelse return c.fail("媒体位置无效");
    const list = c.array() orelse return null;
    if (c.get(q, "branch") != null or c.matches(from, "signal", "audio")) return list;
    const p = c.locationHit(from) orelse return null;
    c.append(list, p);
    return list;
}

export fn ct_render(raw: *ct.CT, v: V) V {
    const c: ct.Call = .{ .raw = raw };
    const source: u64 = @intFromFloat(c.number(v, "source"));
    if (source == 0) return c.fail("请选择图层木偶");
    const puppet = c.read(source, null) orelse return null;
    const picture = c.get(puppet, "picture");
    const w: usize = @intFromFloat(c.number(c.request(), "width"));
    const h: usize = @intFromFloat(c.number(c.request(), "height"));
    const bytes = c.data(picture) orelse return c.fail("木偶未提供画面");
    if (bytes.len != 4 * w * h) return c.fail("木偶没有提供与请求尺寸一致的画面");
    return ct.Region.crop(c, c.request(), picture);
}
