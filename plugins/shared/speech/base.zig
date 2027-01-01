//! The few helpers the speech code shares.
const std = @import("std");
pub const S = []const u8;
pub const A = std.mem.Allocator;
pub fn eq(x: S, y: S) bool {
    return std.mem.eql(u8, x, y);
}
pub fn starts(s: S, p: S) bool {
    return std.mem.startsWith(u8, s, p);
}
pub fn ends(s: S, p: S) bool {
    return std.mem.endsWith(u8, s, p);
}
pub fn path(a: A, dir: S, name: S) S {
    return std.fs.path.join(a, &.{ dir, name }) catch "";
}
const File = opaque {};
extern "c" fn fopen([*:0]const u8, [*:0]const u8) ?*File;
extern "c" fn fread(*anyopaque, usize, usize, *File) usize;
extern "c" fn fclose(*File) c_int;
/// The C library is enough. The portable file layer would pull networking and
/// quad precision arithmetic into the package.
pub fn file(a: A, name: S, limit: usize) !S {
    const path_z = try a.dupeSentinel(u8, name, 0);
    defer a.free(path_z);
    const f = fopen(path_z.ptr, "rb") orelse return error.FileNotFound;
    defer _ = fclose(f);
    var out: std.ArrayList(u8) = .empty;
    errdefer out.deinit(a);
    while (true) {
        const room = try out.addManyAsSlice(a, 1 << 20);
        const n = fread(room.ptr, 1, room.len, f);
        out.shrinkRetainingCapacity(out.items.len - room.len + n);
        if (n < room.len) break;
        if (out.items.len > limit) return error.FileTooLarge;
    }
    if (out.items.len > limit) return error.FileTooLarge;
    return out.toOwnedSlice(a);
}
