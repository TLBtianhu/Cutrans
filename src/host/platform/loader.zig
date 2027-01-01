//! Resolve the compiled backend and plugin images. This layer deals with
//! the platform loader only. IR checks, linking and cache policy live elsewhere.
const std = @import("std");
const c = std.c;
const os = @import("builtin").os.tag;
const Path = [:0]const u8;
pub const Handle = *anyopaque;

extern "kernel32" fn LoadLibraryW([*:0]const u16) callconv(.winapi) ?Handle;
extern "kernel32" fn GetProcAddress(Handle, [*:0]const u8) callconv(.winapi) ?*anyopaque;
extern "kernel32" fn FreeLibrary(Handle) callconv(.winapi) i32;

pub fn open(path: Path, keep: bool) !Handle {
    if (os == .windows) {
        const wide = try std.unicode.wtf8ToWtf16LeAllocZ(std.heap.c_allocator, path);
        defer std.heap.c_allocator.free(wide);
        return LoadLibraryW(wide) orelse error.OpenLibrary;
    }
    // Resolve imports now. Darwin may keep framework references to constants.
    const mode: c.RTLD = if (os == .macos)
        .{ .NOW = true, .LOCAL = true, .FIRST = true, .NODELETE = keep }
    else
        .{ .NOW = true };
    return c.dlopen(path, mode) orelse error.OpenLibrary;
}

pub fn framework(a: std.mem.Allocator, name: []const u8) !Handle {
    if (os != .macos) return error.UnsupportedFramework;
    const path = try a.printSentinel("/System/Library/Frameworks/{s}.framework/{s}", .{ name, name }, 0);
    return c.dlopen(path, .{ .NOW = true, .GLOBAL = true }) orelse error.OpenFramework;
}

pub fn lookup(handle: Handle, comptime T: type, key: Path) ?T {
    const addr = (if (os == .windows) GetProcAddress(handle, key.ptr) else @call(.never_tail, c.dlsym, .{ handle, key.ptr })) orelse return null;
    return @ptrCast(@alignCast(addr));
}

pub fn detail() ?[]const u8 {
    if (os != .windows) if (c.dlerror()) |msg| return std.mem.span(msg);
    return null;
}

pub fn close(handle: Handle) void {
    if (os == .windows) {
        _ = FreeLibrary(handle);
    } else {
        _ = c.dlclose(handle);
    }
}
