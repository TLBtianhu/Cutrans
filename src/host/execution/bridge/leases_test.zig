const std = @import("std");
const t = std.testing;
const bridge = @import("../bridge.zig");
const instances = @import("../instances.zig");
const Memory = @import("../memory.zig").Memory;
const Provider = @import("leases.zig").Provider;
const CT = @import("abi.zig").CT;
const CTV = @import("frame.zig").CTV;
const Completion = @import("completion.zig").Completion;
const V = std.json.Value;
const S = []const u8;
const empty: V = .{ .object = .empty };

const Probe = struct {
    pins: usize = 0,
    builds: usize = 0,
    drops: usize = 0,
    shrinks: usize = 0,
    previous: ?*anyopaque = null,
    joined_live: bool = false,
    left: std.atomic.Value(bool) = .init(false),
    observed_cancel: std.atomic.Value(usize) = .init(0),
    pause: bool = false,
    proceed: std.Io.Event = .unset,

    fn from(ptr: *anyopaque) *Probe {
        return @ptrCast(@alignCast(ptr));
    }
    fn retain(ptr: *anyopaque) void {
        from(ptr).pins += 1;
    }
    fn release(ptr: *anyopaque) void {
        from(ptr).pins -= 1;
    }
    const Table = struct {
        owner: *Probe,
        storage: *Memory,

        fn fromObject(ptr: ?*anyopaque) *Table {
            return @ptrCast(@alignCast(ptr.?));
        }
    };

    fn create(ptr: ?*anyopaque, storage: *Memory) callconv(.c) ?*anyopaque {
        const p = from(ptr.?);
        p.builds += 1;
        if (p.pause) p.proceed.waitUncancelable(t.io);
        const object = storage.alloc(storage.context, @sizeOf(Table), @alignOf(Table)) orelse return null;
        Table.fromObject(object).* = .{ .owner = p, .storage = storage };
        return object;
    }
    fn destroy(ptr: ?*anyopaque, storage: *Memory) callconv(.c) void {
        const table = Table.fromObject(ptr);
        std.debug.assert(table.storage == storage and table.owner.pins != 0);
        table.owner.drops += 1;
        storage.free(storage.context, ptr);
    }
    fn shrink(ptr: ?*anyopaque, storage: *Memory) callconv(.c) void {
        const table = Table.fromObject(ptr);
        std.debug.assert(table.storage == storage and table.owner.pins != 0);
        table.owner.shrinks += 1;
    }
    fn lookup(ptr: *const anyopaque, caller: S, name: ?S) ?Provider {
        if (name) |n| if (!std.mem.eql(u8, n, caller)) return null;
        return .{
            .name = caller,
            .digest = @splat('a'),
            .pin = .{ .context = @constCast(ptr), .retain = retain, .release = release },
        };
    }
    fn noRead(_: *anyopaque, _: i64, _: V) anyerror!V {
        return error.UnexpectedRead;
    }
    fn context(self: *Probe) bridge.Context {
        return .{
            .user = self,
            .read = noRead,
            .instances = .{ .registry = self, .caller = "probe", .lookup = lookup },
        };
    }
    fn render(ct: *CT, input: CTV) callconv(.c) CTV {
        const p = from(ct.user.ctx.user);
        var object: ?*anyopaque = p;
        if (ct.acquireInstance(ct, "other", "table", null, 0, 0, 8, p, create, destroy, null, &object) != null or object != null)
            return ct.fail(ct, "unknown provider");
        if (ct.cancelled(ct) != 0) return ct.fail(ct, "refusal reported as cancellation");
        if (ct.acquireInstance(ct, null, "table", null, 1, 0, 8, p, create, destroy, null, &object) != null or
            ct.acquireInstance(ct, null, "table", "a", 4097, 0, 8, p, create, destroy, null, &object) != null or
            ct.acquireInstance(ct, null, "table", null, 0, 0, 8, p, null, destroy, null, &object) != null)
            return ct.fail(ct, "invalid arguments");
        const first = ct.acquireInstance(ct, null, "table", "a\x00b", 3, 0, 8, p, create, destroy, shrink, &object) orelse return ct.fail(ct, "first");
        const original = object;
        const second = ct.acquireInstance(ct, "probe", "table", "a\x00b", 3, 0, 0, p, create, destroy, shrink, &object) orelse return ct.fail(ct, "second");
        if (first == second or original != object or object == null) return ct.fail(ct, "lease alias");
        if (Table.fromObject(object).storage == ct.memory) return ct.fail(ct, "instance used call storage");
        ct.releaseInstance(ct, p.previous);
        ct.releaseInstance(ct, first);
        ct.releaseInstance(ct, first);
        if (instances.stats().leases != 1 or instances.trim() != 0 or instances.shrink() != 0) return ct.fail(ct, "released another token");
        p.previous = second;
        return input; // deliberately leave the second lease for cleanup
    }
    fn start(_: ?*anyopaque, done: Completion) callconv(.c) void {
        done.finish(done.token, "failed asynchronously");
    }
    fn join(ptr: ?*anyopaque) callconv(.c) void {
        from(ptr.?).joined_live = instances.stats().leases == 1 and instances.trim() == 0;
    }
    fn pending(ct: *CT, input: CTV) callconv(.c) CTV {
        const ptr = ct.user.ctx.user;
        var object: ?*anyopaque = null;
        _ = ct.acquireInstance(ct, null, "table", null, 0, 1, 8, ptr, create, destroy, null, &object) orelse return ct.fail(ct, "lease");
        if (ct.get(input, "reject") != null) return ct.fail(ct, "failed synchronously");
        return ct.pending(ct, input, ptr, start, join);
    }
    fn stopped(ptr: *anyopaque) bool {
        return from(ptr).left.load(.acquire);
    }
    fn use(ct: *CT, input: CTV) callconv(.c) CTV {
        const ptr = ct.user.ctx.user;
        var object: ?*anyopaque = null;
        const token = ct.acquireInstance(ct, null, "shared", null, 0, 0, 8, ptr, create, destroy, null, &object) orelse {
            if (ct.cancelled(ct) != 0) {
                _ = from(ptr).observed_cancel.fetchAdd(1, .monotonic);
                return null;
            }
            return ct.fail(ct, "lease");
        };
        ct.releaseInstance(ct, token);
        if (ct.cancelled(ct) != 0) return ct.fail(ct, "another client left");
        return input;
    }
};

test "instance tokens are independent, single use, confined to their invocation and cleaned up after join" {
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var probe = Probe{};
    instances.open();
    defer instances.close();
    for (0..2) |_| {
        _ = try bridge.invoke(a, probe.context(), @ptrCast(&Probe.render), "ct_render", empty, empty, null, .null);
        try t.expectEqual(0, instances.stats().leases);
        try t.expectEqual(1, probe.builds);
        try t.expectEqual(1, probe.pins);
        try t.expectEqual(1, instances.shrink());
    }
    try t.expectEqual(2, probe.shrinks);
    try t.expectEqual(1, instances.trim());
    try t.expectEqual(1, probe.drops);
    try t.expectEqual(0, probe.pins);
    var input = empty;
    for (0..2) |i| {
        if (i == 1) try input.object.put(a, "reject", .{ .bool = true });
        try t.expectError(error.PluginFailed, bridge.invoke(a, probe.context(), @ptrCast(&Probe.pending), "ct_render", input, empty, null, .null));
        try t.expectEqual(i == 0, probe.joined_live);
        probe.joined_live = false;
        try t.expectEqual(0, instances.stats().leases);
        try t.expectEqual(1, instances.trim());
        try t.expectEqual(0, probe.pins);
    }
    try t.expectEqual(3, probe.drops);
}

test "instance requests honour cancellation before work and independently during shared creation" {
    const Client = struct {
        ctx: bridge.Context,
        failure: ?anyerror = null,
        done: std.atomic.Value(bool) = .init(false),

        fn run(self: *@This()) void {
            defer self.done.store(true, .release);
            var arena = std.heap.ArenaAllocator.init(t.allocator);
            defer arena.deinit();
            _ = bridge.invoke(arena.allocator(), self.ctx, @ptrCast(&Probe.use), "ct_render", empty, empty, null, .null) catch |err| {
                self.failure = err;
                return;
            };
        }
    };
    var probe = Probe{};
    instances.open();
    defer instances.close();
    var flag = std.atomic.Value(bool).init(true);
    var early = Client{ .ctx = probe.context() };
    early.ctx.cancel = &flag;
    early.run();
    try t.expectEqual(error.Cancelled, early.failure.?);
    try t.expectEqual(1, probe.observed_cancel.load(.acquire));
    try t.expectEqual(0, probe.builds);

    probe.pause = true;
    flag.store(false, .release);
    var creator = Client{ .ctx = probe.context() };
    creator.ctx.stopped = Probe.stopped;
    var leaving = Client{ .ctx = probe.context() };
    leaving.ctx.cancel = &flag;
    var remaining = Client{ .ctx = probe.context() };
    const before = instances.stats();
    {
        var threads: [3]std.Thread = undefined;
        var n: usize = 0;
        defer {
            probe.proceed.set(t.io);
            for (threads[0..n]) |th| th.join();
        }
        for ([_]*Client{ &creator, &leaving, &remaining }) |client| {
            threads[n] = try std.Thread.spawn(.{}, Client.run, .{client});
            n += 1;
            for (0..2000) |_| {
                const info = instances.stats();
                if (info.creating == 1 and info.waits == before.waits + n - 1) break;
                try std.Io.sleep(t.io, .fromMilliseconds(1), .awake);
            } else return error.ExpectedSharedCreation;
        }
        flag.store(true, .release);
        for (0..2000) |_| {
            if (leaving.done.load(.acquire)) break;
            try std.Io.sleep(t.io, .fromMilliseconds(1), .awake);
        } else return error.CancelledWaiterStillBlocked;
        try t.expectEqual(error.Cancelled, leaving.failure.?);
        try t.expectEqual(2, probe.observed_cancel.load(.acquire));
        try t.expect(!remaining.done.load(.acquire));
        probe.left.store(true, .release);
    }
    try t.expectEqual(error.Cancelled, creator.failure.?);
    try t.expectEqual(3, probe.observed_cancel.load(.acquire));
    try t.expect(remaining.failure == null);
    try t.expectEqual(1, probe.builds);
    try t.expectEqual(0, instances.stats().leases);
    try t.expectEqual(1, instances.trim());
    try t.expectEqual(1, probe.drops);
    try t.expectEqual(0, probe.pins);
}
