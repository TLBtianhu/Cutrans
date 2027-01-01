//! Keep the author's crop fixed in the full canvas. Only read the overlap
//! with the consumer's pixel window, leaving the remainder transparent.
const std = @import("std");
const ct = @import("cutrans");
const V = ct.Value;
const Region = ct.Region;
const Layers = ct.Layers;

fn crop(c: ct.Call, v: V, request: V) ?Region {
    const q = c.clone(request) orelse return null;
    c.put(q, "region", c.get(v, "region"));
    return Region.parse(c, q);
}

export fn ct_locate(raw: *ct.CT, v: V) V {
    const c: ct.Call = .{ .raw = raw };
    const q = c.request();
    const from = ct.MediaLocation.input(c) orelse return c.fail("媒体位置无效");
    const list = c.array() orelse return null;
    if (c.get(q, "branch") != null or c.matches(from, "signal", "audio")) return list;
    // A still samples the layer format at its default position. A different
    // upstream instant cannot be represented by this composition.
    if (c.number(q, "reverse") != 0 and c.number(from, "t") != 0) return list;
    const position = c.clone(from) orelse return null;
    c.put(position, "t", null);
    const p = c.locationHit(position) orelse return null;
    const layer = c.get(v, "layer");
    const key = c.slice(layer) orelse "";
    if (key.len > 0) {
        if (c.text(c.locationKey(q, "layers"))) |member| if (!ct.equal(member, key)) return list;
        if (c.number(q, "reverse") == 0) c.put(p, "member", c.locationMember("layers", layer));
    }
    if (c.get(from, "x") != null) {
        const r = crop(c, v, from) orelse return list;
        const x = c.number(from, "x");
        const y = c.number(from, "y");
        if (x < f(r.x) or y < f(r.y) or x >= f(r.x + r.width) or y >= f(r.y + r.height)) return list;
    }
    c.append(list, p);
    return list;
}

fn f(x: i32) f64 {
    return @floatFromInt(x);
}
fn u(x: i32) usize {
    return @intCast(x);
}

export fn ct_render(raw: *ct.CT, v: V) V {
    const c: ct.Call = .{ .raw = raw };
    const source: u64 = @intFromFloat(c.number(v, "source"));
    if (source == 0) return c.fail("请选择分层图像");
    const out = Region.parse(c, c.request()) orelse return c.fail("取样区域超出画布或尺寸无效");
    const r = crop(c, v, c.request()) orelse return c.fail("取样区域超出画布或尺寸无效");
    const x = @max(out.x, r.x);
    const y = @max(out.y, r.y);
    const area: Region = .{ .x = x, .y = y, .width = @min(r.x + r.width, out.x + out.width) - x, .height = @min(r.y + r.height, out.y + out.height) - y };
    if (area.width <= 0 or area.height <= 0) return (c.buffer(out.byteCount()) orelse return null).value;
    const keys = c.array() orelse return null;
    const layer = c.get(v, "layer");
    if (c.text(layer)) |key| if (key[0] != 0) c.append(keys, layer);
    const request = Layers.request(c, keys, area) orelse return null;
    const canvas = c.read(source, request) orelse return null;
    const actual = Region.parse(c, canvas) orelse return c.fail("图层区域无效");
    if (!std.meta.eql(actual, area)) return c.fail("图层区域与请求不一致");
    if (f(out.width) == c.number(c.request(), "width") and f(out.height) == c.number(c.request(), "height"))
        return Layers.picture(c, canvas);
    const tile = Layers.tile(c, canvas) orelse return null;
    if (out.width == area.width and out.height == area.height) return tile;
    const src = c.data(tile) orelse return null;
    const result = c.buffer(out.byteCount()) orelse return null;
    const stride = 4 * u(area.width);
    for (0..u(area.height)) |j| {
        const at = 4 * ((j + u(y - out.y)) * u(out.width) + u(x - out.x));
        @memcpy(result.bytes[at..][0..stride], src[j * stride ..][0..stride]);
    }
    return result.value;
}
