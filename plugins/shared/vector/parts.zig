//! Animated vector parts share a single CPU path engine for rendering,
//! selection and picking. Editor zoom and outlines stay out of projection.
const std = @import("std");
const ct = @import("cutrans");
pub const vec = @import("path.zig");
const C = ct.Call;
const V = ct.Value;
pub const channels = .{ "dx", "dy", "angle", "sx", "sy", "opacity" };
const Pose = struct { dx: f64 = 0, dy: f64 = 0, angle: f64 = 0, sx: f64 = 1, sy: f64 = 1, opacity: f64 = 1, ease: ct.String = "smooth" };
pub const Transform = struct { parent: vec.Mat, world: vec.Mat, alpha: f64, visible: bool };

pub fn text(c: C, o: V, k: ct.String) ct.String {
    return c.text(c.get(o, k)) orelse "";
}
pub fn clock(c: C, v: V, q: V) f64 {
    const t = c.number(q, "t");
    const loop = c.number(v, "loop");
    return if (loop > 0) @mod(t, loop) else t;
}

pub fn sample(c: C, keys: V, t: f64) Pose {
    const n = c.count(keys);
    if (n == 0) return .{};
    var lo: usize = 0;
    var hi = n;
    while (lo < hi) {
        const mid = (lo + hi) / 2;
        if (c.number(c.at(keys, mid), "t") <= t) lo = mid + 1 else hi = mid;
    }
    const a = c.at(keys, lo -| 1);
    const b = c.at(keys, @min(lo, n - 1));
    const start = c.number(a, "t");
    const end = c.number(b, "t");
    const ease = text(c, a, "ease");
    const interval = [2]ct.audio.CurveKey{
        .{ .t = start, .value = 0, .ease = std.meta.stringToEnum(ct.audio.CurveEase, std.mem.span(ease)) orelse .linear },
        .{ .t = end, .value = 1 },
    };
    const k = if (start < end) ct.audio.curveSample(&interval, t, 0) else 0;
    var p: Pose = .{ .ease = ease };
    inline for (channels) |field| @field(p, field) = c.number(a, field) * (1 - k) + c.number(b, field) * k;
    return p;
}

pub fn layout(c: C, v: V, parts: V, q: V, zoom: f64, storage: *[256]Transform) ?[]Transform {
    const w = c.number(q, "width");
    const h = c.number(q, "height");
    const unit = @min(w / 640, h / 360) * zoom;
    const canvas: vec.Mat = .{ .a = unit, .d = unit, .x = (w - 640 * unit) / 2, .y = (h - 360 * unit) / 2 };
    const t = clock(c, v, q);
    if (c.count(parts) > storage.len) return null;
    const out = storage[0..c.count(parts)];
    for (out, 0..) |*tr, i| {
        const p = c.at(parts, i);
        const parent = c.index(parts, c.get(p, "parent"));
        if (parent) |j| if (j >= i) return null;
        const k = sample(c, c.get(p, "keys"), t);
        const base = if (parent) |j| out[j].world else canvas;
        const m = base.transform(c.number(p, "x") + k.dx, c.number(p, "y") + k.dy, c.number(p, "angle") + k.angle, c.number(p, "sx") * k.sx, c.number(p, "sy") * k.sy);
        if (!(@abs(m.x) < 1e9 and @abs(m.y) < 1e9 and @abs(m.a) + @abs(m.b) + @abs(m.c) + @abs(m.d) < 1e6)) return null;
        const alpha = (if (parent) |j| out[j].alpha else 1) * c.number(p, "opacity") * k.opacity;
        tr.* = .{ .parent = base, .world = m, .alpha = alpha, .visible = alpha > 0 and @abs(m.det()) > 1e-12 and !c.matches(p, "kind", "group") };
    }
    return out;
}

pub fn shape(c: C, p: V, m: vec.Mat) !vec.Path {
    var path: vec.Path = .{ .transform = m };
    errdefer path.deinit();
    if (c.matches(p, "kind", "path")) {
        try vec.parse(&path, text(c, p, "d"));
    } else {
        try path.roundRect(c.number(p, "w"), c.number(p, "h"), c.number(p, "radius"), c.matches(p, "kind", "ellipse"));
    }
    return path;
}

pub fn color(c: C, p: V, key: ct.String) vec.Color {
    return vec.color(std.mem.span(text(c, p, key))) orelse .{ 0, 0, 0, 0 };
}

pub fn paint(c: C, v: V, zoom: f64, selected: ?usize) V {
    const q = c.request();
    const w: usize = @intFromFloat(c.number(q, "width"));
    const h: usize = @intFromFloat(c.number(q, "height"));
    if (w == 0 or h == 0 or w > 32768 or h > 32768 or w * h > 67108864) return c.fail("ct.vector 图像尺寸超限");
    const parts = c.get(v, "parts");
    var storage: [256]Transform = undefined;
    const transforms = layout(c, v, parts, q, zoom, &storage) orelse return c.fail("ct.vector 变换超限");
    const image = c.buffer(w * h * 4) orelse return c.fail("ct.vector 图像分配失败");
    const raster = vec.Raster.init(image.bytes, w, h) catch return c.fail("ct.vector 无法分配扫描行");
    defer raster.deinit();
    for (transforms, 0..) |tr, i| {
        if (!tr.visible) continue;
        const p = c.at(parts, i);
        var path = shape(c, p, tr.world) catch return c.fail("ct.vector 无法构建路径");
        defer path.deinit();
        raster.draw(&path, color(c, p, "fill"), tr.alpha, 0, false) catch return c.fail("ct.vector 填充内存不足");
        const line = c.number(p, "line");
        if (line > 0) raster.draw(&path, color(c, p, "stroke"), tr.alpha, line, false) catch return c.fail("ct.vector 描边内存不足");
    }
    if (selected) |i| if (i < transforms.len and transforms[i].visible) {
        var path = shape(c, c.at(parts, i), transforms[i].world) catch return c.fail("ct.vector 无法构建选中轮廓");
        defer path.deinit();
        raster.draw(&path, .{ 0, 217, 255, 255 }, 1, 2, true) catch return c.fail("ct.vector 轮廓内存不足");
    };
    return image.value;
}

pub fn replace(c: C, v: V, p: V) V {
    const out = c.clone(v) orelse return null;
    const parts = c.clone(c.get(v, "parts")) orelse return null;
    c.setByKey(parts, text(c, p, "$id"), p);
    c.put(out, "parts", parts);
    return out;
}
