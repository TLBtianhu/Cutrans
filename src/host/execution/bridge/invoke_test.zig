const std = @import("std");
const bridge = @import("../bridge.zig");
const CT = @import("abi.zig").CT;
const memory = @import("../memory.zig");
const frame = @import("frame.zig");
const CString = @import("context.zig").CString;
const CTV = frame.CTV;
const Context = bridge.Context;
const Pool = bridge.Pool;
const invoke = bridge.invoke;
const Allocator = std.mem.Allocator;
const V = std.json.Value;
const S = []const u8;
const Completion = @import("completion.zig").Completion;
const max_depth = frame.max_depth;
const testing = std.testing;
const empty: V = .{ .object = .empty };
const Test = struct {
    fn noRead(_: *anyopaque, _: i64, _: V) anyerror!V {
        return error.UnexpectedRead;
    }
    fn echo(ct: *CT, value: CTV) callconv(.c) CTV {
        if (ct.abi != 49) return ct.fail(ct, "wrong ABI version");
        const out = ct.clone(ct, value);
        ct.put(ct, out, "abc", ct.str(ct, "abc"));
        return out;
    }
};

test "ABI 49 layout and basic projection" {
    try testing.expectEqual(448, @sizeOf(CT));
    try testing.expectEqual(440, @offsetOf(CT, "linked"));
    try testing.expectEqual(432, @offsetOf(CT, "outputReset"));
    try testing.expectEqual(424, @offsetOf(CT, "outputWrite"));
    try testing.expectEqual(416, @offsetOf(CT, "memory"));
    try testing.expectEqual(48, @sizeOf(memory.Memory));
    try testing.expectEqual(40, @offsetOf(memory.Memory, "reportPool"));
    try testing.expectEqual(0, @offsetOf(memory.Memory, "context"));
    try testing.expectEqual(8, @offsetOf(memory.Memory, "alloc"));
    try testing.expectEqual(16, @offsetOf(memory.Memory, "free"));
    try testing.expectEqual(24, @offsetOf(memory.Memory, "external"));
    try testing.expectEqual(32, @offsetOf(memory.Memory, "retain"));
    try testing.expectEqual(16, @sizeOf(memory.Storage));
    try testing.expectEqual(8, @offsetOf(memory.Storage, "release"));
    try testing.expectEqual(408, @offsetOf(CT, "cancelled"));
    try testing.expectEqual(392, @offsetOf(CT, "assetDigest"));
    try testing.expectEqual(400, @offsetOf(CT, "fileDigest"));
    try testing.expectEqual(376, @offsetOf(CT, "acquireInstance"));
    try testing.expectEqual(384, @offsetOf(CT, "releaseInstance"));
    try testing.expectEqual(368, @offsetOf(CT, "accessHint"));
    try testing.expectEqual(344, @offsetOf(CT, "restore"));
    try testing.expectEqual(352, @offsetOf(CT, "checkpoint"));
    try testing.expectEqual(360, @offsetOf(CT, "appearance"));
    try testing.expectEqual(24, @sizeOf(Completion));
    try testing.expectEqual(312, @offsetOf(CT, "pending"));
    try testing.expectEqual(320, @offsetOf(CT, "deviceHandle"));
    try testing.expectEqual(328, @offsetOf(CT, "ephemeral"));
    try testing.expectEqual(336, @offsetOf(CT, "cacheAvailable"));
    try testing.expectEqual(168, @offsetOf(CT, "read"));
    try testing.expectEqual(264, @offsetOf(CT, "editor"));
    try testing.expectEqual(288, @offsetOf(CT, "file"));
    try testing.expectEqual(296, @offsetOf(CT, "byKey"));
    try testing.expectEqual(304, @offsetOf(CT, "setByKey"));
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const ctx: Context = .{ .user = &arena, .read = Test.noRead };
    const result = try invoke(arena.allocator(), ctx, @ptrCast(&Test.echo), "ct_render", .{ .object = .empty }, .{ .object = .empty }, null, .null);
    try testing.expectEqualStrings("abc", result.object.get("abc").?.string);
}

test "validate is isolated, preserves rejection text and cannot read upstream" {
    const Plugin = struct {
        fn validate(ct: *CT, value: CTV) callconv(.c) CTV {
            if (ct.request != null or ct.state != null or ct.editor != null) return ct.fail(ct, "leaked context");
            if (ct.get(value, "read") != null) _ = ct.read(ct, 1, null);
            if (ct.get(value, "file") != null) _ = ct.file(ct, null, "sample");
            if (ct.get(value, "progress") != null) _ = ct.progress(ct, 1, null);
            return ct.get(value, "reject");
        }
    };
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var msg: ?[]const u8 = null;
    const ctx: Context = .{ .user = &arena, .read = Test.noRead, .message = &msg };
    const function: *const anyopaque = @ptrCast(&Plugin.validate);
    var values: V = .{ .object = .empty };
    try testing.expect((try invoke(a, ctx, function, "ct_validate", values, values, null, .null)) == .null);
    try values.object.put(a, "reject", .{ .string = "校验失败" });
    try testing.expectError(error.PluginValidationFailed, invoke(a, ctx, function, "ct_validate", values, values, null, .null));
    try testing.expectEqualStrings("校验失败", msg.?);
    try values.object.put(a, "reject", .{ .bool = true });
    try testing.expectError(error.InvalidValidationResult, invoke(a, ctx, function, "ct_validate", values, values, null, .null));
    try testing.expect(msg == null);
    for ([_]S{ "read", "file", "progress" }) |name| {
        try values.object.put(a, name, .{ .bool = true });
        try testing.expectError(error.InvalidValidationCallback, invoke(a, ctx, function, "ct_validate", values, values, null, .null));
        _ = values.object.orderedRemove(name);
    }
}

test "callbacks preserve the first failure even when the plugin returns a value" {
    const Plugin = struct {
        fn render(ct: *CT, values: CTV) callconv(.c) CTV {
            const list = ct.array(ct);
            const map = ct.object(ct);
            switch (@as(u8, @intFromFloat(ct.number(ct.get(values, "operation"))))) {
                0 => ct.put(ct, values, "field", null),
                1 => {
                    ct.append(ct, list, map);
                    ct.put(ct, map, "list", list);
                },
                2 => _ = ct.read(ct, 1, null),
                3 => _ = ct.read(ct, 1, list),
                4 => _ = ct.read(ct, 9007199254740992, null),
                5 => _ = ct.num(ct, std.math.nan(f64)),
                6 => _ = ct.str(ct, "\xff"),
                7 => ct.set(ct, list, 0, map),
                8 => _ = ct.asset(ct, 1),
                else => unreachable,
            }
            _ = ct.fail(ct, "second error");
            return values;
        }
    };
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var msg: ?[]const u8 = null;
    const ctx: Context = .{ .user = &arena, .read = Test.noRead, .message = &msg };
    var values: V = .{ .object = .empty };
    const errors = [_]anyerror{
        error.ImmutablePluginInput, error.CyclicPluginValue,      error.UnexpectedRead,
        error.InvalidPluginRequest, error.InvalidPluginReference, error.InvalidPluginNumber,
        error.InvalidPluginString,  error.InvalidPluginIndex,     error.UnsupportedPluginCallback,
    };
    for (errors, 0..) |err, operation| {
        try values.object.put(a, "operation", .{ .integer = @intCast(operation) });
        try testing.expectError(err, invoke(a, ctx, @ptrCast(&Plugin.render), "ct_render", values, values, null, .null));
    }
    try testing.expectEqualStrings("当前调用不支持 asset", msg.?);
}

test "forwarded requests and their nested read results are read-only" {
    const Plugin = struct {
        fn upstream(_: *anyopaque, id: i64, request: V) anyerror!V {
            try testing.expectEqual(23, id);
            try testing.expectEqual(42, request.object.get("t").?.integer);
            return request;
        }
        fn render(ct: *CT, _: CTV) callconv(.c) CTV {
            const ref = ct.read(ct, 23, null) orelse return null;
            const copy = ct.clone(ct, ref);
            ct.put(ct, ct.get(copy, "nested"), "t", null);
            return copy;
        }
    };
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const ctx: Context = .{ .user = &arena, .read = Plugin.upstream };
    const request = try std.json.parseFromSliceLeaky(V, a,
        \\{"t":42,"nested":{"t":5}}
    , .{});
    try testing.expectError(error.ImmutablePluginInput, invoke(a, ctx, @ptrCast(&Plugin.render), "ct_render", request, request, null, .null));
    try testing.expectEqual(5, request.object.get("nested").?.object.get("t").?.integer);
}

test "keys sort by UTF-8 and earlier handles survive deletion and array replacement" {
    const Plugin = struct {
        fn render(ct: *CT, _: CTV) callconv(.c) CTV {
            const obj = ct.object(ct);
            const list = ct.array(ct);
            ct.put(ct, obj, "甲", ct.str(ct, "old"));
            ct.put(ct, obj, "b", list);
            const name = ct.key(obj, 1);
            const child = ct.get(obj, name);
            ct.put(ct, obj, name, null);
            ct.append(ct, list, child);
            const old = ct.text(ct.at(list, 0));
            ct.set(ct, list, 0, ct.boolean(ct, 1));
            ct.put(ct, obj, name, ct.str(ct, old));
            ct.put(ct, obj, "same", list);
            ct.append(ct, list, ct.num(ct, ct.number(ct.at(list, 0))));
            return obj;
        }
    };
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const ctx: Context = .{ .user = &arena, .read = Test.noRead };
    const result = try invoke(arena.allocator(), ctx, @ptrCast(&Plugin.render), "ct_render", empty, empty, null, .null);
    try testing.expectEqualStrings("old", result.object.get("甲").?.string);
    try testing.expect(result.object.get("b").?.array.items[0].bool);
    try testing.expectEqual(1, result.object.get("same").?.array.items[1].float);
}

test "temporary byte buffers are zeroed and cannot enter JSON results" {
    const Plugin = struct {
        fn render(ct: *CT, _: CTV) callconv(.c) CTV {
            var writable: ?*anyopaque = null;
            var n: usize = 0;
            const buf = ct.buffer(ct, 32, &writable) orelse return null;
            if (ct.data(buf, &n) != writable or n != 32) return ct.fail(ct, "wrong buffer");
            const bytes: [*]u8 = @ptrCast(writable.?);
            if (bytes[31] != 0) return ct.fail(ct, "uninitialized");
            bytes[31] = 1;
            return buf;
        }
    };
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const ctx: Context = .{ .user = &arena, .read = Test.noRead };
    try testing.expectError(error.NonJsonPluginResult, invoke(arena.allocator(), ctx, @ptrCast(&Plugin.render), "ct_render", empty, empty, null, .null));
}

test "nested reads and player forward binary leaves without copying or exposing handles to JSON" {
    const Plugin = struct {
        a: Allocator,
        pool: Pool = .{},
        ptr: ?*anyopaque = null,
        fn ctx(self: *@This()) Context {
            return .{ .user = self, .read = upstream, .pool = &self.pool };
        }
        fn upstream(raw: *anyopaque, id: i64, request: V) anyerror!V {
            const self: *@This() = @ptrCast(@alignCast(raw));
            try testing.expectEqual(3, id);
            return invoke(self.a, self.ctx(), @ptrCast(&produce), "ct_render", empty, request, null, .null);
        }
        fn produce(ct: *CT, _: CTV) callconv(.c) CTV {
            const self: *@This() = @ptrCast(@alignCast(ct.user.frame.ctx.user));
            const out = ct.object(ct);
            const blob = ct.buffer(ct, 4096, &self.ptr);
            const bytes: [*]u8 = @ptrCast(self.ptr orelse return null);
            bytes[4095] = 71;
            ct.put(ct, out, "left", blob);
            ct.put(ct, out, "right", blob);
            return out;
        }
        fn relay(ct: *CT, _: CTV) callconv(.c) CTV {
            return ct.read(ct, 3, null);
        }
        fn play(ct: *CT, input: CTV) callconv(.c) CTV {
            const left = ct.get(input, "left");
            if (ct.kind(left) != .bytes or ct.data(left, null) != ct.data(ct.get(input, "right"), null)) return ct.fail(ct, "different buffers");
            return left;
        }
        fn action(ct: *CT, _: CString, _: CTV, _: CTV) callconv(.c) CTV {
            return ct.read(ct, 3, null);
        }
    };
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var p = Plugin{ .a = a };
    defer p.pool.deinit();
    const projection = try invoke(a, p.ctx(), @ptrCast(&Plugin.relay), "ct_render", empty, empty, null, .null);
    try testing.expectError(error.NonJsonPluginResult, p.pool.requireJson(projection));
    const played = try invoke(a, p.ctx(), @ptrCast(&Plugin.play), "ct_play", projection, empty, null, .null);
    const bytes = p.pool.data(played).?;
    try testing.expectEqual(@intFromPtr(p.ptr.?), @intFromPtr(bytes.ptr));
    try testing.expectEqual(0, @intFromPtr(bytes.ptr) % 16);
    try testing.expectEqual(71, bytes[4095]);
    try testing.expectEqual(1, p.pool.leaves.count());
    const detached: V = .{ .number_string = try a.dupe(u8, played.number_string) };
    try testing.expect(p.pool.data(detached) == null);
    try testing.expectError(error.NonJsonPluginResult, p.pool.requireJson(detached));
    try testing.expectEqualStrings("null", try std.json.Stringify.valueAlloc(a, played, .{}));
    try testing.expectError(error.NonJsonPluginResult, invoke(a, p.ctx(), @ptrCast(&Plugin.action), "ct_action", empty, empty, "copy", empty));
}

test "instance state is isolated, wait runs once on demand and every resource is released once" {
    const Plugin = struct {
        released: usize = 0,
        waited: usize = 0,
        fn release(raw: ?*anyopaque) callconv(.c) void {
            const self: *@This() = @ptrCast(@alignCast(raw.?));
            self.released += 1;
        }
        fn wait(raw: ?*anyopaque) callconv(.c) void {
            const self: *@This() = @ptrCast(@alignCast(raw.?));
            self.waited += 1;
        }
        fn render(ct: *CT, _: CTV) callconv(.c) CTV {
            if (ct.get(ct.state, "cache")) |cached| return cached;
            const obj = ct.resource(ct, "test.handle", ct.user.frame.ctx.user, 32, release, wait);
            ct.put(ct, ct.state, "cache", obj);
            return obj;
        }
        fn consume(ct: *CT, projection: CTV) callconv(.c) CTV {
            if (ct.kind(projection) != .resource) return ct.fail(ct, "lost handle");
            const ptr = ct.handle(ct, projection, "test.handle") orelse return null;
            if (ptr != ct.user.frame.ctx.user) return ct.fail(ct, "wrong pointer");
            return ct.boolean(ct, 1);
        }
        fn wrong(ct: *CT, projection: CTV) callconv(.c) CTV {
            _ = ct.handle(ct, projection, "wrong");
            return projection;
        }
        fn failing(ct: *CT, _: CTV) callconv(.c) CTV {
            _ = ct.resource(ct, "unused", ct.user.frame.ctx.user, 8, release, wait);
            return ct.fail(ct, "aborted");
        }
    };
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var p = Plugin{};
    var pool: Pool = .{};
    defer pool.deinit();
    var ctx = Context{ .user = &p, .read = Test.noRead, .pool = &pool, .state_key = "1" };
    const first = try invoke(a, ctx, @ptrCast(&Plugin.render), "ct_render", empty, empty, null, .null);
    const again = try invoke(a, ctx, @ptrCast(&Plugin.render), "ct_render", empty, empty, null, .null);
    try testing.expect(pool.isResource(first));
    try testing.expectError(error.NonJsonPluginResult, pool.requireJson(first));
    try testing.expectError(error.InvalidResourceType, invoke(a, ctx, @ptrCast(&Plugin.wrong), "ct_play", first, empty, null, .null));
    try testing.expectEqual(0, p.waited);
    for ([_]V{ first, again }) |value| {
        const accepted = try invoke(a, ctx, @ptrCast(&Plugin.consume), "ct_play", value, empty, null, .null);
        try testing.expect(accepted.bool);
    }
    try testing.expectEqual(1, p.waited);
    ctx.state_key = "2";
    _ = try invoke(a, ctx, @ptrCast(&Plugin.render), "ct_render", empty, empty, null, .null);
    try testing.expectEqual(64, pool.resource_cost);
    try testing.expectError(error.PluginFailed, invoke(a, ctx, @ptrCast(&Plugin.failing), "ct_render", empty, empty, null, .null));
    try testing.expectEqual(0, p.released);
    pool.deinit();
    try testing.expectEqual(3, p.released);
    try testing.expectEqual(1, p.waited);
    try testing.expect(!pool.isResource(first));
    ctx.pool = null;
    try testing.expectError(error.PluginFailed, invoke(a, ctx, @ptrCast(&Plugin.failing), "ct_render", empty, empty, null, .null));
    try testing.expectEqual(4, p.released);
}

test "a retained backing survives the producing call and follows its output resource" {
    const Page = struct {
        hold: *memory.Storage,
        released: *usize,
        sample: u32,

        fn from(ptr: ?*anyopaque) *@This() {
            return @ptrCast(@alignCast(ptr.?));
        }
        fn release(ptr: ?*anyopaque) callconv(.c) void {
            const page = from(ptr);
            page.released.* += 1;
            page.hold.release(page.hold.context);
        }
        fn produce(ct: *CT, _: CTV) callconv(.c) CTV {
            const api = ct.memory;
            const raw = api.alloc(api.context, @sizeOf(@This()), @alignOf(@This())) orelse return ct.fail(ct, "page");
            defer api.free(api.context, raw);
            const hold = api.retain(api.context, raw) orelse return ct.fail(ct, "retain");
            from(raw).* = .{ .hold = hold, .released = @ptrCast(@alignCast(ct.user.frame.ctx.user)), .sample = 617 };
            return ct.resource(ct, "page", raw, @sizeOf(@This()), release, null) orelse {
                hold.release(hold.context);
                return null;
            };
        }
        fn consume(ct: *CT, input: CTV) callconv(.c) CTV {
            const raw = ct.handle(ct, input, "page") orelse return null;
            return ct.num(ct, @floatFromInt(from(raw).sample));
        }
    };

    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    var releases: usize = 0;
    var pool: Pool = .{};
    const ctx = Context{ .user = &releases, .read = Test.noRead, .pool = &pool };
    const before = memory.summary();
    const detached = memory.detached();
    {
        defer pool.deinit();
        const output = try invoke(arena.allocator(), ctx, @ptrCast(&Page.produce), "ct_render", empty, empty, null, .null);
        try testing.expectEqual(before.bytes, memory.summary().bytes);
        try testing.expectEqual(detached.bytes + @sizeOf(Page), memory.detached().bytes);
        const sample = try invoke(arena.allocator(), ctx, @ptrCast(&Page.consume), "ct_play", output, empty, null, .null);
        try testing.expectEqual(617, sample.float);
        try testing.expectEqual(0, releases);
    }
    try testing.expectEqual(1, releases);
    try testing.expectEqual(detached.bytes, memory.detached().bytes);
    try testing.expectEqual(before.leaks, memory.summary().leaks);
}

test "scratch cleanup covers direct returns, failures and cancellation" {
    const Plugin = struct {
        const Mode = enum { success, failed, cancelled };
        mode: Mode,

        fn render(ct: *CT, _: CTV) callconv(.c) CTV {
            const self: *@This() = @ptrCast(@alignCast(ct.user.frame.ctx.user));
            const api = ct.memory;
            const bytes = api.alloc(api.context, 31, 64) orelse return ct.fail(ct, "allocation failed");
            if (@intFromPtr(bytes) % 64 != 0) return ct.fail(ct, "misaligned");
            // Deliberately leave one block for the host on the two early returns.
            if (self.mode == .failed) return ct.fail(ct, "failed");
            if (ct.cancelled(ct) != 0) return null;
            api.free(api.context, bytes);
            return ct.num(ct, 31);
        }
    };

    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    for (std.enums.values(Plugin.Mode)) |mode| {
        var p = Plugin{ .mode = mode };
        const cancel = std.atomic.Value(bool).init(mode == .cancelled);
        const before = memory.summary();
        const reply = invoke(arena.allocator(), .{ .user = &p, .read = Test.noRead, .cancel = &cancel }, @ptrCast(&Plugin.render), "ct_render", empty, empty, null, .null);
        switch (mode) {
            .success => try testing.expectEqual(31, (try reply).float),
            .failed => try testing.expectError(error.PluginFailed, reply),
            .cancelled => try testing.expectError(error.Cancelled, reply),
        }
        const after = memory.summary();
        try testing.expectEqual(before.bytes, after.bytes);
        try testing.expectEqual(before.allocations + 1, after.allocations);
        try testing.expectEqual(before.releases + 1, after.releases);
        try testing.expectEqual(before.leaks + @as(usize, @intFromBool(mode != .success)), after.leaks);
    }
}

test "pending renders join before unused resources are released, even on cancellation and bad replies" {
    const Plugin = struct {
        const Mode = enum { success, failed, cancelled, duplicate, wrong_reply };
        const Event = enum { traced, waiting, started, finished, joined, released };
        mode: Mode,
        worker: ?std.Thread = null,
        events: [8]Event = undefined,
        n: usize = 0,
        observed_cancel: bool = false,
        scratch: *memory.Memory = undefined,
        marker: *u32 = undefined,
        account: ?*anyopaque = null,
        valid_at_join: bool = false,

        fn from(raw: ?*anyopaque) *@This() {
            return @ptrCast(@alignCast(raw.?));
        }
        fn record(self: *@This(), event: Event) void {
            self.events[self.n] = event;
            self.n += 1;
        }
        fn trace(raw: *anyopaque, path: S, op: bridge.Observation) anyerror!void {
            try testing.expectEqualStrings("", path);
            try testing.expectEqual(bridge.Observation.field, op);
            from(raw).record(.traced);
        }
        fn waiting(raw: *anyopaque) void {
            from(raw).record(.waiting);
        }
        fn render(ct: *CT, input: CTV) callconv(.c) CTV {
            const self = from(ct.user.frame.ctx.user);
            self.scratch = ct.memory;
            const ptr = ct.memory.alloc(ct.memory.context, @sizeOf(u32), @alignOf(u32)) orelse return ct.fail(ct, "scratch");
            self.marker = @ptrCast(@alignCast(ptr));
            self.marker.* = 37;
            _ = ct.resource(ct, "unused", self, 8, release, null);
            const result = ct.pending(ct, input, self, start, join);
            return if (self.mode == .wrong_reply) null else result;
        }
        fn start(raw: ?*anyopaque, ticket: Completion) callconv(.c) void {
            const self = from(raw);
            self.record(.started);
            self.worker = std.Thread.spawn(.{}, work, .{ self, ticket }) catch {
                ticket.finish(ticket.token, "cannot start worker");
                return;
            };
        }
        fn work(self: *@This(), ticket: Completion) void {
            self.observed_cancel = ticket.cancelled(ticket.token) != 0;
            self.marker.* += 5;
            self.account = self.scratch.external(self.scratch.context, 79, 1);
            ticket.finish(ticket.token, if (self.mode == .failed) "worker failed" else null);
            if (self.mode == .duplicate) ticket.finish(ticket.token, null);
            self.record(.finished);
        }
        fn join(raw: ?*anyopaque) callconv(.c) void {
            const self = from(raw);
            if (self.worker) |worker| worker.join();
            self.valid_at_join = self.marker.* == 42 and self.account != null;
            self.scratch.free(self.scratch.context, self.account);
            self.scratch.free(self.scratch.context, self.marker);
            self.record(.joined);
        }
        fn release(raw: ?*anyopaque) callconv(.c) void {
            from(raw).record(.released);
        }
    };
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    for (std.enums.values(Plugin.Mode)) |mode| {
        var p = Plugin{ .mode = mode };
        var message: ?S = null;
        const cancel = std.atomic.Value(bool).init(mode == .cancelled);
        const ctx = Context{ .user = &p, .read = Test.noRead, .trace = Plugin.trace, .waiting = Plugin.waiting, .cancel = &cancel, .message = &message };
        const before = memory.summary();
        const reply = invoke(arena.allocator(), ctx, @ptrCast(&Plugin.render), "ct_render", empty, empty, null, .null);
        switch (mode) {
            .success => try testing.expect((try reply) == .object),
            .failed => {
                try testing.expectError(error.PluginFailed, reply);
                try testing.expectEqualStrings("worker failed", message.?);
            },
            .cancelled => try testing.expectError(error.Cancelled, reply),
            .duplicate => try testing.expectError(error.DuplicateCompletion, reply),
            .wrong_reply => try testing.expectError(error.InvalidPendingResult, reply),
        }
        try testing.expectEqual(mode == .cancelled, p.observed_cancel);
        try testing.expect(p.valid_at_join);
        const after = memory.summary();
        try testing.expectEqual(before.bytes, after.bytes);
        try testing.expectEqual(before.releases + 2, after.releases);
        try testing.expectEqual(before.leaks, after.leaks);
        const order = [_]Plugin.Event{ .traced, .waiting, .started, .finished, .joined, .released };
        try testing.expectEqualSlices(Plugin.Event, if (mode == .wrong_reply) order[1..] else &order, p.events[0..p.n]);
    }
}

test "actions resolve symbols and stage bytes only until cancelled" {
    const Plugin = struct {
        cancelled: bool = false,
        staged: usize = 0,
        title: S = "",
        blob: S = "",
        fn resolve(_: *anyopaque, id: i64) anyerror!S {
            try testing.expectEqual(7, id);
            return "abc\x00y";
        }
        fn stageAsset(raw: *anyopaque, title: S, bytes: S) anyerror!i64 {
            const self: *@This() = @ptrCast(@alignCast(raw));
            self.staged += 1;
            self.blob = bytes;
            self.title = title;
            return 31;
        }
        fn report(raw: *anyopaque, fraction: f64, message: S) anyerror!bool {
            const self: *@This() = @ptrCast(@alignCast(raw));
            try testing.expectEqual(0.75, fraction);
            try testing.expectEqualStrings("处理中", message);
            return !self.cancelled;
        }
        fn library(scope: @import("leases.zig").Scope, package: S, entry: S) anyerror!@import("leases.zig").Symbol {
            try testing.expectEqualStrings("demo.client", scope.caller);
            try testing.expectEqualStrings("demo.math", package);
            try testing.expectEqualStrings("twice", entry);
            var child = scope;
            child.caller = "demo.math";
            child.image = child.caller;
            return .{ .address = @ptrCast(&twice), .scope = child };
        }
        fn twice(n: f64) callconv(.c) f64 {
            return n * 2;
        }
        fn action(ct: *CT, _: CString, value: CTV, _: CTV) callconv(.c) CTV {
            var bound: ?*CT = null;
            const twiceFn: *const fn (f64) callconv(.c) f64 = @ptrCast(@alignCast(ct.symbol(ct, "demo.math", "twice", &bound) orelse return null));
            if (bound == null or bound.? == ct or bound.?.user.frame != ct.user.frame) return ct.fail(ct, "unbound symbol");
            const input = ct.asset(ct, 7);
            var n: usize = 0;
            const bytes: [*]const u8 = @ptrCast(ct.data(input, &n) orelse return null);
            var ptr: ?*anyopaque = null;
            const blob = ct.buffer(ct, n, &ptr);
            const output: [*]u8 = @ptrCast(ptr orelse return null);
            @memcpy(output[0..n], bytes[0..n]);
            output[n - 1] = @intFromFloat(twiceFn(61));
            _ = ct.progress(ct, 0.75, "处理中");
            // Even if the plugin ignores cancellation it must not stage more assets.
            const id = ct.store(ct, "配音", blob);
            const result = ct.clone(ct, value);
            ct.put(ct, result, "output", ct.num(ct, @floatFromInt(id)));
            return result;
        }
    };
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var p = Plugin{};
    const ctx = Context{ .user = &p, .read = Test.noRead, .asset = Plugin.resolve, .store = Plugin.stageAsset, .progress = Plugin.report, .scope = .{ .caller = "demo.client", .image = "demo.client", .registry = &p, .symbol = Plugin.library } };
    const result = try invoke(a, ctx, @ptrCast(&Plugin.action), "ct_action", empty, empty, "run", empty);
    try testing.expectEqual(31, result.object.get("output").?.float);
    try testing.expectEqualStrings("配音", p.title);
    try testing.expectEqualStrings("abc\x00z", p.blob);
    p.cancelled = true;
    try testing.expectError(error.Cancelled, invoke(a, ctx, @ptrCast(&Plugin.action), "ct_action", empty, empty, "run", empty));
    try testing.expectEqual(1, p.staged);
}

test "catalog and local selections take immutable query snapshots" {
    const Plugin = struct {
        all: V = .null,
        selected: V = .null,
        local: V = .null,
        fn refName(_: *anyopaque, id: i64) anyerror!S {
            try testing.expectEqual(7, id);
            return "ct.audio";
        }
        fn descriptors(raw: *anyopaque, id: i64, name: S, query: V) anyerror!V {
            const self: *@This() = @ptrCast(@alignCast(raw));
            try testing.expectEqual(7, id);
            try testing.expectEqualStrings("tracks", name);
            if (self.all == .null) self.all = query else self.selected = query;
            return query;
        }
        fn keys(raw: *anyopaque, path: S, query: V) anyerror!V {
            const self: *@This() = @ptrCast(@alignCast(raw));
            try testing.expectEqualStrings("/tracks", path);
            self.local = query;
            return query.object.get("keys").?;
        }
        fn render(ct: *CT, _: CTV) callconv(.c) CTV {
            const fmt = ct.format(ct, 7);
            _ = ct.catalog(ct, 7, "tracks");
            const names = ct.array(ct);
            ct.append(ct, names, ct.str(ct, "a"));
            const query = ct.object(ct);
            ct.put(ct, query, "keys", names);
            const projected = ct.catalogQuery(ct, 7, "tracks", query);
            ct.set(ct, names, 0, ct.str(ct, "b"));
            const local = ct.selectKeys(ct, "/tracks", query);
            ct.set(ct, names, 0, ct.str(ct, "c"));
            const out = ct.object(ct);
            ct.put(ct, out, "format", ct.str(ct, fmt));
            ct.put(ct, out, "upstream", ct.at(ct.get(projected, "keys"), 0));
            ct.put(ct, out, "local", ct.at(local, 0));
            return out;
        }
    };
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    var p = Plugin{};
    const ctx = Context{ .user = &p, .read = Test.noRead, .format = Plugin.refName, .catalog = Plugin.descriptors, .selectKeys = Plugin.keys };
    const out = try invoke(arena.allocator(), ctx, @ptrCast(&Plugin.render), "ct_render", empty, empty, null, .null);
    try testing.expectEqualStrings("ct.audio", out.object.get("format").?.string);
    try testing.expectEqualStrings("a", out.object.get("upstream").?.string);
    try testing.expectEqualStrings("b", out.object.get("local").?.string);
    try testing.expectEqual(0, p.all.object.count());
    try testing.expectEqualStrings("a", p.selected.object.get("keys").?.array.items[0].string);
    try testing.expectEqualStrings("b", p.local.object.get("keys").?.array.items[0].string);
}

test "preview is lazy, draw-only and pinned once; editors have no state and players cannot read" {
    const Plugin = struct {
        previews: usize = 0,
        fn project(raw: *anyopaque) anyerror!V {
            const self: *@This() = @ptrCast(@alignCast(raw));
            self.previews += 1;
            return .{ .integer = 7 };
        }
        fn draw(ct: *CT, _: CTV, view: CTV) callconv(.c) CTV {
            if (ct.state != null or ct.kind(view) != .object) return ct.fail(ct, "leaked state");
            if (!std.mem.eql(u8, std.mem.span(ct.editor orelse return null), "demo.ext/main")) return ct.fail(ct, "wrong editor");
            const image = ct.preview(ct);
            if (image != ct.preview(ct)) return ct.fail(ct, "unstable");
            return image;
        }
        fn interact(ct: *CT, _: CTV, _: CTV, _: CTV, gesture: CTV) callconv(.c) CTV {
            if (ct.state != null or ct.editor == null or ct.kind(gesture) != .object) return ct.fail(ct, "leaked state");
            _ = ct.preview(ct);
            return ct.object(ct);
        }
        fn player(ct: *CT, input: CTV) callconv(.c) CTV {
            if (ct.editor != null) return ct.fail(ct, "leaked editor");
            _ = ct.read(ct, 3, null);
            return input;
        }
    };
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var p = Plugin{};
    const ctx = Context{ .user = &p, .read = Test.noRead, .preview = Plugin.project, .editor = "demo.ext/main" };
    try testing.expectError(error.InvalidPlayerCallback, invoke(a, ctx, @ptrCast(&Plugin.player), "ct_play", empty, empty, null, .null));
    try testing.expectError(error.InvalidPreviewCallback, invoke(a, ctx, @ptrCast(&Plugin.interact), "ct_interact", empty, empty, null, empty));
    try testing.expectEqual(0, p.previews);
    const result = try invoke(a, ctx, @ptrCast(&Plugin.draw), "ct_draw", empty, empty, null, .null);
    try testing.expectEqual(7, result.integer);
    try testing.expectEqual(1, p.previews);
}

test "immutable projections borrow existing containers, edit replies survive retiring their input" {
    const Plugin = struct {
        fn relay(_: *CT, values: CTV) callconv(.c) CTV {
            return values;
        }
        fn echoGesture(_: *CT, _: CTV, _: CTV, _: CTV, gesture: CTV) callconv(.c) CTV {
            return gesture;
        }
    };
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var ctx = Context{ .user = &arena, .read = Test.noRead, .editor = "demo.ext/main" };
    {
        var source = std.heap.ArenaAllocator.init(testing.allocator);
        defer source.deinit();
        ctx.gesture = try std.json.parseFromSliceLeaky(V, source.allocator(),
            \\{"action":{"name":"update"}}
        , .{ .allocate = .alloc_always });
        const projected = try invoke(a, ctx, @ptrCast(&Plugin.relay), "ct_render", ctx.gesture, empty, null, .null);
        try testing.expectEqual(ctx.gesture.object.values().ptr, projected.object.values().ptr);
        var reply = try invoke(a, ctx, @ptrCast(&Plugin.echoGesture), "ct_interact", empty, empty, null, empty);
        try testing.expect(ctx.gesture.object.values().ptr != reply.object.values().ptr);
        ctx.gesture = reply.object.get("action").?;
        _ = reply.object.orderedRemove("action");
    }
    try testing.expectEqualStrings("update", ctx.gesture.object.get("name").?.string);
}

test "forwarded untouched containers retain depth and string checks" {
    const Plugin = struct {
        fn relay(ct: *CT, values: CTV) callconv(.c) CTV {
            const out = ct.array(ct);
            ct.append(ct, out, values);
            return out;
        }
        fn broken(ct: *CT, values: CTV) callconv(.c) CTV {
            _ = ct.at(values, 0);
            return ct.num(ct, 3);
        }
    };
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const ctx = Context{ .user = &arena, .read = Test.noRead };
    var values: V = .{ .array = std.json.Array.init(a) };
    try values.array.append(.{ .string = "bad\x00suffix" });
    try testing.expectError(error.InvalidPluginString, invoke(a, ctx, @ptrCast(&Plugin.relay), "ct_render", values, empty, null, .null));
    try testing.expectError(error.InvalidPluginString, invoke(a, ctx, @ptrCast(&Plugin.broken), "ct_render", values, empty, null, .null));
    values.array.items[0] = .{ .integer = 1 };
    for (1..max_depth) |_| {
        var parent = std.json.Array.init(a);
        try parent.append(values);
        values = .{ .array = parent };
    }
    try testing.expectError(error.PluginValueTooDeep, invoke(a, ctx, @ptrCast(&Plugin.relay), "ct_render", values, empty, null, .null));
}
