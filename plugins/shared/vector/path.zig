//! CPU paths in image space. Rendering and picking use the same flattened
//! edges, even-odd fill and round stroke, including under nonuniform scale.
const std = @import("std");
const heap = std.heap.c_allocator;

pub const Point = struct {
    x: f64,
    y: f64,
    fn mid(a: Point, b: Point) Point {
        return .{ .x = (a.x + b.x) * 0.5, .y = (a.y + b.y) * 0.5 };
    }
};
fn point(x: f64, y: f64) Point {
    return .{ .x = x, .y = y };
}
pub const Mat = struct {
    a: f64 = 1,
    b: f64 = 0,
    c: f64 = 0,
    d: f64 = 1,
    x: f64 = 0,
    y: f64 = 0,
    pub fn det(m: Mat) f64 {
        return m.a * m.d - m.b * m.c;
    }
    pub fn map(m: Mat, p: Point) Point {
        return .{ .x = m.a * p.x + m.c * p.y + m.x, .y = m.b * p.x + m.d * p.y + m.y };
    }
    pub fn transform(m: Mat, x: f64, y: f64, angle: f64, sx: f64, sy: f64) Mat {
        const origin = m.map(point(x, y));
        const r = angle * std.math.pi / 180;
        const co = @cos(r);
        const si = @sin(r);
        return .{ .a = (m.a * co + m.c * si) * sx, .b = (m.b * co + m.d * si) * sx, .c = (m.c * co - m.a * si) * sy, .d = (m.d * co - m.b * si) * sy, .x = origin.x, .y = origin.y };
    }
};
pub const Color = [4]u8;
pub fn color(s: []const u8) ?Color {
    if ((s.len != 7 and s.len != 9) or s[0] != '#') return null;
    var out: Color = @splat(255);
    for (0..(s.len - 1) / 2) |i| {
        const hi = std.fmt.charToDigit(s[1 + 2 * i], 16) catch return null;
        const lo = std.fmt.charToDigit(s[2 + 2 * i], 16) catch return null;
        out[i] = hi * 16 + lo;
    }
    return out;
}

fn f(x: anytype) f64 {
    return @floatFromInt(x);
}
fn u(x: f64) usize {
    return @intFromFloat(x);
}

const Edge = struct {
    a: Point,
    b: Point,
    stroke: bool,
    fn byTop(_: void, x: *const Edge, y: *const Edge) bool {
        return @min(x.a.y, x.b.y) < @min(y.a.y, y.b.y);
    }
};
pub const Path = struct {
    edges: std.ArrayList(Edge) = .empty,
    transform: Mat,
    first: ?Point = null,
    current: Point = undefined,

    pub fn deinit(p: *Path) void {
        p.edges.deinit(heap);
    }
    fn line(p: *Path, b: Point, stroke: bool) !void {
        if (p.edges.items.len >= 1 << 20) return error.PathTooComplex;
        try p.edges.append(heap, .{ .a = p.current, .b = b, .stroke = stroke });
        p.current = b;
    }
    fn close(p: *Path, stroke: bool) !void {
        if (p.first) |a| {
            if (!std.meta.eql(a, p.current)) try p.line(a, stroke);
            p.first = null;
        }
    }
    fn start(p: *Path, a: Point) !void {
        try p.close(false);
        p.first = a;
        p.current = a;
    }

    // Subdivide in screen coordinates. The second differences also detect a
    // collinear curve that doubles back beyond one of its endpoints.
    fn cubic(p: *Path, b: Point, c: Point, d: Point, depth: u8) error{ OutOfMemory, PathTooComplex }!void {
        const a = p.current;
        if (depth >= 14 or @max(@abs(a.x - 2 * b.x + c.x), @abs(a.y - 2 * b.y + c.y), @abs(b.x - 2 * c.x + d.x), @abs(b.y - 2 * c.y + d.y)) <= 0.08) {
            return p.line(d, true);
        }
        const ab = a.mid(b);
        const bc = b.mid(c);
        const cd = c.mid(d);
        const l = ab.mid(bc);
        const r = bc.mid(cd);
        try p.cubic(ab, l, l.mid(r), depth + 1);
        try p.cubic(r, cd, d, depth + 1);
    }

    pub fn roundRect(p: *Path, w: f64, h: f64, radius: f64, ellipse: bool) !void {
        const rx = if (ellipse) w / 2 else @min(radius, @min(w, h) / 2);
        const ry = if (ellipse) h / 2 else rx;
        const m = p.transform;
        const extent = rx * std.math.hypot(m.a, m.b) + ry * std.math.hypot(m.c, m.d);
        const steps = u(@min(4096, @max(1, @ceil(2.5 * @sqrt(extent)))));
        for (0..4) |corner| {
            const cx = if (corner == 0 or corner == 3) w / 2 - rx else rx - w / 2;
            const cy = if (corner < 2) h / 2 - ry else ry - h / 2;
            for (0..steps + 1) |i| {
                const angle = (f(corner) + f(i) / f(steps)) * (std.math.pi / 2.0);
                const q = m.map(point(cx + rx * @cos(angle), cy + ry * @sin(angle)));
                if (corner == 0 and i == 0) try p.start(q) else if (!std.meta.eql(q, p.current)) try p.line(q, true);
            }
        }
        try p.close(true);
    }

    pub fn hit(p: *const Path, q: Point, fill: bool, lineWidth: f64) bool {
        var inside = false;
        const pen = Pen.init(p.transform, lineWidth);
        for (p.edges.items) |edge| {
            if (fill) if (crossing(edge, q.y)) |x| {
                if (x > q.x) inside = !inside;
            };
            if (edge.stroke and lineWidth > 0) if (pen.span(edge, q.y)) |s| {
                if (q.x >= s.left and q.x <= s.right) return true;
            };
        }
        return inside;
    }
};

// Read numbers in the shared paths grammar. strtod advances one token so
// adjacent signs and exponents are handled exactly as in the author input.
extern "c" fn strtod([*:0]const u8, *[*:0]const u8) f64;
fn skip(s: *[*:0]const u8) void {
    while (true) switch (s.*[0]) {
        ' ', ',', '\n', '\r', '\t' => s.* += 1,
        else => return,
    };
}
pub fn parse(path: ?*Path, input: [*:0]const u8) !void {
    var s = input;
    var count: usize = 0;
    var open = false;
    while (true) {
        skip(&s);
        const op = s[0];
        if (op == 0) break;
        s += 1;
        count += 1;
        if (count > 4096 or (!open and op != 'M')) return error.InvalidPath;
        const n: usize = switch (op) {
            'M', 'L' => 2,
            'Q' => 4,
            'C' => 6,
            'Z' => 0,
            else => return error.InvalidPath,
        };
        var a: [6]f64 = undefined;
        for (a[0..n]) |*value| {
            skip(&s);
            const before = s;
            value.* = strtod(before, &s);
            if (s == before or !(@abs(value.*) <= 32768)) return error.InvalidPath;
        }
        open = op != 'Z';
        const p = path orelse continue;
        const m = p.transform;
        if (op == 'Z') {
            try p.close(true);
            continue;
        }
        const b = m.map(point(a[0], a[1]));
        switch (op) {
            'M' => try p.start(b),
            'L' => try p.line(b, true),
            'Q' => {
                const c = m.map(point(a[2], a[3]));
                const start = p.current;
                try p.cubic(point((start.x + 2 * b.x) / 3, (start.y + 2 * b.y) / 3), point((c.x + 2 * b.x) / 3, (c.y + 2 * b.y) / 3), c, 0);
            },
            'C' => try p.cubic(b, m.map(point(a[2], a[3])), m.map(point(a[4], a[5])), 0),
            else => unreachable,
        }
    }
    if (count == 0) return error.InvalidPath;
    if (path) |p| try p.close(false);
}

const Span = struct {
    left: f64,
    right: f64,
    fn less(_: void, a: Span, b: Span) bool {
        return a.left < b.left;
    }
};
fn crossing(e: Edge, y: f64) ?f64 {
    if ((e.a.y > y) == (e.b.y > y)) return null;
    return e.a.x + (e.b.x - e.a.x) * (y - e.a.y) / (e.b.y - e.a.y);
}

// A transformed disc is an ellipse. Removing a horizontal shear makes its
// scanline half-width rx * sqrt(1 - (dy/ry)^2). Sweep that ellipse along
// the segment, including both exterior tangents, to obtain a round stroke.
const Pen = struct {
    rx: f64,
    ry: f64,
    shear: f64,
    fn init(m: Mat, width: f64) Pen {
        const sy = std.math.hypot(m.b, m.d);
        return .{ .rx = width * 0.5 * @abs(m.det()) / sy, .ry = width * 0.5 * sy, .shear = (m.a * m.b + m.c * m.d) / (sy * sy) };
    }
    fn span(p: Pen, e: Edge, y: f64) ?Span {
        if (y < @min(e.a.y, e.b.y) - p.ry or y > @max(e.a.y, e.b.y) + p.ry) return null;
        var lo = std.math.inf(f64);
        var hi = -lo;
        for ([2]Point{ e.a, e.b }) |center| {
            const dy = y - center.y;
            if (@abs(dy) > p.ry) continue;
            const x = center.x + p.shear * dy;
            const half = p.rx * @sqrt(@max(0, 1 - (dy / p.ry) * (dy / p.ry)));
            lo = @min(lo, x - half);
            hi = @max(hi, x + half);
        }
        const dy = e.b.y - e.a.y;
        if (dy != 0) {
            const dx = e.b.x - e.a.x;
            const a = (dx - p.shear * dy) / p.rx;
            const b = dy / p.ry;
            const inv = 1 / @sqrt(a * a + b * b);
            const oy = a * inv * p.ry;
            const ox = -b * inv * p.rx + p.shear * oy;
            for ([2]f64{ 1, -1 }) |side| {
                const t = (y - e.a.y - side * oy) / dy;
                if (t < 0 or t > 1) continue;
                const x = e.a.x + t * dx + side * ox;
                lo = @min(lo, x);
                hi = @max(hi, x);
            }
        }
        return if (lo <= hi) .{ .left = lo, .right = hi } else null;
    }
};

pub const Raster = struct {
    pixels: []u8,
    w: usize,
    h: usize,
    coverage: []f64,
    const samples = 8;

    pub fn init(pixels: []u8, w: usize, h: usize) !Raster {
        return .{ .pixels = pixels, .w = w, .h = h, .coverage = try heap.alloc(f64, w) };
    }
    pub fn deinit(r: Raster) void {
        heap.free(r.coverage);
    }

    fn cover(r: Raster, left: f64, right: f64) void {
        const a = @max(0, left);
        const b = @min(f(r.w), right);
        if (a >= b) return;
        const first = u(a);
        const last = u(@ceil(b)) - 1;
        if (first == last) {
            r.coverage[first] += b - a;
        } else {
            r.coverage[first] += f(first + 1) - a;
            for (r.coverage[first + 1 .. last]) |*v| v.* += 1;
            r.coverage[last] += b - f(last);
        }
    }

    // Sample Y at regular offsets and integrate exact horizontal coverage.
    // Merge intersecting stroke spans before applying opacity once.
    pub fn draw(r: Raster, p: *const Path, ink: Color, opacity: f64, width: f64, screen: bool) !void {
        if (ink[3] == 0 or opacity <= 0 or p.edges.items.len == 0) return;
        const stroke = width > 0;
        const pen = Pen.init(if (screen) .{} else p.transform, width);
        var x0 = f(r.w);
        var x1: f64 = 0;
        var y0 = f(r.h);
        var y1: f64 = 0;
        const pad = pen.rx + @abs(pen.shear) * pen.ry;
        for (p.edges.items) |edge| {
            x0 = @min(x0, edge.a.x - pad, edge.b.x - pad);
            x1 = @max(x1, edge.a.x + pad, edge.b.x + pad);
            y0 = @min(y0, edge.a.y - pen.ry, edge.b.y - pen.ry);
            y1 = @max(y1, edge.a.y + pen.ry, edge.b.y + pen.ry);
        }
        const left = u(@max(0, x0));
        const right = u(@min(f(r.w), @ceil(x1)));
        const top = u(@max(0, y0));
        const bottom = u(@min(f(r.h), @ceil(y1)));
        if (left >= right or top >= bottom) return;
        const cuts = try heap.alloc(f64, if (stroke) 0 else p.edges.items.len);
        defer heap.free(cuts);
        const spans = try heap.alloc(Span, if (stroke) p.edges.items.len else 0);
        defer heap.free(spans);
        // Sort once, retaining only edges that can cross the current row.
        // Expired edges move to the consumed prefix, leaving the unread
        // suffix in order. This keeps a long curve cheap at large scales.
        const order = try heap.alloc(*const Edge, p.edges.items.len);
        defer heap.free(order);
        for (order, p.edges.items) |*entry, *edge| entry.* = edge;
        std.mem.sort(*const Edge, order, {}, Edge.byTop);
        var first: usize = 0;
        var end: usize = 0;
        for (top..bottom) |row| {
            while (end < order.len and @min(order[end].a.y, order[end].b.y) - pen.ry < f(row + 1)) end += 1;
            for (first..end) |i| {
                const e = order[i];
                if ((stroke and !e.stroke) or @max(e.a.y, e.b.y) + pen.ry <= f(row)) {
                    order[i] = order[first];
                    first += 1;
                }
            }
            if (first == end) continue;
            @memset(r.coverage[left..right], 0);
            for (0..samples) |k| {
                const y = f(row) + (f(k) + 0.5) / samples;
                var n: usize = 0;
                if (stroke) {
                    for (order[first..end]) |e| {
                        spans[n] = pen.span(e.*, y) orelse continue;
                        n += 1;
                    }
                    if (n == 0) continue;
                    std.mem.sort(Span, spans[0..n], {}, Span.less);
                    var s = spans[0];
                    for (spans[1..n]) |next| {
                        if (next.left > s.right) {
                            r.cover(s.left, s.right);
                            s = next;
                        } else s.right = @max(s.right, next.right);
                    }
                    r.cover(s.left, s.right);
                } else {
                    for (order[first..end]) |e| {
                        cuts[n] = crossing(e.*, y) orelse continue;
                        n += 1;
                    }
                    std.mem.sort(f64, cuts[0..n], {}, std.sort.asc(f64));
                    for (0..n / 2) |i| r.cover(cuts[2 * i], cuts[2 * i + 1]);
                }
            }
            for (r.coverage[left..right], left..) |total, x| {
                if (total <= 0) continue;
                const d = r.pixels[4 * (row * r.w + x) ..];
                const a = f(ink[3]) * opacity * @min(1, total / samples);
                const b = f(d[3]) * (1 - a / 255);
                if (a + b < 0.5) continue;
                for (0..3) |ch| d[ch] = @intFromFloat((a * f(ink[ch]) + b * f(d[ch])) / (a + b) + 0.5);
                d[3] = @intFromFloat(a + b + 0.5);
            }
        }
    }
};

test "an even-odd hole stays empty and its curved outline remains pickable" {
    var path: Path = .{ .transform = .{} };
    defer path.deinit();
    try parse(&path, "M 0 0 L 48 0 L 48 48 L 0 48 Z M 8 8 Q 24 16 40 8 L 40 40 L 8 40 Z");
    var pixels: [48 * 48 * 4]u8 = @splat(0);
    const raster = try Raster.init(&pixels, 48, 48);
    defer raster.deinit();
    try raster.draw(&path, .{ 20, 80, 160, 128 }, 1, 0, false);
    try std.testing.expectEqual(@as(u8, 0), pixels[(24 * 48 + 24) * 4 + 3]);
    try std.testing.expectEqual(@as(u8, 128), pixels[(3 * 48 + 24) * 4 + 3]);
    try std.testing.expect(!path.hit(point(24, 24), true, 2));
    try std.testing.expect(path.hit(point(24, 12), false, 2));
}

test "stroke scales with the parent and open contours have no closing stroke" {
    var path: Path = .{ .transform = .{ .a = 2, .d = 3 } };
    defer path.deinit();
    try parse(&path, "M1 1 L10 1 L10 10");
    try std.testing.expect(path.hit(point(12, 5.9), false, 2));
    try std.testing.expect(!path.hit(point(12, 6.1), false, 2));
    try std.testing.expect(!path.hit(point(10, 15), false, 2));
    try std.testing.expectError(error.InvalidPath, parse(null, "M 0 0 Q 1 2"));
    try std.testing.expectError(error.InvalidPath, parse(null, "M 0 0 Z L 8 9"));
}
