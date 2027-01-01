//! Pictures as premultiplied float pixels, and the passes every effect needs.
const std = @import("std");
const Thread = @import("threads").Thread;
pub const P = @Vector(4, f32);
pub const heap = std.heap.c_allocator;

pub fn f(v: anytype) f32 {
    return @floatFromInt(v);
}
pub fn all(v: f32) P {
    return @splat(v);
}
pub fn smooth(lo: f32, hi: f32, x: f32) f32 {
    const t = std.math.clamp((x - lo) / @max(hi - lo, 1e-6), 0, 1);
    return t * t * (3 - 2 * t);
}

/// Cut `count` rows into even parts and work on them at the same time.
pub fn split(count: usize, context: anytype, comptime work: fn (@TypeOf(context), usize, usize) void) void {
    const C = @TypeOf(context);
    const Part = struct {
        context: C,
        from: usize,
        to: usize,
        fn run(raw: *anyopaque) void {
            const p: *@This() = @ptrCast(@alignCast(raw));
            work(p.context, p.from, p.to);
        }
    };
    const n: usize = if (count < 96) 1 else 8;
    var parts: [8]Part = undefined;
    var threads: [8]?Thread = @splat(null);
    for (parts[0..n], 0..) |*p, i| p.* = .{ .context = context, .from = count * i / n, .to = count * (i + 1) / n };
    for (1..n) |i| threads[i] = Thread.start(Part.run, &parts[i]);
    Part.run(&parts[0]);
    for (1..n) |i| if (threads[i]) |t| t.join() else Part.run(&parts[i]);
}

pub const Image = struct {
    px: []P,
    w: usize,
    h: usize,

    pub fn create(w: usize, h: usize) !Image {
        return .{ .px = try heap.alloc(P, w * h), .w = w, .h = h };
    }
    pub fn free(m: Image) void {
        heap.free(m.px);
    }
    pub fn copy(m: Image) !Image {
        const out = try create(m.w, m.h);
        @memcpy(out.px, m.px);
        return out;
    }
    pub fn row(m: Image, y: usize) []P {
        return m.px[y * m.w ..][0..m.w];
    }
    pub fn load(m: Image, rgba: []const u8) void {
        const Job = struct { m: Image, rgba: []const u8 };
        split(m.h, Job{ .m = m, .rgba = rgba }, struct {
            fn run(c: Job, from: usize, to: usize) void {
                for (c.m.px[from * c.m.w .. to * c.m.w], from * c.m.w..) |*p, i| {
                    const v: P = @floatFromInt(@as(@Vector(4, u8), c.rgba[4 * i ..][0..4].*));
                    const a = v[3] * (1.0 / 255.0);
                    p.* = (v * P{ a, a, a, 1 }) * all(1.0 / 255.0);
                }
            }
        }.run);
    }
    pub fn save(m: Image, rgba: []u8) void {
        const Job = struct { m: Image, rgba: []u8 };
        split(m.h, Job{ .m = m, .rgba = rgba }, struct {
            fn run(c: Job, from: usize, to: usize) void {
                for (c.m.px[from * c.m.w .. to * c.m.w], from * c.m.w..) |p, i| {
                    const a = std.math.clamp(p[3], 0, 1);
                    const k = if (a > 0.0005) 1 / a else 0;
                    const v = @min(@max(p * P{ k, k, k, 1 }, all(0)), all(1)) * all(255) + all(0.5);
                    c.rgba[4 * i ..][0..4].* = @as(@Vector(4, u8), @intFromFloat(v));
                }
            }
        }.run);
    }
    /// Bilinear at a pixel position whose whole numbers are pixel centres.
    /// `extend` repeats the border, otherwise everything outside is clear.
    pub fn at(m: Image, x: f32, y: f32, comptime extend: bool) P {
        const w = f(m.w);
        const h = f(m.h);
        var px = x;
        var py = y;
        if (extend) {
            px = std.math.clamp(x, 0, w - 1);
            py = std.math.clamp(y, 0, h - 1);
        } else if (!(x > -1 and y > -1 and x < w and y < h)) return all(0);
        const fx = @floor(px);
        const fy = @floor(py);
        const ix: isize = @intFromFloat(fx);
        const iy: isize = @intFromFloat(fy);
        const u = all(px - fx);
        const v = all(py - fy);
        const top = m.get(ix, iy, extend) * (all(1) - u) + m.get(ix + 1, iy, extend) * u;
        const low = m.get(ix, iy + 1, extend) * (all(1) - u) + m.get(ix + 1, iy + 1, extend) * u;
        return top * (all(1) - v) + low * v;
    }
    fn get(m: Image, x: isize, y: isize, comptime extend: bool) P {
        const inside = x >= 0 and y >= 0 and x < m.w and y < m.h;
        if (!inside) {
            if (!extend) return all(0);
            const cx: usize = @intCast(std.math.clamp(x, 0, @as(isize, @intCast(m.w)) - 1));
            const cy: usize = @intCast(std.math.clamp(y, 0, @as(isize, @intCast(m.h)) - 1));
            return m.px[cy * m.w + cx];
        }
        return m.px[@as(usize, @intCast(y)) * m.w + @as(usize, @intCast(x))];
    }
};

/// A Gaussian of standard deviation `sigma` pixels, as three box passes each
/// way. The cost does not depend on sigma, and it changes without steps.
pub fn blur(m: Image, sigma: f32) !void {
    if (!(sigma > 0.05)) return;
    const box = (@sqrt(4 * sigma * sigma + 1) - 1) * 0.5;
    const tmp = try Image.create(m.w, m.h);
    defer tmp.free();
    const Pass = struct { from: Image, to: Image, radius: usize, part: f32 };
    const r = @floor(box);
    var a = Pass{ .from = m, .to = tmp, .radius = @intFromFloat(r), .part = box - r };
    for (0..2) |axis| {
        for (0..3) |_| {
            if (axis == 0) split(m.h, a, struct {
                fn run(p: Pass, from: usize, to: usize) void {
                    for (from..to) |y| across(p.from.row(y), p.to.row(y), p.radius, p.part);
                }
            }.run) else split(m.w, a, struct {
                fn run(p: Pass, from: usize, to: usize) void {
                    down(p.from, p.to, from, to, p.radius, p.part);
                }
            }.run);
            std.mem.swap(Image, &a.from, &a.to);
        }
    }
    // Six passes end where they began.
}
fn across(src: []const P, dst: []P, radius: usize, part: f32) void {
    const n = src.len;
    const scale = all(1 / (2 * f(radius) + 1 + 2 * part));
    const edge = all(part);
    var sum = src[0] * all(f(radius));
    for (0..radius + 1) |i| sum += src[@min(i, n - 1)];
    for (dst, 0..) |*d, x| {
        const left = src[x -| (radius + 1)];
        const right = src[@min(n - 1, x + radius + 1)];
        d.* = (sum + (left + right) * edge) * scale;
        sum += right - src[x -| radius];
    }
}
fn down(src: Image, dst: Image, from: usize, to: usize, radius: usize, part: f32) void {
    const scale = all(1 / (2 * f(radius) + 1 + 2 * part));
    const edge = all(part);
    const last = src.h - 1;
    // Strips of a few columns keep the running sums in the first cache.
    var x = from;
    while (x < to) {
        var sums: [64]P = undefined;
        const n = @min(64, to - x);
        for (sums[0..n], 0..) |*s, i| {
            s.* = src.px[x + i] * all(f(radius));
            for (0..radius + 1) |y| s.* += src.px[@min(y, last) * src.w + x + i];
        }
        for (0..src.h) |y| {
            const above = src.px[(y -| (radius + 1)) * src.w + x ..][0..n];
            const below = src.px[@min(last, y + radius + 1) * src.w + x ..][0..n];
            const leaving = src.px[(y -| radius) * src.w + x ..][0..n];
            const out = dst.px[y * src.w + x ..][0..n];
            for (sums[0..n], above, below, leaving, out) |*s, a, b, l, *o| {
                o.* = (s.* + (a + b) * edge) * scale;
                s.* += b - l;
            }
        }
        x += n;
    }
}
test "a blur keeps the total and stays centred" {
    const m = try Image.create(101, 101);
    defer m.free();
    @memset(m.px, all(0));
    m.px[50 * 101 + 50] = all(1);
    try blur(m, 4.3);
    var sum: f32 = 0;
    var spread: f32 = 0;
    for (m.px, 0..) |p, i| {
        sum += p[0];
        const x = f(i % 101) - 50;
        spread += p[0] * x * x;
    }
    try std.testing.expectApproxEqAbs(@as(f32, 1), sum, 1e-3);
    try std.testing.expectApproxEqAbs(@as(f32, 4.3), @sqrt(spread), 0.08);
    try std.testing.expectApproxEqAbs(m.px[50 * 101 + 45][0], m.px[55 * 101 + 50][0], 1e-6);
}
