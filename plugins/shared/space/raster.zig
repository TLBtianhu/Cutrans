//! Software rasterizer. Both the picker and the image interpolate reciprocal
//! depth on the same triangles after clipping against the near plane.
const std = @import("std");
const ct = @import("cutrans");
pub const scene = @import("scene.zig");
const Vec = scene.Vec;
const vec = scene.vec;
const f = scene.f;
const Camera = scene.Camera;
const Scene = scene.Scene;
const V = ct.Value;
const Call = ct.Call;
const Pixel = [4]u8;

fn channel(v: f64) u8 {
    return @intFromFloat(@min(255, @max(0, 255 * v + 0.5)));
}
fn solid(rgb: Vec) Pixel {
    return .{ channel(rgb.x), channel(rgb.y), channel(rgb.z), 255 };
}
fn coord(seed: *u32, extent: usize) i32 {
    seed.* = seed.* *% 1664525 +% 1013904223;
    return @intCast((@as(u64, seed.*) * extent) >> 32);
}
fn clamp(x: f64, lo: usize, hi: usize) usize {
    return @intFromFloat(@max(f(lo), @min(x, f(hi))));
}

const Face = struct {
    a: Vec,
    b: Vec,
    d: Vec,
    id: usize,
    ink: Pixel,
    fn depth(p: Face, x: f64, y: f64, area: f64) ?f64 {
        const dx = x - p.a.x;
        const dy = y - p.a.y;
        const u = (dx * (p.d.y - p.a.y) - dy * (p.d.x - p.a.x)) / area;
        const v = (dy * (p.b.x - p.a.x) - dx * (p.b.y - p.a.y)) / area;
        if (u < -1e-9 or v < -1e-9 or u + v > 1.000000001) return null;
        return p.a.z + u * (p.b.z - p.a.z) + v * (p.d.z - p.a.z);
    }
    fn area2(p: Face) f64 {
        return (p.b.x - p.a.x) * (p.d.y - p.a.y) - (p.b.y - p.a.y) * (p.d.x - p.a.x);
    }
};
pub const Hit = struct {
    x: f64,
    y: f64,
    closest: f64 = 0,
    id: ?usize = null,
    fn accept(h: *Hit, p: Face) !void {
        const area = p.area2();
        if (@abs(area) < 1e-12) return;
        const z = p.depth(h.x, h.y, area) orelse return;
        if (z > h.closest) {
            h.id = p.id;
            h.closest = z;
        }
    }
};
const Faces = struct {
    alloc: std.mem.Allocator,
    items: std.ArrayList(Face) = .empty,
    fn accept(list: *Faces, p: Face) !void {
        try list.items.append(list.alloc, p);
    }
};

const Target = struct {
    w: usize,
    h: usize,
    depth: []f32,
    pixels: []Pixel,
    mask: ?[]bool = null,
    selected: ?usize = null,
    top: usize = 0,
    rows: usize,

    fn backdrop(out: Target, c: Call, v: V) void {
        const end = out.top + out.rows;
        @memset(out.depth[0 .. out.rows * out.w], 0);
        if (c.matches(v, "sky", "transparent")) {
            @memset(out.pixels[0 .. out.rows * out.w], @splat(0));
            return;
        }
        const base = scene.color(c, v, "background") orelse vec(0, 0, 0);
        const stars = c.matches(v, "sky", "stars");
        for (out.top..end) |y| {
            const frac = (f(y) + 0.5) / f(out.h);
            const rgb = if (stars) base.add(vec(0.08 * frac, 0.05 * frac, 0.15 * frac)) else base;
            @memset(out.pixels[(y - out.top) * out.w ..][0..out.w], solid(rgb));
        }
        if (!stars) return;
        var seed: u32 = 0x8debb75;
        const n = 180 * out.w / out.h;
        for (0..n) |i| {
            const x = coord(&seed, out.w);
            const y = coord(&seed, out.h);
            const radius = @max(0.48, f(out.h) * (if (i % 15 == 0) @as(f64, 0.00165) else 0.00075));
            const size: i32 = @intFromFloat(@ceil(radius * 2.2));
            if (y + size < out.top or y - size >= end) continue;
            var j = -size;
            while (j <= size) : (j += 1) {
                if (y + j < out.top or y + j >= end) continue;
                const row: usize = @intCast(y + j);
                var l = -size;
                while (l <= size) : (l += 1) {
                    if (x + l < 0 or x + l >= out.w) continue;
                    const p = &out.pixels[(row - out.top) * out.w + @as(usize, @intCast(x + l))];
                    const b = @exp(-0.85 * (f(l) * f(l) + f(j) * f(j)) / (radius * radius)) * (0.24 + 0.72 * f(i % 7) / 6);
                    for (p[0..3]) |*ch| ch.* = @intFromFloat(f(ch.*) + f(255 - ch.*) * b);
                }
            }
        }
    }

    fn accept(out: *Target, p: Face) !void {
        const a = p.a;
        const b = p.b;
        const d = p.d;
        const miny = @min(a.y, b.y, d.y);
        const maxy = @max(a.y, b.y, d.y);
        if (maxy < f(out.top) or miny >= f(out.top + out.rows)) return;
        const minx = @min(a.x, b.x, d.x);
        const maxx = @max(a.x, b.x, d.x);
        if (maxx < 0 or minx >= f(out.w)) return;
        const area = p.area2();
        if (@abs(area) < 1e-12) return;
        const x0 = clamp(minx, 0, out.w - 1);
        const x1 = clamp(maxx, 0, out.w - 1);
        const y0 = clamp(miny, out.top, out.top + out.rows - 1);
        const y1 = clamp(maxy, out.top, out.top + out.rows - 1);
        const points = [_]Vec{ a, b, d, a };
        for (y0..y1 + 1) |y| {
            const cy = f(y) + 0.5;
            var lo = f(x1);
            var hi = f(x0);
            var crossed = false;
            for (points[0..3], points[1..]) |from, to| {
                const start = from.y - cy;
                const stop = to.y - cy;
                if ((start < 0) == (stop < 0)) continue;
                const x = from.x + (to.x - from.x) * (start / (start - stop));
                lo = @min(lo, x);
                hi = @max(hi, x);
                crossed = true;
            }
            // A grazing edge can miss both intersections. Keep two spare
            // pixels on either side and always use the exact per-pixel test.
            const left = if (crossed) clamp(@floor(lo) - 2, x0, x1) else x0;
            const right = if (crossed) clamp(@ceil(hi) + 2, x0, x1) else x1;
            const row = (y - out.top) * out.w;
            for (left..right + 1) |x| {
                const z: f32 = @floatCast(p.depth(f(x) + 0.5, cy, area) orelse continue);
                const i = row + x;
                if (z <= out.depth[i]) continue;
                out.depth[i] = z;
                out.pixels[i] = p.ink;
                if (out.mask) |mask| mask[i] = out.selected == p.id;
            }
        }
    }

    fn outline(out: Target, c: Call, aa: usize) !void {
        const mask = out.mask.?;
        const w = out.w;
        for (0..out.h) |y| {
            if (y % 32 == 0 and c.cancelled()) return error.Cancelled;
            for (0..w) |x| {
                const i = y * w + x;
                if (!mask[i]) continue;
                for (1..2 * aa + 1) |d| {
                    if ((x >= d and !mask[i - d]) or (x + d < w and !mask[i + d]) or
                        (y >= d and !mask[i - w * d]) or (y + d < out.h and !mask[i + w * d]))
                    {
                        out.pixels[i] = if (d <= aa) .{ 255, 237, 118, 255 } else .{ 42, 33, 61, 255 };
                        break;
                    }
                }
            }
        }
    }
};

pub fn draw(c: Call, v: V, s: *const Scene, cam: Camera, sink: anytype) !void {
    const lamp = c.get(v, "light");
    const light = scene.direction(c.number(lamp, "yaw") * scene.rad, c.number(lamp, "pitch") * scene.rad);
    const ambient = c.number(lamp, "ambient");
    const power = c.number(lamp, "intensity");
    for (s.tri.items, 0..) |t, index| {
        if (index % 256 == 0 and c.cancelled()) return error.Cancelled;
        const p = [_]Vec{ cam.view(t.a), cam.view(t.b), cam.view(t.c) };
        var poly: [4]Vec = undefined;
        var n: usize = 0;
        const near = 0.01;
        for (p, 0..) |a, j| {
            const b = p[(j + 1) % 3];
            if (a.z >= near) {
                poly[n] = cam.project(a);
                n += 1;
            }
            if ((a.z < near) != (b.z < near)) {
                var q = a.add(b.sub(a).mul((near - a.z) / (b.z - a.z)));
                q.z = near;
                poly[n] = cam.project(q);
                n += 1;
            }
        }
        if (n < 3) continue;
        var normal = t.b.sub(t.a).cross(t.c.sub(t.a)).unit();
        const eye = cam.eye.sub(t.a.add(t.b).add(t.c).mul(1.0 / 3.0)).unit();
        if (normal.dot(eye) < 0) normal = normal.mul(-1);
        const diffuse = @max(0, normal.dot(light));
        const edge = 1 - normal.dot(eye);
        var rgb = s.colors[t.mesh].mul(ambient + power * diffuse);
        rgb = rgb.add(vec(0.08, 0.16, 0.26).mul(power * edge * edge * edge));
        rgb = rgb.add(vec(0.25, 0.22, 0.19).mul(power * std.math.pow(f64, @max(0, normal.dot(light.add(eye).unit())), 20)));
        for (2..n) |k| try sink.accept(.{ .a = poly[0], .b = poly[k - 1], .d = poly[k], .id = t.mesh, .ink = solid(rgb) });
    }
}

fn resolve(c: Call, dst: []Pixel, w: usize, src: []const Pixel, comptime opaque_only: bool) !void {
    for (0..dst.len / w) |y| {
        if (y % 32 == 0 and c.cancelled()) return error.Cancelled;
        for (0..w) |x| {
            const p = src[4 * y * w + 2 * x ..];
            const a = p[0];
            const b = p[1];
            const d = p[2 * w];
            const e = p[2 * w + 1];
            const count: u16 = if (opaque_only) 4 else (@as(u16, a[3]) + b[3] + d[3] + e[3]) / 255;
            if (count == 0) continue;
            const pixel = &dst[y * w + x];
            inline for (0..3) |k| pixel[k] = @intCast((@as(u16, a[k]) + b[k] + d[k] + e[k]) / count);
            pixel[3] = @intCast((count * 255 + 2) / 4);
        }
    }
}

fn render(c: Call, v: V, s: *const Scene, cam: Camera, selected: ?usize, w: usize, h: usize, aa: usize, dst: []Pixel) !void {
    // Four samples per pixel. Opaque, unselected scenes only need a strip
    // of 32 rows at a time. Selection outlines span adjacent strips.
    const bands = aa == 2 and selected == null and !c.matches(v, "sky", "transparent");
    const rows = if (bands) @min(32, h) else h;
    const n = w * rows * aa * aa;
    const alloc = c.allocator();
    const depth = try alloc.alloc(f32, n);
    defer alloc.free(depth);
    const pixels = if (aa == 1) dst else try alloc.alloc(Pixel, n);
    defer if (aa != 1) alloc.free(pixels);
    var target: Target = .{ .w = w * aa, .h = h * aa, .rows = rows * aa, .depth = depth, .pixels = pixels, .selected = selected };
    if (bands) {
        var list: Faces = .{ .alloc = alloc };
        defer list.items.deinit(alloc);
        try draw(c, v, s, cam, &list);
        var y: usize = 0;
        while (y < h) : (y += rows) {
            if (c.cancelled()) return error.Cancelled;
            const count = @min(rows, h - y);
            target.top = 2 * y;
            target.rows = 2 * count;
            target.backdrop(c, v);
            for (list.items.items) |face| try target.accept(face);
            try resolve(c, dst[y * w ..][0 .. count * w], w, pixels, true);
        }
        return;
    }
    if (selected != null) {
        target.mask = try alloc.alloc(bool, n);
        @memset(target.mask.?, false);
    }
    defer if (target.mask) |mask| alloc.free(mask);
    target.backdrop(c, v);
    try draw(c, v, s, cam, &target);
    if (target.mask != null) try target.outline(c, aa);
    if (aa == 2) try resolve(c, dst, w, pixels, false);
}

pub fn frame(c: Call, v: V, editor: V, selected: ?usize) V {
    const q = c.request();
    const w: usize = @intFromFloat(c.number(q, "width"));
    const h: usize = @intFromFloat(c.number(q, "height"));
    const t = c.number(q, "t");
    if (w < 1 or h < 1 or w * h > 33554432) return c.fail("三维画幅上限为 33554432 像素");
    if (c.cancelled()) return null;
    const out = c.buffer(w * h * 4) orelse return c.fail("无法创建三维画幅");
    var s = Scene.build(c, v, t) catch |err| {
        if (err == error.Cancelled) return null;
        return c.fail("无法创建三角网格");
    };
    defer s.deinit();
    const aa: usize = if (w * h <= 2073600) 2 else 1;
    const cam = Camera.init(c, v, editor, t, f(w * aa), f(h * aa));
    render(c, v, &s, cam, selected, w, h, aa, std.mem.bytesAsSlice(Pixel, out.bytes)) catch |err| {
        if (err == error.Cancelled) return null;
        return c.fail("无法创建深度缓冲");
    };
    return out.value;
}
