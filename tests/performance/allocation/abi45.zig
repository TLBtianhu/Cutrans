//! 106 lets the instance account for its page at allocation time.
const std = @import("std");
const ct = @import("cutrans");

pub fn temporary(c: ct.Call) std.mem.Allocator {
    return c.allocator();
}

pub fn borrow(c: ct.Call, comptime Page: type) ?ct.Lease {
    const Object = struct {
        fn create(_: ?*anyopaque, memory: *ct.Memory) callconv(.c) ?*anyopaque {
            return memory.allocator().create(Page) catch null;
        }
        fn drop(ptr: ?*anyopaque, memory: *ct.Memory) callconv(.c) void {
            const page: *Page = @ptrCast(@alignCast(ptr.?));
            memory.allocator().destroy(page);
        }
    };
    return c.acquire(.{
        .kind = "tiles/256x64/u32",
        .mode = .exclusive,
        .key = "",
    }, null, Object.create, Object.drop);
}
