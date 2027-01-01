//! Bidirectional block matching in premultiplied RGBA. Neighbor predictions
//! are local to the current pair of frames, including after a seek.
const std = @import("std");
const block = 8;
// Trained on synthetic matches, 3818 / 4000 correct on the held-out set.
const coefficients = [_]f32{ 6.0580078, -6.8196858, -0.0394048, -5.7739454 };

pub const Pixel = [4]u8;
const Color = @Vector(4, f32);
pub const Match = struct { dx: i8 = 0, dy: i8 = 0, residual: f32 = 0, gain: f32 = 0 };
pub const Warp = struct { dx: i8, dy: i8, score: u8, occupied: u8 };
const Feature = struct { y: u8, alpha: u8 };

inline fn fp(n: anytype) f32 {
    return @floatFromInt(n);
}
inline fn index(n: i32) usize {
    return @intCast(n);
}
fn pixel(p: Pixel) Color {
    const alpha = fp(p[3]) * (1.0 / 255.0);
    return .{ fp(p[0]) * alpha, fp(p[1]) * alpha, fp(p[2]) * alpha, fp(p[3]) };
}
fn mix(a: Color, b: Color, f: f32) Color {
    return @mulAdd(Color, @splat(1 - f), a, @as(Color, @splat(f)) * b);
}
fn encode(v: Color) Pixel {
    const alpha: u8 = @intFromFloat(v[3] + 0.5);
    if (alpha == 0) return @splat(0);
    const scale = 255 / v[3];
    var rgba = Pixel{ 0, 0, 0, alpha };
    inline for (0..3) |i| rgba[i] = @intFromFloat(@mulAdd(f32, v[i], scale, 0.5));
    return rgba;
}

// Ignore RGB hidden under transparent pixels.
fn feature(p: Pixel) Feature {
    const luma = (@as(u32, p[0]) * 77 + @as(u32, p[1]) * 150 + @as(u32, p[2]) * 29) * p[3] / (256 * 255);
    return .{ .y = @intCast(luma), .alpha = p[3] };
}

pub const Grid = struct {
    w: i32,
    h: i32,
    nx: i32,
    cells: usize,

    pub fn init(w: i32, h: i32) Grid {
        const nx = @divTrunc(w + block - 1, block);
        const ny = @divTrunc(h + block - 1, block);
        return .{ .w = w, .h = h, .nx = nx, .cells = index(nx * ny) };
    }
    inline fn at(g: Grid, x: i32, y: i32) usize {
        return index(y * g.w + x);
    }
    inline fn cell(g: Grid, x: i32, y: i32) usize {
        return index(@divTrunc(y, block) * g.nx + @divTrunc(x, block));
    }

    fn sample(g: Grid, data: []const Pixel, px: f32, py: f32) Color {
        const x = std.math.clamp(px, 0, fp(g.w - 1));
        const y = std.math.clamp(py, 0, fp(g.h - 1));
        const i: i32 = @intFromFloat(x);
        const j: i32 = @intFromFloat(y);
        const first = g.at(i, j);
        const right: usize = @intFromBool(i + 1 < g.w);
        const down = if (j + 1 < g.h) index(g.w) else 0;
        return mix(mix(pixel(data[first]), pixel(data[first + right]), x - fp(i)), mix(pixel(data[first + down]), pixel(data[first + down + right]), x - fp(i)), y - fp(j));
    }

    fn project(g: Grid, here: []const Match, there: []const Match, map: []Warp, fraction: f32, reverse: bool, threshold: f32) void {
        var y: i32 = 0;
        while (y < g.h) : (y += block) {
            var x: i32 = 0;
            while (x < g.w) : (x += block) {
                const m = here[g.cell(x, y)];
                if (m.dx == 0 and m.dy == 0) continue;
                const xx = @min(x + m.dx + block / 2, g.w - 1);
                const yy = @min(y + m.dy + block / 2, g.h - 1);
                const back = there[g.cell(xx, yy)];
                const roundtrip = fp(@abs(@as(i32, m.dx) + back.dx) + @abs(@as(i32, m.dy) + back.dy));
                const z = coefficients[0] + coefficients[1] * m.residual / 32 + coefficients[2] * m.gain / 64 + coefficients[3] * roundtrip / 2;
                const reliability = 1 / (1 + @exp(-z));
                if (reliability < threshold) continue;
                const score: u32 = 1 + @as(u32, @intFromFloat(254 * reliability));
                const dx: i32 = @intFromFloat(@round(fp(m.dx) * fraction));
                const dy: i32 = @intFromFloat(@round(fp(m.dy) * fraction));
                const end_x = @min(x + block, g.w);
                const end_y = @min(y + block, g.h);
                var j = y;
                while (j < end_y) : (j += 1) {
                    for (map[g.at(x, j)..g.at(end_x, j)]) |*v| v.occupied |= if (reverse) @as(u8, 2) else 1;
                }
                // Extend votes by two pixels across diagonal corners. A direct
                // vote always wins over a halo, which also needs color agreement.
                const left = x + dx;
                const top = y + dy;
                const right = end_x + dx;
                const bottom = end_y + dy;
                j = @max(0, top - 2);
                while (j < @min(bottom + 2, g.h)) : (j += 1) {
                    var i = @max(0, left - 2);
                    while (i < @min(right + 2, g.w)) : (i += 1) {
                        const v = &map[g.at(i, j)];
                        const halo = i < left or i >= right or j < top or j >= bottom;
                        const vote = if (halo) 1 + score / 4 else 65 + score * 190 / 255;
                        if (vote > v.score) {
                            v.score = @intCast(vote);
                            v.dx = if (reverse) -m.dx else m.dx;
                            v.dy = if (reverse) -m.dy else m.dy;
                        }
                    }
                }
            }
        }
    }

    pub const Settings = struct {
        fraction: f32,
        strength: f32,
        threshold: f32,
        radius: i32,
        mask: ?[]const Pixel,
        invert: bool,
    };

    pub fn interpolate(g: Grid, original: []const Pixel, left: []const Pixel, right: []const Pixel, output: []Pixel, matches: []Match, map: []Warp, settings: Settings) void {
        const fwd = matches[0..g.cells];
        const rev = matches[g.cells..];
        // The unpublished output doubles as two feature planes until voting.
        comptime {
            std.debug.assert(2 * @sizeOf(Feature) == @sizeOf(Pixel));
        }
        const features: [*]Feature = @ptrCast(output.ptr);
        const a = features[0..output.len];
        const b = features[output.len..][0..output.len];
        for (left, right, 0..) |before, after, i| {
            a[i] = feature(before);
            b[i] = feature(after);
        }
        const forward = Pair{ .g = g, .a = a, .b = b };
        const backward = Pair{ .g = g, .a = b, .b = a };
        var y: i32 = 0;
        while (y < g.h) : (y += block) {
            var x: i32 = 0;
            while (x < g.w) : (x += block) {
                const slot = g.cell(x, y);
                fwd[slot] = forward.search(x, y, settings.radius, fwd);
                rev[slot] = backward.search(x, y, settings.radius, rev);
            }
        }
        const f = settings.fraction;
        g.project(fwd, rev, map, f, false, settings.threshold);
        g.project(rev, fwd, map, 1 - f, true, settings.threshold);
        for (output, original, map, 0..) |*dst, src, m, k| {
            var opacity = settings.strength;
            if (settings.mask) |mask| {
                const alpha = mask[k][3];
                opacity *= fp(if (settings.invert) 255 - alpha else alpha) / 255;
            }
            dst.* = src;
            if (opacity == 0 or (m.score == 0 and (m.occupied == 0 or m.occupied == 3))) continue;
            const result = if (m.score != 0) blk: {
                const x = fp(k % index(g.w));
                const row = fp(k / index(g.w));
                const before = g.sample(left, @mulAdd(f32, -f, fp(m.dx), x), @mulAdd(f32, -f, fp(m.dy), row));
                const after = g.sample(right, @mulAdd(f32, 1 - f, fp(m.dx), x), @mulAdd(f32, 1 - f, fp(m.dy), row));
                const diff = @abs(before - after);
                if (m.score <= 64 and diff[0] + diff[1] + diff[2] + diff[3] > 24) continue;
                break :blk mix(before, after, f);
            } else pixel(if (m.occupied == 1) right[k] else left[k]);
            dst.* = encode(mix(pixel(src), result, opacity));
        }
    }
};

const Pair = struct {
    g: Grid,
    a: []const Feature,
    b: []const Feature,

    fn cost(p: Pair, x: i32, y: i32, dx: i32, dy: i32, cutoff: u32) u32 {
        var sum: u32 = 0;
        var j = y;
        while (j < @min(y + block, p.g.h)) : (j += 2) {
            const a = p.a[p.g.at(x, j)..];
            const b = p.b[p.g.at(x + dx, j + dy)..];
            var i: usize = 0;
            while (i < index(@min(block, p.g.w - x))) : (i += 2) {
                sum += @abs(@as(i32, a[i].y) - b[i].y) + @abs(@as(i32, a[i].alpha) - b[i].alpha);
            }
            if (sum >= cutoff) break;
        }
        return sum;
    }

    fn search(p: Pair, x: i32, y: i32, radius: i32, found: []const Match) Match {
        const base = p.cost(x, y, 0, 0, 20000);
        if (base == 0) return .{};
        const bw = @min(block, p.g.w - x);
        const bh = @min(block, p.g.h - y);
        const n = fp(@divTrunc(bw + 1, 2) * @divTrunc(bh + 1, 2));
        const xmin = @max(-radius, -x);
        const xmax = @min(radius, p.g.w - bw - x);
        const ymin = @max(-radius, -y);
        const ymax = @min(radius, p.g.h - bh - y);
        const slot = p.g.cell(x, y);
        // Only exact matches may skip the search.
        for (0..2) |k| {
            if ((k == 0 and x == 0) or (k == 1 and y == 0)) continue;
            const m = found[slot - (if (k == 0) 1 else index(p.g.nx))];
            if ((m.dx != 0 or m.dy != 0) and m.dx >= xmin and m.dx <= xmax and m.dy >= ymin and m.dy <= ymax and
                p.cost(x, y, m.dx, m.dy, 1) == 0) return .{ .dx = m.dx, .dy = m.dy, .gain = fp(base) / n };
        }
        // Search a coarse lattice for large radii, then refine to integer precision.
        var best = 8 * base;
        var bx: i32 = 0;
        var by: i32 = 0;
        var min_x: i32 = xmin;
        var max_x: i32 = xmax;
        var min_y: i32 = ymin;
        var max_y: i32 = ymax;
        var step: i32 = if (radius > 32) 4 else if (radius > 16) 2 else 1;
        while (step > 0) : (step = @divTrunc(step, 2)) {
            var dy = min_y;
            while (dy <= max_y) : (dy += step) {
                var dx = min_x;
                while (dx <= max_x) : (dx += step) {
                    const penalty = @abs(dx) + @abs(dy);
                    if (penalty >= best) continue;
                    const v = 8 * p.cost(x, y, dx, dy, (best - penalty + 7) / 8) + penalty;
                    if (v < best) {
                        best = v;
                        bx = dx;
                        by = dy;
                    }
                }
            }
            min_x = @max(xmin, bx - step);
            max_x = @min(xmax, bx + step);
            min_y = @max(ymin, by - step);
            max_y = @min(ymax, by + step);
        }
        const err = (best - @abs(bx) - @abs(by)) / 8;
        return .{ .dx = @intCast(bx), .dy = @intCast(by), .residual = fp(err) / n, .gain = fp(base - err) / n };
    }
};
