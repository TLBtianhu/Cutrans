// Both consumers borrow this provider's table. The lower-level pixel
// calculation lives in lab.integral and can be updated independently.
const ct = @import("cutrans");
const bias: u32 = 0;
const stride = 3073;
const Table = [stride * stride]u32;
extern fn integral_build(table: [*]u32, phase: u32) void;
extern fn integral_direct(phase: u32, x: u32, y: u32, w: u32, h: u32) u32;

export fn grid_create(arg: ?*anyopaque, memory: *ct.Memory) ?*anyopaque {
    const phase: *const u8 = @ptrCast(arg.?);
    const table = memory.allocator().create(Table) catch return null;
    integral_build(table, @as(u32, phase.*) + bias);
    return table;
}

export fn grid_drop(ptr: ?*anyopaque, memory: *ct.Memory) void {
    const table: *Table = @ptrCast(@alignCast(ptr.?));
    memory.allocator().destroy(table);
}

// The fallback uses the identical phase transformation without building a table.
export fn grid_sum(ptr: ?*const anyopaque, phase: u32, x: u32, y: u32, w: u32, h: u32) u32 {
    const table: *const Table = @ptrCast(@alignCast(ptr orelse return integral_direct(phase + bias, x, y, w, h)));
    const top = y * stride + x;
    const bottom = top + h * stride;
    return (table[bottom + w] - table[bottom]) - (table[top + w] - table[top]);
}
