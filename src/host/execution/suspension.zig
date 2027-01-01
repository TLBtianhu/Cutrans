//! A worker drives a bounded number of independent stacks, on that worker
//! only. A callback can signal a wait, never resume the stack itself. The
//! caller keeps the Wait alive under its registration lock until detached.
const std = @import("std");
const fiber = std.Io.fiber;
const pages = std.heap.PageAllocator;
const Flag = std.atomic.Value(bool);
threadlocal var current: ?*Stack = null;

pub const Wait = struct {
    owner: *Stack,
    signalled: Flag = .init(false),
    cancel: ?*const Flag,

    // Only a follower may leave on cancellation. A producer always waits
    // for finish and joins before releasing the job's storage.
    pub fn begin(cancel: ?*const Flag) ?Wait {
        return .{ .owner = current orelse return null, .cancel = cancel };
    }

    pub fn notify(w: *Wait) void {
        w.signalled.store(true, .release);
        w.owner.wake(w.owner.pool);
    }

    fn ready(w: *const Wait) bool {
        return w.signalled.load(.acquire) or (if (w.cancel) |c| c.load(.acquire) else false);
    }

    /// Always called after releasing the registration lock. The signal
    /// may have arrived between unlock and this call.
    pub fn park(w: *Wait) void {
        if (w.ready()) return;
        w.owner.waiter = w;
        w.owner.leave();
    }
};

pub const Stack = struct {
    stack: ?[]align(std.heap.page_size_min) u8 = null,
    context: fiber.Context = undefined,
    dispatcher: fiber.Context = undefined,
    waiter: ?*Wait = null,
    pool: *anyopaque = undefined,
    wake: *const fn (*anyopaque) void = undefined,
    task: *anyopaque = undefined,
    execute: *const fn (*anyopaque) void = undefined,

    pub fn deinit(s: *Stack) void {
        std.debug.assert(s.waiter == null);
        if (s.stack) |bytes| pages.unmap(bytes);
    }

    // Reserve a lazily backed stack as large as the original worker stack.
    // Guard the low end. Reuse the mapping, never any suspended context.
    pub fn initTask(s: *Stack, pool: *anyopaque, wake: *const fn (*anyopaque) void, task: *anyopaque, execute: *const fn (*anyopaque) void) !void {
        std.debug.assert(s.waiter == null);
        if (s.stack == null) {
            const guard = std.heap.pageSize();
            const size = guard + 16 * 1024 * 1024;
            const base = pages.map(size, .fromByteUnits(std.heap.page_size_min)) orelse return error.OutOfMemory;
            const bytes: []align(std.heap.page_size_min) u8 = @alignCast(base[0..size]);
            errdefer pages.unmap(bytes);
            if (std.c.mprotect(bytes.ptr, guard, .{}) != 0) return error.StackGuardFailed;
            s.stack = bytes;
        }
        const mem = s.stack.?;
        const top = @intFromPtr(mem.ptr) + mem.len;
        s.context = switch (@import("builtin").cpu.arch) {
            .aarch64, .riscv64 => .{ .sp = top, .fp = 0, .pc = @intFromPtr(&entry) },
            .x86_64 => .{ .rsp = top - 8, .rbp = 0, .rip = @intFromPtr(&entry) },
            else => @compileError("unsupported fiber target"),
        };
        s.pool = pool;
        s.wake = wake;
        s.task = task;
        s.execute = execute;
    }

    pub fn runnable(s: *const Stack) bool {
        return s.waiter.?.ready();
    }

    // Keep this a real C ABI call. Inlining across a TLS access let the
    // arm64 optimizer keep its address in x30 across a stack switch. The
    // wrapper spills callee-saved registers and LR onto each owning stack.
    noinline fn change(old: *fiber.Context, new: *fiber.Context) callconv(.c) void {
        _ = fiber.contextSwitch(&.{ .old = old, .new = new });
    }

    pub fn drive(s: *Stack) void {
        std.debug.assert(current == null);
        s.waiter = null;
        current = s;
        defer current = null;
        change(&s.dispatcher, &s.context);
    }

    fn leave(s: *Stack) void {
        change(&s.context, &s.dispatcher);
    }

    // Branch to a no-argument entry with the platform C stack alignment.
    // No return address is needed; the dispatcher owns the mapping.
    fn entry() callconv(.c) noreturn {
        const s = current.?;
        s.execute(s.task);
        s.leave();
        unreachable;
    }
};
