//! Rasterize a UTF-16 line into a top-down DIB using the system GDI font.
const std = @import("std");
const Font = @This();
const P = *anyopaque;
const Header = extern struct {
    size: u32 = 40,
    width: i32,
    height: i32,
    planes: u16 = 1,
    bits: u16 = 32,
    compression: u32 = 0,
    bytes: u32 = 0,
    x: i32 = 0,
    y: i32 = 0,
    colors: u32 = 0,
    important: u32 = 0,
};
extern "kernel32" fn LoadLibraryExW([*:0]const u16, ?P, u32) ?P;
extern "kernel32" fn FreeLibrary(P) i32;
extern "kernel32" fn GetProcAddress(P, [*:0]const u8) ?*const anyopaque;
const Api = struct {
    CreateCompatibleDC: *const fn (?P) callconv(.c) ?P,
    DeleteDC: *const fn (P) callconv(.c) i32,
    CreateDIBSection: *const fn (P, *const Header, u32, *?[*]u32, ?P, u32) callconv(.c) ?P,
    SelectObject: *const fn (P, P) callconv(.c) ?P,
    DeleteObject: *const fn (P) callconv(.c) i32,
    SetTextColor: *const fn (P, u32) callconv(.c) u32,
    SetBkColor: *const fn (P, u32) callconv(.c) u32,
    CreateFontW: *const fn (i32, i32, i32, i32, i32, u32, u32, u32, u32, u32, u32, u32, u32, [*:0]const u16) callconv(.c) ?P,
    TextOutW: *const fn (P, i32, i32, [*]const u16, i32) callconv(.c) i32,
    GdiFlush: *const fn () callconv(.c) i32,
};
library: P,
api: Api,
font: P,
height: i32,
pub fn init(size: f64) ?Font {
    const lib = LoadLibraryExW(std.unicode.utf8ToUtf16LeStringLiteral("gdi32.dll"), null, 0x800) orelse return null;
    var api: Api = undefined;
    inline for (@typeInfo(Api).@"struct".field_names) |field| {
        @field(api, field) = @ptrCast(GetProcAddress(lib, field) orelse {
            _ = FreeLibrary(lib);
            return null;
        });
    }
    const height: i32 = @intFromFloat(@round(size));
    const font = api.CreateFontW(-height, 0, 0, 0, 500, 0, 0, 0, 1, 0, 0, 4, 0, std.unicode.utf8ToUtf16LeStringLiteral("Microsoft YaHei UI")) orelse {
        _ = FreeLibrary(lib);
        return null;
    };
    return .{ .library = lib, .api = api, .font = font, .height = height };
}
pub fn deinit(font: Font) void {
    _ = font.api.DeleteObject(font.font);
    _ = FreeLibrary(font.library);
}
pub fn draw(font: Font, pixels: []u32, w: usize, h: usize, text: []const u8) bool {
    const a = &font.api;
    const ctx = a.CreateCompatibleDC(null) orelse return false;
    defer _ = a.DeleteDC(ctx);
    const header: Header = .{ .width = @intCast(w), .height = -@as(i32, @intCast(h)) };
    var data: ?[*]u32 = null;
    const bmp = a.CreateDIBSection(ctx, &header, 0, &data, null, 0) orelse return false;
    defer _ = a.DeleteObject(bmp);
    const buf = (data orelse return false)[0..pixels.len];
    @memset(buf, 0);
    const old = a.SelectObject(ctx, bmp) orelse return false;
    defer _ = a.SelectObject(ctx, old);
    const original = a.SelectObject(ctx, font.font) orelse return false;
    defer _ = a.SelectObject(ctx, original);
    _ = a.SetTextColor(ctx, 0xffffff);
    _ = a.SetBkColor(ctx, 0);
    var utf16: [320]u16 = undefined;
    const len = std.unicode.utf8ToUtf16Le(&utf16, text) catch return false;
    if (a.TextOutW(ctx, 0, @divTrunc(@as(i32, @intCast(h)) - font.height, 2), &utf16, @intCast(len)) == 0 or a.GdiFlush() == 0) return false;
    @memcpy(pixels, buf);
    return true;
}
