//! Software timeline canvas with system text shaping. A missing backend
//! or a rendering failure is reported to the editor and never changes media.
const std = @import("std");
const ct = @import("cutrans");
const Canvas = @This();
const Font = if (@import("builtin").os.tag == .windows) @import("gdi.zig") else @import("pango.zig");
const Point = ct.Canvas.Point;
pixels: []u8,
w: usize,
h: usize,
size: f64,
font: Font,

pub fn init(pixels: []u8, w: usize, h: usize, size: f64) ?Canvas {
    return .{ .pixels = pixels, .w = w, .h = h, .size = size, .font = Font.init(size) orelse return null };
}
pub fn deinit(dc: Canvas) void {
    dc.font.deinit();
}
pub fn flush(_: Canvas) void {}
fn f(x: usize) f64 {
    return @floatFromInt(x);
}
fn clamp(x: f64, bound: usize) usize {
    return @intFromFloat(@max(0, @min(f(bound), @round(x))));
}
fn row(dc: Canvas, y: usize, left: usize, right: usize, rgb: u32, opacity: f64) void {
    if (left >= right) return;
    const fill = [4]u8{ @truncate(rgb >> 16), @truncate(rgb >> 8), @truncate(rgb), 255 };
    const data = std.mem.bytesAsSlice([4]u8, dc.pixels)[y * dc.w + left .. y * dc.w + right];
    if (opacity == 1) return @memset(data, fill);
    for (data) |*pixel| {
        inline for (0..3) |k| pixel[k] = @intFromFloat(f(pixel[k]) * (1 - opacity) + f(fill[k]) * opacity + 0.5);
    }
}
pub fn rect(dc: Canvas, x: f64, y: f64, w: f64, h: f64, rgb: u32) void {
    if (w <= 0 or h <= 0) return;
    for (clamp(y, dc.h)..clamp(y + h, dc.h)) |line| dc.row(line, clamp(x, dc.w), clamp(x + w, dc.w), rgb, 1);
}
pub fn polygon(dc: Canvas, points: []const Point, rgb: u32, opacity: f64, left: f64, right: f64) void {
    var lo = f(dc.h);
    var hi: f64 = 0;
    for (points) |p| {
        lo = @min(lo, p.y);
        hi = @max(hi, p.y);
    }
    for (clamp(lo, dc.h)..clamp(hi, dc.h)) |line| {
        const y = f(line) + 0.5;
        var a = f(dc.w);
        var b: f64 = 0;
        for (points, 0..) |p, i| {
            const q = points[(i + 1) % points.len];
            if ((p.y < y) == (q.y < y)) continue;
            const x = p.x + (q.x - p.x) * (y - p.y) / (q.y - p.y);
            a = @min(a, x);
            b = @max(b, x);
        }
        dc.row(line, clamp(@max(left, a), dc.w), clamp(@min(right, b), dc.w), rgb, opacity);
    }
}
pub fn label(dc: Canvas, x: f64, mid: f64, width: f64, rgb: u32, s: []const u8) bool {
    if (width < dc.size or s.len == 0) return true;
    const left = clamp(x, dc.w);
    const right = clamp(x + width, dc.w);
    if (left >= right) return true;
    const w = right - left;
    const h: usize = @intFromFloat(@ceil(dc.size * 2));
    const n = w * h;
    const buffer = std.heap.c_allocator.alloc(u32, n) catch return false;
    defer std.heap.c_allocator.free(buffer);
    @memset(buffer, 0);
    if (!dc.font.draw(buffer, w, h, s)) return false;
    const top: i64 = @intFromFloat(@round(mid - f(h) / 2));
    const color = [_]u8{ @truncate(rgb >> 16), @truncate(rgb >> 8), @truncate(rgb) };
    for (0..h) |dy| {
        const y = top + @as(i64, @intCast(dy));
        if (y < 0 or y >= dc.h) continue;
        const dest = dc.pixels[4 * (@as(usize, @intCast(y)) * dc.w + left) ..];
        for (0..w) |dx| {
            const alpha = buffer[dy * w + dx] & 255;
            if (alpha == 0) continue;
            inline for (0..3) |k| dest[4 * dx + k] = @intCast((dest[4 * dx + k] * (255 - alpha) + color[k] * alpha + 127) / 255);
        }
    }
    return true;
}
