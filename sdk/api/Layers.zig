//! Public ct.layers helpers. Link ct.layers for merge, blend, crop or over.
const std = @import("std");
const ct = @import("Cutrans.zig");
const Region = ct.Region;
const Call = ct.Call;
const V = ct.Value;
const heap = std.heap.c_allocator;

pub const Blend = enum(c_uint) {
    normal,
    multiply,
    screen,
    overlay,
    darken,
    lighten,
    difference,
    exclusion,
    add,
    subtract,
    hardLight,
    softLight,
    _,
};

/// Wire layout is also used by ct_layers_merge in the library plugin.
pub const Style = extern struct {
    opacity: f64 = 1,
    visible: c_int = 1,
    clip: c_int = 0,
    dependency: c_int = 0,
    blend: Blend = .normal,
};
pub const Planes = struct { pixels: ?[]const u8, mask: ?[]const u8 };

extern fn ct_layers_blend(name: ct.String, out: *Blend) c_int;
extern fn ct_layers_merge(dst: ?[*]u8, previous: [*]u8, pixels: ?[*]const u8, mask: ?[*]const u8, count: usize, params: Style) c_int;
extern fn ct_layers_crop8(src: [*]const u8, width: c_int, height: c_int, channels: c_int, area: Region, dst: [*]u8) c_int;
pub extern fn ct_layers_over(dst: *[4]u8, src: *const [3]u8, alpha: u8) void;
pub const over = ct_layers_over;

pub fn blend(name: ct.String) ?Blend {
    var mode: Blend = undefined;
    return if (ct_layers_blend(name, &mode) != 0) mode else null;
}

pub fn merge(dst: ?[]u8, previous: []u8, planes: Planes, params: Style) bool {
    const n = previous.len;
    if (n > std.math.maxInt(usize) / 4) return false;
    if (dst) |d| if (d.len < n * 4) return false;
    if (planes.pixels) |p| if (p.len != n * 4) return false;
    if (planes.mask) |m| if (m.len != n) return false;
    return ct_layers_merge(if (dst) |d| d.ptr else null, previous.ptr, if (planes.pixels) |p| p.ptr else null, if (planes.mask) |m| m.ptr else null, n, params) != 0;
}

/// Null keys select the entire stack. Null area requests a full frame,
/// independent of the current plugin's own region and layer selection.
pub fn request(c: Call, keys: V, area: ?Region) V {
    const q = c.object() orelse return null;
    const input = c.request() orelse return null;
    inline for (.{ "t", "width", "height" }) |field| c.put(q, field, c.get(input, field));
    c.put(q, "layerKeys", keys orelse c.array() orelse return null);
    if (area) |r| c.put(q, "region", r.rect(c) orelse return null);
    return q;
}

pub fn styleRequest(c: Call, keys: V) V {
    const q = request(c, keys, null) orelse return null;
    return if (c.putBool(q, "styleOnly", true)) q else null;
}

pub fn styleOnly(c: Call, q: V) bool {
    return c.number(q, "styleOnly") != 0;
}

pub fn style(c: Call, layer: V) ?Style {
    if (c.kind(layer) != ct.abi.CT_OBJECT) return null;
    var result: Style = .{};
    if (c.get(layer, "opacity")) |v| {
        if (c.kind(v) != ct.abi.CT_NUMBER) return null;
        result.opacity = c.scalar(v);
        if (!(result.opacity >= 0 and result.opacity <= 1)) return null;
    }
    inline for (.{ "visible", "clip", "dependency" }) |field| {
        if (c.get(layer, field)) |v| {
            if (c.kind(v) != ct.abi.CT_BOOL) return null;
            @field(result, field) = @intFromBool(c.scalar(v) != 0);
        }
    }
    if (c.get(layer, "blend")) |v| result.blend = blend(c.text(v) orelse return null) orelse return null;
    return result;
}

/// A named raw layer remains readable even when its contribution is zero.
pub fn wantsPixels(c: Call, q: V, params: Style) bool {
    return !styleOnly(c, q) and ((params.visible != 0 and params.opacity > 0) or
        (params.dependency == 0 and c.count(c.get(q, "layerKeys")) > 0));
}

fn needsBelow(c: Call, row: V) bool {
    if (c.number(row, "clip") == 0) return false;
    if (c.get(row, "visible")) |v| if (c.scalar(v) == 0) return false;
    if (c.get(row, "opacity")) |v| if (c.scalar(v) == 0) return false;
    return true;
}

/// Plan metadata and the actual neighbouring rows needed by a clipping chain.
/// Call wantsPixels on the result rows before generating their planes.
pub fn begin(c: Call, rows: V, q: V) V {
    const r = Region.parse(c, q) orelse return c.fail("ct.layers 请求区域超出画布或尺寸无效");
    const keys = c.get(q, "layerKeys");
    if (c.kind(rows) != ct.abi.CT_ARRAY or (keys != null and c.kind(keys) != ct.abi.CT_ARRAY))
        return c.fail("ct.layers 需要图层数组和图层键数组");
    const result = c.object() orelse return null;
    const layers = c.array() orelse return null;
    inline for (.{ "width", "height" }) |field| c.put(result, field, c.get(q, field));
    c.put(result, "region", r.rect(c) orelse return null);
    c.put(result, "layers", layers);
    if (styleOnly(c, q)) c.put(result, "styleOnly", c.get(q, "styleOnly"));

    const Need = enum { none, selected, dependency };
    const n = c.count(rows);
    const count = c.count(keys);
    const need = heap.alloc(Need, n) catch return c.fail("ct.layers 无法分配图层选择表");
    defer heap.free(need);
    @memset(need, if (count == 0) .selected else .none);
    for (0..count) |i| {
        const at = c.index(rows, c.at(keys, i)) orelse return c.fail("ct.layers 请求了不存在的图层键");
        need[at] = .selected;
    }
    var end = n;
    while (end > 1) : (end -= 1) {
        if (need[end - 1] != .none and need[end - 2] == .none and needsBelow(c, c.at(rows, end - 1)))
            need[end - 2] = .dependency;
    }
    for (need, 0..) |which, i| {
        if (which == .none) continue;
        const row = c.at(rows, i);
        const key = c.get(row, "$id");
        const name = c.get(row, "name");
        if (c.text(key) == null or (name != null and c.text(name) == null))
            return c.fail("ct.layers 图层缺少键或名称无效");
        const item = c.object() orelse return null;
        c.put(item, "$id", key);
        c.put(item, "name", name orelse key);
        inline for (.{ "visible", "opacity", "clip", "blend", "parent" }) |field| {
            if (c.get(row, field)) |v| c.put(item, field, v);
        }
        if (which == .dependency and !c.putBool(item, "dependency", true)) return null;
        c.append(layers, item);
    }
    return result;
}

/// Read a selected subset in publication order until a visible clip
/// actually needs to know the preceding row of the complete stack.
pub fn select(c: Call, path: ct.String, rows: V, q: V) V {
    const keys = c.get(q, "layerKeys");
    if (c.count(keys) == 0) return begin(c, rows, q);
    const query = c.object() orelse return null;
    const subset = c.array() orelse return null;
    c.put(query, "keys", keys);
    const ids = c.selectKeys(path, query);
    if (c.kind(ids) != ct.abi.CT_ARRAY) return c.fail("ct.layers 图层选择无效");
    for (0..c.count(ids)) |i| {
        const id = c.text(c.at(ids, i)) orelse return c.fail("ct.layers 图层选择无效");
        const row = c.byKey(rows, id) orelse return c.fail("ct.layers 请求了不存在的图层键");
        if (needsBelow(c, row)) return begin(c, rows, q);
        c.append(subset, row);
    }
    return begin(c, subset, q);
}

pub fn pixelCount(r: Region) usize {
    return @as(usize, @intCast(r.width)) * @as(usize, @intCast(r.height));
}

pub fn crop(c: Call, projection: V, full: V, channels: u8) V {
    const r = Region.parse(c, projection) orelse return c.fail("ct.layers 裁切需要有效区域");
    if (channels != 1 and channels != 4) return c.fail("ct.layers 裁切需要 RGBA8 或 A8");
    const w: i32 = @intFromFloat(c.number(projection, "width"));
    const h: i32 = @intFromFloat(c.number(projection, "height"));
    const src = c.data(full) orelse return c.fail("ct.layers 原图字节数不符");
    if (src.len != @as(usize, @intCast(w)) * @as(usize, @intCast(h)) * channels) return c.fail("ct.layers 原图字节数不符");
    if (w == r.width and h == r.height) return full;
    const out = c.buffer(pixelCount(r) * channels) orelse return null;
    if (ct_layers_crop8(src.ptr, w, h, channels, r, out.bytes.ptr) == 0) return c.fail("ct.layers 裁切失败");
    return out.value;
}

pub fn data(c: Call, layer: V, count: usize) ?Planes {
    if (count > std.math.maxInt(usize) / 4 or c.kind(layer) != ct.abi.CT_OBJECT) return null;
    const rgba = c.get(layer, "pixels");
    const mask = c.get(layer, "mask");
    const result: Planes = .{
        .pixels = if (rgba != null) c.data(rgba) orelse return null else null,
        .mask = if (mask != null) c.data(mask) orelse return null else null,
    };
    if (result.pixels) |p| if (p.len != 4 * count) return null;
    if (result.mask) |m| if (m.len != count) return null;
    return result;
}

pub fn composite(c: Call, projection: V, full: bool) V {
    if (styleOnly(c, projection)) return c.fail("ct.layers 只有样式，合成图像请重新请求像素");
    const layers = c.get(projection, "layers");
    const r = Region.parse(c, projection) orelse return c.fail("ct.layers 投影区域无效");
    if (c.kind(layers) != ct.abi.CT_ARRAY or
        c.number(projection, "width") != c.number(c.request(), "width") or
        c.number(projection, "height") != c.number(c.request(), "height"))
        return c.fail("ct.layers 投影格式或画布尺寸与请求不符");
    const rw: usize = @intCast(r.width);
    const w: usize = if (full) @intFromFloat(c.number(projection, "width")) else rw;
    const h: usize = if (full) @intFromFloat(c.number(projection, "height")) else @intCast(r.height);
    const count = pixelCount(r);
    const out = c.buffer(w * h * 4) orelse return null;
    const offset = if (full) @as(usize, @intCast(r.y)) * w + @as(usize, @intCast(r.x)) else 0;
    const previous = heap.alloc(u8, count) catch return c.fail("ct.layers 无法分配裁剪遮罩");
    defer heap.free(previous);
    @memset(previous, 0);
    const run = if (w == rw) count else rw;
    for (0..c.count(layers)) |i| {
        const layer = c.at(layers, i);
        const params = style(c, layer) orelse return c.fail("ct.layers 图层混合参数无效");
        const planes = data(c, layer, count) orelse return c.fail("ct.layers 图层像素或遮罩长度无效");
        var at: usize = 0;
        while (at < count) : (at += run) {
            const row = out.bytes[(offset + at / rw * w) * 4 ..][0 .. 4 * run];
            if (!merge(row, previous[at..][0..run], .{
                .pixels = if (planes.pixels) |p| p[at * 4 ..][0 .. run * 4] else null,
                .mask = if (planes.mask) |m| m[at..][0..run] else null,
            }, params)) return c.fail("ct.layers 混合参数无效");
        }
    }
    return out.value;
}

pub fn picture(c: Call, projection: V) V {
    return composite(c, projection, true);
}

pub fn tile(c: Call, projection: V) V {
    return composite(c, projection, false);
}

/// Checkerboard and overlays belong only to the current editor. Never draw
/// into a projection's borrowed pixels, even when the paper is disabled.
pub fn editorFrame(c: Call, image: V, paper: bool, overlay: ?*[]u8) V {
    if (image == null or (!paper and overlay == null)) return image;
    const w: usize = @intFromFloat(c.number(c.request(), "width"));
    const h: usize = @intFromFloat(c.number(c.request(), "height"));
    const src = c.data(image) orelse return c.fail("编辑图像无效");
    if (src.len != w * h * 4) return c.fail("编辑图像尺寸有误");
    const out = c.buffer(src.len) orelse return null;
    if (overlay) |p| p.* = out.bytes;
    if (!paper) {
        @memcpy(out.bytes, src);
    } else {
        for (0..w * h) |i| {
            const g: u8 = if ((((i % w) / 14 ^ (i / w) / 14) & 1) != 0) 226 else 245;
            const pixel = out.bytes[i * 4 ..][0..4];
            pixel.* = .{ g, g + 2, g + 3, 255 };
            over(pixel, src[4 * i ..][0..3], src[i * 4 + 3]);
        }
    }
    return out.value;
}
