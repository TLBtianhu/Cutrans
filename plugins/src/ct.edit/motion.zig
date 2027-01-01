//! One transform for rendering, regional reads and navigating into a source.
//! Coordinates start at the frame edge. The first pixel centre is (0.5,0.5).
const std = @import("std");
const ct = @import("cutrans");
const Region = ct.Region;
const curve = ct.audio.curveValue;
const pi = std.math.pi;
fn f(n: anytype) f64 {
    return @floatFromInt(n);
}
fn small(x: f64) f32 {
    return @floatCast(x);
}
fn index(x: i32) usize {
    return @intCast(x);
}

pub const Fade = struct {
    start: f64,
    end: f64,
    enter: f64,
    leave: f64, // absolute sample frames
    pub fn level(fade: Fade, frame: f64) f64 {
        var gain: f64 = 1;
        if (fade.enter > 0) gain *= @sin(@min(1, @max(0, (frame - fade.start) / fade.enter)) * (pi / 2.0));
        if (fade.leave > 0) gain *= @sin(@min(1, @max(0, (fade.end - frame) / fade.leave)) * (pi / 2.0));
        return gain;
    }
};

const Effect = @import("clips").Effect;
const effect = @import("clips").effect;
fn ramp(v: f32) f32 {
    const x = @min(1, @max(0, v));
    return x * x * (3 - 2 * x);
}
const Edge = struct {
    kind: Effect,
    leaving: bool,
    p: f32,
    soft: f32,
    dx: f32,
    dy: f32,
    fn cover(e: Edge, x: f32, y: f32, wide: f32, tall: f32) f32 {
        var at: f32 = undefined;
        if (e.kind == .iris) {
            at = std.math.hypot(x * wide, y * tall) / (std.math.hypot(wide, tall) * 0.5);
        } else {
            const reach = @abs(e.dx) * wide + @abs(e.dy) * tall;
            at = (x * wide * e.dx + y * tall * e.dy) / reach + 0.5;
            if (e.kind == .blinds) {
                at *= 8;
                at -= @floor(at);
            }
        }
        const soft = @max(e.soft, 0.002);
        if (e.leaving and e.kind == .iris) return ramp(((1 - e.p) * (1 + soft) - at) / soft);
        const open = ramp((e.p * (1 + soft) - at) / soft);
        return if (e.leaving) 1 - open else open;
    }
};

pub const Point = struct { x: f64, y: f64 };
pub const Motion = struct {
    w: f64,
    h: f64,
    co: f64 = 0,
    si: f64 = 0,
    cx: f64 = 0,
    cy: f64 = 0,
    alpha: f64 = 0,
    glow: f32 = 0,
    masks: [2]Edge = undefined,
    count: usize = 0,
    smooth: bool,

    pub fn init(c: ct.Call, p: ct.Value, t: f64, w: f64, h: f64) Motion {
        const keys = c.get(p, "keys");
        var x = c.number(p, "x");
        var y = c.number(p, "y");
        var scale = c.number(p, "scale");
        var angle = c.number(p, "angle");
        var alpha = c.number(p, "opacity");
        var m: Motion = .{ .w = w, .h = h, .smooth = angle != 0 or c.count(keys) != 0 };
        if (c.count(keys) != 0) {
            x += curve(c, keys, "x", t, 0);
            y += curve(c, keys, "y", t, 0);
            scale *= curve(c, keys, "scale", t, 1);
            angle += curve(c, keys, "angle", t, 0);
            alpha *= curve(c, keys, "opacity", t, 1);
        }
        const way = c.number(p, "way") * pi / 180;
        for ([_]bool{ false, true }) |leaving| {
            const kind = effect(c, p, leaving);
            const soft = small(c.number(p, "soft"));
            if (kind == .none) continue;
            m.smooth = true;
            const length = c.number(p, if (leaving) "leaveTime" else "enterTime");
            const at = if (leaving) t - (c.number(p, "duration") - length) else t;
            if (if (leaving) at <= 0 else at >= length) continue;
            const e: Edge = .{ .kind = kind, .leaving = leaving, .p = ramp(small(at / length)), .soft = soft, .dx = small(@cos(way)), .dy = small(@sin(way)) };
            const here: f64 = if (leaving) @as(f32, 1) - e.p else e.p;
            const off = 1 - here;
            const sign: f64 = if (leaving) 1 else -1;
            switch (kind) {
                .none => unreachable,
                .fade => alpha *= here,
                .slide => {
                    x += sign * off * e.dx;
                    y += sign * off * e.dy;
                },
                .zoom => {
                    scale *= 1 + sign * 0.25 * off;
                    alpha *= here;
                },
                .spin => {
                    angle += sign * 120 * off;
                    scale *= @max(0.02, 1 - 0.75 * off);
                    alpha *= @min(1, here * 1.6);
                },
                .flash => {
                    m.glow = @max(m.glow, small(off));
                    alpha *= @min(1, here * 4);
                },
                .wipe, .iris, .blinds => {
                    m.masks[m.count] = e;
                    m.count += 1;
                },
            }
        }
        if (!(alpha > 0) or !(scale > 1e-6)) return m;
        const r = angle * pi / 180;
        m.co = @cos(r) / scale;
        m.si = @sin(r) / scale;
        m.cx = w * (0.5 + x);
        m.cy = h * (0.5 + y);
        m.alpha = alpha;
        return m;
    }
    pub fn source(m: *const Motion, x: f64, y: f64) Point {
        return .{ .x = (x - m.cx) * m.co + m.w * 0.5 + (y - m.cy) * m.si, .y = (y - m.cy) * m.co + m.h * 0.5 - (x - m.cx) * m.si };
    }
    pub fn target(m: *const Motion, x: f64, y: f64) Point {
        const d = m.co * m.co + m.si * m.si;
        return .{ .x = m.cx + ((x - m.w * 0.5) * m.co - (y - m.h * 0.5) * m.si) / d, .y = m.cy + ((y - m.h * 0.5) * m.co + (x - m.w * 0.5) * m.si) / d };
    }
    pub fn coverage(m: *const Motion, x: f64, y: f64) f32 {
        var a = small(m.alpha);
        for (m.masks[0..m.count]) |mask| a *= mask.cover(small(x) / small(m.w) - 0.5, small(y) / small(m.h) - 0.5, small(m.w), small(m.h));
        return a;
    }

    /// Affine extrema occur at the four corners. Include both neighbours
    /// when bilinear filtering and use exactly the same precision as layer().
    pub fn region(m: *const Motion, out: Region) ?Region {
        if (m.alpha <= 0) return null;
        var left = m.w;
        var top = m.h;
        var right: f64 = 0;
        var bottom: f64 = 0;
        for (0..4) |i| {
            const x = f(out.x) + 0.5 + (if (i & 1 != 0) f(out.width - 1) else 0);
            const y = f(out.y) + 0.5 + (if (i & 2 != 0) f(out.height - 1) else 0);
            const p = m.source(x, y);
            const u = @floor(if (m.smooth) @as(f64, small(p.x - 0.5)) else p.x);
            const v = @floor(if (m.smooth) @as(f64, small(p.y - 0.5)) else p.y);
            const reach: f64 = if (m.smooth) 2 else 1;
            left = @min(left, u);
            top = @min(top, v);
            right = @max(right, u + reach);
            bottom = @max(bottom, v + reach);
        }
        left = @max(0, left);
        top = @max(0, top);
        right = @min(m.w, right);
        bottom = @min(m.h, bottom);
        if (left >= right or top >= bottom) return null;
        return .{ .x = @intFromFloat(left), .y = @intFromFloat(top), .width = @intFromFloat(right - left), .height = @intFromFloat(bottom - top) };
    }

    pub fn layer(m: *const Motion, dst: []u8, src: Region.ImageView, out: Region, input: Region) void {
        if (!(m.alpha > 0)) return;
        if (m.smooth) return m.filtered(dst, src, out, input);
        for (0..index(out.height)) |y| {
            const sy = @floor((f(y) + f(out.y) + 0.5 - m.cy) * m.co + m.h * 0.5);
            if (sy < f(input.y) or sy >= f(input.y + input.height)) continue;
            const row = @as(usize, @intFromFloat(sy - f(input.y))) * src.stride;
            for (0..index(out.width)) |x| {
                const sx = @floor((f(x) + f(out.x) + 0.5 - m.cx) * m.co + m.w * 0.5);
                if (sx < f(input.x) or sx >= f(input.x + input.width)) continue;
                const a = src.pixels[row + 4 * @as(usize, @intFromFloat(sx - f(input.x))) ..][0..4];
                const b = dst[(y * index(out.width) + x) * 4 ..][0..4];
                const front = f(a[3]) * m.alpha;
                if (front == 0) continue;
                if (front == 255) {
                    @memcpy(b, a);
                    continue;
                }
                const back = f(b[3]) * (1 - front / 255);
                const total = front + back;
                inline for (0..3) |k| b[k] = @intFromFloat(@round((front * f(a[k]) + back * f(b[k])) / total));
                b[3] = @intFromFloat(@round(total));
            }
        }
    }

    // Interpolate premultiplied colour. Outside the clip is transparent.
    fn filtered(m: *const Motion, dst: []u8, src: Region.ImageView, out: Region, input: Region) void {
        for (0..index(out.height)) |j| {
            for (0..index(out.width)) |i| {
                const x = f(i) + f(out.x) + 0.5;
                const y = f(j) + f(out.y) + 0.5;
                const p = m.source(x, y);
                const sx = small(p.x - 0.5);
                const sy = small(p.y - 0.5);
                if (sx <= -1 or sy <= -1 or sx >= m.w or sy >= m.h) continue;
                const a = m.coverage(x, y);
                if (a <= 0.001) continue;
                const ix: i32 = @intFromFloat(@floor(sx));
                const iy: i32 = @intFromFloat(@floor(sy));
                const fx = sx - @floor(sx);
                const fy = sy - @floor(sy);
                var v: [4]f32 = @splat(0);
                for (0..4) |q| {
                    const qx = ix + @as(i32, @intCast(q & 1));
                    const qy = iy + @as(i32, @intCast(q >> 1));
                    if (qx < input.x or qy < input.y or qx >= input.x + input.width or qy >= input.y + input.height) continue;
                    const s = src.pixels[index(qy - input.y) * src.stride + 4 * index(qx - input.x) ..][0..4];
                    const weight = (if (q & 1 != 0) fx else 1 - fx) * (if (q >> 1 != 0) fy else 1 - fy) * small(f(s[3]));
                    inline for (0..3) |k| v[k] = @mulAdd(f32, weight, small(f(s[k])), v[k]);
                    v[3] += weight;
                }
                if (v[3] <= 0) continue;
                const front = v[3] * a;
                const d = dst[4 * (j * index(out.width) + i) ..][0..4];
                const back = small(f(d[3])) * (1 - front / 255);
                const total = front + back;
                if (total < 0.5) continue;
                inline for (0..3) |k| {
                    var color = v[k] / v[3];
                    color = @mulAdd(f32, 255 - color, m.glow, color);
                    d[k] = @intFromFloat((front * color + back * small(f(d[k]))) / total + 0.5);
                }
                d[3] = @intFromFloat(total + 0.5);
            }
        }
    }
};
