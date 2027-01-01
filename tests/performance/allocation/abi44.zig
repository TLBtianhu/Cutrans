//! 105 declares the page size before construction.
const std = @import("std");
const ct = @import("cutrans");

pub fn temporary(_: ct.Call) std.mem.Allocator {
    return std.heap.c_allocator;
}

pub fn borrow(c: ct.Call, comptime Page: type) ?ct.Lease {
    const Object = struct {
        fn create(_: ?*anyopaque) callconv(.c) ?*anyopaque {
            return std.heap.c_allocator.create(Page) catch null;
        }
        fn drop(ptr: ?*anyopaque) callconv(.c) void {
            const page: *Page = @ptrCast(@alignCast(ptr.?));
            std.heap.c_allocator.destroy(page);
        }
    };
    return c.acquire(.{
        .kind = "tiles/256x64/u32",
        .mode = .exclusive,
        .key = "",
        .cpu_bytes = @sizeOf(Page),
    }, null, Object.create, Object.drop);
}
