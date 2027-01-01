//! malloc as a Zig allocator. A linked library may not bring globals along,
//! which rules out the one in the standard library.
const std = @import("std");
const Alignment = std.mem.Alignment;
extern "c" fn malloc(usize) ?*anyopaque;
extern "c" fn free(?*anyopaque) void;

pub const heap = std.mem.Allocator{ .ptr = undefined, .vtable = &.{
    .alloc = alloc,
    .resize = resize,
    .remap = remap,
    .free = release,
} };

fn alloc(_: *anyopaque, n: usize, alignment: Alignment, _: usize) ?[*]u8 {
    // The C allocator serves every type here. Nothing asks for more.
    if (alignment.toByteUnits() > 16) return null;
    return @ptrCast(malloc(@max(n, 1)));
}
fn resize(_: *anyopaque, memory: []u8, _: Alignment, n: usize, _: usize) bool {
    return n <= memory.len;
}
fn remap(_: *anyopaque, memory: []u8, _: Alignment, n: usize, _: usize) ?[*]u8 {
    return if (n <= memory.len) memory.ptr else null;
}
fn release(_: *anyopaque, memory: []u8, _: Alignment, _: usize) void {
    free(memory.ptr);
}
