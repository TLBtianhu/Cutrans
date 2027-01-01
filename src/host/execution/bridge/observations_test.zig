const std = @import("std");
const bridge = @import("../bridge.zig");
const CT = @import("abi.zig").CT;
const frame = @import("frame.zig");
const CString = @import("context.zig").CString;
const CTV = frame.CTV;
const Context = bridge.Context;
const Pool = bridge.Pool;
const invoke = bridge.invoke;
const V = std.json.Value;
const S = []const u8;
const testing = std.testing;
const empty: V = .{ .object = .empty };
const Allocator = std.mem.Allocator;
const Directory = @import("../../editing/row_index.zig").Directory;
const Entry = @import("context.zig").Entry;
const Frame = frame.Frame;
const Observation = bridge.Observation;

const Inspector = struct {
    a: Allocator,
    entries: std.ArrayList(struct { path: S, op: Observation }) = .empty,

    fn noRead(_: *anyopaque, _: i64, _: V) anyerror!V {
        return error.UnexpectedRead;
    }
    fn observe(user: *anyopaque, path: S, op: Observation) anyerror!void {
        const self: *Inspector = @ptrCast(@alignCast(user));
        try self.entries.append(self.a, .{ .path = try self.a.dupe(u8, path), .op = op });
    }
    fn has(self: *const Inspector, path: S, op: Observation) bool {
        for (self.entries.items) |item| if (item.op == op and std.mem.eql(u8, item.path, path)) return true;
        return false;
    }
    fn context(self: *Inspector) Context {
        self.entries.clearRetainingCapacity();
        return .{ .user = self, .read = noRead, .trace = observe };
    }
};

test "tracing follows sources, draft passthrough and original rows without observing the whole array" {
    const Plugin = struct {
        fn action(ct: *CT, _: CString, values: CTV, _: CTV) callconv(.c) CTV {
            const out = ct.clone(ct, values);
            const rows = ct.clone(ct, ct.get(out, "rows"));
            const first = ct.byKey(rows, "a");
            const last = ct.clone(ct, ct.byKey(rows, "b"));
            if (ct.byKey(rows, "absent") != null) return ct.fail(ct, "unexpected match");
            ct.put(ct, last, "value", ct.get(first, "value"));
            ct.setByKey(ct, rows, "b", last);
            ct.put(ct, out, "rows", rows);
            return out;
        }
        fn interact(ct: *CT, values: CTV, _: CTV, _: CTV, _: CTV) callconv(.c) CTV {
            const out = ct.object(ct);
            ct.put(ct, out, "values", ct.clone(ct, values));
            ct.put(ct, out, "gesture", ct.get(values, "matrix"));
            return out;
        }
        fn forwardAll(ct: *CT, values: CTV) callconv(.c) CTV {
            return ct.clone(ct, values);
        }
        fn keep(ct: *CT, values: CTV) callconv(.c) CTV {
            ct.put(ct, ct.state, "memo", ct.clone(ct, ct.get(values, "matrix")));
            return ct.object(ct);
        }
        fn validate(ct: *CT, values: CTV) callconv(.c) CTV {
            const rows = ct.get(values, "rows");
            _ = ct.at(rows, 9);
            _ = ct.count(rows);
            const row = ct.at(rows, 1);
            _ = ct.key(row, 0);
            _ = ct.get(row, "missing");
            _ = ct.number(ct.get(row, "value"));
            _ = ct.kind(ct.get(values, "matrix"));
            return null;
        }
    };
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const values = try std.json.parseFromSliceLeaky(V, a,
        \\{"rows":[{"$id":"a","value":1},{"$id":"b","value":3}],"matrix":{"x":2},"note":"unchanged"}
    , .{});
    var inspector: Inspector = .{ .a = a };
    const updated = try invoke(a, inspector.context(), @ptrCast(&Plugin.action), "ct_action", values, empty, "duplicate", empty);
    try testing.expectEqual(1, updated.object.get("rows").?.array.items[1].object.get("value").?.integer);
    try testing.expect(inspector.has("/rows/@absent", .presence));
    try testing.expect(inspector.has("/rows/@a/value", .field));
    try testing.expect(inspector.has("/rows/@b", .presence));
    try testing.expect(!inspector.has("/rows/@b/value", .field));
    for (inspector.entries.items) |item| {
        try testing.expect(item.op != .count and item.op != .position);
        if (item.op == .field) try testing.expectEqualStrings("/rows/@a/value", item.path);
    }
    var editor = inspector.context();
    editor.editor = "test/panel";
    _ = try invoke(a, editor, @ptrCast(&Plugin.interact), "ct_interact", values, empty, null, empty);
    try testing.expect(!inspector.has("", .field));
    try testing.expect(inspector.has("/matrix", .field));
    _ = try invoke(a, inspector.context(), @ptrCast(&Plugin.forwardAll), "ct_render", values, empty, null, empty);
    try testing.expect(inspector.has("", .field));
    var pool: Pool = .{};
    defer pool.deinit();
    var render = inspector.context();
    render.pool = &pool;
    render.state_key = "1";
    _ = try invoke(a, render, @ptrCast(&Plugin.keep), "ct_render", values, empty, null, empty);
    try testing.expect(inspector.has("/matrix", .field));
    try testing.expect(!inspector.has("", .field));
    _ = try invoke(a, inspector.context(), @ptrCast(&Plugin.validate), "ct_validate", values, empty, null, empty);
    try testing.expect(inspector.has("/rows/9", .position));
    try testing.expect(inspector.has("/rows/1", .position));
    try testing.expect(inspector.has("/rows", .count));
    try testing.expect(inspector.has("/rows/1", .names));
    try testing.expect(inspector.has("/rows/1/missing", .presence));
    try testing.expect(inspector.has("/rows/1/value", .field));
    try testing.expect(inspector.has("/matrix", .tag));
    try testing.expect(!inspector.has("/matrix", .field));
}

test "moving a keyed row keeps its other fields independent but re-keying transfers its contents" {
    const Plugin = struct {
        fn action(ct: *CT, name: CString, values: CTV, _: CTV) callconv(.c) CTV {
            const rows = ct.get(values, "rows");
            const list = ct.clone(ct, rows);
            const a = ct.byKey(rows, "a");
            if (std.mem.eql(u8, std.mem.span(name.?), "move")) {
                const b = ct.byKey(rows, "b");
                ct.set(ct, list, 0, b);
                ct.set(ct, list, 1, a);
            } else {
                const v = ct.clone(ct, a);
                ct.put(ct, v, "$id", ct.str(ct, "z"));
                ct.set(ct, list, 0, v);
            }
            const out = ct.clone(ct, values);
            ct.put(ct, out, "rows", list);
            return out;
        }
    };
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const values = try std.json.parseFromSliceLeaky(V, a,
        \\{"rows":[{"$id":"a","x":2},{"$id":"b","x":1},{"$id":"c"},{"$id":"d"},{"$id":"e"},{"$id":"f"},{"$id":"g"},{"$id":"h"},{"$id":"i"}]}
    , .{});
    var inspector: Inspector = .{ .a = a };
    const moved = try invoke(a, inspector.context(), @ptrCast(&Plugin.action), "ct_action", values, empty, "move", empty);
    try testing.expectEqualStrings("b", moved.object.get("rows").?.array.items[0].object.get("$id").?.string);
    try testing.expect(inspector.has("/rows/0", .position));
    try testing.expect(inspector.has("/rows/1", .position));
    try testing.expect(!inspector.has("/rows/@a", .field));
    try testing.expect(!inspector.has("/rows/@b", .field));
    _ = try invoke(a, inspector.context(), @ptrCast(&Plugin.action), "ct_action", values, empty, "copy", empty);
    try testing.expect(inspector.has("/rows/@a", .field));
    try testing.expect(!inspector.has("/rows/@b", .field));
}

test "a selected subtree forwarded as a request is an input even without reading its leaves" {
    const Plugin = struct {
        fn render(ct: *CT, values: CTV) callconv(.c) CTV {
            const query = ct.clone(ct, ct.get(values, "frame"));
            return ct.read(ct, 1, query);
        }
        fn echo(_: *anyopaque, _: i64, request: V) anyerror!V {
            return request;
        }
    };
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const values = try std.json.parseFromSliceLeaky(V, a,
        \\{"frame":{"t":5,"width":1280},"library":"not read"}
    , .{});
    var inspector: Inspector = .{ .a = a };
    var ctx = inspector.context();
    ctx.read = Plugin.echo;
    _ = try invoke(a, ctx, @ptrCast(&Plugin.render), "ct_render", values, empty, null, empty);
    try testing.expect(inspector.has("/frame", .field));
    try testing.expect(!inspector.has("", .field));
    try testing.expect(!inspector.has("/library", .field));
}

test "borrowed scalar reads and row counts allocate independently of unread table size" {
    const j = struct {
        fn run(a: Allocator, n: usize) !usize {
            var values = try std.json.parseFromSliceLeaky(V, a,
                \\{"level":31,"tracks":[]}
            , .{});
            const row = try std.json.parseFromSliceLeaky(V, a,
                \\{"$id":"r0","name":"Track 000000"}
            , .{});
            const list = &values.object.getPtr("tracks").?.array;
            try list.ensureTotalCapacity(n);
            for (0..n) |_| list.appendAssumeCapacity(row);
            var usage = testing.FailingAllocator.init(std.heap.page_allocator, .{});
            var temp = std.heap.ArenaAllocator.init(usage.allocator());
            defer temp.deinit();
            var pool: Pool = .{};
            defer pool.deinit();
            var inspector = Inspector{ .a = a };
            var f = Frame{ .temp = temp.allocator(), .out = a, .ctx = inspector.context(), .entry = .ct_render, .pool = &pool };
            defer f.deinit();
            const root = try f.borrow(values);
            try f.attach(root, "");
            var binding = @import("abi.zig").Binding.init(&f, f.temp);
            const ct = CT{ .user = &binding, .memory = f.scratch.api(), .request = null, .state = null };
            const level = ct.get(root, "level");
            try testing.expectEqual(31, ct.number(level));
            try testing.expect(ct.get(root, "level") == level);
            try testing.expect(inspector.has("/level", .field));
            try testing.expect(!inspector.has("/tracks", .presence));
            const tracks = ct.get(root, "tracks");
            try testing.expectEqual(n, ct.count(tracks));
            try testing.expect(inspector.has("/tracks", .count));
            try testing.expect(!inspector.has("/tracks", .field));
            return usage.allocated_bytes;
        }
    };
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const small = try j.run(a, 100);
    const large = try j.run(a, 100_000);
    if (std.c.getenv("CUTRANS_BRIDGE_BENCH") != null) std.debug.print("frame_temp_bytes: 100={d}, 100000={d} ", .{ small, large });
    try testing.expectEqual(small, large);
}

test "snapshot index covers hits and misses in render and edit calls without copying the array" {
    const j = @import("../../values.zig");
    const Probe = struct {
        fn now() u64 {
            var t: std.c.timespec = undefined;
            if (std.c.clock_gettime(.MONOTONIC, &t) != 0) return 0;
            return @as(u64, @intCast(t.sec)) * 1_000_000_000 + @as(u64, @intCast(t.nsec));
        }

        fn read(rows: V, dir: ?*const Directory, entry: Entry) !usize {
            var usage = testing.FailingAllocator.init(std.heap.page_allocator, .{});
            var arena = std.heap.ArenaAllocator.init(usage.allocator());
            defer arena.deinit();
            const a = arena.allocator();
            var pool: Pool = .{};
            defer pool.deinit();
            var inspector = Inspector{ .a = a };
            var f = Frame{ .temp = a, .out = a, .ctx = inspector.context(), .entry = entry, .pool = &pool };
            defer f.deinit();
            f.ctx.rows = dir;
            const input = try f.borrow(rows);
            try f.attach(input, "/tracks");
            var binding = @import("abi.zig").Binding.init(&f, f.temp);
            const ct = CT{ .user = &binding, .memory = f.scratch.api(), .request = null, .state = null };
            try testing.expect(ct.byKey(input, "missing") == null);
            const selected = ct.byKey(input, "r99");
            try testing.expectEqual(99, ct.number(ct.get(selected, "gain")));
            try testing.expect(inspector.has("/tracks/@missing", .presence));
            try testing.expect(inspector.has("/tracks/@r99/gain", .field));
            try testing.expect(!inspector.has("/tracks/99", .position));
            try testing.expect(ct.at(input, 99) == selected);
            try testing.expect(inspector.has("/tracks/99", .position));
            try testing.expectEqual(dir == null, input.origin.?.by_id != null);
            try testing.expectEqual(1, input.borrowed.?.handles.count());
            return usage.allocated_bytes;
        }
    };
    const bench = std.c.getenv("CUTRANS_BRIDGE_BENCH") != null;
    var arena = std.heap.ArenaAllocator.init(if (bench) std.heap.page_allocator else testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var small: ?usize = null;
    for ([_]usize{ 100, if (bench) 100_000 else 512 }) |n| {
        var rows = try std.json.Array.initCapacity(a, n);
        for (0..n) |i| rows.appendAssumeCapacity(try j.obj(a, .{
            .@"$id" = j.string(try a.print("r{d}", .{i})),
            .gain = j.int(@intCast(i)),
        }));
        const input = V{ .array = rows };
        var directory: Directory = .{};
        try directory.capture(a, input);
        for ([_]Entry{ .ct_render, .ct_validate, .ct_locate, .ct_draw, .ct_interact, .ct_action }) |entry| {
            const used = try Probe.read(input, &directory, entry);
            if (small) |bytes| try testing.expectEqual(bytes, used) else small = used;
        }
        if (bench) for (0..17) |round| {
            for (0..2) |offset| {
                const shared = (round + offset) % 2 == 1;
                const start = Probe.now();
                const bytes = try Probe.read(input, if (shared) &directory else null, .ct_render);
                const ns = Probe.now() - start;
                std.debug.print("rows={d} round={d} shared={} bytes={d} ns={d}\n", .{ n, round, shared, bytes, ns });
            }
        };
    }
}

test "writable and staged row lists cannot inherit stale positions from their original" {
    const j = @import("../../values.zig");
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var rows = try std.json.Array.initCapacity(a, 16);
    for (0..16) |i| rows.appendAssumeCapacity(try j.obj(a, .{ .@"$id" = j.string(try a.print("r{d}", .{i})) }));
    const input = V{ .array = rows };
    var directory: Directory = .{};
    try directory.capture(a, input);
    try testing.expect(directory.bind(rows.items[0..15]) == null);
    var inspector = Inspector{ .a = a };
    var pool: Pool = .{};
    defer pool.deinit();
    var f = Frame{ .temp = a, .out = a, .ctx = inspector.context(), .entry = .ct_action, .pool = &pool };
    defer f.deinit();
    f.ctx.rows = &directory;
    const root = try f.borrow(input);
    try f.attach(root, "/tracks");
    var binding = @import("abi.zig").Binding.init(&f, f.temp);
    var ct = CT{ .user = &binding, .memory = f.scratch.api(), .request = null, .state = null };
    const draft = ct.clone(&ct, root);
    const first = ct.byKey(root, "r0");
    const last = ct.byKey(root, "r15");
    ct.set(&ct, draft, 0, last);
    ct.set(&ct, draft, 15, first);
    try testing.expect(ct.byKey(draft, "r0") == first and ct.byKey(draft, "r15") == last);
    try testing.expect(ct.at(draft, 0) == last and ct.at(root, 0) == first);
    try testing.expect(root.origin.?.by_id == null);
    const moved = try f.snapshot(draft.?);
    try testing.expect(directory.bind(moved.array.items) == null);
    const staged = try f.borrow(moved);
    try f.attach(staged, "/tracks");
    try testing.expect(ct.byKey(staged, "r0") == ct.at(staged, 15));
    try testing.expect(ct.byKey(staged, "r15") == ct.at(staged, 0));
    try testing.expect(staged.origin.?.by_id != null);
    try testing.expect(f.failure == null);
}

test "borrowed keyed, positional and alias accesses keep handles, traces and clone isolation" {
    const Plugin = struct {
        fn observe(ct: *CT, input: CTV) callconv(.c) CTV {
            const rows = ct.get(input, "rows");
            const row = ct.byKey(rows, "k");
            if (row == null or row != ct.at(rows, 9)) return ct.fail(ct, "unstable handle");
            if (ct.byKey(rows, "missing") != null or ct.at(rows, 11) != null) return ct.fail(ct, "bad miss");
            const same = ct.get(input, "alias");
            if (same == row or ct.number(ct.get(same, "n")) != 4) return ct.fail(ct, "aliased");
            if (!std.mem.eql(u8, std.mem.span(ct.key(row, 0).?), "$id")) return ct.fail(ct, "sort");
            const old = ct.get(row, "n");
            const draft = ct.clone(ct, row);
            ct.put(ct, draft, "n", ct.num(ct, 7));
            if (ct.get(row, "n") != old or ct.number(old) != 4) return ct.fail(ct, "overwritten");
            const copy = ct.clone(ct, rows);
            if (ct.at(copy, 9) != row) return ct.fail(ct, "detached old handle");
            ct.setByKey(ct, copy, "k", draft);
            if (ct.byKey(rows, "k") != row) return ct.fail(ct, "detached original");
            return ct.get(ct.byKey(copy, "k"), "n");
        }
    };
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var values = try std.json.parseFromSliceLeaky(V, a,
        \\{"rows":[{"$id":"a"},{"$id":"b"},{"$id":"c"},{"$id":"d"},{"$id":"e"},{"$id":"f"},{"$id":"g"},{"$id":"h"},{"$id":"i"},{"n":4,"$id":"k"}]}
    , .{});
    try values.object.put(a, "alias", values.object.get("rows").?.array.items[9]);
    var inspector: Inspector = .{ .a = a };
    const output = try invoke(a, inspector.context(), @ptrCast(&Plugin.observe), "ct_render", values, empty, null, .null);
    try testing.expectEqual(7, output.float);
    try testing.expect(inspector.has("/rows/@k", .presence));
    try testing.expect(inspector.has("/rows/@k/n", .field));
    try testing.expect(inspector.has("/alias/n", .field));
    try testing.expect(inspector.has("/rows/@missing", .presence));
    try testing.expect(inspector.has("/rows/9", .position));
    try testing.expect(inspector.has("/rows/11", .position));
    try testing.expect(!inspector.has("/rows", .field));
    try testing.expect(!inspector.has("/rows/0", .position));
}
