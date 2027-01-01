const std = @import("std");
const Handle = *anyopaque;
extern "kernel32" fn CloseHandle(Handle) callconv(.winapi) i32;
extern "kernel32" fn CreateFileW([*:0]const u16, u32, u32, ?*anyopaque, u32, u32, ?Handle) callconv(.winapi) Handle;
extern "kernel32" fn GetFileSizeEx(Handle, *i64) callconv(.winapi) i32;
extern "kernel32" fn CreateFileMappingW(Handle, ?*anyopaque, u32, u32, u32, ?[*:0]const u16) callconv(.winapi) ?Handle;
extern "kernel32" fn MapViewOfFile(Handle, u32, u32, u32, usize) callconv(.winapi) ?[*]const u8;
extern "kernel32" fn UnmapViewOfFile([*]const u8) callconv(.winapi) i32;

pub fn unmap(bytes: []const u8) void {
    _ = UnmapViewOfFile(bytes.ptr);
}

pub const File = struct {
    handle: Handle,
    size: usize,

    pub fn init(a: std.mem.Allocator, path: [*:0]const u8) !File {
        const wide = try std.unicode.utf8ToUtf16LeAllocZ(a, std.mem.span(path));
        defer a.free(wide);
        const generic_read = 0x80000000;
        const share_read = 1;
        const open_existing = 3;
        const file = CreateFileW(wide.ptr, generic_read, share_read, null, open_existing, 0, null);
        if (@intFromPtr(file) == std.math.maxInt(usize)) return error.BankUnavailable;
        errdefer _ = CloseHandle(file);
        var length: i64 = undefined;
        if (GetFileSizeEx(file, &length) == 0) return error.BankUnavailable;
        if (length < 32 or length > std.math.maxInt(u32)) return error.InvalidBank;
        return .{ .handle = file, .size = @intCast(length) };
    }
    pub fn deinit(file: File) void {
        _ = CloseHandle(file.handle);
    }
    /// The read-only view outlives both handles.
    pub fn map(file: File) ![]const u8 {
        const page_readonly = 2;
        const file_map_read = 4;
        const mapping = CreateFileMappingW(file.handle, null, page_readonly, 0, 0, null) orelse return error.BankUnavailable;
        defer _ = CloseHandle(mapping);
        const view = MapViewOfFile(mapping, file_map_read, 0, 0, file.size) orelse return error.BankUnavailable;
        return view[0..file.size];
    }
};
