const std = @import("std");
const ct = @import("cutrans");
const L = ct.Layers;
const V = ct.Value;

const Offset = struct {
    x: i64 = 0,
    y: i64 = 0,

    // Apply the inverse translation before clipping. Keep both endpoints
    // wide until the intersection is known to lie inside the source.
    fn intersect(d: Offset, c: ct.Call, out: ct.Region) ?ct.Region {
        const w: i64 = @intFromFloat(c.number(c.request(), "width"));
        const h: i64 = @intFromFloat(c.number(c.request(), "height"));
        const x = out.x - d.x;
        const y = out.y - d.y;
        const left = @max(x, 0);
        const top = @max(y, 0);
        const right = @min(x + out.width, w);
        const bottom = @min(y + out.height, h);
        if (right <= left or bottom <= top) return null;
        return .{
            .x = @intCast(left),
            .y = @intCast(top),
            .width = @intCast(right - left),
            .height = @intCast(bottom - top),
        };
    }
};

fn offset(c: ct.Call, edits: V, key: []const u8) Offset {
    var d = Offset{};
    for (0..c.count(edits)) |i| {
        const edit = c.at(edits, i);
        if (!c.matches(edit, "layer", key)) continue;
        d.x += @intFromFloat(c.number(edit, "x"));
        d.y += @intFromFloat(c.number(edit, "y"));
    }
    return d;
}

// Pixels and A8 coverage move together. In the common case the entire
// requested tile lies over the source, so both buffers remain borrowed.
fn sample(c: ct.Call, id: u64, layers: V, keys: V, d: Offset, out: ct.Region) bool {
    const area = d.intersect(c, out) orelse return true;
    const q = L.request(c, keys, area) orelse return false;
    const p = c.read(id, q) orelse return false;
    if (L.styleOnly(c, p) or !std.meta.eql(ct.Region.parse(c, p) orelse return false, area) or
        c.number(p, "width") != c.number(q, "width") or c.number(p, "height") != c.number(q, "height")) return false;
    const x: usize = @intCast(area.x + d.x - out.x);
    const y: usize = @intCast(area.y + d.y - out.y);
    for (0..c.count(keys)) |i| {
        const key = c.text(c.at(keys, i)) orelse return false;
        const src = c.byKey(c.get(p, "layers"), key) orelse return false;
        const dst = c.byKey(layers, key) orelse return false;
        _ = L.data(c, src, L.pixelCount(area)) orelse return false;
        inline for (.{ "pixels", "mask" }, .{ 4, 1 }) |field, channels| {
            if (c.get(src, field)) |plane| {
                if (area.width == out.width and area.height == out.height) {
                    c.put(dst, field, plane);
                } else {
                    const bytes = c.data(plane) orelse return false;
                    const padded = c.buffer(L.pixelCount(out) * channels) orelse return false;
                    const stride = @as(usize, @intCast(out.width)) * channels;
                    const n = @as(usize, @intCast(area.width)) * channels;
                    for (0..@intCast(area.height)) |j| {
                        const at = (y + j) * stride + x * channels;
                        @memcpy(padded.bytes[at..][0..n], bytes[j * n ..][0..n]);
                    }
                    c.put(dst, field, padded.value);
                }
            }
        }
    }
    return true;
}

export fn ct_render(raw: *ct.CT, values: V) V {
    const c = ct.Call{ .raw = raw };
    const id: u64 = @intFromFloat(c.number(values, "source"));
    const edits = c.get(values, "adjustments");
    if (c.count(edits) == 0) return c.read(id, null);
    const q = c.request();
    const area = ct.Region.parse(c, q) orelse return c.fail("图层调整的取样区域无效");
    const style_query = L.styleRequest(c, c.get(q, "layerKeys")) orelse return null;
    const styles = c.read(id, style_query) orelse return null;
    if (!L.styleOnly(c, styles)) return c.fail("分层来源没有交付样式");
    const rows = c.clone(c.get(styles, "layers")) orelse return null;

    // A multiplier in [0, 1] may shorten a clipping chain, never extend it.
    // Replan after dimming, before requesting any raw layer data.
    for (0..c.count(edits)) |i| {
        const edit = c.at(edits, i);
        const key = c.text(c.get(edit, "layer")) orelse return null;
        const row = c.byKey(rows, key) orelse continue;
        const factor = c.number(edit, "opacity");
        if (factor == 1) continue;
        const style = L.style(c, row) orelse return c.fail("分层来源的样式无效");
        const next = c.clone(row) orelse return null;
        if (!c.putNumber(next, "opacity", style.opacity * factor)) return null;
        c.setByKey(rows, key, next);
    }
    const result = L.begin(c, rows, q) orelse return null;
    if (L.styleOnly(c, q)) return result;
    const layers = c.get(result, "layers");
    var groups: std.AutoHashMapUnmanaged(Offset, V) = .empty;
    defer groups.deinit(c.allocator());
    for (0..c.count(layers)) |i| {
        const row = c.at(layers, i);
        const style = L.style(c, row) orelse return c.fail("图层样式无效");
        if (!L.wantsPixels(c, q, style)) continue;
        const key = c.get(row, "$id");
        const d = offset(c, edits, c.slice(key) orelse return null);
        const group = groups.getOrPut(c.allocator(), d) catch return c.fail("无法分配图层取样表");
        if (!group.found_existing) group.value_ptr.* = c.array() orelse return null;
        c.append(group.value_ptr.*, key);
    }
    var it = groups.iterator();
    while (it.next()) |group| {
        if (c.cancelled()) return null;
        if (!sample(c, id, layers, group.value_ptr.*, group.key_ptr.*, area)) return c.fail("分层来源的区域、像素或遮罩无效");
    }
    return result;
}

export fn ct_locate(raw: *ct.CT, values: V) V {
    const c = ct.Call{ .raw = raw };
    const q = c.request();
    const hits = c.array() orelse return null;
    if (c.get(q, "branch") != null) return hits;
    const position = ct.MediaLocation.input(c) orelse return c.fail("请提供有效的画幅与位置");
    const hit = c.locationHit(c.clone(position)) orelse return null;
    // Without a member the coordinates identify a point on the canvas.
    // Only a point attached to a specific layer follows that layer's offset.
    if (c.locationKey(q, "layers")) |key| {
        c.put(hit, "member", c.get(q, "member"));
        if (c.get(position, "x") != null) {
            const d = offset(c, c.get(values, "adjustments"), c.slice(key) orelse return null);
            const sign: f64 = if (c.number(q, "reverse") != 0) 1 else -1;
            const x = c.number(position, "x") + sign * @as(f64, @floatFromInt(d.x));
            const y = c.number(position, "y") + sign * @as(f64, @floatFromInt(d.y));
            if (!ct.MediaLocation.point(c, hit, x, y)) return hits;
        }
    }
    c.append(hits, hit);
    return hits;
}
