//! Offline mountain landscape model. The training rows are original sketches
//! of ridge altitude at 13 positions. Each layer samples its own profile.
const std = @import("std");
const ct = @import("cutrans");
const Film = @import("Film.zig");
const Scene = @This();
const layers = 6;
const Ridge = [13]f32;
const ridges = [_]Ridge{
    .{ 66, 51, 54, 37, 23, 27, 16, 33, 38, 29, 46, 64, 68 },
    .{ 32, 45, 67, 71, 40, 21, 30, 26, 42, 69, 57, 43, 21 },
    .{ 78, 63, 40, 51, 39, 27, 36, 62, 58, 44, 40, 25, 35 },
    .{ 27, 43, 42, 28, 34, 56, 77, 63, 36, 29, 42, 51, 62 },
    .{ 55, 71, 39, 30, 40, 23, 24, 38, 36, 41, 68, 62, 82 },
    .{ 47, 43, 55, 48, 63, 52, 24, 20, 15, 43, 34, 25, 54 },
    .{ 32, 46, 26, 19, 12, 31, 22, 19, 41, 35, 44, 73, 69 },
    .{ 76, 62, 37, 44, 71, 54, 35, 27, 20, 15, 36, 32, 26 },
    .{ 71, 55, 32, 23, 12, 26, 28, 13, 23, 37, 45, 36, 58 },
    .{ 17, 34, 50, 36, 21, 32, 56, 47, 66, 57, 32, 47, 45 },
};
const mean: Ridge = blk: {
    var m: Ridge = @splat(0);
    for (ridges) |example| {
        for (&m, example) |*value, height| value.* += height;
    }
    for (&m) |*value| value.* /= ridges.len;
    break :blk m;
};

const Color = @Vector(3, f32);
const Palette = enum { sunset, night, sea, autumn, dawn };
// Zenith, middle sky, horizon, sunlight, far mountains, near mountains, lake.
const palettes = [_][7]u24{
    .{ 0x364572, 0xe78077, 0xffdd9b, 0xfff5c4, 0xc06a72, 0x141d3b, 0x34365b },
    .{ 0x10112e, 0x205079, 0x76c7c3, 0xfff4ce, 0x387294, 0x080e26, 0x0c1940 },
    .{ 0x255a82, 0x75c8d5, 0xfff1cc, 0xfffcda, 0x689faf, 0x0e3242, 0x398b9c },
    .{ 0x6d4c73, 0xf49a57, 0xffeab3, 0xfff8c4, 0xd57441, 0x391d36, 0x6a3741 },
    .{ 0x50798a, 0xb4d3cd, 0xffefd8, 0xfffeed, 0x88a89e, 0x123337, 0x537b78 },
};

key: u32,
sun_x: f32,
sun_y: f32,
relief: f32,
motion: f32,
altitude: [layers]Ridge,
night: bool,
snow: bool,
zenith: Color,
middle: Color,
horizon: Color,
sun: Color,
far: Color,
near: Color,
lake: Color,

fn float(n: anytype) f32 {
    return @floatFromInt(n);
}

// Keep interpolation and colour rounding independent of compiler contraction.
fn mad(a: f32, b: f32, c: f32) f32 {
    return @mulAdd(f32, a, b, c);
}

fn clamp(x: f32) f32 {
    return std.math.clamp(x, 0, 1);
}

fn color(rgb: u24) Color {
    return .{ float(rgb >> 16), float((rgb >> 8) & 255), float(rgb & 255) };
}

fn mix(a: Color, b: Color, t: f32) Color {
    return @mulAdd(Color, b - a, @splat(clamp(t)), a);
}

fn channel(x: f32) u8 {
    return @intFromFloat(mad(clamp(x / 255), 255, 0.5));
}

fn hash32(seed: u32) u32 {
    const a = (seed ^ (seed >> 16)) *% 0x7feb352d;
    const b = (a ^ (a >> 15)) *% 0x846ca68b;
    return b ^ (b >> 16);
}

fn unit(x: u32) f32 {
    return float(hash32(x) >> 8) / 16777216;
}

fn normal(key: u32) f32 {
    var sum: f32 = 0;
    for (0..12) |i| sum += unit(key +% @as(u32, @intCast(i)));
    return sum - 6;
}

fn noise(x: f32, seed: u32) f32 {
    const base = @floor(x);
    const key = seed +% @as(u32, @bitCast(@as(i32, @intFromFloat(base))));
    const t = x - base;
    const a = unit(key);
    const b = unit(key +% 1);
    return mad((b - a) * t * t, mad(-2, t, 3), a) - 0.5;
}

// The centered examples divided by sqrt(n - 1) factor the sample covariance.
// Independent unit-variance draws then give correlated elevations.
fn sampleRidge(key: u32) Ridge {
    var out = mean;
    for (ridges, 0..) |example, i| {
        const z = normal(key +% @as(u32, @intCast(12 * i))) / @sqrt(float(ridges.len - 1));
        for (&out, example, mean) |*v, height, m| v.* = mad(z, height - m, v.*);
    }
    return out;
}

fn contains(prompt: []const u8, words: []const []const u8) bool {
    for (words) |word| {
        if (std.ascii.findIgnoreCase(prompt, word) != null) return true;
    }
    return false;
}

fn palette(prompt: []const u8) Palette {
    if (contains(prompt, &.{ "夜", "月", "night", "moon" })) return .night;
    if (contains(prompt, &.{ "晨", "雾", "mist", "dawn" })) return .dawn;
    if (contains(prompt, &.{ "秋", "autumn" })) return .autumn;
    if (contains(prompt, &.{ "落", "夕", "sunset", "黄昏" })) return .sunset;
    if (contains(prompt, &.{ "海", "sea", "blue", "蓝" })) return .sea;
    return .sunset;
}

pub fn init(prompt: []const u8, seed: u32, relief: f32, motion: f32) Scene {
    const pal = palette(prompt);
    const p = palettes[@backingInt(pal)];
    var hash = seed;
    for (prompt) |byte| hash = (hash *% 16777619) ^ byte;
    const key = hash32(hash);
    var altitude: [layers]Ridge = undefined;
    for (&altitude, 0..) |*row, k| row.* = sampleRidge(hash32(key +% @as(u32, @intCast(k))));
    return .{
        .key = key,
        .sun_x = mad(0.46, unit(key +% 1), 0.27),
        .sun_y = mad(0.17, unit(key +% 2), 0.20),
        .relief = relief,
        .motion = motion,
        .altitude = altitude,
        .night = pal == .night,
        .snow = contains(prompt, &.{ "雪", "snow" }),
        .zenith = color(p[0]),
        .middle = color(p[1]),
        .horizon = color(p[2]),
        .sun = color(p[3]),
        .far = color(p[4]),
        .near = color(p[5]),
        .lake = color(p[6]),
    };
}

fn ridge(s: *const Scene, k: u32, u: f32, pan: f32) f32 {
    const x = mad(pan * float(k + 1), 0.013, u);
    const q = mad(9.8, x, 1.1);
    const i: usize = @intFromFloat(q);
    const a = &s.altitude[k];
    var y = mad(a[i + 1] - a[i], q - float(i), a[i]);
    inline for (0..6) |j| {
        const scale: f32 = 1 << j;
        y += noise(x * (17 * scale), s.key +% (1471 * k + 113 * @as(u32, j))) * (17 / scale);
    }
    const height = mad(0.00335, y, mad(-0.045, float(k), 0.204));
    return mad(-mad(0.84, s.relief, 0.16), height, 0.698);
}

fn sky(s: *const Scene, u: f32, v: f32, x: f32, phase: f32, height: f32, key: u32) Color {
    const y = v - s.sun_y;
    const d = @sqrt(mad(x, x, y * y));
    var rgb = if (v < 0.37)
        mix(s.zenith, s.middle, v / 0.37)
    else
        mix(s.middle, s.horizon, (v - 0.37) / 0.28);
    rgb = mix(rgb, s.sun, 0.33 / mad(40 * d, d, 1));
    if (s.night and unit(key) > 0.9988) {
        const twinkle = @sin(mad(unit(key +% 17), 6.28, phase));
        rgb = mix(rgb, s.sun, mad(0.35, twinkle, 0.65) * clamp(mad(-3, v, 1.5)));
    }
    const radius: f32 = if (s.night) 0.067 else 0.102;
    rgb = mix(rgb, s.sun, mad(radius - d, height, 0.5));
    const wisps = noise(mad(v, 201, -u * 3), s.key +% 105);
    const cloud = mad(0.33, wisps, noise(mad(v, 57, u * 2), s.key +% 373));
    return mix(rgb, s.horizon, (cloud - 0.29) * 0.9);
}

pub fn draw(s: *const Scene, c: ct.Call, film: Film, frame: u32, dst: []u8) bool {
    const width = float(film.width);
    const height = float(film.height);
    const phase = 6.28318531 * float(frame) / float(film.frames);
    const pan = @sin(phase) * s.motion;
    var profiles: [1280][layers]f32 = undefined;
    for (profiles[0..film.width], 0..) |*profile, x| {
        const u = (float(x) + 0.5) / width;
        for (profile, 0..) |*h, k| h.* = s.ridge(@intCast(k), u, pan);
    }

    const shore: f32 = 0.702;
    const aspect = width / height;
    for (0..film.height) |row| {
        if (row % 16 == 0) {
            const line = @as(f64, @floatFromInt(row)) / @as(f64, height);
            const progress = (@as(f64, @floatFromInt(frame)) + line) / @as(f64, @floatFromInt(film.frames));
            if (!c.progress(progress, if (film.frames == 1) "正在生成山水插画" else "正在逐帧生成山水短片")) return false;
        }
        const output = dst[(film.height - 1 - row) * film.stride() ..];
        const v = (float(row) + 0.5) / height;
        const depth = clamp((v - shore) / (1 - shore));
        const wave = @sin(mad(noise(87 * v, s.key), 3, mad(phase, 2, -271 * v)));
        const reflect = if (depth > 0) mad(depth * wave, 0.026, 2 * shore - v) else v;
        for (profiles[0..film.width], 0..) |profile, x| {
            const key = s.key +% @as(u32, @intCast(row * film.width + x));
            const u = (float(x) + 0.5) / width;
            const sun_distance = (u - s.sun_x) * aspect;
            const ripple = noise(mad(19, u, float(row * 179)) + wave, s.key);
            var rgb = s.sky(mad(pan, 0.07, u), reflect, sun_distance, phase, height, key);
            for (profile, 0..) |elevation, k| {
                const dy = mad(0.018 * depth, ripple, reflect - elevation);
                if (dy < -1 / height) continue;
                const z = float(k) / (layers - 1);
                var ink = mix(s.far, s.near, z);
                ink = mix(ink, s.horizon, (1 - z) * mad(1.45, dy, 0.09));
                if (s.snow and k < 3) {
                    const cap = mad(noise(130 * u, s.key +% @as(u32, @intCast(k))), 0.028, 0.026);
                    ink = mix(ink, s.sun, (cap - dy) * height * clamp((0.49 - reflect) * 12));
                }
                rgb = mix(rgb, ink, mad(dy, height, 0.5));
            }
            if (depth > 0) {
                rgb = mix(rgb, s.lake, mad(ripple, 0.21, mad(0.44, depth, 0.24)));
                const streak = clamp((mad(0.24, wave, ripple) - 0.04) * 4);
                const beam = clamp(1 - @abs(sun_distance) / mad(0.17, depth, 0.066));
                rgb = mix(rgb, s.sun, streak * mad(beam, 0.95, 0.12));
            }
            const grain = (unit(key +% 2654435761) - 0.5) * 7;
            output[3 * x ..][0..3].* = .{ channel(rgb[2] + grain), channel(rgb[1] + grain), channel(rgb[0] + grain) };
        }
    }
    return true;
}
