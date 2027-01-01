//! Account for a backing allocation at its owner, never at each borrow.
//! An owner is built on one lane, then immutable through the final release.
//! Only the budgets it draws from are shared between independent producers.
const std = @import("std");
const Budget = @import("memory.zig").Budget;
const A = std.mem.Allocator;

pub var output: Budget = .{};
pub const outputs: Account = .{ .process = &output };

pub const Account = struct {
    process: *Budget,
    process_limit: usize = std.math.maxInt(usize),
    space: ?*Budget = null,
    space_limit: usize = std.math.maxInt(usize),

    pub fn claim(a: Account, n: usize) bool {
        if (n == 0) return true;
        if (!a.process.claim(n, a.process_limit)) return false;
        if (a.space) |local| {
            if (!local.claim(n, a.space_limit)) {
                a.process.refund(n);
                return false;
            }
        }
        return true;
    }

    pub fn refund(a: Account, n: usize) void {
        if (n == 0) return;
        if (a.space) |local| local.refund(n);
        a.process.refund(n);
    }
};

/// Payloads in an existing arena are charged by slice. A cache entry owns
/// the entire arena, so its allocator instead charges the underlying chunks.
/// Never charge both against the same budget.
pub const Owner = struct {
    account: Account,
    bytes: usize = 0,

    pub fn claim(o: *Owner, n: usize) bool {
        if (!o.account.claim(n)) return false;
        o.bytes += n;
        return true;
    }

    fn refund(o: *Owner, n: usize) void {
        o.bytes -= n;
        o.account.refund(n);
    }

    pub fn release(o: *Owner) void {
        o.refund(o.bytes);
    }

    pub fn slice(o: *Owner, a: A, n: usize) ![]align(16) u8 {
        if (!o.claim(n)) return error.OutOfMemory;
        errdefer o.refund(n);
        return a.alignedAlloc(u8, .@"16", n);
    }

    /// Keep the owner at a stable address while the allocator is in use.
    pub fn allocator(o: *Owner) A {
        return .{ .ptr = o, .vtable = &.{ .alloc = alloc, .resize = A.noResize, .remap = A.noRemap, .free = free } };
    }

    fn alloc(ctx: *anyopaque, n: usize, alignment: std.mem.Alignment, pc: usize) ?[*]u8 {
        const o: *Owner = @ptrCast(@alignCast(ctx));
        if (!o.claim(n)) return null;
        return std.heap.c_allocator.rawAlloc(n, alignment, pc) orelse {
            o.refund(n);
            return null;
        };
    }

    fn free(ctx: *anyopaque, bytes: []u8, alignment: std.mem.Alignment, pc: usize) void {
        const o: *Owner = @ptrCast(@alignCast(ctx));
        std.heap.c_allocator.rawFree(bytes, alignment, pc);
        o.refund(bytes.len);
    }
};

test "an arena slice refunds a failed backing allocation and a refused local reservation" {
    const t = std.testing;
    var process: Budget = .{};
    var space: Budget = .{};
    var owner: Owner = .{ .account = .{ .process = &process, .space = &space, .space_limit = 32 } };
    var fixed = std.heap.FixedBufferAllocator.init(&.{});
    try t.expectError(error.OutOfMemory, owner.slice(fixed.allocator(), 32));
    try t.expect(!owner.claim(33));
    try t.expectEqual(0, process.bytes());
    try t.expectEqual(0, space.bytes());
    try t.expectEqual(0, owner.bytes);
}
