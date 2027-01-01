//! Obtain an antialiased text mask from PangoCairo on GNU/Linux.
const std = @import("std");
const Font = @This();
const P = *anyopaque;
const Api = struct {
    cairo_image_surface_create_for_data: *const fn ([*]u32, i32, i32, i32, i32) callconv(.c) ?P,
    cairo_surface_destroy: *const fn (P) callconv(.c) void,
    cairo_surface_flush: *const fn (P) callconv(.c) void,
    cairo_create: *const fn (P) callconv(.c) ?P,
    cairo_destroy: *const fn (P) callconv(.c) void,
    cairo_status: *const fn (P) callconv(.c) i32,
    cairo_move_to: *const fn (P, f64, f64) callconv(.c) void,
    cairo_set_source_rgb: *const fn (P, f64, f64, f64) callconv(.c) void,
    pango_cairo_create_layout: *const fn (P) callconv(.c) ?P,
    pango_cairo_show_layout: *const fn (P, P) callconv(.c) void,
    pango_layout_set_text: *const fn (P, [*]const u8, i32) callconv(.c) void,
    pango_layout_set_ellipsize: *const fn (P, i32) callconv(.c) void,
    pango_layout_set_width: *const fn (P, i32) callconv(.c) void,
    pango_layout_set_single_paragraph_mode: *const fn (P, i32) callconv(.c) void,
    pango_layout_get_unknown_glyphs_count: *const fn (P) callconv(.c) i32,
    pango_layout_get_pixel_size: *const fn (P, ?*i32, ?*i32) callconv(.c) void,
    pango_font_description_from_string: *const fn ([*:0]const u8) callconv(.c) ?P,
    pango_font_description_set_absolute_size: *const fn (P, f64) callconv(.c) void,
    pango_font_description_free: *const fn (P) callconv(.c) void,
    pango_layout_set_font_description: *const fn (P, P) callconv(.c) void,
    g_object_unref: *const fn (P) callconv(.c) void,
};
library: std.DynLib,
api: Api,
font: P,
pub fn init(size: f64) ?Font {
    var lib = std.DynLib.openZ("libpangocairo-1.0.so.0") catch return null;
    var api: Api = undefined;
    inline for (@typeInfo(Api).@"struct".field_names) |field| {
        @field(api, field) = lib.lookup(@FieldType(Api, field), field) orelse {
            lib.close();
            return null;
        };
    }
    const desc = api.pango_font_description_from_string("Sans Medium") orelse {
        lib.close();
        return null;
    };
    api.pango_font_description_set_absolute_size(desc, size * 1024);
    return .{ .library = lib, .api = api, .font = desc };
}
pub fn deinit(font: Font) void {
    font.api.pango_font_description_free(font.font);
    var library = font.library;
    library.close();
}
pub fn draw(font: Font, pixels: []u32, w: usize, h: usize, text: []const u8) bool {
    const a = &font.api;
    const surface = a.cairo_image_surface_create_for_data(pixels.ptr, 0, @intCast(w), @intCast(h), @intCast(4 * w)) orelse return false;
    defer a.cairo_surface_destroy(surface);
    const ctx = a.cairo_create(surface) orelse return false;
    defer a.cairo_destroy(ctx);
    const layout = a.pango_cairo_create_layout(ctx) orelse return false;
    defer a.g_object_unref(layout);
    a.pango_layout_set_font_description(layout, font.font);
    a.pango_layout_set_text(layout, text.ptr, @intCast(text.len));
    a.pango_layout_set_width(layout, @intCast(w * 1024));
    a.pango_layout_set_single_paragraph_mode(layout, 1);
    a.pango_layout_set_ellipsize(layout, 3);
    if (a.pango_layout_get_unknown_glyphs_count(layout) != 0) return false;
    var height: i32 = 0;
    a.pango_layout_get_pixel_size(layout, null, &height);
    a.cairo_move_to(ctx, 0, (@as(f64, @floatFromInt(h)) - @as(f64, @floatFromInt(height))) * 0.5);
    a.cairo_set_source_rgb(ctx, 1, 1, 1);
    a.pango_cairo_show_layout(ctx, layout);
    a.cairo_surface_flush(surface);
    return a.cairo_status(ctx) == 0;
}
