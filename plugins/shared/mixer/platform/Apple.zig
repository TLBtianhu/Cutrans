//! CoreGraphics and CoreText adapter. No knowledge of tracks, signals, or controls.
//! All coordinates are measured from the upper left, in logical points.
const std = @import("std");
const Ref = *const anyopaque;
const String = [*:0]const u8;
const Pair = extern struct { x: f64, y: f64 };
const Rect = extern struct { x: f64, y: f64, w: f64, h: f64 };
const Transform = extern struct { a: f64 = 1, b: f64 = 0, c: f64 = 0, d: f64 = 1, tx: f64 = 0, ty: f64 = 0 };
extern fn CGColorSpaceCreateDeviceRGB() ?Ref;
extern fn CGColorSpaceRelease(Ref) void;
extern fn CGBitmapContextCreate([*]u8, usize, usize, usize, usize, Ref, u32) ?Ref;
extern fn CGContextRelease(Ref) void;
extern fn CGContextTranslateCTM(Ref, f64, f64) void;
extern fn CGContextScaleCTM(Ref, f64, f64) void;
extern fn CGContextSaveGState(Ref) void;
extern fn CGContextRestoreGState(Ref) void;
extern fn CGContextSetRGBFillColor(Ref, f64, f64, f64, f64) void;
extern fn CGContextSetRGBStrokeColor(Ref, f64, f64, f64, f64) void;
extern fn CGContextFillRect(Ref, Rect) void;
extern fn CGContextFillEllipseInRect(Ref, Rect) void;
extern fn CGContextStrokeEllipseInRect(Ref, Rect) void;
extern fn CGPathCreateWithRoundedRect(Rect, f64, f64, ?*const Transform) ?Ref;
extern fn CGPathRelease(Ref) void;
extern fn CGContextAddPath(Ref, Ref) void;
extern fn CGContextFillPath(Ref) void;
extern fn CGContextClip(Ref) void;
extern fn CGContextClipToRect(Ref, Rect) void;
extern fn CGGradientCreateWithColorComponents(Ref, [*]const f64, [*]const f64, usize) ?Ref;
extern fn CGGradientRelease(Ref) void;
extern fn CGContextDrawLinearGradient(Ref, Ref, Pair, Pair, u32) void;
extern fn CGContextSetTextMatrix(Ref, Transform) void;
extern fn CGContextSetTextPosition(Ref, f64, f64) void;
extern fn CFRelease(Ref) void;
extern fn CFStringCreateWithBytes(?Ref, [*]const u8, isize, u32, u8) ?Ref;
extern fn CFDictionaryCreate(?Ref, [*]const Ref, [*]const Ref, isize, ?Ref, ?Ref) ?Ref;
extern fn CFAttributedStringCreate(?Ref, Ref, Ref) ?Ref;
extern fn CTFontCreateWithName(Ref, f64, ?*const Transform) ?Ref;
extern fn CTFontCreateUIFontForLanguage(u32, f64, ?Ref) ?Ref;
extern fn CTLineCreateWithAttributedString(Ref) ?Ref;
extern fn CTLineCreateTruncatedLine(Ref, f64, u32, ?Ref) ?Ref;
extern fn CTLineGetTypographicBounds(Ref, *f64, *f64, ?*f64) f64;
extern fn CTLineDraw(Ref, Ref) void;
extern const kCTFontAttributeName: Ref;
extern const kCTForegroundColorFromContextAttributeName: Ref;
extern const kCFBooleanTrue: Ref;

fn string(s: []const u8) ?Ref {
    return CFStringCreateWithBytes(null, s.ptr, @intCast(s.len), 0x08000100, 0);
}

pub const Font = struct {
    handle: Ref,

    pub fn named(name: []const u8, size: f64) ?Font {
        const text = string(name) orelse return null;
        defer CFRelease(text);
        return .{ .handle = CTFontCreateWithName(text, size, null) orelse return null };
    }

    pub fn system(size: f64) ?Font {
        return .{ .handle = CTFontCreateUIFontForLanguage(2, size, null) orelse return null };
    }

    pub fn release(font: Font) void {
        CFRelease(font.handle);
    }

    fn line(font: Font, utf8: []const u8) ?Ref {
        const text = string(utf8) orelse return null;
        defer CFRelease(text);
        const attrs = CFDictionaryCreate(null, &.{ kCTFontAttributeName, kCTForegroundColorFromContextAttributeName }, &.{ font.handle, kCFBooleanTrue }, 2, null, null) orelse return null;
        defer CFRelease(attrs);
        const rich = CFAttributedStringCreate(null, text, attrs) orelse return null;
        defer CFRelease(rich);
        return CTLineCreateWithAttributedString(rich);
    }
};

pub const Surface = struct {
    ctx: Ref,
    rgb: Ref,
    gradient: ?Ref = null,

    pub fn open(bytes: []u8, w: usize, h: usize) ?Surface {
        if (w == 0 or h == 0 or bytes.len / 4 / w < h) return null;
        const rgb = CGColorSpaceCreateDeviceRGB() orelse return null;
        const ctx = CGBitmapContextCreate(bytes.ptr, w, h, 8, 4 * w, rgb, 1) orelse {
            CGColorSpaceRelease(rgb);
            return null;
        };
        CGContextTranslateCTM(ctx, 0, @floatFromInt(h));
        CGContextScaleCTM(ctx, 1, -1);
        return .{ .ctx = ctx, .rgb = rgb };
    }

    pub fn close(s: Surface) void {
        if (s.gradient) |gradient| CGGradientRelease(gradient);
        CGContextRelease(s.ctx);
        CGColorSpaceRelease(s.rgb);
    }

    pub fn transform(s: Surface, x: f64, y: f64, k: f64) void {
        CGContextTranslateCTM(s.ctx, x, y);
        CGContextScaleCTM(s.ctx, k, k);
    }

    fn ink(s: Surface, color: u32) void {
        const r = @as(f64, @floatFromInt(color >> 16)) / 255;
        const g = @as(f64, @floatFromInt((color >> 8) & 255)) / 255;
        const b = @as(f64, @floatFromInt(color & 255)) / 255;
        CGContextSetRGBFillColor(s.ctx, r, g, b, 1);
        CGContextSetRGBStrokeColor(s.ctx, r, g, b, 1);
    }

    pub fn box(s: Surface, x: f64, y: f64, w: f64, h: f64, r: f64, color: u32) void {
        if (w <= 0 or h <= 0) return;
        s.ink(color);
        const rect = Rect{ .x = x, .y = y, .w = w, .h = h };
        if (r <= 0) return CGContextFillRect(s.ctx, rect);
        const path = CGPathCreateWithRoundedRect(rect, r, r, null) orelse return;
        defer CGPathRelease(path);
        CGContextAddPath(s.ctx, path);
        CGContextFillPath(s.ctx);
    }

    pub fn circle(s: Surface, x: f64, y: f64, r: f64, fill: bool, color: u32) void {
        s.ink(color);
        const rect = Rect{ .x = x - r, .y = y - r, .w = 2 * r, .h = 2 * r };
        if (fill) CGContextFillEllipseInRect(s.ctx, rect) else CGContextStrokeEllipseInRect(s.ctx, rect);
    }

    pub fn setGradient(s: *Surface, rgba: []const f64, stops: []const f64) void {
        if (rgba.len != 4 * stops.len) return;
        if (s.gradient) |g| CGGradientRelease(g);
        s.gradient = CGGradientCreateWithColorComponents(s.rgb, rgba.ptr, stops.ptr, stops.len);
    }

    pub fn shade(s: Surface, x: f64, y: f64, w: f64, h: f64, r: f64) void {
        const gradient = s.gradient orelse return;
        const path = CGPathCreateWithRoundedRect(.{ .x = x, .y = y, .w = w, .h = h }, r, r, null) orelse return;
        defer CGPathRelease(path);
        CGContextSaveGState(s.ctx);
        defer CGContextRestoreGState(s.ctx);
        CGContextAddPath(s.ctx, path);
        CGContextClip(s.ctx);
        CGContextDrawLinearGradient(s.ctx, gradient, .{ .x = x, .y = y }, .{ .x = x, .y = y + h }, 0);
    }

    pub fn centered(s: Surface, font: Font, x: f64, y: f64, w: f64, ratio: f64, color: u32, utf8: []const u8) void {
        if (w <= 0 or utf8.len == 0) return;
        var text = font.line(utf8) orelse return;
        defer CFRelease(text);
        var top: f64 = 0;
        var bottom: f64 = 0;
        var length = CTLineGetTypographicBounds(text, &top, &bottom, null);
        if (length * ratio > w * 1.25) {
            if (CTLineCreateTruncatedLine(text, w / ratio, 1, null)) |short| {
                CFRelease(text);
                text = short;
                length = CTLineGetTypographicBounds(text, &top, &bottom, null);
            }
        }
        const scale = @min(ratio, w / @max(1, length));
        CGContextSaveGState(s.ctx);
        defer CGContextRestoreGState(s.ctx);
        CGContextTranslateCTM(s.ctx, x, y);
        CGContextScaleCTM(s.ctx, scale, -scale);
        CGContextSetTextMatrix(s.ctx, .{});
        CGContextSetTextPosition(s.ctx, -length / 2, -(top - bottom) / 2);
        s.ink(color);
        CTLineDraw(text, s.ctx);
    }

    pub fn baseline(s: Surface, font: Font, x: f64, y: f64, w: f64, height: f64, color: u32, utf8: []const u8) void {
        if (w <= 0 or utf8.len == 0) return;
        const text = font.line(utf8) orelse return;
        defer CFRelease(text);
        CGContextSaveGState(s.ctx);
        defer CGContextRestoreGState(s.ctx);
        CGContextClipToRect(s.ctx, .{ .x = x, .y = 0, .w = w, .h = height });
        s.ink(color);
        CGContextTranslateCTM(s.ctx, 0, height);
        CGContextScaleCTM(s.ctx, 1, -1);
        CGContextSetTextPosition(s.ctx, x, height - y);
        CTLineDraw(text, s.ctx);
    }
};
extern "c" fn snprintf([*]u8, usize, String, ...) c_int;
pub fn format(buf: []u8, spec: String, args: anytype) String {
    const n = @call(.auto, snprintf, .{ buf.ptr, buf.len, spec } ++ args);
    if (n < 0 or n >= buf.len) return "";
    return buf[0..@intCast(n) :0].ptr;
}
