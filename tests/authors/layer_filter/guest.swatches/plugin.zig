const ct = @import("cutrans");
const L = ct.Layers;

export fn ct_render(raw: *ct.CT, values: ct.Value) ct.Value {
    const c: ct.Call = .{ .raw = raw };
    const rows = c.get(values, "layers");
    const result = L.select(c, "/layers", rows, c.request()) orelse return null;
    if (L.styleOnly(c, result)) return result;
    const area = ct.Region.parse(c, result) orelse return null;
    const layers = c.get(result, "layers");
    const width: usize = @intCast(area.width);
    for (0..c.count(layers)) |i| {
        const item = c.at(layers, i);
        const style = L.style(c, item) orelse return c.fail("图层样式无效");
        if (!L.wantsPixels(c, c.request(), style)) continue;
        const key = c.text(c.get(item, "$id")) orelse return null;
        const row = c.byKey(rows, key) orelse return null;
        const level: u8 = @intFromFloat(c.number(row, "level"));
        const coverage: u8 = @intFromFloat(c.number(row, "coverage"));
        const alpha: u8 = @intFromFloat(c.number(row, "alpha"));
        const pixels = c.buffer(area.byteCount()) orelse return null;
        const mask = c.buffer(L.pixelCount(area)) orelse return null;
        for (mask.bytes, 0..) |*m, j| {
            const x = j % width + @as(usize, @intCast(area.x));
            const y = j / width + @as(usize, @intCast(area.y));
            const v = if (x % 2 == 0) level else level / 2;
            pixels.bytes[j * 4 ..][0..4].* = .{ v, v, v, alpha };
            m.* = if (y % 2 == 0) coverage else coverage / 2;
        }
        c.put(item, "pixels", pixels.value);
        c.put(item, "mask", mask.value);
    }
    return result;
}

export fn ct_play(raw: *ct.CT, projection: ct.Value) ct.Value {
    return L.picture(.{ .raw = raw }, projection);
}
