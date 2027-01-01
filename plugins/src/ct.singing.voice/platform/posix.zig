const std = @import("std");

extern "c" fn open([*:0]const u8, c_int, ...) c_int;
extern "c" fn close(c_int) c_int;
extern "c" fn lseek(c_int, i64, c_int) i64;
extern "c" fn mmap(?*anyopaque, usize, c_int, c_int, c_int, i64) [*]const u8;
extern "c" fn munmap([*]const u8, usize) c_int;

pub const File = struct {
    fd: c_int,
    size: usize,

    pub fn init(_: std.mem.Allocator, path: [*:0]const u8) !File {
        const fd = open(path, 0);
        if (fd < 0) return error.BankUnavailable;
        errdefer _ = close(fd);
        const length = lseek(fd, 0, 2);
        if (length < 32 or length > std.math.maxInt(u32)) return error.InvalidBank;
        return .{ .fd = fd, .size = @intCast(length) };
    }
    pub fn deinit(file: File) void {
        _ = close(file.fd);
    }
    pub fn map(file: File) ![]const u8 {
        const bytes = mmap(null, file.size, 1, 2, file.fd, 0);
        if (@intFromPtr(bytes) == std.math.maxInt(usize)) return error.BankUnavailable;
        return bytes[0..file.size];
    }
};

pub fn unmap(bytes: []const u8) void {
    _ = munmap(bytes.ptr, bytes.len);
}
