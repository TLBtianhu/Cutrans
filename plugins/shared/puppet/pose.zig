const std = @import("std");
const ct = @import("cutrans");
pub const mesh = @import("mesh.zig");
const heap = std.heap.c_allocator;
const V = ct.Value;
const C = ct.Call;
const L = ct.Layers;
const Pin = mesh.Pin;
const Size = mesh.Size;

pub fn f(x: anytype) f64 {
    return @floatFromInt(x);
}
pub fn u(x: f64) usize {
    return @intFromFloat(x);
}
pub fn sizeOf(c: C, q: V) Size {
    return .{ .w = u(c.number(q, "width")), .h = u(c.number(q, "height")) };
}
// The bind position is the implicit time-zero key.
pub fn evaluate(c: C, p: V, size: Size, t: f64) Pin {
    const w = f(size.w);
    const h = f(size.h);
    const x = c.number(p, "x") * w;
    const y = c.number(p, "y") * h;
    var pin: Pin = .{ .x = x, .y = y, .tx = x, .ty = y, .radius = c.number(p, "radius") * @min(w, h) };
    const keys = c.get(p, "keys");
    var lo: usize = 0;
    var hi = c.count(keys);
    while (lo < hi) {
        const mid = lo + (hi - lo) / 2;
        if (c.number(c.at(keys, mid), "t") <= t) lo = mid + 1 else hi = mid;
    }
    var base: f64 = 0;
    if (lo != 0) {
        const a = c.at(keys, lo - 1);
        base = c.number(a, "t");
        pin.tx = c.number(a, "x") * w;
        pin.ty = c.number(a, "y") * h;
    }
    if (lo < c.count(keys) and t > base) {
        const b = c.at(keys, lo);
        const k = (t - base) / (c.number(b, "t") - base);
        pin.tx += (c.number(b, "x") * w - pin.tx) * k;
        pin.ty += (c.number(b, "y") * h - pin.ty) * k;
    }
    return pin;
}

pub fn readCanvas(c: C, v: V, styles: bool) V {
    const source: u64 = @intFromFloat(c.number(v, "source"));
    if (source == 0) return c.fail("请选择分层图像");
    const request = (if (styles) L.styleRequest(c, null) else L.request(c, null, null)) orelse return null;
    return c.read(source, request);
}

pub fn render(c: C, v: V, guide: ?[]u8) V {
    return deform(c, v, readCanvas(c, v, false) orelse return null, guide);
}

pub fn deform(c: C, v: V, canvas: V, guide: ?[]u8) V {
    const layers = c.get(canvas, "layers");
    const pins = c.get(v, "pins");
    const size = sizeOf(c, c.request());
    const area = ct.Region.parse(c, canvas) orelse return c.fail("木偶需要有效的分层图像区域");
    if (c.kind(layers) != ct.abi.CT_ARRAY or c.number(canvas, "width") != f(size.w) or c.number(canvas, "height") != f(size.h) or area.width != size.w or area.height != size.h)
        return c.fail("木偶需要与请求尺寸一致的全幅分层图像");
    const pixels = size.w * size.h;
    const count = c.count(pins);
    var indices: [128]usize = undefined;
    var poses: [128]Pin = undefined;
    for (0..count) |i| {
        const p = c.at(pins, i);
        const key = c.get(p, "layer");
        indices[i] = c.index(layers, key) orelse {
            var buf: [160]u8 = undefined;
            const msg = std.fmt.bufPrintSentinel(&buf, "第 {d} 个钉点引用的画布图层键 {s} 不存在", .{ i + 1, c.slice(key) orelse "" }, 0) catch return c.fail("引用的画布图层键不存在");
            return c.fail(msg);
        };
        poses[i] = evaluate(c, p, size, c.number(c.request(), "t"));
    }
    const result = c.object() orelse return null;
    const picture = c.buffer(4 * pixels) orelse return null;
    const previous = heap.alloc(u8, pixels) catch return c.fail("木偶裁剪缓冲内存不足");
    defer heap.free(previous);
    @memset(previous, 0);
    var warped: ?[]u8 = null;
    var cover: ?[]u8 = null;
    defer if (warped) |w| heap.free(w);
    defer if (cover) |m| heap.free(m);
    for (0..c.count(layers)) |i| {
        const layer = c.at(layers, i);
        const style = L.style(c, layer) orelse return c.fail("分层图像的混合参数无效");
        var planes = L.data(c, layer, pixels) orelse return c.fail("分层图像的像素或遮罩长度无效");
        var local: [128]Pin = undefined;
        var n: usize = 0;
        for (indices[0..count], 0..) |at, j| if (at == i) {
            local[n] = poses[j];
            n += 1;
        };
        const grid_guide = if (style.dependency == 0 and style.visible != 0 and style.opacity > 0) guide else null;
        if (n != 0 and planes.pixels != null and (grid_guide != null or mesh.moving(local[0..n]))) {
            if (warped == null) warped = heap.alloc(u8, 4 * pixels) catch return c.fail("木偶形变缓冲内存不足");
            if (planes.mask != null and cover == null) cover = heap.alloc(u8, pixels) catch return c.fail("木偶遮罩缓冲内存不足");
            const grid = mesh.Grid.init(size, local[0..n], u(c.number(v, "cells"))) catch return c.fail("木偶网格分配失败");
            defer grid.deinit();
            grid.warp(size, .{ .src = planes.pixels.?, .mask = planes.mask, .dst = warped.?, .cover = cover }, grid_guide);
            planes.pixels = warped.?;
            if (planes.mask != null) planes.mask = cover.?;
        }
        if (!L.merge(picture.bytes, previous, planes, style)) return c.fail("木偶图层混合失败");
    }
    c.put(result, "picture", picture.value);
    c.put(result, "pins", pins);
    return result;
}

pub fn readPicture(c: C, projection: V) V {
    const image = c.get(projection, "picture");
    const size = sizeOf(c, c.request());
    const data = c.data(image) orelse return c.fail("投影图像尺寸有误");
    return if (data.len == 4 * size.w * size.h) image else c.fail("投影图像尺寸有误");
}
