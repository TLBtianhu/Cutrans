//! A borrowed RGBA bitmap and owned CoreText objects. No editor or caption
//! semantics here. Coordinates start at the lower left until flipped.
const std = @import("std");
const ct = @import("cutrans");
const Rect = ct.Canvas.Rect;
const CF = *const anyopaque;
const Range = extern struct { location: isize, length: isize };
const Matrix = extern struct { a: f64 = 1, b: f64 = 0, c: f64 = 0, d: f64 = 1, tx: f64 = 0, ty: f64 = 0 };
pub const Context = *opaque {};
extern "c" const kCGColorSpaceSRGB: CF;
extern "c" fn CGColorSpaceCreateWithName(CF) ?CF;
extern "c" fn CGColorSpaceCreateDeviceRGB() ?CF;
extern "c" fn CGColorSpaceRelease(CF) void;
extern "c" fn CGBitmapContextCreate([*]u8, usize, usize, usize, usize, CF, u32) ?Context;
extern "c" fn CGContextRelease(Context) void;
extern "c" fn CGContextTranslateCTM(Context, f64, f64) void;
extern "c" fn CGContextScaleCTM(Context, f64, f64) void;
extern "c" fn CGContextSaveGState(Context) void;
extern "c" fn CGContextRestoreGState(Context) void;
extern "c" fn CGContextSetRGBFillColor(Context, f64, f64, f64, f64) void;
extern "c" fn CGContextSetRGBStrokeColor(Context, f64, f64, f64, f64) void;
extern "c" fn CGContextFillRect(Context, Rect) void;
extern "c" fn CGContextClipToRect(Context, Rect) void;
extern "c" fn CGContextSetLineJoin(Context, c_int) void;
extern "c" fn CGContextSetLineCap(Context, c_int) void;
extern "c" fn CGContextSetLineWidth(Context, f64) void;
extern "c" fn CGContextMoveToPoint(Context, f64, f64) void;
extern "c" fn CGContextAddLineToPoint(Context, f64, f64) void;
extern "c" fn CGContextStrokePath(Context) void;
extern "c" fn CGContextFillPath(Context) void;
extern "c" fn CGContextAddPath(Context, CF) void;
extern "c" fn CGPathCreateWithRoundedRect(Rect, f64, f64, ?*const Matrix) ?CF;
extern "c" fn CGPathRelease(CF) void;
extern "c" fn CGContextSetTextPosition(Context, f64, f64) void;
extern "c" fn CGContextSetTextDrawingMode(Context, c_int) void;
extern "c" fn CGContextSetTextMatrix(Context, Matrix) void;
pub const save = CGContextSaveGState;
pub const restore = CGContextRestoreGState;
pub const clip = CGContextClipToRect;
pub const translate = CGContextTranslateCTM;
pub const scale = CGContextScaleCTM;
pub const release = CGContextRelease;
pub const move = CGContextMoveToPoint;
pub const line = CGContextAddLineToPoint;
pub const stroke = CGContextStrokePath;
pub const pen = CGContextSetLineWidth;

pub fn bitmap(pixels: []u8, w: usize, h: usize, srgb: bool) ?Context {
    const colors = (if (srgb) CGColorSpaceCreateWithName(kCGColorSpaceSRGB) else CGColorSpaceCreateDeviceRGB()) orelse return null;
    defer CGColorSpaceRelease(colors);
    // kCGImageAlphaPremultipliedLast | kCGImageByteOrder32Big
    return CGBitmapContextCreate(pixels.ptr, w, h, 8, w * 4, colors, 1 | (4 << 12));
}
pub fn flip(g: Context, height: f64, k: f64) void {
    translate(g, 0, height);
    scale(g, k, -k);
    CGContextSetLineJoin(g, 1);
    CGContextSetLineCap(g, 1);
    CGContextSetTextMatrix(g, .{ .d = -1 });
}
pub fn ink(g: Context, rgb: u32, alpha: f64) void {
    const r = @as(f64, @floatFromInt(rgb >> 16 & 255)) / 255;
    const green = @as(f64, @floatFromInt(rgb >> 8 & 255)) / 255;
    const b = @as(f64, @floatFromInt(rgb & 255)) / 255;
    CGContextSetRGBFillColor(g, r, green, b, alpha);
    CGContextSetRGBStrokeColor(g, r, green, b, alpha);
}
pub fn box(g: Context, x: f64, y: f64, w: f64, h: f64, rgb: u32, alpha: f64) void {
    ink(g, rgb, alpha);
    CGContextFillRect(g, .{ .x = x, .y = y, .w = w, .h = h });
}
pub fn brushRect(raw: ?*anyopaque, r: Rect, radius: f64, rgb: u32, alpha: f64, width: f64) callconv(.c) void {
    const g: Context = @ptrCast(raw.?);
    ink(g, rgb, alpha);
    if (radius == 0 and width == 0) return CGContextFillRect(g, r);
    const path = CGPathCreateWithRoundedRect(r, radius, radius, null) orelse return;
    defer CGPathRelease(path);
    CGContextAddPath(g, path);
    if (width > 0) {
        pen(g, width);
        stroke(g);
    } else CGContextFillPath(g);
}
pub fn brushLine(raw: ?*anyopaque, p: ct.Canvas.Point, q: ct.Canvas.Point, rgb: u32, alpha: f64, width: f64) callconv(.c) void {
    const g: Context = @ptrCast(raw.?);
    ink(g, rgb, alpha);
    pen(g, width);
    move(g, p.x, p.y);
    line(g, q.x, q.y);
    stroke(g);
}

extern "c" const kCTFontAttributeName: CF;
extern "c" const kCTForegroundColorFromContextAttributeName: CF;
extern "c" const kCFBooleanTrue: CF;
extern "c" const kCFTypeDictionaryKeyCallBacks: opaque {};
extern "c" const kCFTypeDictionaryValueCallBacks: opaque {};
extern "c" fn CFRelease(CF) void;
extern "c" fn CFStringCreateWithBytes(?CF, [*]const u8, isize, u32, u8) ?CF;
extern "c" fn CFStringGetLength(CF) isize;
extern "c" fn CFStringGetRangeOfComposedCharactersAtIndex(CF, isize) Range;
extern "c" fn CFDictionaryCreate(?CF, [*]const CF, [*]const CF, isize, CF, CF) ?CF;
extern "c" fn CFAttributedStringCreate(?CF, CF, CF) ?CF;
extern "c" fn CTFontCreateWithName(CF, f64, ?*const Matrix) ?CF;
extern "c" fn CTFontCreateUIFontForLanguage(u32, f64, ?CF) ?CF;
extern "c" fn CTTypesetterCreateWithAttributedString(CF) ?CF;
extern "c" fn CTTypesetterSuggestLineBreak(CF, isize, f64) isize;
extern "c" fn CTTypesetterCreateLine(CF, Range) ?CF;
extern "c" fn CTLineCreateWithAttributedString(CF) ?CF;
const Truncation = enum(u32) { end = 1 };
extern "c" fn CTLineCreateTruncatedLine(CF, f64, Truncation, ?CF) ?CF;
extern "c" fn CTLineGetTypographicBounds(CF, ?*f64, ?*f64, ?*f64) f64;
extern "c" fn CTLineGetOffsetForStringIndex(CF, isize, ?*f64) f64;
extern "c" fn CTLineDraw(CF, Context) void;
fn string(s: []const u8) ?CF {
    return CFStringCreateWithBytes(null, s.ptr, @intCast(s.len), 0x08000100, 0);
}

/// Convert a composed character index to a byte index without splitting
/// surrogate pairs, combining marks or emoji sequences.
pub fn boundary(s: []const u8, offset: usize) ?usize {
    const text = string(s) orelse return null;
    defer CFRelease(text);
    const len = CFStringGetLength(text);
    var pos: isize = 0;
    for (0..offset) |_| {
        if (pos >= len) return null;
        const r = CFStringGetRangeOfComposedCharactersAtIndex(text, pos);
        pos = r.location + r.length;
    }
    var it = std.unicode.Utf8View.initUnchecked(s).iterator();
    while (pos > 0) pos -= if ((it.nextCodepoint() orelse return null) > 0xffff) @as(isize, 2) else 1;
    return it.i;
}

fn attributed(text: CF, name: ?[]const u8, size: f64) ?CF {
    const font = if (name) |n| blk: {
        const family = string(n) orelse return null;
        defer CFRelease(family);
        break :blk CTFontCreateWithName(family, size, null) orelse return null;
    } else CTFontCreateUIFontForLanguage(2, size, null) orelse return null;
    defer CFRelease(font);
    const attrs = CFDictionaryCreate(null, &.{ kCTFontAttributeName, kCTForegroundColorFromContextAttributeName }, &.{ font, kCFBooleanTrue }, 2, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks) orelse return null;
    defer CFRelease(attrs);
    return CFAttributedStringCreate(null, text, attrs);
}
pub const Typesetter = struct {
    text: CF,
    handle: CF,
    length: usize,
    pos: usize = 0,
    pub fn init(s: []const u8, name: []const u8, size: f64) ?Typesetter {
        const text = string(s) orelse return null;
        const rich = attributed(text, name, size) orelse {
            CFRelease(text);
            return null;
        };
        defer CFRelease(rich);
        const handle = CTTypesetterCreateWithAttributedString(rich) orelse {
            CFRelease(text);
            return null;
        };
        return .{ .text = text, .handle = handle, .length = @intCast(CFStringGetLength(text)) };
    }
    pub fn deinit(self: Typesetter) void {
        CFRelease(self.handle);
        CFRelease(self.text);
    }
    pub fn next(self: *Typesetter, width: f64) ?Line {
        if (self.pos >= self.length) return null;
        const start: isize = @intCast(self.pos);
        var n = CTTypesetterSuggestLineBreak(self.handle, start, width);
        if (n <= 0) n = CFStringGetRangeOfComposedCharactersAtIndex(self.text, start).length;
        if (n <= 0) return null;
        const handle = CTTypesetterCreateLine(self.handle, .{ .location = start, .length = n }) orelse return null;
        const first = self.pos;
        self.pos += @intCast(n);
        return .{ .handle = handle, .first = first, .end = self.pos, .width = CTLineGetTypographicBounds(handle, null, null, null) };
    }
};
pub const Line = struct {
    handle: CF,
    first: usize = 0,
    end: usize = 0,
    width: f64,
    /// Measure and draw the same shaped line, including fallback fonts.
    pub fn init(name: ?[]const u8, s: []const u8, size: f64) ?Line {
        const text = string(s) orelse return null;
        defer CFRelease(text);
        const rich = attributed(text, name, size) orelse return null;
        defer CFRelease(rich);
        const handle = CTLineCreateWithAttributedString(rich) orelse return null;
        return .{ .handle = handle, .end = @intCast(CFStringGetLength(text)), .width = CTLineGetTypographicBounds(handle, null, null, null) };
    }
    /// Choose the first complete wording that fits. Numeric labels and units
    /// can be omitted together instead of displaying a misleading prefix.
    pub fn choose(name: ?[]const u8, choices: []const []const u8, size: f64, room: f64) ?Line {
        if (room <= 0) return null;
        for (choices) |s| {
            if (s.len == 0) continue;
            const l = init(name, s, size) orelse return null;
            if (l.width <= room) return l;
            l.deinit();
        }
        return null;
    }
    fn truncated(self: Line, room: f64, suffix: ?CF) ?Line {
        const handle = CTLineCreateTruncatedLine(self.handle, room, .end, suffix) orelse return null;
        const width = CTLineGetTypographicBounds(handle, null, null, null);
        if (width <= room) return .{ .handle = handle, .width = width };
        CFRelease(handle);
        return null;
    }
    /// Let CoreText shape the ellipsis too. If only the ellipsis would fit,
    /// use the slot for the first whole character instead.
    pub fn fit(name: ?[]const u8, s: []const u8, size: f64, room: f64) ?Line {
        if (room <= 0 or s.len == 0) return null;
        const full = init(name, s, size) orelse return null;
        if (full.width <= room) return full;
        defer full.deinit();
        const token = init(name, "…", size) orelse return null;
        defer token.deinit();
        if (room > token.width) {
            if (full.truncated(room, token.handle)) |l| {
                if (l.width > token.width) return l;
                l.deinit();
            }
        }
        return full.truncated(room, null);
    }
    pub fn deinit(self: Line) void {
        CFRelease(self.handle);
    }
    pub fn draw(self: Line, g: Context, x: f64, y: f64, rgb: u32, alpha: f64, outline: f64) void {
        save(g);
        defer restore(g);
        if (outline > 0) {
            CGContextSetTextDrawingMode(g, 1);
            CGContextSetLineJoin(g, 1);
            pen(g, outline);
        }
        ink(g, rgb, alpha);
        CGContextSetTextPosition(g, x, y);
        CTLineDraw(self.handle, g);
    }
    pub fn offset(self: Line, index: usize) f64 {
        return CTLineGetOffsetForStringIndex(self.handle, @intCast(std.math.clamp(index, self.first, self.end)), null);
    }
};
pub fn label(g: Context, name: ?[]const u8, s: []const u8, x: f64, y: f64, size: f64, color: u32, alpha: f64, room: f64) f64 {
    const l = Line.fit(name, s, size, room) orelse return 0;
    defer l.deinit();
    l.draw(g, x, y + (if (name == null) size * 0.36 else 0), color, alpha, 0);
    return l.width;
}

/// Lay out from either end, in priority order. Coordinates are device pixels.
/// The caller supplies preferred wording first and may offer compact wording.
/// An item too small to fit is folded without consuming the next item's room.
pub const StatusRow = struct {
    ctx: Context,
    left: f64,
    right: f64,
    baseline: f64,
    unit: f64,
    font: ?[]const u8 = null,
    gap: f64 = 12,
    pub const Side = enum { left, right };
    pub const Space = struct { x: f64, width: f64 };

    pub fn available(row: StatusRow) f64 {
        return @max(0, row.right - row.left);
    }

    /// Reserve a flexible control in the same row as measured text.
    pub fn reserve(row: *StatusRow, side: Side, minimum: f64, ideal: f64) ?Space {
        const room = row.available();
        if (!(minimum >= 0 and ideal >= minimum and ideal > 0 and room >= minimum and room > 0)) return null;
        const width = @min(ideal, room);
        const x = if (side == .left) row.left else row.right - width;
        const advance = width + @max(0, row.gap * row.unit);
        if (side == .left) row.left += advance else row.right -= advance;
        return .{ .x = x, .width = width };
    }

    pub fn place(row: *StatusRow, side: Side, size: f64, color: u32, choices: []const []const u8) void {
        const label_line = Line.choose(row.font, choices, size * row.unit, row.available()) orelse return;
        defer label_line.deinit();
        const span = row.reserve(side, label_line.width, label_line.width) orelse return;
        label_line.draw(row.ctx, span.x, row.baseline, color, 1, 0);
    }
};
