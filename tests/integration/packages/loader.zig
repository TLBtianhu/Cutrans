//! Compile real native API paths. This witness does not execute cross-target DLLs.
const std = @import("std");
const loader = @import("loader");
const target = @import("target");

export fn useLibrary(path: [*:0]const u8, symbol: [*:0]const u8, label: [*:0]const u8) c_int {
    if (!target.supports(std.mem.span(label))) return -1;
    const h = loader.open(std.mem.span(path), true) catch return if (loader.detail() != null) -2 else -3;
    defer loader.close(h);
    const f = loader.lookup(h, *const fn () callconv(.c) c_int, std.mem.span(symbol)) orelse return -4;
    return f();
}
