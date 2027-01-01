const std = @import("std");
const t = std.testing;
const pool = @import("instances.zig");
const memory = @import("memory.zig");
const bytes = @sizeOf(Object);
const pkg: [64]u8 = @splat('a');
const other_pkg: [64]u8 = @splat('b');
const Counter = std.atomic.Value(usize);

const Object = struct {
    owner: *Fixture,
    api: *memory.Memory,
    extra: ?*anyopaque,
    id: usize,
    busy: std.atomic.Value(bool) = .init(false),

    fn from(ptr: *anyopaque) *Object {
        return @ptrCast(@alignCast(ptr));
    }
};

const Fixture = struct {
    refs: Counter = .init(0),
    calls: Counter = .init(0),
    drops: Counter = .init(0),
    errors: Counter = .init(0),
    extra: usize = 0,
    started: std.Io.Event = .unset,
    fail: bool = false,
    nested: bool = false,
    pause_create: bool = false,
    probe_budget: bool = false,
    pause_destroy: bool = false,
    pause_shrink: bool = false,
    report_shrink: bool = false,
    shrink_started: std.Io.Event = .unset,
    proceed: std.Io.Event = .unset,

    fn note(f: *Fixture, ok: bool) void {
        if (!ok) _ = f.errors.fetchAdd(1, .monotonic);
    }

    fn retain(ptr: *anyopaque) void {
        const f: *Fixture = @ptrCast(@alignCast(ptr));
        _ = f.refs.fetchAdd(1, .monotonic);
        f.note(pool.stats().creating != 0);
    }

    fn release(ptr: *anyopaque) void {
        const f: *Fixture = @ptrCast(@alignCast(ptr));
        f.note(f.refs.fetchSub(1, .acq_rel) > 0);
    }

    fn build(arg: ?*anyopaque, api: *memory.Memory) callconv(.c) ?*anyopaque {
        const f: *Fixture = @ptrCast(@alignCast(arg.?));
        f.note(f.refs.load(.acquire) > 0);
        const id = f.calls.fetchAdd(1, .monotonic);
        if (f.nested) f.note(f.acquire(spec("a")) == null);
        const obj = Object.from(api.alloc(api.context, bytes, @alignOf(Object)) orelse return null);
        const extra = if (f.extra == 0) null else api.external(api.context, f.extra, 0) orelse return null;
        obj.* = .{ .owner = f, .id = id, .api = api, .extra = extra };
        f.started.set(t.io);
        if (f.pause_create) f.proceed.waitUncancelable(t.io);
        if (f.probe_budget) f.note(api.external(api.context, pool.stats().budgetBytes, 0) == null);
        // A partial initialization deliberately leaves the managed block to
        // the owner, to test cleanup on a null constructor result.
        if (f.fail) return null;
        return obj;
    }

    fn drop(ptr: ?*anyopaque, api: *memory.Memory) callconv(.c) void {
        const obj = Object.from(ptr.?);
        const f = obj.owner;
        f.note(f.refs.load(.acquire) > 0 and !obj.busy.load(.acquire));
        f.note(pool.stats().destroying != 0);
        if (f.nested) f.note(f.acquire(spec("b")) == null);
        if (f.pause_destroy) f.proceed.waitUncancelable(t.io);
        _ = f.drops.fetchAdd(1, .monotonic);
        f.note(api == obj.api);
        api.free(api.context, obj.extra);
        api.free(api.context, obj);
    }

    fn reduce(ptr: ?*anyopaque, api: *memory.Memory) callconv(.c) void {
        const obj = Object.from(ptr.?);
        const f = obj.owner;
        f.note(!obj.busy.swap(true, .acq_rel));
        f.note(api == obj.api and f.refs.load(.acquire) > 0);
        f.note(pool.stats().shrinking == 1);
        if (f.nested) {
            f.note(f.acquire(spec("recursive")) == null);
            f.note(pool.trim() == 0 and pool.shrink() == 0);
        }
        f.shrink_started.set(t.io);
        if (f.pause_shrink) f.proceed.waitUncancelable(t.io);
        api.free(api.context, obj.extra);
        obj.extra = null;
        if (f.report_shrink) api.reportPool(api, 41, 0, 0, 25);
        f.note(obj.busy.swap(false, .acq_rel));
    }

    fn acquire(f: *Fixture, s: pool.Spec) ?pool.Lease {
        return pool.acquire(s, .{ .context = f, .retain = retain, .release = release }, f, build, drop);
    }

    fn warm(f: *Fixture, s: pool.Spec) !usize {
        const lease = f.acquire(s) orelse return error.UnexpectedRefusal;
        defer lease.release();
        return Object.from(lease.object).id;
    }

    fn check(f: *Fixture, expected_drops: usize) !void {
        try t.expectEqual(expected_drops, f.drops.load(.acquire));
        try t.expectEqual(0, f.refs.load(.acquire));
        try t.expectEqual(0, f.errors.load(.acquire));
    }
};

fn spec(key: []const u8) pool.Spec {
    return .{ .kind = "table/1", .provider = "sample.provider", .digest = "aa", .key = key, .packages = &.{pkg} };
}

test "instance sharing uses owned binary identities, retains the creator and exposes no keys" {
    var first = Fixture{};
    var second = Fixture{};
    pool.open();
    defer pool.close();
    var key = [_]u8{ 0xff, 0, 12 };
    _ = try first.warm(spec(&key));
    key[2] = 11;
    const id = spec("\xff\x00\x0c");
    const a = second.acquire(id).?;
    const b = second.acquire(id).?;
    try t.expectEqual(a.object, b.object);
    try t.expectEqual(&first, Object.from(a.object).owner);
    try t.expectEqual(0, second.calls.load(.acquire));
    try t.expectEqual(2, pool.stats().leases);
    try t.expectEqual(1, pool.stats().active);
    try t.expectEqual(bytes, pool.stats().activeBytes);
    try t.expectEqual(bytes, pool.stats().managedBytes);
    try t.expectEqual(0, pool.trim());
    a.release();
    try t.expectEqual(0, pool.trim());
    b.release();

    var other = id;
    other.digest = "ab";
    _ = try second.warm(other);
    other = id;
    other.provider = "another.provider";
    _ = try second.warm(other);
    other = id;
    other.kind = "table/2";
    _ = try second.warm(other);
    _ = try second.warm(spec(&key));

    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const info = try pool.report(arena.allocator(), .{});
    try t.expectEqual(5, info.object.get("idle").?.integer);
    try t.expectEqual(5 * bytes, info.object.get("idleBytes").?.integer);
    try t.expectEqual(5 * bytes, info.object.get("managedBytes").?.integer);
    try t.expectEqual(5, pool.trim());
    for (info.object.get("entries").?.array.items) |row| {
        try t.expect(row.object.get("key") == null);
        try t.expect(row.object.get("pool").? == .null);
        try t.expectEqual(bytes, row.object.get("bytes").?.integer);
        try t.expectEqual(bytes, row.object.get("managedBytes").?.integer);
        try t.expectEqual(0, row.object.get("unknownCount").?.integer);
        try t.expectEqualStrings("idle", row.object.get("status").?.string);
        try t.expectEqualStrings("shared", row.object.get("mode").?.string);
        try t.expect(std.mem.startsWith(u8, row.object.get("kind").?.string, "table/"));
    }
    try first.check(1);
    try second.check(4);
}

test "acquire status belongs to the caller on new instances, hits and every failure path" {
    var f = Fixture{};
    pool.open();
    defer pool.close();
    var status: u32 = 99;
    var key = spec("status");
    key.status = &status;
    key.mode = 2;
    try t.expect(f.acquire(key) == null);
    try t.expectEqual(@backingInt(pool.Status.invalid), status);
    key.mode = 0;
    key.hint_bytes = std.math.maxInt(usize);
    try t.expect(f.acquire(key) == null);
    try t.expectEqual(@backingInt(pool.Status.budget), status);
    key.hint_bytes = 0;
    f.fail = true;
    try t.expect(f.acquire(key) == null);
    try t.expectEqual(@backingInt(pool.Status.failed), status);
    f.fail = false;
    // The first allocation succeeds. The ticket needs one byte too much.
    const before = pool.stats();
    f.extra = before.budgetBytes + 1 - bytes;
    try t.expect(f.acquire(key) == null);
    try t.expectEqual(@backingInt(pool.Status.budget), status);
    try t.expectEqual(before.failures + 1, pool.stats().failures);
    try t.expectEqual(before.allocationDenied + 1, pool.stats().allocationDenied);
    try t.expectEqual(before.rejected, pool.stats().rejected);
    try t.expectEqual(before.bytes, pool.stats().bytes);
    f.extra = 0;
    const live = f.acquire(key).?;
    try t.expectEqual(@backingInt(pool.Status.ok), status);
    try t.expect(live.entry.spec.status == null);
    var another: u32 = 98;
    key.status = &another;
    _ = try f.warm(key);
    try t.expectEqual(@backingInt(pool.Status.ok), another);
    const stale = struct {
        fn valid(_: *const anyopaque) bool {
            return false;
        }
    };
    const pin = pool.Pin{ .context = &f, .retain = Fixture.retain, .release = Fixture.release, .valid = stale.valid, .source = &f };
    try t.expect(pool.acquire(key, pin, &f, Fixture.build, Fixture.drop) == null);
    try t.expectEqual(@backingInt(pool.Status.unavailable), another);
    const stopped = std.atomic.Value(bool).init(true);
    try t.expect(pool.acquireCancelable(key, pin, &f, Fixture.build, Fixture.drop, .{ .user = &f, .cancel = &stopped }) == null);
    try t.expectEqual(@backingInt(pool.Status.cancelled), another);
    try t.expectEqual(@backingInt(pool.Status.ok), status);
    live.release();
    try t.expectEqual(1, pool.trim());
    try f.check(1);
}

test "exclusive instances never overlap and hints do not change reuse or accounting" {
    var f = Fixture{};
    pool.open();
    defer pool.close();
    var s = spec("");
    const shared = f.acquire(s).?;
    s.mode = 1;
    const a = f.acquire(s).?;
    const b = f.acquire(s).?;
    try t.expect(a.object != b.object and a.object != shared.object);
    s.hint_bytes = std.math.maxInt(usize);
    try t.expect(f.acquire(s) == null);
    a.release();
    const c = f.acquire(s).?;
    try t.expectEqual(a.object, c.object);
    try t.expectEqual(3 * bytes, pool.stats().bytes);
    b.release();
    c.release();
    shared.release();
    try t.expectEqual(3, pool.trim());
    try f.check(3);
}

test "instance limits validate lengths, hint overflow and recursive plugin callbacks" {
    var f = Fixture{ .nested = true };
    pool.open();
    defer pool.close();
    var s = spec("a");
    s.kind = "";
    try t.expect(f.acquire(s) == null);
    s.kind = "\xc0\x80";
    try t.expect(f.acquire(s) == null);
    s.kind = &@as([129]u8, @splat('a'));
    try t.expect(f.acquire(s) == null);
    s.kind = &@as([128]u8, @splat('a'));
    s.key = &@as([4097]u8, @splat('x'));
    try t.expect(f.acquire(s) == null);
    s.key = &@as([4096]u8, @splat('x'));
    s.mode = 2;
    try t.expect(f.acquire(s) == null);
    s.mode = 0;
    s.hint_bytes = std.math.maxInt(usize);
    try t.expect(f.acquire(s) == null);
    try t.expectEqual(0, f.calls.load(.acquire));
    s.hint_bytes = 0;
    _ = try f.warm(s);
    _ = try f.warm(spec("a"));
    try t.expectEqual(2, pool.trim());
    try f.check(2);
}

test "parallel instance initialization coalesces, fails once, retries and retires during creation" {
    const Waiter = struct {
        f: *Fixture,
        result: ?usize = null,
        status: u32 = 99,

        fn run(w: *@This()) void {
            var key = spec("a");
            key.status = &w.status;
            w.result = w.f.warm(key) catch null;
        }
    };
    pool.open();
    defer pool.close();
    var f = Fixture{ .pause_create = true };
    var side = Fixture{};
    for ([_]pool.Status{ .failed, .budget, .ok }) |outcome| {
        const fail = outcome != .ok;
        f.fail = fail;
        f.probe_budget = outcome != .failed;
        f.proceed = .unset;
        f.started = .unset;
        const before = pool.stats();
        var waiters: [8]Waiter = @splat(.{ .f = &f });
        var threads: [waiters.len]std.Thread = undefined;
        var n: usize = 0;
        {
            defer {
                f.proceed.set(t.io);
                for (threads[0..n]) |th| th.join();
            }
            for (&threads, &waiters) |*th, *waiter| {
                th.* = try std.Thread.spawn(.{}, Waiter.run, .{waiter});
                n += 1;
            }
            for (0..2000) |_| {
                if (pool.stats().waits == before.waits + n - 1) break;
                try std.Io.sleep(t.io, .fromMilliseconds(1), .awake);
            } else return error.NotAllWaiting;
            try t.expectEqual(1, pool.stats().creating);
            try Client.await(&f.started);
            try t.expectEqual(bytes, pool.stats().creatingBytes);
            try t.expectEqual(0, pool.trim());
            var other = spec("b");
            other.provider = "other";
            other.packages = &.{other_pkg};
            // A concurrent denial must not turn the other constructor's
            // unrelated failure into permission for a private fallback.
            const other_lease = side.acquire(other).?;
            const api = Object.from(other_lease.object).api;
            try t.expect(api.external(api.context, before.budgetBytes, 0) == null);
            other_lease.release();
            pool.markRetired(pkg);
            try t.expectEqual(0, pool.collectRetired());
            try t.expectEqual(1, pool.trim());
        }
        const after = pool.stats();
        for (waiters) |w| {
            try t.expectEqual(@backingInt(outcome), w.status);
            if (fail) try t.expect(w.result == null) else try t.expectEqual(2, w.result.?);
        }
        try t.expectEqual(before.failures + @as(usize, @intFromBool(fail)), after.failures);
        try t.expectEqual(before.hits + if (fail) @as(usize, 0) else n - 1, after.hits);
        try t.expectEqual(0, after.bytes);
    }
    try t.expectEqual(3, f.calls.load(.acquire));
    try f.check(1);
    try side.check(3);
}

test "last session and provider retirement defer drops until all outstanding leases end" {
    var f = Fixture{};
    pool.open();
    pool.open();
    var other = spec("a");
    other.provider = "other";
    other.packages = &.{other_pkg};
    _ = try f.warm(other);
    _ = try f.warm(spec("b"));
    const a = f.acquire(spec("a")).?;
    const b = f.acquire(spec("a")).?;
    pool.close();
    pool.markRetired(pkg);
    try t.expectEqual(1, pool.collectRetired());
    try t.expectEqual(1, pool.stats().idle);
    a.release();
    const fresh = f.acquire(spec("a")).?;
    try t.expect(fresh.object != b.object);
    b.release();
    try t.expectEqual(2, f.drops.load(.acquire));
    pool.close();
    try t.expectEqual(3, f.drops.load(.acquire));
    pool.open();
    const next = f.acquire(spec("a")).?;
    try t.expect(fresh.object != next.object);
    fresh.release();
    next.release();
    pool.close();
    try f.check(5);
}

test "hard budget evicts cold idle instances, preserves active leases and charges each once" {
    pool.open();
    defer pool.close();
    const before = pool.stats();
    const half = before.budgetBytes / 2;
    var f = Fixture{ .extra = half - bytes };
    const a = try f.warm(spec("a"));
    const b = try f.warm(spec("b"));
    for (0..32) |_| try t.expectEqual(a, try f.warm(spec("a")));
    const c = f.acquire(spec("c")).?;
    try t.expectEqual(before.evictions + 1, pool.stats().evictions);
    const held = f.acquire(spec("a")).?;
    try t.expectEqual(a, Object.from(held.object).id);
    try t.expect(f.acquire(spec("b")) == null);
    try t.expectEqual(half * 2, pool.stats().activeBytes);
    c.release();
    try t.expect(b != try f.warm(spec("b")));
    try t.expectEqual(1, pool.trim());
    held.release();
    try t.expectEqual(1, pool.trim());
    const after = pool.stats();
    try t.expectEqual(0, after.bytes);
    try t.expect(after.peakBytes <= after.budgetBytes);
    try f.check(4);
}

test "instance limits hold while a destructor runs without the registry mutex" {
    var f = Fixture{ .pause_destroy = true };
    pool.open();
    defer pool.close();
    f.extra = pool.stats().budgetBytes - bytes;
    _ = try f.warm(spec("a"));
    const Trimmer = struct {
        fn run() void {
            _ = pool.trim();
        }
    };
    {
        const th = try std.Thread.spawn(.{}, Trimmer.run, .{});
        defer {
            f.proceed.set(t.io);
            th.join();
        }
        for (0..2000) |_| {
            if (pool.stats().destroying == 1) break;
            try std.Io.sleep(t.io, .fromMilliseconds(1), .awake);
        } else return error.NotDestroying;
        try t.expectEqual(0, pool.trim());
        try t.expectEqual(pool.stats().budgetBytes, pool.stats().destroyingBytes);
        try t.expect(f.acquire(spec("b")) == null);
        try t.expectEqual(1, f.refs.load(.acquire));
    }
    try t.expectEqual(0, pool.stats().bytes);
    try f.check(1);
}

test "exclusive instance contention and concurrent trimming always release every object once" {
    const Worker = struct {
        fn run(f: *Fixture) void {
            for (0..1000) |i| {
                const key: usize = i % 4;
                var s = spec(std.mem.asBytes(&key));
                s.mode = 1;
                const lease = f.acquire(s) orelse {
                    f.note(false);
                    continue;
                };
                const obj = Object.from(lease.object);
                f.note(!obj.busy.swap(true, .acq_rel));
                f.note(obj.owner == f);
                f.note(obj.busy.swap(false, .acq_rel));
                lease.release();
            }
        }
    };
    var f = Fixture{};
    pool.open();
    defer pool.close();
    const before = pool.stats();
    var threads: [8]std.Thread = undefined;
    var n: usize = 0;
    {
        defer for (threads[0..n]) |th| th.join();
        for (&threads) |*th| {
            th.* = try std.Thread.spawn(.{}, Worker.run, .{&f});
            n += 1;
        }
        for (0..200) |_| _ = pool.trim();
    }
    _ = pool.trim();
    const after = pool.stats();
    try t.expectEqual(8000, after.requests - before.requests);
    try t.expectEqual(8000, (after.creates - before.creates) + (after.hits - before.hits));
    try t.expectEqual(0, after.leases);
    try t.expectEqual(0, after.bytes);
    try f.check(f.calls.load(.acquire));
}

test "instance count bounds key storage independently of payload budget" {
    var f = Fixture{};
    pool.open();
    defer pool.close();
    const max = pool.stats().limit;
    for (0..max + 1) |i| {
        const s = spec(std.mem.asBytes(&i));
        _ = try f.warm(s);
    }
    try t.expectEqual(max, pool.stats().idle);
    try t.expectEqual(1, f.drops.load(.acquire));
    // The same fixed arena fits a summary and a one-row query even at
    // capacity. It cannot hold one memory.Stats per instance.
    var storage: [32768]u8 = undefined;
    var small = std.heap.FixedBufferAllocator.init(&storage);
    const summary = try pool.report(small.allocator(), null);
    try t.expect(summary.object.get("entries") == null and summary.object.get("entryPage") == null);
    try t.expectEqual(@as(i64, @intCast(max * bytes)), summary.object.get("bytes").?.integer);
    small.reset();
    const one = try pool.report(small.allocator(), .{ .size = 1 });
    try t.expectEqual(1, one.object.get("entries").?.array.items.len);
    try t.expectEqual(@as(i64, @intCast(max)), one.object.get("entryPage").?.object.get("total").?.integer);
    try t.expectEqual(max, pool.trim());
    try f.check(max + 1);
}

test "instance pages keep their place across removal, reuse and insertion" {
    var f = Fixture{};
    pool.open();
    defer pool.close();
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    _ = try f.warm(spec("one"));
    var other = spec("two");
    other.packages = &.{other_pkg};
    other.provider = "test.b";
    _ = try f.warm(other);
    var third = spec("three");
    third.packages = &.{other_pkg};
    _ = try f.warm(third);
    const first = try pool.report(a, .{ .size = 1 });
    const after: usize = @intCast(first.object.get("entryPage").?.object.get("nextAfter").?.integer);
    const all = (try pool.report(a, .{})).object.get("entries").?.array.items;
    try t.expectEqual(@as(i64, @intCast(after)), all[0].object.get("instance").?.integer);
    pool.markRetired(pkg);
    try t.expectEqual(1, pool.collectRetired());
    _ = try f.warm(third);
    _ = try f.warm(spec("one"));
    const second = try pool.report(a, .{ .after = after, .size = 2 });
    const rows = second.object.get("entries").?.array.items;
    try t.expectEqual(2, rows.len);
    for (rows, all[1..]) |row, previous| try t.expectEqual(previous.object.get("instance").?.integer, row.object.get("instance").?.integer);
    const page = second.object.get("entryPage").?.object;
    try t.expectEqual(0, page.get("offset").?.integer);
    try t.expectEqual(3, page.get("total").?.integer);
    const continuation: usize = @intCast(page.get("nextAfter").?.integer);
    const filtered = try pool.report(a, .{ .provider = "sample.provider", .after = continuation });
    try t.expectEqual(2, filtered.object.get("entryPage").?.object.get("total").?.integer);
    try t.expectEqual(1, filtered.object.get("entryPage").?.object.get("offset").?.integer);
    try t.expect(filtered.object.get("entryPage").?.object.get("nextAfter").? == .null);
    const tail = filtered.object.get("entries").?.array.items;
    try t.expectEqual(1, tail.len);
    try t.expect(tail[0].object.get("instance").?.integer > continuation);
    try t.expectEqual(3 * bytes, filtered.object.get("idleBytes").?.integer);
    const gone = try pool.report(a, .{ .instance = after });
    try t.expectEqual(0, gone.object.get("entries").?.array.items.len);
    try t.expectEqual(3, pool.trim());
    try f.check(4);
}

test "configured instance budgets admit exact fits and zero disables construction" {
    const Ticket = struct {
        fn build(raw: ?*anyopaque, api: *memory.Memory) callconv(.c) ?*anyopaque {
            const f: *Fixture = @ptrCast(@alignCast(raw.?));
            _ = f.calls.fetchAdd(1, .monotonic);
            return api.external(api.context, f.extra, 0);
        }
        fn drop(ptr: ?*anyopaque, api: *memory.Memory) callconv(.c) void {
            api.free(api.context, ptr);
        }
    };
    pool.open();
    defer pool.close();
    const start = pool.stats();
    const physical = std.process.totalSystemMemory() catch 0;
    const share = @min(physical / 8, 8 * 1024 * 1024 * 1024);
    const fallback = if (share != 0) share else 128 * 1024 * 1024;
    const expected = if (std.c.getenv("CUTRANS_INSTANCE_BYTES")) |v|
        std.fmt.parseUnsigned(u63, std.mem.span(v), 10) catch fallback
    else
        fallback;
    try t.expectEqual(expected, start.budgetBytes);
    var f = Fixture{ .extra = start.budgetBytes };
    const pin = pool.Pin{ .context = &f, .retain = Fixture.retain, .release = Fixture.release };
    const s = spec("configured");
    const fit = pool.acquire(s, pin, &f, Ticket.build, Ticket.drop);
    if (start.budgetBytes == 0) {
        try t.expect(fit == null);
        try t.expectEqual(0, f.calls.load(.acquire));
    } else {
        try t.expectEqual(start.budgetBytes, pool.stats().knownBytes);
        try t.expectEqual(start.budgetBytes, pool.stats().activeBytes);
        try t.expect(pool.acquire(spec("over"), pin, &f, Ticket.build, Ticket.drop) == null);
        fit.?.release();
        _ = pool.trim();
        try t.expectEqual(0, pool.stats().bytes);
        try t.expectEqual(2, f.calls.load(.acquire));
        try f.check(0);
    }
}

// Explicitly set CUTRANS_INSTANCE_IDLE_MS to 50 for a short probe or
// 60000 to check the real interval. Normal unit runs do not wait a minute.
test "idle instance timer evicts excess without polling and spares active and small objects" {
    const ms = pool.stats().idleMs;
    if (ms == 0 or ms > 60_000 or std.c.getenv("CUTRANS_INSTANCE_IDLE_MS") == null) return error.SkipZigTest;
    var f = Fixture{};
    pool.open();
    defer pool.close();
    f.extra = 129 * 1024 * 1024;
    const active = f.acquire(spec("large")).?;
    f.extra = 0;
    try std.Io.sleep(t.io, .fromMilliseconds(@intCast(@min(2 * ms, 250))), .awake);
    try t.expectEqual(0, f.drops.load(.acquire));
    const start = std.Io.Timestamp.now(t.io, .awake);
    active.release();
    _ = try f.warm(spec("small"));
    if (ms >= 50) try t.expectEqual(2, pool.stats().idle);
    if (ms > 50) try std.Io.sleep(t.io, .fromMilliseconds(@intCast(ms - 50)), .awake);
    for (0..3000) |_| {
        if (pool.stats().idle == 1 and pool.stats().destroying == 0) break;
        try std.Io.sleep(t.io, .fromMilliseconds(1), .awake);
    } else return error.IdleTimeout;
    const elapsed = std.Io.Timestamp.now(t.io, .awake).toNanoseconds() - start.toNanoseconds();
    try t.expect(elapsed >= ms * std.time.ns_per_ms);
    if (ms == 60_000) std.debug.print("idle {d} ns, target {d} ms. ", .{ elapsed, ms });
    try t.expectEqual(bytes, pool.stats().idleBytes);
    try t.expectEqual(1, pool.trim());
    try f.check(2);
}

const Client = struct {
    f: *Fixture,
    flag: std.atomic.Value(bool) = .init(false),
    use_stop: bool = false,
    pause_check: bool = false,
    checking: std.Io.Event = .unset,
    resume_check: std.Io.Event = .unset,
    done: std.Io.Event = .unset,
    acquired: bool = false,
    status: u32 = 99,
    acknowledge: bool = false,
    observed: ?anyerror = null,

    fn build(ctx: ?*anyopaque, api: *memory.Memory) callconv(.c) ?*anyopaque {
        const c: *Client = @ptrCast(@alignCast(ctx.?));
        const result = Fixture.build(c.f, api);
        // Mirror the bridge's sticky cancellation result. A flag changing
        // during a real failure need not have been observed by the builder.
        if (c.acknowledge and c.flag.load(.acquire)) c.observed = error.Cancelled;
        return result;
    }

    fn stop(ptr: *anyopaque) bool {
        const c: *Client = @ptrCast(@alignCast(ptr));
        // A graph or job cancellation query can take another lock.
        const during_wait = pool.stats().waiting != 0;
        if (c.pause_check and during_wait) {
            c.checking.set(t.io);
            c.resume_check.waitUncancelable(t.io);
        }
        return c.flag.load(.acquire);
    }

    fn run(c: *Client) void {
        defer c.done.set(t.io);
        const pin = pool.Pin{ .context = c.f, .retain = Fixture.retain, .release = Fixture.release };
        var key = spec("a");
        key.status = &c.status;
        const lease = pool.acquireCancelable(key, pin, c, build, Fixture.drop, .{
            .user = c,
            .cancel = if (c.use_stop) null else &c.flag,
            .stopped = if (c.use_stop) stop else null,
            .observed = &c.observed,
        }) orelse return;
        c.acquired = true;
        lease.release();
    }

    fn await(event: *std.Io.Event) !void {
        try event.waitTimeout(t.io, .{ .duration = .{ .clock = .awake, .raw = .fromSeconds(3) } });
    }

    fn awaitCount(n: usize) !void {
        for (0..2000) |_| {
            const snapshot = pool.stats();
            if (snapshot.creating == 1 and snapshot.waiting == n) return;
            try std.Io.sleep(t.io, .fromMilliseconds(1), .awake);
        }
        return error.ParticipantsNotReady;
    }
};

test "cancelled constructor hands off only its abandoned attempt to live waiters" {
    pool.open();
    defer pool.close();
    const Scenario = struct {
        followers: usize,
        primary: pool.Status = .cancelled,
        expected: pool.Status = .ok,
        retire: bool = false,
        finish: bool = false,
        budget: bool = false,
    };
    for ([_]Scenario{
        .{ .followers = 0, .expected = .cancelled },
        .{ .followers = 1 },
        .{ .followers = 6 },
        .{ .followers = 3, .expected = .cancelled },
        .{ .followers = 3, .retire = true, .expected = .unavailable },
        .{ .followers = 2, .primary = .failed, .expected = .failed },
        .{ .followers = 4, .budget = true, .primary = .budget, .expected = .budget },
        .{ .followers = 5, .finish = true },
        .{ .followers = 4, .finish = true, .retire = true },
    }) |case| {
        const before = pool.stats();
        var initial = Fixture{ .pause_create = true, .fail = !case.finish, .probe_budget = case.budget };
        var next = Fixture{};
        var first = Client{ .f = &initial, .acknowledge = case.primary == .cancelled };
        var clients: [6]Client = @splat(.{ .f = &next, .use_stop = true });
        {
            const worker = try std.Thread.spawn(.{}, Client.run, .{&first});
            var waiting: [6]std.Thread = undefined;
            var count: usize = 0;
            defer {
                initial.proceed.set(t.io);
                worker.join();
                for (waiting[0..count]) |thread| thread.join();
            }
            try Client.await(&initial.started);
            for (clients[0..case.followers]) |*c| {
                waiting[count] = try std.Thread.spawn(.{}, Client.run, .{c});
                count += 1;
            }
            try Client.awaitCount(count);
            if (case.retire) pool.markRetired(pkg);
            if (case.expected == .cancelled) {
                for (clients[0..count]) |*c| c.flag.store(true, .release);
            }
            first.flag.store(true, .release);
        }
        try t.expectEqual(@backingInt(case.primary), first.status);
        try t.expect(!first.acquired);
        for (clients[0..case.followers]) |c| {
            try t.expectEqual(@backingInt(case.expected), c.status);
            try t.expectEqual(case.expected == .ok, c.acquired);
        }
        const after = pool.stats();
        const handoff = case.expected == .ok and !case.finish;
        try t.expectEqual(before.requests + case.followers + 1, after.requests);
        try t.expectEqual(before.failures + @as(usize, @intFromBool(case.primary != .cancelled)), after.failures);
        try t.expectEqual(0, after.waiting);
        try t.expectEqual(0, after.leases);
        try t.expectEqual(1, initial.calls.load(.acquire));
        try t.expectEqual(@intFromBool(handoff), next.calls.load(.acquire));
        try t.expectEqual(@intFromBool(case.expected == .ok and !case.retire), pool.trim());
        try initial.check(@intFromBool(case.finish));
        try next.check(@intFromBool(handoff));
        try t.expectEqual(before.bytes, pool.stats().bytes);
    }
}

test "cancelled waiters can leave during initialization and the creator still delivers to others" {
    pool.open();
    defer pool.close();
    const before = pool.stats();
    var f = Fixture{};
    var early = Client{ .f = &f, .flag = .init(true) };
    early.run();
    try t.expect(!early.acquired);
    try t.expectEqual(0, f.calls.load(.acquire));

    f.pause_create = true;
    var owner = Client{ .f = &f };
    var flag = Client{ .f = &f };
    var callback = Client{ .f = &f, .use_stop = true };
    var subscriber = Client{ .f = &f };
    var threads: [4]std.Thread = undefined;
    var n: usize = 0;
    {
        defer {
            f.proceed.set(t.io);
            for (threads[0..n]) |th| th.join();
        }
        for ([_]*Client{ &owner, &flag, &callback, &subscriber }) |c| {
            threads[n] = try std.Thread.spawn(.{}, Client.run, .{c});
            n += 1;
            try Client.awaitCount(n - 1);
        }
        owner.flag.store(true, .release);
        callback.flag.store(true, .release);
        flag.flag.store(true, .release);
        try Client.await(&callback.done);
        try Client.await(&flag.done);
        try Client.awaitCount(1);
        try t.expect(!owner.done.isSet() and !subscriber.done.isSet());
        try t.expectEqual(0, pool.trim());
    }
    try t.expect(!owner.acquired and !flag.acquired and !callback.acquired and subscriber.acquired);
    const after = pool.stats();
    try t.expectEqual(before.cancelled + 4, after.cancelled);
    try t.expectEqual(before.waits + 3, after.waits);
    try t.expectEqual(0, after.waiting);
    try t.expectEqual(0, after.leases);
    try t.expectEqual(1, f.calls.load(.acquire));
    try t.expectEqual(1, pool.trim());
    try f.check(1);
}

test "instance completion while a subscriber is checking cancellation retains the reserved lease" {
    pool.open();
    defer pool.close();
    for ([_]bool{ false, true }) |fail| {
        var f = Fixture{ .pause_create = true, .fail = fail };
        var owner = Client{ .f = &f };
        var follower = Client{ .f = &f, .use_stop = true, .pause_check = true };
        {
            const builder = try std.Thread.spawn(.{}, Client.run, .{&owner});
            defer {
                f.proceed.set(t.io);
                builder.join();
            }
            try Client.awaitCount(0);
            const waiter = try std.Thread.spawn(.{}, Client.run, .{&follower});
            defer {
                f.proceed.set(t.io);
                follower.resume_check.set(t.io);
                waiter.join();
            }
            try Client.await(&follower.checking);
            f.proceed.set(t.io);
            try Client.await(&owner.done);
            try t.expectEqual(@intFromBool(!fail), pool.stats().leases);
            try t.expectEqual(0, pool.trim());
            follower.flag.store(true, .release);
        }
        try t.expectEqual(!fail, owner.acquired);
        try t.expect(!follower.acquired);
        try t.expectEqual(0, pool.stats().waiting);
        try t.expectEqual(0, pool.stats().leases);
        try t.expectEqual(@intFromBool(!fail), pool.trim());
        try f.check(@intFromBool(!fail));
    }
}

test "instance cancellation during eviction avoids an unnecessary new construction" {
    pool.open();
    defer pool.close();
    var old = Fixture{ .pause_destroy = true };
    const max = pool.stats().limit;
    for (0..max) |i| _ = try old.warm(spec(std.mem.asBytes(&i)));
    var f = Fixture{};
    var replacement = Client{ .f = &f, .use_stop = true };
    {
        const th = try std.Thread.spawn(.{}, Client.run, .{&replacement});
        defer {
            old.proceed.set(t.io);
            th.join();
        }
        for (0..2000) |_| {
            if (pool.stats().destroying == 1) break;
            try std.Io.sleep(t.io, .fromMilliseconds(1), .awake);
        } else return error.NotEvicting;
        replacement.flag.store(true, .release);
    }
    try t.expect(!replacement.acquired);
    try t.expectEqual(0, f.calls.load(.acquire));
    try t.expectEqual(max - 1, pool.trim());
    try old.check(max);
    try f.check(0);
}

test "uninstall matches individual transitive digests and stale snapshots cannot undo retirement" {
    const Installed = struct {
        fn check(ptr: *const anyopaque) bool {
            const flag: *const std.atomic.Value(bool) = @ptrCast(@alignCast(ptr));
            return flag.load(.acquire);
        }
    };
    var f = Fixture{};
    pool.open();
    defer pool.close();
    const base: [64]u8 = @splat('c');
    const library: [64]u8 = @splat('d');
    var dependencies = [_][64]u8{ base, library, pkg };
    var old = spec("reference");
    old.packages = &dependencies;
    var current = old;
    current.digest = "updated dependency";
    current.packages = &.{ base, library, other_pkg };
    const first = try f.warm(old);
    const second = try f.warm(current);
    try t.expect(first != second);

    // A snapshot and its buffers can disappear with the originating call.
    dependencies[2] = other_pkg;
    var installed = std.atomic.Value(bool).init(true);
    const pin = pool.Pin{
        .context = &f,
        .retain = Fixture.retain,
        .release = Fixture.release,
        .valid = Installed.check,
        .source = &installed,
    };
    const held = pool.acquire(current, pin, &f, Fixture.build, Fixture.drop).?;
    installed.store(false, .release);
    pool.markRetired(pkg);
    try t.expect(pool.acquire(current, pin, &f, Fixture.build, Fixture.drop) == null);
    try t.expect(pool.acquire(old, pin, &f, Fixture.build, Fixture.drop) == null);
    held.release();
    try t.expectEqual(second, try f.warm(current));

    // A reinstall can be used between marking and releasing the old image.
    old.packages = &.{ base, library, pkg };
    const replacement = try f.warm(old);
    try t.expect(replacement != first);
    try t.expectEqual(1, pool.collectRetired());
    try t.expectEqual(replacement, try f.warm(old));
    try t.expectEqual(second, try f.warm(current));
    pool.markRetired(library);
    try t.expectEqual(2, pool.collectRetired());
    try f.check(3);
}

test "growing a borrowed instance reclaims idle storage and releases the actual amount" {
    var f = Fixture{};
    pool.open();
    defer pool.close();
    const before = pool.stats();
    const lease = f.acquire(spec("live")).?;
    const child = f.acquire(spec("live")).?;
    const api = Object.from(lease.object).api;
    const idle = try f.warm(spec("warm"));
    // Even dropping every idle instance would not help this request.
    try t.expect(api.external(api.context, before.budgetBytes, 0) == null);
    try t.expectEqual(idle, try f.warm(spec("warm")));
    try t.expectEqual(before.evictions, pool.stats().evictions);

    const extra = before.budgetBytes - bytes;
    const full = api.external(api.context, extra, 1).?;
    const grown = pool.stats();
    try t.expectEqual(before.evictions + 1, grown.evictions);
    try t.expectEqual(0, grown.idle);
    try t.expectEqual(2, grown.leases);
    try t.expectEqual(before.budgetBytes, grown.activeBytes);
    try t.expectEqual(extra, grown.estimatedBytes);
    try t.expect(api.alloc(api.context, 1, 1) == null);
    const unknown = api.external(api.context, 0, 2).?;
    try t.expectEqual(1, pool.stats().unknownCount);
    api.free(api.context, full);
    try t.expectEqual(bytes, pool.stats().activeBytes);
    try t.expectEqual(0, pool.stats().estimatedBytes);
    const block = api.alloc(api.context, 64, 16).?;
    const known = api.external(api.context, 21, 0).?;
    const estimate = api.external(api.context, 13, 1).?;
    var scratch = memory.Owner{};
    defer scratch.deinit();
    const temp = scratch.api();
    const temporary = temp.alloc(temp.context, 77, 8).?;
    defer temp.free(temp.context, temporary);
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const info = try pool.report(arena.allocator(), .{});
    const row = info.object.get("entries").?.array.items[0];
    for ([_]std.json.Value{ info, row }) |item| {
        try t.expectEqual(bytes + 64 + 21 + 13, item.object.get("bytes").?.integer);
        try t.expectEqual(bytes + 64, item.object.get("managedBytes").?.integer);
        try t.expectEqual(21, item.object.get("knownBytes").?.integer);
        try t.expectEqual(13, item.object.get("estimatedBytes").?.integer);
        try t.expectEqual(1, item.object.get("unknownCount").?.integer);
    }
    try t.expectEqual(77, info.object.get("scratch").?.object.get("bytes").?.integer);
    try t.expectEqual(1, row.object.get("hits").?.integer);
    try t.expectEqual(2, row.object.get("leases").?.integer);
    api.free(api.context, estimate);
    api.free(api.context, known);
    api.free(api.context, unknown);
    lease.release();
    api.free(api.context, block);
    child.release();
    try t.expectEqual(bytes, pool.stats().idleBytes);
    try t.expectEqual(0, pool.stats().unknownCount);
    try t.expectEqual(1, pool.trim());
    try f.check(2);
}

test "retained storage moves from the instance to detached until its last reader leaves" {
    var f = Fixture{};
    pool.open();
    defer pool.close();
    const lease = f.acquire(spec("retained")).?;
    const api = Object.from(lease.object).api;
    const token = api.alloc(api.context, 123, 1).?;
    const data: [*]u8 = @ptrCast(token);
    @memset(data[0..123], 0x4a);
    const first = api.retain(api.context, token).?;
    const second = api.retain(api.context, token).?;
    try t.expectEqual(0, memory.detached().bytes);
    try t.expectEqual(bytes + 123, pool.stats().bytes);
    // Drop the instance with both readers still using the underlying block.
    lease.release();
    try t.expectEqual(1, pool.trim());
    try t.expectEqual(0, pool.stats().bytes);
    first.release(first.context);
    try t.expectEqualSlices(u8, &@as([123]u8, @splat(0x4a)), data[0..123]);
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const info = try pool.report(arena.allocator(), .{});
    try t.expectEqual(0, info.object.get("bytes").?.integer);
    try t.expectEqual(123, info.object.get("detached").?.object.get("managedBytes").?.integer);
    second.release(second.context);
    try t.expectEqual(0, memory.detached().bytes);
    try f.check(1);
}

test "eight concurrent increases of one instance cannot overspend four remaining blocks" {
    const Worker = struct {
        api: *memory.Memory,
        chunk: usize,
        start: std.Io.Event = .unset,
        done: Counter = .init(0),
        success: Counter = .init(0),
        release: std.Io.Event = .unset,

        fn run(w: *@This()) void {
            w.start.waitUncancelable(t.io);
            const block = w.api.external(w.api.context, w.chunk, 0);
            if (block != null) _ = w.success.fetchAdd(1, .monotonic);
            _ = w.done.fetchAdd(1, .release);
            w.release.waitUncancelable(t.io);
            w.api.free(w.api.context, block);
        }
    };
    var f = Fixture{};
    pool.open();
    defer pool.close();
    const held = f.acquire(spec("parallel")).?;
    const budget = pool.stats().budgetBytes;
    var worker = Worker{ .api = Object.from(held.object).api, .chunk = (budget - bytes) / 4 };
    var threads: [8]std.Thread = undefined;
    var n: usize = 0;
    {
        defer {
            worker.start.set(t.io);
            worker.release.set(t.io);
            for (threads[0..n]) |thread| thread.join();
        }
        for (&threads) |*thread| {
            thread.* = try std.Thread.spawn(.{}, Worker.run, .{&worker});
            n += 1;
        }
        worker.start.set(t.io);
        for (0..2000) |_| {
            if (worker.done.load(.acquire) == n) break;
            try std.Io.sleep(t.io, .fromMilliseconds(1), .awake);
        } else return error.AllocationTimeout;
        try t.expectEqual(4, worker.success.load(.acquire));
        const current = pool.stats();
        try t.expectEqual(worker.chunk * 4, current.knownBytes);
        try t.expectEqual(bytes + worker.chunk * 4, current.bytes);
        try t.expect(current.peakBytes <= budget);
        try t.expectEqual(0, pool.trim());
    }
    try t.expectEqual(bytes, pool.stats().bytes);
    held.release();
    try t.expectEqual(1, pool.trim());
    try f.check(1);
}

fn compactable(key: []const u8) pool.Spec {
    var s = spec(key);
    s.shrink = Fixture.reduce;
    return s;
}

fn poolSample(a: std.mem.Allocator) !std.json.Value {
    const snapshot = try pool.report(a, .{});
    const rows = snapshot.object.get("entries").?.array.items;
    try t.expectEqual(1, rows.len);
    return rows[0].object.get("pool").?;
}

test "provider snapshots are optional observations and never change budget or scratch" {
    var f = Fixture{};
    pool.open();
    defer pool.close();
    const held = f.acquire(compactable("pool")).?;
    const m = Object.from(held.object).api;
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var temp: memory.Owner = .{};
    defer temp.deinit();
    const call = temp.api();
    call.reportPool(call, 10, 10, 10, 1);
    try t.expect((try poolSample(a)) == .null);
    try t.expectEqual(0, temp.stats().bytes);
    m.reportPool(m, 0, 0, 0, 0);
    const zero = (try poolSample(a)).object;
    try t.expectEqual(0, zero.get("activeBytes").?.integer);
    try t.expectEqual(1, zero.get("reports").?.integer);
    m.reportPool(m, 101, 33, 5, 0);
    m.reportPool(m, 10, 4, 5, 1);
    m.reportPool(m, std.math.maxInt(u64), 16, 1, 1);
    const sample = (try poolSample(a)).object;
    try t.expectEqual(101, sample.get("activeBytes").?.integer);
    try t.expectEqual(33, sample.get("idleBytes").?.integer);
    try t.expectEqual(5, sample.get("reclaimableBytes").?.integer);
    try t.expectEqual(0, sample.get("idleDelayMs").?.integer);
    try t.expectEqual(2, sample.get("reports").?.integer);
    held.release();
    try t.expectEqual(bytes, pool.stats().idleBytes);
    try t.expectEqual(1, pool.trim());
    try f.check(1);
}

test "a provider's timer waits for the last lease, shrinks once and can be disabled" {
    var f = Fixture{ .report_shrink = true };
    pool.open();
    defer pool.close();
    const initial = pool.stats();
    const key = compactable("native");
    const a = f.acquire(key).?;
    const b = f.acquire(key).?;
    const m = Object.from(a.object).api;
    m.reportPool(m, 41, 60, 60, 25);
    a.release();
    try std.Io.sleep(t.io, .fromMilliseconds(55), .awake);
    try t.expectEqual(initial.shrinks, pool.stats().shrinks);
    const start = std.Io.Timestamp.now(t.io, .awake);
    b.release();
    for (0..2000) |_| {
        if (pool.stats().shrinks != initial.shrinks) break;
        try std.Io.sleep(t.io, .fromMilliseconds(1), .awake);
    } else return error.IdleTimeout;
    const elapsed = std.Io.Timestamp.now(t.io, .awake).toNanoseconds() - start.toNanoseconds();
    try t.expect(elapsed >= 25 * std.time.ns_per_ms);
    try t.expectEqual(initial.shrinkBytes, pool.stats().shrinkBytes);
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const sample = (try poolSample(arena.allocator())).object;
    try t.expectEqual(2, sample.get("reports").?.integer);
    try t.expectEqual(0, sample.get("idleBytes").?.integer);
    const reused = f.acquire(key).?;
    try t.expectEqual(a.object, reused.object);
    m.reportPool(m, 12, 60, 60, 0);
    reused.release();
    try std.Io.sleep(t.io, .fromMilliseconds(55), .awake);
    try t.expectEqual(initial.shrinks + 1, pool.stats().shrinks);
    try t.expectEqual(1, pool.shrink());
    try t.expectEqual(1, pool.trim());
    try f.check(1);
}

const Shrinker = struct {
    result: pool.ShrinkReport = .{},

    fn run(self: *Shrinker) void {
        self.result = pool.shrinkReport();
    }
};

test "shrink consumes idle storage once and survives denied expansion, recalc and transfer" {
    pool.open();
    defer pool.close();
    const before = pool.stats();
    var f = Fixture{ .extra = 111 };
    const s = compactable("index");
    const held = f.acquire(s).?;
    const obj = Object.from(held.object);
    const api = obj.api;
    const id = obj.id;
    try t.expectEqual(0, pool.shrink());
    const reader = api.retain(api.context, obj.extra).?;
    try t.expect(api.external(api.context, before.budgetBytes, 0) == null);
    try t.expectEqual(before.allocationDenied + 1, pool.stats().allocationDenied);
    try t.expectEqual(before.rejected, pool.stats().rejected);
    try t.expectEqual(before.failures, pool.stats().failures);
    held.release();
    f.nested = true;
    const result = pool.shrinkReport();
    try t.expectEqual(1, result.count);
    try t.expectEqual(111, result.bytes);
    try t.expectEqual(111, memory.detached().bytes);
    reader.release(reader.context);
    try t.expectEqual(0, memory.detached().bytes);
    try t.expectEqual(bytes, pool.stats().idleBytes);
    try t.expectEqual(0, pool.shrinkReport().bytes);
    const reused = f.acquire(s).?;
    try t.expectEqual(id, Object.from(reused.object).id);
    obj.extra = api.alloc(api.context, 101, 1).?;
    reused.release();
    try t.expectEqual(101, pool.shrinkReport().bytes);
    const after = pool.stats();
    try t.expectEqual(before.creates + 1, after.creates);
    try t.expectEqual(before.shrinks + 3, after.shrinks);
    try t.expectEqual(before.shrinkBytes + 212, after.shrinkBytes);
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const info = try pool.report(arena.allocator(), .{});
    const row = info.object.get("entries").?.array.items[0].object;
    try t.expect(row.get("canShrink").?.bool);
    try t.expectEqual(3, row.get("shrinks").?.integer);
    try t.expectEqual(212, row.get("shrinkBytes").?.integer);
    try t.expectEqual(1, row.get("allocationDenied").?.integer);
    try t.expectEqual(1, pool.trim());
    try t.expectEqual(after.allocationDenied, pool.stats().allocationDenied);
    try f.check(1);
}

test "shrink waits on one entry only, preserves clients already waiting on retirement and honors cancellation" {
    pool.open();
    defer pool.close();
    var f = Fixture{ .extra = 73, .pause_shrink = true };
    var other = Fixture{ .extra = 75 };
    var b = compactable("b");
    b.packages = &.{other_pkg};
    const id = try other.warm(b);
    _ = try f.warm(compactable("a"));
    var pass: Shrinker = .{};
    var cancel = Client{ .f = &f };
    var waiting = Client{ .f = &f };
    {
        const worker = try std.Thread.spawn(.{}, Shrinker.run, .{&pass});
        var readers: [2]std.Thread = undefined;
        var started: usize = 0;
        defer {
            f.proceed.set(t.io);
            worker.join();
            for (readers[0..started]) |th| th.join();
        }
        try Client.await(&f.shrink_started);
        try t.expectEqual(1, pool.stats().shrinking);
        try t.expectEqual(bytes + 73, pool.stats().shrinkingBytes);
        try t.expectEqual(0, pool.shrink());
        // This candidate can be reused without waiting for the slow one.
        // It should not be touched after it has been borrowed again.
        try t.expectEqual(id, try other.warm(b));
        for ([_]*Client{ &cancel, &waiting }, &readers) |client, *reader| {
            reader.* = try std.Thread.spawn(.{}, Client.run, .{client});
            started += 1;
        }
        for (0..2000) |_| {
            if (pool.stats().waiting == 2) break;
            try std.Io.sleep(t.io, .fromMilliseconds(1), .awake);
        } else return error.ExpectedShrinkWaiters;
        pool.markRetired(pkg);
        try t.expectEqual(0, pool.collectRetired());
        cancel.flag.store(true, .release);
        try Client.await(&cancel.done);
        try t.expect(!cancel.acquired);
        try t.expectEqual(1, pool.stats().waiting);
        try t.expectEqual(0, f.drops.load(.acquire));
    }
    try t.expectEqual(1, pass.result.count);
    try t.expectEqual(73, pass.result.bytes);
    try t.expect(waiting.acquired);
    try t.expectEqual(0, pool.stats().waiting);
    try t.expectEqual(0, pool.stats().shrinking);
    try t.expectEqual(75, pool.stats().knownBytes);
    try f.check(1);
    try t.expectEqual(1, pool.trim());
    try other.check(1);
}

test "shrink races last close or explicit trim without losing its pin or dropping twice" {
    for ([_]bool{ false, true }) |last_close| {
        pool.open();
        var closed = false;
        defer if (!closed) pool.close();
        var f = Fixture{ .pause_shrink = true, .extra = 29 };
        _ = try f.warm(compactable("a"));
        var pass: Shrinker = .{};
        {
            const worker = try std.Thread.spawn(.{}, Shrinker.run, .{&pass});
            defer {
                f.proceed.set(t.io);
                worker.join();
            }
            try Client.await(&f.shrink_started);
            if (last_close) {
                pool.close();
                closed = true;
            } else try t.expectEqual(0, pool.trim());
            try t.expectEqual(1, f.refs.load(.acquire));
            try t.expectEqual(0, f.drops.load(.acquire));
        }
        try t.expectEqual(1, pass.result.count);
        try t.expectEqual(29, pass.result.bytes);
        try t.expectEqual(0, pool.stats().bytes);
        try f.check(1);
    }
}

test "shrink ignores new objects, preserves nonparticipants and copes with removals during its scan" {
    pool.open();
    defer pool.close();
    var survivor = Fixture{ .extra = 63 };
    var disposable = Fixture{ .extra = 41 };
    var slow = Fixture{ .extra = 53, .pause_shrink = true };
    var removed = compactable("expired");
    removed.packages = &.{other_pkg};
    _ = try disposable.warm(removed);
    _ = try survivor.warm(compactable("cache"));
    _ = try survivor.warm(spec("static"));
    _ = try slow.warm(compactable("slow"));
    var pass: Shrinker = .{};
    {
        const worker = try std.Thread.spawn(.{}, Shrinker.run, .{&pass});
        defer {
            slow.proceed.set(t.io);
            worker.join();
        }
        try Client.await(&slow.shrink_started);
        pool.markRetired(other_pkg);
        try t.expectEqual(1, pool.collectRetired());
        _ = try survivor.warm(compactable("new"));
    }
    try t.expectEqual(2, pass.result.count);
    try t.expectEqual(63 + 53, pass.result.bytes);
    try t.expectEqual(63 * 2, pool.stats().knownBytes);
    const repeat = pool.shrinkReport();
    try t.expectEqual(3, repeat.count);
    try t.expectEqual(63, repeat.bytes);
    try t.expectEqual(63, pool.stats().knownBytes);
    try t.expectEqual(4, pool.trim());
    try disposable.check(1);
    try survivor.check(3);
    try slow.check(1);
}

test "sustained critical pressure retires on last return and normal pressure restores reuse" {
    pool.open();
    defer pool.close();
    defer pool.systemCritical(false);
    var f = Fixture{};
    const first = f.acquire(spec("first")).?;
    _ = try f.warm(spec("idle"));
    pool.systemCritical(true);
    try t.expectEqual(1, pool.trim());
    const second = f.acquire(spec("first")).?;
    try t.expectEqual(first.object, second.object);
    first.release();
    try t.expectEqual(1, pool.stats().leases);
    try t.expectEqual(1, f.refs.load(.acquire));
    second.release();
    try t.expectEqual(0, pool.stats().bytes);
    const one = try f.warm(spec("new"));
    const two = try f.warm(spec("new"));
    try t.expect(one != two);
    try t.expectEqual(0, pool.stats().bytes);
    const returning = f.acquire(spec("again")).?;
    const id = Object.from(returning.object).id;
    pool.systemCritical(false);
    returning.release();
    try t.expectEqual(id, try f.warm(spec("again")));
    try t.expectEqual(1, pool.trim());
    try f.check(5);
}

test "sustained critical pressure keeps all constructor followers and any in-progress reduction alive" {
    pool.open();
    defer pool.close();
    defer pool.systemCritical(false);
    var f = Fixture{ .pause_create = true };
    var lead = Client{ .f = &f };
    var follower = Client{ .f = &f };
    {
        const creator = try std.Thread.spawn(.{}, Client.run, .{&lead});
        var reader: ?std.Thread = null;
        defer {
            f.proceed.set(t.io);
            creator.join();
            if (reader) |th| th.join();
        }
        try Client.await(&f.started);
        reader = try std.Thread.spawn(.{}, Client.run, .{&follower});
        try Client.awaitCount(1);
        pool.systemCritical(true);
        try t.expectEqual(0, pool.trim());
        try t.expectEqual(1, f.refs.load(.acquire));
    }
    try t.expect(lead.acquired and follower.acquired);
    try t.expectEqual(1, f.calls.load(.acquire));
    try f.check(1);
    pool.systemCritical(false);

    var reducing = Fixture{ .extra = 17, .pause_shrink = true };
    _ = try reducing.warm(compactable("index"));
    var pass: Shrinker = .{};
    {
        const worker = try std.Thread.spawn(.{}, Shrinker.run, .{&pass});
        defer {
            reducing.proceed.set(t.io);
            worker.join();
        }
        try Client.await(&reducing.shrink_started);
        pool.systemCritical(true);
        try t.expectEqual(1, reducing.refs.load(.acquire));
    }
    try t.expectEqual(1, pass.result.count);
    try t.expectEqual(17, pass.result.bytes);
    try t.expectEqual(0, pool.stats().bytes);
    try reducing.check(1);
}

const BackgroundTrim = struct {
    fn run(result: *usize) void {
        result.* = pool.trim();
    }

    fn awaitDrop() !void {
        for (0..2000) |_| {
            if (pool.stats().destroying != 0) return;
            try std.Io.sleep(t.io, .fromMilliseconds(1), .awake);
        }
        return error.ExpectedDestructor;
    }
};

test "handoff cohort shares one immediate failure while another reader checks cancellation" {
    try handoffProbe(true);
}

test "handoff cohort reserves late readers across concurrent trim" {
    try handoffProbe(false);
}

fn handoffProbe(fail: bool) !void {
    pool.open();
    defer pool.close();
    const before = pool.stats();
    var initial = Fixture{ .pause_create = true, .fail = true };
    var next = Fixture{ .fail = fail };
    var first = Client{ .f = &initial, .acknowledge = true };
    var delayed = Client{ .f = &next, .use_stop = true, .pause_check = true };
    var successor = Client{ .f = &next };
    var trimmed: usize = 0;
    {
        const creator = try std.Thread.spawn(.{}, Client.run, .{&first});
        defer creator.join();
        defer initial.proceed.set(t.io);
        try Client.await(&initial.started);
        const late = try std.Thread.spawn(.{}, Client.run, .{&delayed});
        defer late.join();
        defer delayed.resume_check.set(t.io);
        defer initial.proceed.set(t.io);
        try Client.await(&delayed.checking);
        const leader = try std.Thread.spawn(.{}, Client.run, .{&successor});
        defer leader.join();
        defer initial.proceed.set(t.io);
        try Client.awaitCount(2);
        first.flag.store(true, .release);
        initial.proceed.set(t.io);
        try Client.await(&successor.done);
        try Client.await(&first.done);
        trimmed = pool.trim();
        delayed.resume_check.set(t.io);
    }
    const after = pool.stats();
    const completed = pool.trim();
    try t.expectEqual(@backingInt(pool.Status.cancelled), first.status);
    try t.expectEqual(if (fail) @backingInt(pool.Status.failed) else @backingInt(pool.Status.ok), successor.status);
    try t.expectEqual(successor.status, delayed.status);
    try t.expectEqual(1, next.calls.load(.acquire));
    try t.expectEqual(0, trimmed);
    try t.expectEqual(@intFromBool(!fail), completed);
    try t.expectEqual(before.failures + @as(usize, @intFromBool(fail)), after.failures);
    try t.expectEqual(before.cancelled + 1, after.cancelled);
    try t.expectEqual(0, after.leases);
    try t.expectEqual(0, after.waiting);
    try initial.check(0);
    try next.check(@intFromBool(!fail));
    try t.expectEqual(before.bytes, pool.stats().bytes);
}

test "trim keeps unrelated not-yet-destroyed shared instance available" {
    pool.open();
    defer pool.close();
    var early = Fixture{};
    var last = Fixture{ .pause_destroy = true };
    _ = try early.warm(spec("early"));
    _ = try last.warm(spec("last"));
    var trimmed: usize = 0;
    var borrowed = false;
    var status: u32 = undefined;
    var other_status: u32 = undefined;
    var during: pool.Stats = undefined;
    {
        const worker = try std.Thread.spawn(.{}, BackgroundTrim.run, .{&trimmed});
        defer worker.join();
        defer last.proceed.set(t.io);
        try BackgroundTrim.awaitDrop();
        during = pool.stats();
        var last_key = spec("last");
        last_key.status = &status;
        if (last.acquire(last_key)) |lease| {
            lease.release();
            return error.CannotReuseClosingHandle;
        }
        var early_key = spec("early");
        early_key.status = &other_status;
        if (early.acquire(early_key)) |lease| {
            borrowed = true;
            lease.release();
        }
    }
    const next = pool.trim();
    try t.expectEqual(@backingInt(pool.Status.unavailable), status);
    try t.expectEqual(@backingInt(pool.Status.ok), other_status);
    try t.expect(borrowed);
    try t.expectEqual(1, during.destroying);
    try t.expectEqual(1, trimmed);
    try t.expectEqual(1, next);
    try t.expectEqual(1, early.calls.load(.acquire));
    try early.check(1);
    try last.check(1);
}

test "handoff keeps one queue for new arrivals and excludes a retired provider" {
    pool.open();
    defer pool.close();
    for ([_]bool{ false, true }) |retire| {
        const before = pool.stats();
        // An oversize probe in the cancelled build must not poison its
        // successor. Pause the old follower outside the pool lock.
        var initial = Fixture{ .pause_create = true, .fail = true, .probe_budget = true };
        var first = Client{ .f = &initial, .acknowledge = true };
        var old = Fixture{};
        var delayed = Client{ .f = &old, .use_stop = true, .pause_check = true };
        var fresh = Fixture{ .fail = !retire };
        var newcomer = Client{ .f = &fresh };
        {
            const creator = try std.Thread.spawn(.{}, Client.run, .{&first});
            defer creator.join();
            defer initial.proceed.set(t.io);
            try Client.await(&initial.started);
            const late = try std.Thread.spawn(.{}, Client.run, .{&delayed});
            defer late.join();
            defer delayed.resume_check.set(t.io);
            defer initial.proceed.set(t.io);
            try Client.await(&delayed.checking);
            first.flag.store(true, .release);
            initial.proceed.set(t.io);
            try Client.await(&first.done);
            try initial.check(0);
            const gap = pool.stats();
            try t.expectEqual(1, gap.waiting);
            try t.expectEqual(1, gap.creating);
            try t.expectEqual(before.bytes, gap.bytes);
            try t.expectEqual(before.allocationDenied + 1, gap.allocationDenied);
            if (retire) {
                pool.markRetired(pkg);
                try t.expectEqual(0, pool.collectRetired());
            } else {
                var rejected = spec("a");
                rejected.hint_bytes = gap.budgetBytes + 1;
                var status: u32 = undefined;
                rejected.status = &status;
                try t.expect(fresh.acquire(rejected) == null);
                try t.expectEqual(@backingInt(pool.Status.budget), status);
                try t.expectEqual(1, pool.stats().waiting);
            }
            Client.run(&newcomer);
        }
        try t.expectEqual(@backingInt(pool.Status.cancelled), first.status);
        try t.expectEqual(if (retire) @backingInt(pool.Status.ok) else @backingInt(pool.Status.failed), newcomer.status);
        try t.expectEqual(if (retire) @backingInt(pool.Status.unavailable) else @backingInt(pool.Status.failed), delayed.status);
        try t.expectEqual(1, fresh.calls.load(.acquire));
        try t.expectEqual(0, old.calls.load(.acquire));
        try t.expectEqual(@intFromBool(retire), pool.trim());
        try t.expectEqual(before.allocationDenied + 1, pool.stats().allocationDenied);
        try t.expectEqual(before.bytes, pool.stats().bytes);
        try t.expectEqual(0, pool.stats().waiting);
        try t.expectEqual(0, pool.stats().creating);
        try old.check(0);
        try fresh.check(@intFromBool(retire));
    }
}

test "a staged trim allows borrowing, retirement and another pass without dangling candidates" {
    pool.open();
    defer pool.close();
    var hot = Fixture{};
    var cool = Fixture{};
    var old = Fixture{};
    var slow = Fixture{ .pause_destroy = true, .nested = true };
    const hot_id = try hot.warm(compactable("hot"));
    _ = try cool.warm(compactable("cool"));
    var retired = compactable("old");
    retired.packages = &.{other_pkg};
    _ = try old.warm(retired);
    _ = try slow.warm(spec("slow"));
    var trimmed: usize = 0;
    {
        const worker = try std.Thread.spawn(.{}, BackgroundTrim.run, .{&trimmed});
        defer worker.join();
        defer slow.proceed.set(t.io);
        try BackgroundTrim.awaitDrop();
        try t.expectEqual(0, pool.shrink());
        pool.markRetired(other_pkg);
        try t.expectEqual(1, pool.collectRetired());
        const lease = hot.acquire(compactable("hot")).?;
        defer lease.release();
        try t.expectEqual(hot_id, Object.from(lease.object).id);
        try t.expectEqual(1, pool.trim());
        try t.expectEqual(0, pool.trim());
        try old.check(1);
        try cool.check(1);
    }
    try t.expectEqual(1, trimmed);
    try t.expectEqual(1, pool.trim());
    try hot.check(1);
    try slow.check(1);
}
