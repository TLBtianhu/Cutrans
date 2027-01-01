//! Every effect of ct.picture. Lengths are shares of the picture height, so a
//! small preview and the exported film agree. People see them in percent. Anything random depends only on
//! the time, never on what was drawn before.
const std = @import("std");
const im = @import("image.zig");
const Table = @import("cube.zig").Table;
const Image = im.Image;
const P = im.P;
const f = im.f;
const all = im.all;
const smooth = im.smooth;
const tau = std.math.tau;

pub const Grade = struct { exposure: f32 = 0, contrast: f32 = 1, saturation: f32 = 1, warmth: f32 = 0, tint: f32 = 0, shadows: f32 = 0, highlights: f32 = 1, gamma: f32 = 1, hue: f32 = 0 };
pub const Blur = struct {
    style: enum { soft, motion, zoom } = .soft,
    size: f32 = 0.01,
    way: f32 = 0,
    x: f32 = 0.5,
    y: f32 = 0.5,
    pub const percent = .{"size"};
};
pub const Sharpen = struct {
    strength: f32 = 0.6,
    size: f32 = 0.002,
    pub const percent = .{"size"};
};
pub const Glow = struct {
    strength: f32 = 0.6,
    threshold: f32 = 0.6,
    size: f32 = 0.03,
    color: P = all(1),
    pub const percent = .{"size"};
};
pub const Lens = struct {
    bulge: f32 = 0,
    fringe: f32 = 0.003,
    zoom: f32 = 1,
    pub const percent = .{"fringe"};
};
pub const Vignette = struct { strength: f32 = 0.5, size: f32 = 0.75, soft: f32 = 0.5 };
pub const Grain = struct {
    strength: f32 = 0.08,
    size: f32 = 0.002,
    colored: bool = false,
    pub const percent = .{"size"};
};
pub const Screen = struct { strength: f32 = 0.25, lines: f32 = 240, dots: f32 = 0.15 };
pub const Pixel = struct {
    size: f32 = 0.02,
    pub const percent = .{"size"};
};
pub const Dots = struct {
    size: f32 = 0.015,
    angle: f32 = 30,
    paper: P = all(1),
    pub const percent = .{"size"};
};
pub const Key = struct { color: P = .{ 0, 1, 0, 1 }, reach: f32 = 0.25, soft: f32 = 0.12, clean: f32 = 1 };
pub const Matte = struct { invert: bool = false, light: bool = false };
pub const Outline = struct {
    width: f32 = 0.006,
    color: P = all(1),
    pub const percent = .{"width"};
};
pub const Shadow = struct {
    x: f32 = 0.01,
    y: f32 = 0.015,
    size: f32 = 0.01,
    color: P = .{ 0, 0, 0, 0.6 },
    pub const percent = .{ "x", "y", "size" };
};
pub const Duotone = struct { dark: P = .{ 0.1, 0.08, 0.25, 1 }, light: P = .{ 1, 0.85, 0.75, 1 } };
pub const Shake = struct {
    strength: f32 = 0.01,
    speed: f32 = 8,
    turn: f32 = 0.5,
    pub const percent = .{"strength"};
};
pub const Glitch = struct { strength: f32 = 0.5, speed: f32 = 10 };
pub const Mirror = struct { style: enum { left, right, top, bottom, kaleidoscope } = .left, slices: f32 = 6, angle: f32 = 0 };
pub const Fill = struct { color: P = .{ 0, 0, 0, 1 } };

/// One value of a pixel at a time, the same everywhere in the picture.
fn each(m: Image, context: anytype, comptime change: fn (@TypeOf(context), P) P) void {
    const Job = struct { m: Image, c: @TypeOf(context) };
    im.split(m.h, Job{ .m = m, .c = context }, struct {
        fn run(j: Job, from: usize, to: usize) void {
            @setFloatMode(.optimized);
            for (j.m.px[from * j.m.w .. to * j.m.w]) |*p| p.* = change(j.c, p.*);
        }
    }.run);
}
/// Every pixel is made again from its position. x and y are in pixels.
fn remake(to: Image, context: anytype, comptime make: fn (@TypeOf(context), f32, f32) P) void {
    const Job = struct { m: Image, c: @TypeOf(context) };
    im.split(to.h, Job{ .m = to, .c = context }, struct {
        fn run(j: Job, from: usize, end: usize) void {
            for (from..end) |y| for (j.m.row(y), 0..) |*p, x| {
                p.* = make(j.c, f(x), f(y));
            };
        }
    }.run);
}
fn replace(m: Image, context: anytype, comptime make: fn (@TypeOf(context), f32, f32) P) !void {
    const old = try m.copy();
    defer old.free();
    var c = context;
    c.from = old;
    remake(m, c, make);
}
fn luma(p: P) f32 {
    return 0.299 * p[0] + 0.587 * p[1] + 0.114 * p[2];
}
fn straight(p: P) P {
    const k = if (p[3] > 0.0005) 1 / p[3] else 0;
    return p * P{ k, k, k, 1 };
}
fn back(rgb: P, a: f32) P {
    return P{ rgb[0] * a, rgb[1] * a, rgb[2] * a, a };
}

const steps = 1024;
const Curves = struct { tables: [3][steps + 2]f32 = undefined, matrix: [3]P = undefined };
pub fn grade(m: Image, o: Grade) !void {
    const c = try im.heap.create(Curves);
    defer im.heap.destroy(c);
    // Exposure and white balance act on light, the values are encoded.
    const light = @exp2(o.exposure / 2.2);
    const gains = [3]f32{ @exp2(0.35 * o.warmth + 0.12 * o.tint), @exp2(-0.25 * o.tint), @exp2(-0.35 * o.warmth + 0.12 * o.tint) };
    for (&c.tables, gains) |*t, g| for (t, 0..) |*v, i| {
        var x = f(i) / steps * light * g;
        x = (x - 0.5) * o.contrast + 0.5;
        x = o.shadows + x * (o.highlights - o.shadows);
        v.* = std.math.pow(f32, @max(0, x), 1 / @max(0.05, o.gamma));
    };
    // Turn the hue around grey, then pull towards or away from grey.
    const co = @cos(o.hue * tau / 360);
    const si = @sin(o.hue * tau / 360);
    const third = (1 - co) / 3;
    const cross = si * @sqrt(1.0 / 3.0);
    const turn = [3][3]f32{ .{ co + third, third - cross, third + cross }, .{ third + cross, co + third, third - cross }, .{ third - cross, third + cross, co + third } };
    const grey = [3]f32{ 0.299, 0.587, 0.114 };
    for (0..3) |col| {
        var g: f32 = 0;
        for (0..3) |r| g += grey[r] * turn[r][col];
        c.matrix[col] = .{ g + (turn[0][col] - g) * o.saturation, g + (turn[1][col] - g) * o.saturation, g + (turn[2][col] - g) * o.saturation, 0 };
    }
    each(m, @as(*const Curves, c), struct {
        fn change(t: *const Curves, p: P) P {
            if (p[3] <= 0) return p;
            const v = @min(@max(straight(p), all(0)), all(1)) * all(steps);
            const i: @Vector(4, u32) = @intFromFloat(v);
            const part = v - @floor(v);
            const a = P{ t.tables[0][i[0]], t.tables[1][i[1]], t.tables[2][i[2]], 0 };
            const b = P{ t.tables[0][i[0] + 1], t.tables[1][i[1] + 1], t.tables[2][i[2] + 1], 0 };
            const x = a + (b - a) * part;
            const rgb = t.matrix[0] * all(x[0]) + t.matrix[1] * all(x[1]) + t.matrix[2] * all(x[2]);
            return back(@min(@max(rgb, all(0)), all(1)), p[3]);
        }
    }.change);
}
pub fn table(m: Image, t: Table) void {
    each(m, t, struct {
        fn change(c: Table, p: P) P {
            return if (p[3] <= 0) p else back(c.look(straight(p)), p[3]);
        }
    }.change);
}
pub fn blur(m: Image, o: Blur) !void {
    const h = f(m.h);
    if (o.style == .soft) return im.blur(m, o.size * h);
    const C = struct { from: Image = undefined, o: Blur, dx: f32, dy: f32, n: usize };
    const reach = o.size * h * 2;
    const n: usize = @intFromFloat(std.math.clamp(@ceil(reach), 2, 48));
    try replace(m, C{ .o = o, .dx = @cos(o.way * tau / 360) * reach, .dy = @sin(o.way * tau / 360) * reach, .n = n }, struct {
        fn make(c: C, x: f32, y: f32) P {
            var dx = c.dx;
            var dy = c.dy;
            if (c.o.style == .zoom) {
                dx = (x - c.o.x * f(c.from.w)) * c.o.size * 4;
                dy = (y - c.o.y * f(c.from.h)) * c.o.size * 4;
            }
            var sum = all(0);
            for (0..c.n) |i| {
                const t = (f(i) + 0.5) / f(c.n) - 0.5;
                sum += c.from.at(x + dx * t, y + dy * t, true);
            }
            return sum * all(1 / f(c.n));
        }
    }.make);
}
pub fn sharpen(m: Image, o: Sharpen) !void {
    const soft = try m.copy();
    defer soft.free();
    try im.blur(soft, o.size * f(m.h));
    const Job = struct { m: Image, soft: Image, k: P };
    im.split(m.h, Job{ .m = m, .soft = soft, .k = all(o.strength) }, struct {
        fn run(j: Job, from: usize, to: usize) void {
            for (j.m.px[from * j.m.w .. to * j.m.w], j.soft.px[from * j.m.w .. to * j.m.w]) |*p, s| {
                const a = p.*[3];
                const v = p.* + (p.* - s) * j.k;
                p.* = @min(@max(v, all(0)), all(a));
                p.*[3] = a;
            }
        }
    }.run);
}
pub fn glow(m: Image, o: Glow) !void {
    const light = try m.copy();
    defer light.free();
    each(light, o, struct {
        fn change(c: Glow, p: P) P {
            const top = @max(p[0], p[1], p[2]);
            return p * all(smooth(c.threshold - 0.15, c.threshold + 0.25, top));
        }
    }.change);
    try im.blur(light, o.size * f(m.h));
    const Job = struct { m: Image, light: Image, k: P };
    im.split(m.h, Job{ .m = m, .light = light, .k = o.color * all(o.strength * 1.6) * P{ 1, 1, 1, 0 } + P{ 0, 0, 0, o.strength } }, struct {
        fn run(j: Job, from: usize, to: usize) void {
            for (j.m.px[from * j.m.w .. to * j.m.w], j.light.px[from * j.m.w .. to * j.m.w]) |*p, l| {
                // Screen. The glow also shows where the picture itself is clear.
                const add = @min(l * j.k, all(1));
                p.* = p.* + add - p.* * add;
            }
        }
    }.run);
}
pub fn lens(m: Image, o: Lens) !void {
    const C = struct { from: Image = undefined, o: Lens };
    try replace(m, C{ .o = o }, struct {
        fn make(c: C, x: f32, y: f32) P {
            const w = f(c.from.w);
            const h = f(c.from.h);
            const half = 0.5 * @sqrt(w * w + h * h);
            const px = (x + 0.5 - w * 0.5) / half;
            const py = (y + 0.5 - h * 0.5) / half;
            const r = px * px + py * py;
            const k = (1 + c.o.bulge * r) / @max(0.01, c.o.zoom) * half;
            var out: P = undefined;
            inline for (.{ 1, 0, -1 }, 0..) |side, ch| {
                const s = k * (1 + side * c.o.fringe * 2 * r);
                const p = c.from.at(px * s + w * 0.5 - 0.5, py * s + h * 0.5 - 0.5, false);
                out[ch] = p[ch];
                if (ch == 1) out[3] = p[3];
            }
            out[3] = @max(out[3], out[0], out[1], out[2]);
            return out;
        }
    }.make);
}
pub fn vignette(m: Image, o: Vignette) void {
    const Job = struct { m: Image, o: Vignette };
    im.split(m.h, Job{ .m = m, .o = o }, struct {
        fn run(j: Job, from: usize, to: usize) void {
            for (from..to) |y| {
                const v = (f(y) + 0.5) / f(j.m.h) * 2 - 1;
                for (j.m.row(y), 0..) |*p, x| {
                    const u = (f(x) + 0.5) / f(j.m.w) * 2 - 1;
                    const r = @sqrt((u * u + v * v) * 0.5);
                    const k = 1 - j.o.strength * smooth(j.o.size - j.o.soft * 0.5, j.o.size + j.o.soft * 0.5, r);
                    p.* *= P{ k, k, k, 1 };
                }
            }
        }
    }.run);
}
fn hash(x: u32, y: u32, z: u32) u32 {
    var h = x *% 0x8da6b343 ^ y *% 0xd8163841 ^ z *% 0xcb1ab31f;
    h = (h ^ h >> 13) *% 0x5bd1e995;
    h = (h ^ h >> 15) *% 0x2c1b3c6d;
    return h ^ h >> 14;
}
fn chance(x: u32, y: u32, z: u32) f32 {
    return @as(f32, @floatFromInt(hash(x, y, z) >> 8)) * (1.0 / 16777216.0);
}
fn tick(time: f64, speed: f32) u32 {
    const n = @floor(time * speed + 1e-6);
    return @truncate(@as(u64, @bitCast(@as(i64, @intFromFloat(std.math.clamp(n, -9e15, 9e15))))));
}
pub fn grain(m: Image, o: Grain, time: f64) void {
    const Job = struct { m: Image, o: Grain, cell: f32, seed: u32 };
    im.split(m.h, Job{ .m = m, .o = o, .cell = @max(1, o.size * f(m.h)), .seed = tick(time, 24) }, struct {
        fn spot(j: Job, x: f32, y: f32, layer: u32) f32 {
            const fx = @floor(x);
            const fy = @floor(y);
            const u = x - fx;
            const v = y - fy;
            const ix: u32 = @intFromFloat(fx);
            const iy: u32 = @intFromFloat(fy);
            const z = j.seed *% 7 +% layer;
            const a = chance(ix, iy, z) + (chance(ix + 1, iy, z) - chance(ix, iy, z)) * u;
            const b = chance(ix, iy + 1, z) + (chance(ix + 1, iy + 1, z) - chance(ix, iy + 1, z)) * u;
            return (a + (b - a) * v) * 2 - 1;
        }
        fn run(j: Job, from: usize, to: usize) void {
            for (from..to) |y| for (j.m.row(y), 0..) |*p, x| {
                const a = p.*[3];
                if (a <= 0) continue;
                const px = f(x) / j.cell;
                const py = f(y) / j.cell;
                const one = spot(j, px, py, 0);
                const n = if (j.o.colored) P{ one, spot(j, px, py, 1), spot(j, px, py, 2), 0 } else P{ one, one, one, 0 };
                // Film shows its grain in the middle tones.
                const l = luma(p.*) / a;
                const k = j.o.strength * (0.35 + 2.6 * l * (1 - l)) * a;
                p.* = @min(@max(p.* + n * all(k), all(0)), all(a));
                p.*[3] = a;
            };
        }
    }.run);
}
pub fn screen(m: Image, o: Screen) void {
    const Job = struct { m: Image, o: Screen };
    im.split(m.h, Job{ .m = m, .o = o }, struct {
        fn run(j: Job, from: usize, to: usize) void {
            for (from..to) |y| {
                const phase = (f(y) + 0.5) / f(j.m.h) * j.o.lines;
                const dark = 1 - j.o.strength * (0.5 + 0.5 * @cos(tau * phase));
                for (j.m.row(y), 0..) |*p, x| {
                    const px = (f(x) + 0.5) / f(j.m.h) * j.o.lines;
                    var mask = P{ dark, dark, dark, 1 };
                    inline for (0..3) |ch| mask[ch] *= 1 + j.o.dots * @cos(tau * (px - f(ch) / 3.0));
                    const a = p.*[3];
                    p.* = @min(p.* * mask, all(a));
                }
            }
        }
    }.run);
}
pub fn pixel(m: Image, o: Pixel) !void {
    const cell = @max(1, o.size * f(m.h));
    if (cell <= 1) return;
    // An average, not one sample, so nothing flickers while things move.
    const soft = try m.copy();
    defer soft.free();
    try im.blur(soft, cell * 0.29);
    const C = struct { from: Image, cell: f32 };
    remake(m, C{ .from = soft, .cell = cell }, struct {
        fn make(c: C, x: f32, y: f32) P {
            const cx = (@floor((x + 0.5 - f(c.from.w) * 0.5) / c.cell) + 0.5) * c.cell + f(c.from.w) * 0.5 - 0.5;
            const cy = (@floor((y + 0.5 - f(c.from.h) * 0.5) / c.cell) + 0.5) * c.cell + f(c.from.h) * 0.5 - 0.5;
            return c.from.at(cx, cy, true);
        }
    }.make);
}
pub fn dots(m: Image, o: Dots) !void {
    const cell = @max(2, o.size * f(m.h));
    const soft = try m.copy();
    defer soft.free();
    try im.blur(soft, cell * 0.29);
    const C = struct { from: Image, cell: f32, co: f32, si: f32, paper: P };
    remake(m, C{ .from = soft, .cell = cell, .co = @cos(o.angle * tau / 360), .si = @sin(o.angle * tau / 360), .paper = o.paper }, struct {
        fn make(c: C, x: f32, y: f32) P {
            const u = (x * c.co + y * c.si) / c.cell;
            const v = (y * c.co - x * c.si) / c.cell;
            var cover: f32 = 0;
            var ink = all(0);
            // A dark dot is larger than its cell and reaches its neighbours.
            for (0..9) |k| {
                const cu = @floor(u) + 0.5 + f(k % 3) - 1;
                const cv = @floor(v) + 0.5 + f(k / 3) - 1;
                const p = c.from.at((cu * c.co - cv * c.si) * c.cell, (cv * c.co + cu * c.si) * c.cell, true);
                const s = straight(p);
                const r = 0.75 * @sqrt(@max(0, 1 - luma(s)));
                const q = @sqrt((u - cu) * (u - cu) + (v - cv) * (v - cv));
                const in = std.math.clamp((r - q) * c.cell + 0.5, 0, 1);
                if (in > cover) {
                    cover = in;
                    ink = s;
                }
            }
            const a = c.from.at(x, y, true)[3];
            const strong = @min(ink * all(0.75), all(1));
            return back(c.paper + (strong - c.paper) * all(cover), a);
        }
    }.make);
}
const Chroma = struct { cb: f32, cr: f32 };
fn chroma(rgb: P) Chroma {
    const y = luma(rgb);
    return .{ .cb = (rgb[2] - y) * 0.564, .cr = (rgb[0] - y) * 0.713 };
}
pub fn key(m: Image, o: Key) void {
    const C = struct { o: Key, c: Chroma, top: usize };
    const top: usize = if (o.color[1] >= o.color[0] and o.color[1] >= o.color[2]) 1 else if (o.color[2] >= o.color[0]) 2 else 0;
    each(m, C{ .o = o, .c = chroma(o.color), .top = top }, struct {
        fn change(c: C, p: P) P {
            if (p[3] <= 0) return p;
            var rgb: [4]f32 = straight(p);
            const k = chroma(rgb);
            const d = @sqrt((k.cb - c.c.cb) * (k.cb - c.c.cb) + (k.cr - c.c.cr) * (k.cr - c.c.cr));
            const a = p[3] * smooth(c.o.reach, c.o.reach + @max(0.005, c.o.soft), d);
            // Light from the backdrop never outshines the other two channels.
            const limit = @max(rgb[(c.top + 1) % 3], rgb[(c.top + 2) % 3]);
            if (rgb[c.top] > limit) rgb[c.top] += (limit - rgb[c.top]) * c.o.clean;
            return back(rgb, a);
        }
    }.change);
}
pub fn matte(m: Image, mask: []const u8, o: Matte) void {
    const Job = struct { m: Image, mask: []const u8, o: Matte };
    im.split(m.h, Job{ .m = m, .mask = mask, .o = o }, struct {
        fn run(j: Job, from: usize, to: usize) void {
            for (j.m.px[from * j.m.w .. to * j.m.w], from * j.m.w..) |*p, i| {
                const q: P = @floatFromInt(@as(@Vector(4, u8), j.mask[4 * i ..][0..4].*));
                var k = q[3] / 255;
                if (j.o.light) k *= luma(q) / 255;
                p.* *= all(if (j.o.invert) 1 - k else k);
            }
        }
    }.run);
}
pub fn outline(m: Image, o: Outline) !void {
    const width = o.width * f(m.h);
    if (width < 0.1) return;
    const C = struct { from: Image = undefined, r: f32, color: P };
    try replace(m, C{ .r = width, .color = o.color }, struct {
        const ring = blk: {
            @setEvalBranchQuota(10000);
            var out: [24][2]f32 = undefined;
            for (&out, 0..) |*p, i| p.* = .{ @cos(tau * f(i) / 24.0), @sin(tau * f(i) / 24.0) };
            break :blk out;
        };
        fn make(c: C, x: f32, y: f32) P {
            const p = c.from.px[@as(usize, @intFromFloat(y)) * c.from.w + @as(usize, @intFromFloat(x))];
            if (p[3] >= 0.999) return p;
            var a: f32 = 0;
            var r = c.r;
            // Thick lines need inner rings, or thin parts would leave holes.
            while (r > 0.2 and a < 0.999) : (r -= @max(1.5, c.r * 0.34)) {
                for (ring) |d| a = @max(a, c.from.at(x + d[0] * r, y + d[1] * r, false)[3]);
            }
            a *= c.color[3];
            return p + back(c.color, a) * all(1 - p[3]);
        }
    }.make);
}
pub fn shadow(m: Image, o: Shadow) !void {
    const h = f(m.h);
    const soft = try Image.create(m.w, m.h);
    defer soft.free();
    const C = struct { from: Image, dx: f32, dy: f32, color: P };
    remake(soft, C{ .from = m, .dx = o.x * h, .dy = o.y * h, .color = o.color }, struct {
        fn make(c: C, x: f32, y: f32) P {
            return back(c.color, c.from.at(x - c.dx, y - c.dy, false)[3] * c.color[3]);
        }
    }.make);
    try im.blur(soft, o.size * h);
    const Job = struct { m: Image, soft: Image };
    im.split(m.h, Job{ .m = m, .soft = soft }, struct {
        fn run(j: Job, from: usize, to: usize) void {
            for (j.m.px[from * j.m.w .. to * j.m.w], j.soft.px[from * j.m.w .. to * j.m.w]) |*p, s| p.* += s * all(1 - p.*[3]);
        }
    }.run);
}
pub fn duotone(m: Image, o: Duotone) void {
    each(m, o, struct {
        fn change(c: Duotone, p: P) P {
            if (p[3] <= 0) return p;
            return back(c.dark + (c.light - c.dark) * all(std.math.clamp(luma(straight(p)), 0, 1)), p[3]);
        }
    }.change);
}
/// Smooth, never repeating, between -1 and 1.
fn wander(time: f64, speed: f32, lane: u32) f32 {
    const at = time * speed;
    const i = tick(time, speed);
    const t: f32 = @floatCast(at - @floor(at + 1e-6));
    const a = chance(i, lane, 91) * 2 - 1;
    const b = chance(i +% 1, lane, 91) * 2 - 1;
    return a + (b - a) * smooth(0, 1, t);
}
pub fn shake(m: Image, o: Shake, time: f64) !void {
    const h = f(m.h);
    const C = struct { from: Image = undefined, dx: f32, dy: f32, co: f32, si: f32 };
    const r = wander(time, o.speed, 3) * o.turn * o.strength * 0.8;
    // A little larger, so the borders stay out of sight.
    const k = 1 / (1 + o.strength * (2.2 + 1.2 * o.turn));
    try replace(m, C{ .dx = wander(time, o.speed, 1) * o.strength * h, .dy = wander(time, o.speed, 2) * o.strength * h, .co = @cos(r) * k, .si = @sin(r) * k }, struct {
        fn make(c: C, x: f32, y: f32) P {
            const cx = f(c.from.w) * 0.5;
            const cy = f(c.from.h) * 0.5;
            const px = x + 0.5 - cx;
            const py = y + 0.5 - cy;
            return c.from.at(px * c.co + py * c.si + cx + c.dx - 0.5, py * c.co - px * c.si + cy + c.dy - 0.5, true);
        }
    }.make);
}
pub fn glitch(m: Image, o: Glitch, time: f64) !void {
    const seed = tick(time, o.speed);
    const C = struct { from: Image = undefined, k: f32, seed: u32, split: f32 };
    try replace(m, C{ .k = o.strength, .seed = seed, .split = (chance(seed, 5, 5) - 0.3) * o.strength * 0.03 * f(m.h) }, struct {
        fn make(c: C, x: f32, y: f32) P {
            const v = y / f(c.from.h);
            var dx: f32 = 0;
            // Two sizes of torn bands. Most of them stay where they are.
            inline for (.{ 9, 34 }, 0..) |n, layer| {
                const band: u32 = @intFromFloat(v * n + chance(c.seed, layer, 17) * 0.99);
                if (chance(band, c.seed, layer) < 0.34 * c.k) dx += (chance(band, c.seed, 7 + layer) - 0.5) * 0.36 * c.k * f(c.from.h);
            }
            const g = c.from.at(x + dx, y, true);
            const r = c.from.at(x + dx + c.split, y, true);
            const b = c.from.at(x + dx - c.split, y, true);
            const a = @max(r[3], g[3], b[3]);
            const line = 1 - 0.22 * c.k * chance(@intFromFloat(y / @max(1, f(c.from.h) / 360)), c.seed, 40);
            return P{ r[0] * line, g[1] * line, b[2] * line, a };
        }
    }.make);
}
pub fn mirror(m: Image, o: Mirror) !void {
    const C = struct { from: Image = undefined, o: Mirror };
    try replace(m, C{ .o = o }, struct {
        fn make(c: C, x: f32, y: f32) P {
            const w = f(c.from.w);
            const h = f(c.from.h);
            const cx = (w - 1) * 0.5;
            const cy = (h - 1) * 0.5;
            const dx = x - cx;
            const dy = y - cy;
            return switch (c.o.style) {
                .left => c.from.at(cx - @abs(dx), y, true),
                .right => c.from.at(cx + @abs(dx), y, true),
                .top => c.from.at(x, cy - @abs(dy), true),
                .bottom => c.from.at(x, cy + @abs(dy), true),
                .kaleidoscope => fold: {
                    const slice = std.math.pi / @max(1, @round(c.o.slices));
                    var a = std.math.atan2(dy, dx) - c.o.angle * tau / 360;
                    a = @abs(@mod(a + slice, 2 * slice) - slice) + c.o.angle * tau / 360;
                    const r = @sqrt(dx * dx + dy * dy) * 0.98;
                    break :fold c.from.at(cx + r * @cos(a), cy + r * @sin(a), true);
                },
            };
        }
    }.make);
}
pub fn fill(m: Image, o: Fill) void {
    each(m, back(o.color, o.color[3]), struct {
        fn change(c: P, p: P) P {
            return p + c * all(1 - p[3]);
        }
    }.change);
}
/// Part of the way from the picture before an effect to the one after it.
pub fn mix(m: Image, before: Image, amount: f32) void {
    const Job = struct { m: Image, before: Image, k: P };
    im.split(m.h, Job{ .m = m, .before = before, .k = all(amount) }, struct {
        fn run(j: Job, from: usize, to: usize) void {
            for (j.m.px[from * j.m.w .. to * j.m.w], j.before.px[from * j.m.w .. to * j.m.w]) |*p, b| p.* = b + (p.* - b) * j.k;
        }
    }.run);
}
