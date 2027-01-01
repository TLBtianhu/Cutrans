//! Core Graphics and Core Text backend. Drawing coordinates use a top-left origin.
const ct = @import("cutrans");
const Canvas = @This();
const CF = *const anyopaque;
const Rect = ct.Canvas.Rect;
const Point = ct.Canvas.Point;
extern "c" const kCGColorSpaceSRGB: CF;
extern "c" const kCTFontAttributeName: CF;
extern "c" const kCTForegroundColorFromContextAttributeName: CF;
extern "c" const kCFBooleanTrue: CF;
extern "c" fn CFRelease(CF) void;
extern "c" fn CGColorSpaceCreateWithName(CF) ?CF;
extern "c" fn CGColorSpaceRelease(CF) void;
extern "c" fn CGBitmapContextCreate([*]u8, usize, usize, usize, usize, CF, u32) ?CF;
extern "c" fn CGContextRelease(CF) void;
extern "c" fn CGContextFlush(CF) void;
extern "c" fn CGContextSetRGBFillColor(CF, f64, f64, f64, f64) void;
extern "c" fn CGContextFillRect(CF, Rect) void;
extern "c" fn CGContextSaveGState(CF) void;
extern "c" fn CGContextRestoreGState(CF) void;
extern "c" fn CGContextClipToRect(CF, Rect) void;
extern "c" fn CGContextSetTextPosition(CF, f64, f64) void;
extern "c" fn CGContextMoveToPoint(CF, f64, f64) void;
extern "c" fn CGContextAddLineToPoint(CF, f64, f64) void;
extern "c" fn CGContextFillPath(CF) void;
extern "c" fn CGContextSetAlpha(CF, f64) void;
extern "c" fn CFStringCreateWithBytes(?CF, [*]const u8, isize, u32, u8) ?CF;
extern "c" fn CFDictionaryCreate(?CF, [*]const CF, [*]const CF, isize, ?CF, ?CF) ?CF;
extern "c" fn CFAttributedStringCreate(?CF, CF, CF) ?CF;
extern "c" fn CTFontCreateWithName(CF, f64, ?CF) ?CF;
extern "c" fn CTLineCreateWithAttributedString(CF) ?CF;
extern "c" fn CTLineGetTypographicBounds(CF, ?*f64, ?*f64, ?*f64) f64;
extern "c" fn CTLineCreateTruncatedLine(CF, f64, u32, ?CF) ?CF;
extern "c" fn CTLineDraw(CF, CF) void;

context: CF,
font: CF,
h: f64,
size: f64,
fn string(s: []const u8) ?CF {
    return CFStringCreateWithBytes(null, s.ptr, @intCast(s.len), 0x08000100, 0);
}
pub fn init(pixels: []u8, w: usize, h: usize, size: f64) ?Canvas {
    const colors = CGColorSpaceCreateWithName(kCGColorSpaceSRGB) orelse return null;
    defer CGColorSpaceRelease(colors);
    const name = string("HelveticaNeue-Medium") orelse return null;
    defer CFRelease(name);
    const font = CTFontCreateWithName(name, size, null) orelse return null;
    const ctx = CGBitmapContextCreate(pixels.ptr, w, h, 8, w * 4, colors, 0x4001) orelse {
        CFRelease(font);
        return null;
    };
    return .{ .context = ctx, .font = font, .h = @floatFromInt(h), .size = size };
}
pub fn deinit(dc: Canvas) void {
    CFRelease(dc.font);
    CGContextRelease(dc.context);
}
pub fn flush(dc: Canvas) void {
    CGContextFlush(dc.context);
}
fn color(dc: Canvas, rgb: u32) void {
    const r: f64 = @floatFromInt(rgb >> 16);
    const g: f64 = @floatFromInt((rgb >> 8) & 255);
    const b: f64 = @floatFromInt(rgb & 255);
    CGContextSetRGBFillColor(dc.context, r / 255, g / 255, b / 255, 1);
}
pub fn rect(dc: Canvas, x: f64, y: f64, w: f64, h: f64, rgb: u32) void {
    if (w <= 0 or h <= 0) return;
    dc.color(rgb);
    CGContextFillRect(dc.context, .{ .x = x, .y = dc.h - y - h, .w = w, .h = h });
}
pub fn label(dc: Canvas, x: f64, mid: f64, width: f64, rgb: u32, s: []const u8) bool {
    if (width < dc.size or s.len == 0) return true;
    const text = string(s) orelse return false;
    defer CFRelease(text);
    const attrs = CFDictionaryCreate(null, &.{ kCTFontAttributeName, kCTForegroundColorFromContextAttributeName }, &.{ dc.font, kCFBooleanTrue }, 2, null, null) orelse return false;
    defer CFRelease(attrs);
    const rich = CFAttributedStringCreate(null, text, attrs) orelse return false;
    defer CFRelease(rich);
    var line = CTLineCreateWithAttributedString(rich) orelse return false;
    defer CFRelease(line);
    if (CTLineGetTypographicBounds(line, null, null, null) > width) {
        if (CTLineCreateTruncatedLine(line, width, 1, null)) |truncated| {
            CFRelease(line);
            line = truncated;
        }
    }
    const ctx = dc.context;
    CGContextSaveGState(ctx);
    defer CGContextRestoreGState(ctx);
    CGContextClipToRect(ctx, .{ .x = x, .y = 0, .w = width, .h = dc.h });
    dc.color(rgb);
    CGContextSetTextPosition(ctx, x, dc.h - mid - dc.size * 0.35);
    CTLineDraw(line, ctx);
    return true;
}
pub fn polygon(dc: Canvas, points: []const Point, rgb: u32, opacity: f64, left: f64, right: f64) void {
    const ctx = dc.context;
    CGContextSaveGState(ctx);
    defer CGContextRestoreGState(ctx);
    CGContextClipToRect(ctx, .{ .x = left, .y = 0, .w = @max(0, right - left), .h = dc.h });
    CGContextSetAlpha(ctx, opacity);
    dc.color(rgb);
    CGContextMoveToPoint(ctx, points[0].x, dc.h - points[0].y);
    for (points[1..]) |p| CGContextAddLineToPoint(ctx, p.x, dc.h - p.y);
    CGContextFillPath(ctx);
}
