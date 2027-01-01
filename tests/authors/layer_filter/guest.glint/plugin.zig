const ct = @import("cutrans");
const L = ct.Layers;

export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c: ct.Call = .{ .raw = raw };
    const source: u64 = @intFromFloat(c.number(values, "source"));
    const original = c.read(source, null) orelse return null;
    if (L.styleOnly(c, original)) return original;

    const key = c.text(c.get(values, "layer")) orelse return c.fail("请选择图层");
    const rows = c.get(original, "layers");
    // 本次按键取样可以不含目标层。
    const row = c.byKey(rows, key) orelse return original;
    const amount: i32 = @intFromFloat(c.number(values, "strength"));
    if (amount == 0) return original;

    const area = ct.Region.parse(c, original) orelse return c.fail("图层区域无效");
    const planes = L.data(c, row, L.pixelCount(area)) orelse return c.fail("图层像素或遮罩长度有误");
    const src = planes.pixels orelse return original;
    const out = c.buffer(src.len) orelse return null;
    for (0..src.len / 4) |i| {
        if (i % 16384 == 0 and c.cancelled()) return null;
        const p = src[4 * i ..][0..4];
        const y = (54 * @as(i32, p[0]) + 183 * @as(i32, p[1]) + 19 * @as(i32, p[2]) + 128) >> 8;
        const lift = @divTrunc(amount * @max(0, y - 159), 96);
        for (0..3) |channel| {
            out.bytes[4 * i + channel] = @intCast(@min(255, @max(0, p[channel] + lift)));
        }
        out.bytes[4 * i + 3] = p[3];
    }

    const result = c.clone(original) orelse return null;
    const changed = c.clone(rows) orelse return null;
    const replacement = c.clone(row) orelse return null;
    c.put(replacement, "pixels", out.value);
    c.setByKey(changed, key, replacement);
    c.put(result, "layers", changed);
    return result;
}
