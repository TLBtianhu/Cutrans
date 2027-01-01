//! A worker can use the completion ticket and scratch allocator through
//! join. The CT and its value handles stay on the calling thread.
const std = @import("std");
const context = @import("context.zig");
const CString = context.CString;
const S = []const u8;

pub const Completion = extern struct {
    token: *anyopaque,
    cancelled: *const fn (*anyopaque) callconv(.c) c_int = Signal.cancelled,
    finish: *const fn (*anyopaque, CString) callconv(.c) void = Signal.finish,
};
pub const Start = *const fn (?*anyopaque, Completion) callconv(.c) void;
pub const Join = *const fn (?*anyopaque) callconv(.c) void;

const Signal = struct {
    const Wait = @import("../suspension.zig").Wait;
    suspended: ?*Wait = null,
    mutex: std.c.pthread_mutex_t = .{},
    cond: std.c.pthread_cond_t = .{},
    stop: @import("../instances.zig").Cancellation,
    ready: bool = false,
    duplicate: bool = false,
    reason: ?S = null,

    fn cancelled(ptr: *anyopaque) callconv(.c) c_int {
        const self: *Signal = @ptrCast(@alignCast(ptr));
        return @intFromBool(self.stop.cancelled());
    }

    fn finish(ptr: *anyopaque, reason: CString) callconv(.c) void {
        const self: *Signal = @ptrCast(@alignCast(ptr));
        _ = std.c.pthread_mutex_lock(&self.mutex);
        defer _ = std.c.pthread_mutex_unlock(&self.mutex);
        if (self.ready) {
            self.duplicate = true;
            return;
        }
        if (reason) |text_ptr| self.reason = std.heap.c_allocator.dupe(u8, std.mem.span(text_ptr)) catch "";
        self.ready = true;
        if (self.suspended) |w| w.notify() else _ = std.c.pthread_cond_signal(&self.cond);
    }

    fn wait(self: *Signal) void {
        _ = std.c.pthread_mutex_lock(&self.mutex);
        defer _ = std.c.pthread_mutex_unlock(&self.mutex);
        if (!self.ready) if (Wait.begin(null)) |ticket| {
            var w = ticket;
            self.suspended = &w;
            _ = std.c.pthread_mutex_unlock(&self.mutex);
            w.park();
            _ = std.c.pthread_mutex_lock(&self.mutex);
            self.suspended = null;
        };
        while (!self.ready) _ = std.c.pthread_cond_wait(&self.cond, &self.mutex);
    }
};

pub const Job = struct {
    user: ?*anyopaque,
    start: Start,
    join: Join,

    pub fn complete(job: Job, ctx: *const context.Context, out: std.mem.Allocator) !void {
        var signal = Signal{ .stop = ctx.cancellation() };
        defer _ = std.c.pthread_cond_destroy(&signal.cond);
        defer _ = std.c.pthread_mutex_destroy(&signal.mutex);
        defer if (signal.reason) |msg| std.heap.c_allocator.free(msg);
        job.start(job.user, .{ .token = &signal });
        signal.wait();
        // In particular, never unload LLVM code with a worker still inside finish.
        job.join(job.user);
        if (signal.duplicate) return error.DuplicateCompletion;
        if (Signal.cancelled(&signal) != 0) return error.Cancelled;
        if (signal.reason) |message| {
            if (!std.unicode.utf8ValidateSlice(message)) return error.InvalidPluginString;
            if (ctx.message) |slot| slot.* = try out.dupe(u8, message);
            return error.PluginFailed;
        }
    }
};
