//! The full-canvas subpixel grid stays fixed when a consumer asks for a tile.
//! OR coverage for one stroke before applying opacity, so a semitransparent
//! brush does not darken its own joins or retraced areas.
const std = @import("std");
const ct = @import("cutrans");
const heap = std.heap.c_allocator;
const Point = struct { x: f64, y: f64, r: f64 = 0 };
const Span = struct { first: usize, stop: usize = 0 };

fn f(x: anytype) f64 {
    return @floatFromInt(x);
}
fn u(x: anytype) usize {
    return @intCast(x);
}
fn int(x: f64) i32 {
    return @intFromFloat(x);
}
fn byte(x: f64) u8 {
    return @intFromFloat(@min(255, @max(0, x + 0.5)));
}

pub fn color(c: ct.Call, row: ct.Value) ?[3]u8 {
    const s = c.slice(c.get(row, "color")) orelse return null;
    if (s.len != 7 or s[0] != '#') return null;
    var rgb: [3]u8 = undefined;
    for (&rgb, 0..) |*ch, i| {
        const a = std.fmt.charToDigit(s[1 + i * 2], 16) catch return null;
        const b = std.fmt.charToDigit(s[2 + i * 2], 16) catch return null;
        ch.* = a * 16 + b;
    }
    return rgb;
}

const Mask = struct {
    x: i32,
    y: i32,
    w: i32,
    h: i32,
    bits: []u16,
    rows: []Span,

    fn span(m: Mask, row: usize, left: f64, right: f64) void {
        if (left >= right or right <= f(m.x) or left >= f(m.x + m.w)) return;
        const a = u(int(@ceil(@max(f(m.x), left) * 4 - 0.5)) - m.x * 4);
        const b = u(int(@ceil(@min(f(m.x + m.w), right) * 4 - 0.5)) - m.x * 4);
        if (a >= b) return;
        const line = m.bits[row / 4 * u(m.w) ..];
        const shift: u4 = @intCast((row & 3) * 4);
        const i = a / 4;
        const j = (b - 1) / 4;
        const range = &m.rows[row / 4];
        range.first = @min(range.first, i);
        range.stop = @max(range.stop, j + 1);
        const first: u16 = (@as(u16, 15) << @intCast(a & 3)) & 15;
        const last: u16 = @as(u16, 15) >> @intCast(3 - ((b - 1) & 3));
        if (i == j) {
            line[i] |= (first & last) << shift;
        } else {
            line[i] |= first << shift;
            for (line[i + 1 .. j]) |*pixel| pixel.* |= @as(u16, 15) << shift;
            line[j] |= last << shift;
        }
    }

    // A varying radius sweeps the convex hull of the two endpoint discs.
    // Intersect their arcs and common exterior tangents with each scanline.
    fn sweep(m: Mask, a: Point, b: Point) void {
        if (a.r == 0 and b.r == 0) return;
        const dx = b.x - a.x;
        const dy = b.y - a.y;
        const distance = @sqrt(dx * dx + dy * dy);
        const dr = b.r - a.r;
        var sides: [2][2]Point = undefined;
        const count: usize = if (distance > @abs(dr)) 2 else 0;
        if (count != 0) {
            const vx = dx / distance;
            const vy = dy / distance;
            const k = dr / distance;
            const h = @sqrt(@max(0, 1 - k * k));
            for (&sides, [2]f64{ h, -h }) |*side, s| {
                const nx = -k * vx - s * vy;
                const ny = -k * vy + s * vx;
                side.* = .{ .{ .x = a.x + a.r * nx, .y = a.y + a.r * ny }, .{ .x = b.x + b.r * nx, .y = b.y + b.r * ny } };
            }
        }
        const first = int(@floor(@max(f(m.y), @min(a.y - a.r, b.y - b.r)) * 4)) - m.y * 4;
        const stop = int(@ceil(@min(f(m.y + m.h), @max(a.y + a.r, b.y + b.r)) * 4)) - m.y * 4;
        if (stop <= first) return;
        for (u(first)..u(stop)) |row| {
            const y = f(m.y) + (f(row) + 0.5) / 4;
            var lo = f(m.x + m.w);
            var hi = f(m.x);
            for ([2]Point{ a, b }) |p| {
                const d = y - p.y;
                if (@abs(d) <= p.r) {
                    const x = @sqrt(@max(0, p.r * p.r - d * d));
                    lo = @min(lo, p.x - x);
                    hi = @max(hi, p.x + x);
                }
            }
            for (sides[0..count]) |side| {
                const q, const s = side;
                if ((q.y > y) == (s.y > y)) continue;
                const x = q.x + (s.x - q.x) * (y - q.y) / (s.y - q.y);
                lo = @min(lo, x);
                hi = @max(hi, x);
            }
            m.span(row, lo, hi);
        }
    }

    fn fill(m: Mask, points: []const Point) !void {
        const cuts = try heap.alloc(f64, points.len);
        defer heap.free(cuts);
        for (0..u(m.h) * 4) |row| {
            const y = f(m.y) + (f(row) + 0.5) / 4;
            var n: usize = 0;
            var prev = points[points.len - 1];
            for (points) |p| {
                defer prev = p;
                if ((p.y > y) == (prev.y > y)) continue;
                cuts[n] = p.x + (prev.x - p.x) * (y - p.y) / (prev.y - p.y);
                n += 1;
            }
            std.mem.sort(f64, cuts[0..n], {}, std.sort.asc(f64));
            for (0..n / 2) |i| m.span(row, cuts[2 * i], cuts[2 * i + 1]);
        }
    }
};

fn blend(d: *[4]u8, rgb: [3]u8, coverage: f64, erase: bool) void {
    const base = f(d[3]) * (1 - coverage);
    const ink = if (erase) 0 else coverage * 255;
    d[3] = byte(base + ink);
    if (d[3] == 0) {
        @memset(d[0..3], 0);
    } else if (!erase) {
        for (0..3) |k| d[k] = byte((f(d[k]) * base + f(rgb[k]) * ink) / (base + ink));
    }
}

// Inverse translate the tile. Fractional offsets require one extra neighbour
// on that axis. Interpolate premultiplied values to suppress hidden RGB.
fn image(c: ct.Call, id: u64, dst: []u8, w: i32, h: i32, area: ct.Region, dx: f64, dy: f64) !void {
    const sx = int(@floor(-dx));
    const sy = int(@floor(-dy));
    const fx = -dx - f(sx);
    const fy = -dy - f(sy);
    const left = @max(0, area.x + sx);
    const top = @max(0, area.y + sy);
    const right = @min(w, area.x + sx + area.width + @as(i32, @intFromBool(fx != 0)));
    const bottom = @min(h, area.y + sy + area.height + @as(i32, @intFromBool(fy != 0)));
    if (right <= left or bottom <= top) return;
    const region: ct.Region = .{ .x = left, .y = top, .width = right - left, .height = bottom - top };
    const q = c.clone(c.request()) orelse return error.Upstream;
    c.put(q, "region", region.rect(c) orelse return error.Upstream);
    const value = c.read(id, q) orelse return error.Upstream;
    const src = ct.Region.view(c, q, value) orelse return error.InvalidImage;
    if (fx == 0 and fy == 0) {
        for (0..u(region.height)) |y| {
            const at = (u(top - sy - area.y) + y) * u(area.width) + u(left - sx - area.x);
            const len = u(region.width) * 4;
            @memcpy(dst[at * 4 ..][0..len], src.pixels[y * src.stride ..][0..len]);
        }
        return;
    }
    for (0..u(area.height)) |y| for (0..u(area.width)) |x| {
        var alpha: f64 = 0;
        var sum: [3]f64 = @splat(0);
        for (0..2) |j| {
            const yy = area.y + @as(i32, @intCast(y + j)) + sy;
            if (yy < top or yy >= bottom) continue;
            for (0..2) |i| {
                const xx = area.x + @as(i32, @intCast(x + i)) + sx;
                if (xx < left or xx >= right) continue;
                const p = src.pixels[u(yy - top) * src.stride + u(xx - left) * 4 ..];
                const weight = (if (i != 0) fx else 1 - fx) * (if (j != 0) fy else 1 - fy) * f(p[3]);
                alpha += weight;
                for (0..3) |k| sum[k] += weight * f(p[k]);
            }
        }
        const d = dst[(y * u(area.width) + x) * 4 ..];
        d[3] = byte(alpha);
        if (d[3] != 0) for (0..3) |k| {
            d[k] = byte(sum[k] / alpha);
        };
    };
}

pub fn paint(c: ct.Call, layer: ct.Value, w: i32, h: i32, area: ct.Region, rgba: []u8) !void {
    const dx = c.number(layer, "x") * f(w);
    const dy = c.number(layer, "y") * f(h);
    const id: u64 = @intFromFloat(c.number(layer, "image"));
    if (id != 0) try image(c, id, rgba, w, h, area, dx, dy);
    const strokes = c.get(layer, "strokes");
    for (0..c.count(strokes)) |index| {
        const stroke = c.at(strokes, index);
        const rows = c.get(stroke, "points");
        const n = c.count(rows);
        const mode = c.text(c.get(stroke, "mode")) orelse return error.InvalidStroke;
        const rgb = color(c, stroke) orelse return error.InvalidStroke;
        const fill = ct.equal(mode, "fill");
        const erase = ct.equal(mode, "erase");
        const opacity = c.number(stroke, "opacity");
        if (n == 0 or (fill and n < 3) or opacity <= 0) continue;
        const radius = if (fill) 0 else c.number(stroke, "size") * f(@min(w, h)) * 0.5;
        const points = try heap.alloc(Point, n);
        defer heap.free(points);
        var x0 = f(w);
        var y0 = f(h);
        var x1: f64 = 0;
        var y1: f64 = 0;
        for (points, 0..) |*p, i| {
            const point = c.at(rows, i);
            p.* = .{ .x = c.number(point, "x") * f(w) + dx, .y = c.number(point, "y") * f(h) + dy, .r = c.number(point, "pressure") * radius };
            x0 = @min(x0, p.x - p.r);
            x1 = @max(x1, p.x + p.r);
            y0 = @min(y0, p.y - p.r);
            y1 = @max(y1, p.y + p.r);
        }
        const left = int(@floor(@max(x0, f(area.x))));
        const top = int(@floor(@max(y0, f(area.y))));
        const width = int(@ceil(@min(x1, f(area.x + area.width)))) - left;
        const height = int(@ceil(@min(y1, f(area.y + area.height)))) - top;
        if (width <= 0 or height <= 0) continue;
        const bits = try heap.alloc(u16, u(width) * u(height));
        defer heap.free(bits);
        const ranges = try heap.alloc(Span, u(height));
        defer heap.free(ranges);
        @memset(bits, 0);
        @memset(ranges, .{ .first = u(width) });
        const mask: Mask = .{ .x = left, .y = top, .w = width, .h = height, .bits = bits, .rows = ranges };
        if (fill) try mask.fill(points) else if (n == 1) mask.sweep(points[0], points[0]) else {
            for (points[0 .. n - 1], points[1..]) |a, b| mask.sweep(a, b);
        }
        for (ranges, 0..) |range, y| {
            if (range.first >= range.stop) continue;
            const row = rgba[((u(top - area.y) + y) * u(area.width) + u(left - area.x)) * 4 ..];
            for (range.first..range.stop) |x| {
                const value = bits[y * u(width) + x];
                if (value != 0) blend(row[x * 4 ..][0..4], rgb, opacity * f(@popCount(value)) / 16, erase);
            }
        }
    }
}

const V = ct.Value;
const L = ct.Layers;

pub fn project(c: ct.Call, v: V, q: V) V {
    const rows = c.get(v, "layers");
    const out = L.select(c, "/layers", rows, q) orelse return null;
    const area = ct.Region.parse(c, out) orelse return c.fail("画布取样区域无效");
    const w: i32 = @intFromFloat(c.number(out, "width"));
    const h: i32 = @intFromFloat(c.number(out, "height"));
    const bytes = area.byteCount();
    var remaining: usize = 512 * 1024 * 1024;
    const layers = c.get(out, "layers");
    for (0..c.count(layers)) |i| {
        const item = c.at(layers, i);
        const layer = c.byKey(rows, c.text(c.get(item, "$id")) orelse return null) orelse return c.fail("图层无效");
        const style = L.style(c, item) orelse return c.fail("图层或混合模式无效");
        if (!L.wantsPixels(c, q, style)) continue;
        if (c.number(layer, "image") == 0 and c.count(c.get(layer, "strokes")) == 0) continue;
        if (bytes > remaining) return c.fail("图层像素超过 512 MiB，请缩小取样区域或减少图层");
        remaining -= bytes;
        const rgba = c.buffer(bytes) orelse return null;
        paint(c, layer, w, h, area, rgba.bytes) catch |err| return switch (err) {
            error.OutOfMemory => c.fail("画笔覆盖采样内存不足，请减小画幅或笔触范围"),
            error.InvalidStroke => c.fail("笔画需指定模式和 #RRGGBB 颜色"),
            error.InvalidImage => c.fail("图层底图需提供所选区域或整幅画面的 RGBA8"),
            error.Upstream => null,
        };
        c.put(item, "pixels", rgba.value);
    }
    return out;
}
