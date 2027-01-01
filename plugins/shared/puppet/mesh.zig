//! Pins insert vertices at the bind position. The projection and both
//! directions of navigation sample the same piecewise affine triangles.
const std = @import("std");
const heap = std.heap.c_allocator;

pub const Pin = struct { x: f64, y: f64, tx: f64, ty: f64, radius: f64 };
pub const Point = struct { x: f64, y: f64 };
pub const Size = struct { w: usize, h: usize };
const Vertex = struct {
    rest: Point,
    at: Point,
    inside: bool = false,
    moved: bool = false,
    fn init(x: f64, y: f64, pins: []const Pin) Vertex {
        const rest: Point = .{ .x = x, .y = y };
        var total: f64 = 1;
        var dx: f64 = 0;
        var dy: f64 = 0;
        var inside = false;
        for (pins) |p| {
            const a = x - p.x;
            const b = y - p.y;
            const d2 = a * a + b * b;
            if (d2 >= p.radius * p.radius) continue;
            inside = true;
            if (d2 == 0) return .{ .rest = rest, .at = .{ .x = p.tx, .y = p.ty }, .inside = true, .moved = x != p.tx or y != p.ty };
            const t = @sqrt(d2) / p.radius;
            const k = t * t * (3 - 2 * t);
            const weight = (1 - k) / k;
            dx += (p.tx - p.x) * weight;
            dy += (p.ty - p.y) * weight;
            total += weight;
        }
        return .{ .rest = rest, .at = .{ .x = x + dx / total, .y = y + dy / total }, .inside = inside, .moved = dx != 0 or dy != 0 };
    }
    fn reversed(a: Vertex) Vertex {
        return .{ .rest = a.at, .at = a.rest };
    }
};

fn f(x: anytype) f64 {
    return @floatFromInt(x);
}
fn u(x: f64) usize {
    return @intFromFloat(x);
}
fn byte(x: f64) u8 {
    return @intFromFloat(x + 0.5);
}

pub fn moving(pins: []const Pin) bool {
    for (pins) |p| if (p.tx != p.x or p.ty != p.y) return true;
    return false;
}

fn axis(out: *[514]f64, length: f64, step: f64, pins: []const Pin, vertical: bool) []f64 {
    const cells = u(@ceil(length / step));
    var n = cells + 1;
    for (out[0..n], 0..) |*v, i| v.* = f(i) * length / f(cells);
    for (pins) |pin| {
        const p = if (vertical) pin.y else pin.x;
        const r = pin.radius;
        const nodes = [3]f64{ p, p - r, p + r };
        for (nodes[0..if (r < step) @as(usize, 3) else 1]) |v| if (v > 0 and v < length) {
            out[n] = v;
            n += 1;
        };
    }
    std.mem.sort(f64, out[0..n], {}, std.sort.asc(f64));
    var keep: usize = 1;
    for (out[1..n]) |v| if (v - out[keep - 1] > 1e-7) {
        out[keep] = v;
        keep += 1;
    };
    out[keep - 1] = length;
    return out[0..keep];
}

pub const Planes = struct {
    src: []const u8,
    mask: ?[]const u8,
    dst: []u8,
    cover: ?[]u8,

    // Interpolate straight RGBA in premultiplied space, but keep A8 separate.
    fn sample(im: Planes, size: Size, point: Point, at: usize) void {
        const x = std.math.clamp(point.x - 0.5, 0, f(size.w - 1));
        const y = std.math.clamp(point.y - 0.5, 0, f(size.h - 1));
        const i = u(x);
        const j = u(y);
        const a = x - f(i);
        const b = y - f(j);
        const p = j * size.w + i;
        const right: usize = @intFromBool(i + 1 < size.w);
        const down = if (j + 1 < size.h) size.w else 0;
        const indices = [4]usize{ p, p + right, p + down, p + right + down };
        const weights = [4]f64{ (1 - a) * (1 - b), a * (1 - b), (1 - a) * b, a * b };
        var rgb: [3]f64 = @splat(0);
        var alpha: f64 = 0;
        var mask: f64 = 0;
        for (indices, weights) |idx, w| {
            const q = im.src[idx * 4 ..];
            const k = w * f(q[3]);
            alpha += k;
            for (0..3) |s| rgb[s] += f(q[s]) * k;
            if (im.mask) |m| mask += w * f(m[idx]);
        }
        const out = im.dst[at * 4 ..];
        out[3] = byte(alpha);
        for (0..3) |s| out[s] = if (out[3] != 0) byte(rgb[s] / alpha) else 0;
        if (im.mask != null) im.cover.?[at] = byte(mask);
    }
};

const Triangle = struct {
    a: Vertex,
    b: Vertex,
    c: Vertex,
    fn area(t: Triangle) f64 {
        const a = t.a.at;
        const b = t.b.at;
        const c = t.c.at;
        return (b.x - a.x) * (c.y - a.y) - (b.y - a.y) * (c.x - a.x);
    }
    fn project(t: Triangle, det: f64, p: Point) ?Point {
        const a = t.a;
        const b = t.b;
        const c = t.c;
        const dx = p.x - a.at.x;
        const dy = p.y - a.at.y;
        const s = (dx * (c.at.y - a.at.y) - dy * (c.at.x - a.at.x)) / det;
        const v = (dy * (b.at.x - a.at.x) - dx * (b.at.y - a.at.y)) / det;
        if (s < -1e-9 or v < -1e-9 or s + v > 1 + 1e-9) return null;
        return .{ .x = a.rest.x + s * (b.rest.x - a.rest.x) + v * (c.rest.x - a.rest.x), .y = a.rest.y + s * (b.rest.y - a.rest.y) + v * (c.rest.y - a.rest.y) };
    }
    fn hit(t: Triangle, p: Point, reverse: bool) ?Point {
        if (t.area() <= 1e-10) return null;
        const face: Triangle = if (reverse) .{ .a = t.a.reversed(), .b = t.b.reversed(), .c = t.c.reversed() } else t;
        const a = face.a.at;
        const b = face.b.at;
        const c = face.c.at;
        if (p.x < @min(a.x, b.x, c.x) or p.x > @max(a.x, b.x, c.x) or p.y < @min(a.y, b.y, c.y) or p.y > @max(a.y, b.y, c.y)) return null;
        return face.project(face.area(), p);
    }
    fn draw(t: Triangle, size: Size, im: Planes) void {
        const det = t.area();
        if (det <= 1e-10) return;
        const a = t.a.at;
        const b = t.b.at;
        const c = t.c.at;
        const x0 = @max(0, @ceil(@min(a.x, b.x, c.x) - 0.5));
        const x1 = @min(f(size.w - 1), @floor(@max(a.x, b.x, c.x) - 0.5));
        const y0 = @max(0, @ceil(@min(a.y, b.y, c.y) - 0.5));
        const y1 = @min(f(size.h - 1), @floor(@max(a.y, b.y, c.y) - 0.5));
        if (x0 > x1 or y0 > y1) return;
        for (u(y0)..u(y1) + 1) |y| for (u(x0)..u(x1) + 1) |x| {
            const pt = t.project(det, .{ .x = f(x) + 0.5, .y = f(y) + 0.5 }) orelse continue;
            im.sample(size, pt, y * size.w + x);
        };
    }
};

fn edge(size: Size, guide: []u8, a: Vertex, b: Vertex) void {
    if (!a.inside and !b.inside) return;
    const steep = @abs(b.at.y - a.at.y) > @abs(b.at.x - a.at.x);
    const x0 = if (steep) a.at.y else a.at.x;
    const x1 = if (steep) b.at.y else b.at.x;
    const y0 = if (steep) a.at.x else a.at.y;
    const y1 = if (steep) b.at.x else b.at.y;
    if (x0 == x1) return;
    const first = @max(0, @ceil(@min(x0, x1) - 0.5));
    const last = @min(f(if (steep) size.h else size.w) - 1, @floor(@max(x0, x1) - 0.5));
    if (first > last) return;
    for (u(first)..u(last) + 1) |i| {
        const y = y0 + (f(i) + 0.5 - x0) * (y1 - y0) / (x1 - x0) - 0.5;
        const low = @floor(y);
        for ([2]f64{ low, low + 1 }) |j| {
            if (j < 0 or j >= f(if (steep) size.w else size.h)) continue;
            const at = if (steep) i * size.w + u(j) else u(j) * size.w + i;
            const alpha = byte(135 * (1 - @abs(j - y)));
            if (alpha > guide[4 * at + 3]) guide[4 * at ..][0..4].* = .{ 22, 214, 244, alpha };
        }
    }
}

const Cell = struct {
    a: Vertex,
    b: Vertex,
    d: Vertex,
    e: Vertex,
    fn moved(v: Cell) bool {
        return v.a.moved or v.b.moved or v.d.moved or v.e.moved;
    }
    fn first(v: Cell) Triangle {
        return .{ .a = v.a, .b = v.b, .c = v.e };
    }
    fn last(v: Cell) Triangle {
        return .{ .a = v.a, .b = v.e, .c = v.d };
    }
};

pub const Grid = struct {
    vertices: []Vertex,
    nx: usize,
    ny: usize,
    pub fn init(size: Size, pins: []const Pin, cells: usize) !Grid {
        if (size.w == 0 or size.h == 0 or pins.len > 128 or cells < 8 or cells > 128) return error.InvalidGrid;
        var xs: [514]f64 = undefined;
        var ys: [514]f64 = undefined;
        const step = f(@max(size.w, size.h)) / f(cells);
        const xx = axis(&xs, f(size.w), step, pins, false);
        const yy = axis(&ys, f(size.h), step, pins, true);
        const vertices = try heap.alloc(Vertex, xx.len * yy.len);
        for (yy, 0..) |y, j| for (xx, 0..) |x, i| {
            vertices[j * xx.len + i] = Vertex.init(x, y, pins);
        };
        return .{ .vertices = vertices, .nx = xx.len, .ny = yy.len };
    }
    pub fn deinit(g: Grid) void {
        heap.free(g.vertices);
    }
    fn cell(g: Grid, i: usize, j: usize) Cell {
        const p = g.vertices[j * g.nx + i ..];
        return .{ .a = p[0], .b = p[1], .d = p[g.nx], .e = p[g.nx + 1] };
    }

    // A folded mesh may cover a point twice. The last painted face wins.
    pub fn position(g: Grid, p: Point, reverse: bool) ?Point {
        var cleared = false;
        for (1..g.ny) |j| for (1..g.nx) |i| {
            const v = g.cell(g.nx - 1 - i, g.ny - 1 - j);
            if (!v.moved()) continue;
            if (p.x >= v.a.rest.x and p.x < v.e.rest.x and p.y >= v.a.rest.y and p.y < v.e.rest.y) cleared = true;
            if (v.last().hit(p, reverse)) |q| return q;
            if (v.first().hit(p, reverse)) |q| return q;
        };
        return if (cleared) null else p;
    }

    // Clear all displaced footprints before drawing any triangles. Leave
    // unchanged cells byte-identical, including hidden RGB.
    pub fn warp(g: Grid, size: Size, im: Planes, guide: ?[]u8) void {
        @memcpy(im.dst, im.src);
        if (im.mask) |m| @memcpy(im.cover.?, m);
        for (0..2) |pass| for (0..g.ny - 1) |j| for (0..g.nx - 1) |i| {
            const v = g.cell(i, j);
            if (pass == 0) if (guide) |p| {
                edge(size, p, v.a, v.b);
                edge(size, p, v.a, v.d);
                edge(size, p, v.a, v.e);
                if (i + 2 == g.nx) edge(size, p, v.b, v.e);
                if (j + 2 == g.ny) edge(size, p, v.d, v.e);
            };
            if (!v.moved()) continue;
            if (pass == 0) {
                const x0 = u(@ceil(v.a.rest.x - 0.5));
                const x1 = u(@ceil(v.e.rest.x - 0.5));
                for (u(@ceil(v.a.rest.y - 0.5))..u(@ceil(v.e.rest.y - 0.5))) |y| {
                    const at = y * size.w + x0;
                    @memset(im.dst[4 * at ..][0 .. 4 * (x1 - x0)], 0);
                    if (im.mask != null) @memset(im.cover.?[at..][0 .. x1 - x0], 0);
                }
            } else {
                v.first().draw(size, im);
                v.last().draw(size, im);
            }
        };
    }
};
