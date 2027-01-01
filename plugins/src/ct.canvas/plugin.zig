const std = @import("std");
const ct = @import("cutrans");
const L = ct.Layers;
const V = ct.Value;
const raster = @import("raster");

export fn ct_locate(raw: *ct.CT, v: V) V {
    const c: ct.Call = .{ .raw = raw };
    const q = c.request();
    const from = ct.MediaLocation.input(c) orelse return c.fail("媒体位置无效");
    const list = c.array() orelse return null;
    if (c.get(q, "branch") != null or c.matches(from, "signal", "audio")) return list;
    var path: [*c]const u8 = c.text(c.get(q, "path")) orelse return list;
    const layer = c.pathRow(v, &path, "layers") orelse return list;
    if (!ct.equal(path, "/image")) return list;
    const key = c.get(layer, "$id");
    const back = c.number(q, "reverse") != 0;
    if (!back and c.get(q, "member") != null and !c.matches(c.get(q, "member"), "key", c.slice(key) orelse return list)) return list;
    const to_position = c.clone(from) orelse return null;
    // The referenced pixel image has no playhead. Returning to its
    // placement preserves the caller's original position, if any.
    c.put(to_position, "t", if (back) c.get(c.get(q, "anchor"), "t") else null);
    const p = c.locationHit(to_position) orelse return null;
    if (back) c.put(p, "member", c.locationMember("layers", key));
    if (c.get(from, "x") != null) {
        inline for (.{ "x", "y" }, .{ "width", "height" }) |axis, extent| {
            const size = c.number(from, extent);
            const value = c.number(from, axis);
            const delta = c.number(layer, axis) * size;
            const to = if (back) value + delta else value - delta;
            if (!(to >= 0 and to < size)) return list;
            if (!c.putNumber(to_position, axis, to)) return null;
        }
    }
    c.append(list, p);
    return list;
}

export fn ct_validate(raw: *ct.CT, v: V) V {
    const c: ct.Call = .{ .raw = raw };
    const layers = c.get(v, "layers");
    for (0..c.count(layers)) |i| {
        const strokes = c.get(c.at(layers, i), "strokes");
        for (0..c.count(strokes)) |j| {
            if (raster.color(c, c.at(strokes, j)) == null) {
                var buf: [128]u8 = undefined;
                const why = std.fmt.bufPrintSentinel(&buf, "第 {d} 层的第 {d} 笔颜色应为 #RRGGBB", .{ i + 1, j + 1 }, 0) catch unreachable;
                return c.str(why);
            }
        }
    }
    return null;
}

export fn ct_render(raw: *ct.CT, v: V) V {
    return raster.project(.{ .raw = raw }, v, raw.request);
}
export fn ct_play(raw: *ct.CT, projection: V) V {
    return L.picture(.{ .raw = raw }, projection);
}
export fn ct_action(raw: *ct.CT, name: ct.String, v: V, args: V) V {
    const c: ct.Call = .{ .raw = raw };
    if (!ct.equal(name, "addLayer")) return c.fail("未知画布动作");
    const layers = c.clone(c.get(v, "layers")) orelse return null;
    const out = c.clone(v) orelse return null;
    const layer = c.object() orelse return null;
    c.put(layer, "name", c.get(args, "name"));
    c.append(layers, layer);
    c.put(out, "layers", layers);
    return out;
}
