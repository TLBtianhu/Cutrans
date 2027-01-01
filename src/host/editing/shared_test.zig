//! Store/edit boundary tests. CUTRANS_SHARED_BENCH=1 exercises the same
//! algorithm with 100,000 keyed rows and reports live allocation sizes.
const std = @import("std");
const testing = std.testing;
const j = @import("../values.zig");
const Store = @import("../environment/store.zig").Store;
const merge = @import("merge.zig");
const schema = @import("schema.zig");
const Directory = @import("row_index.zig").Directory;
const same = @import("../validator/schema.zig").sameStorage;
const V = j.V;
const A = j.A;

fn json(a: A, source: j.S) !V {
    return std.json.parseFromSliceLeaky(V, a, source, .{});
}

fn values(doc: V) V {
    return doc.object.get("comps").?.object.get("1").?.object.get("values").?;
}

fn replace(a: A, store: *Store, payload: V) !void {
    var draft = try j.copy(a, store.current());
    try draft.object.put(a, "next", j.int(2));
    const comp = try j.obj(a, .{ .id = j.int(1), .plugin = j.string("test"), .title = j.string("A"), .values = payload });
    try draft.object.put(a, "comps", try j.obj(a, .{ .@"1" = comp }));
    try store.commit(draft);
}

fn rows(a: A, count: usize) !V {
    var result = try std.json.Array.initCapacity(a, count);
    for (0..count) |i| result.appendAssumeCapacity(try j.obj(a, .{
        .@"$id" = j.string(try a.print("r{d}", .{i})),
        .name = j.string(try a.print("Track {d:0>6}", .{i})),
    }));
    return .{ .array = result };
}

fn clock() u64 {
    var t: std.c.timespec = undefined;
    if (std.c.clock_gettime(.MONOTONIC, &t) != 0) return 0;
    return @as(u64, @intCast(t.sec)) * 1_000_000_000 + @as(u64, @intCast(t.nsec));
}

test "shared branch stays pinned through 68 scalar edits, eviction, undo, redo and teardown" {
    const bench = std.c.getenv("CUTRANS_SHARED_BENCH") != null;
    const count: usize = if (bench) 100_000 else 32;
    const allocator = if (bench) std.heap.page_allocator else testing.allocator;
    var usage = testing.FailingAllocator.init(allocator, .{});
    var setup = std.heap.ArenaAllocator.init(allocator);
    defer setup.deinit();
    const spec = try json(setup.allocator(),
        \\{"type":"object","fields":{"level":{"type":"integer","min":0,"max":255},
        \\"tracks":{"type":"array","identity":true,"items":{"type":"object","fields":{"name":{"type":"string"}}}}}}
    );
    try schema.check(spec);
    {
        var store = try Store.blank(usage.allocator());
        var active = true;
        defer if (active) store.deinit();
        {
            var seed = std.heap.ArenaAllocator.init(allocator);
            defer seed.deinit();
            const a = seed.allocator();
            const input = try j.obj(a, .{ .level = j.int(0), .tracks = try rows(a, count) });
            try replace(a, &store, try schema.normalize(a, spec, input));
        }
        const first = store.head.retain();
        defer first.release();
        const shared = try j.field(values(first.value), "tracks");
        const before = usage.allocated_bytes - usage.freed_bytes;
        const start = clock();
        for (1..69) |i| {
            var transaction = std.heap.ArenaAllocator.init(allocator);
            defer transaction.deinit();
            const a = transaction.allocator();
            const original = values(store.current());
            var edits = std.json.Array.init(a);
            try edits.append(try j.obj(a, .{ .op = j.string("replace"), .path = j.string("/level"), .value = j.int(@intCast(i)) }));
            var confirmed: merge.Confirmed = .empty;
            const proposed = try merge.patchConfirmed(a, original, .{ .array = edits }, &confirmed);
            const validated = try schema.normalizeEditAt(a, spec, proposed, original, null);
            try merge.requireRebind(a, spec, original, validated, &confirmed);
            const merged = try merge.merge(a, spec, original, validated, original);
            try testing.expect(merge.equal(merged, try schema.normalizeEditAt(a, spec, merged, original, null)));
            try replace(a, &store, merged);
            try testing.expect(same(shared, try j.field(values(store.current()), "tracks")));
            try testing.expectEqual(5, Directory.find(store.head.rowIndex("1").?, shared.array.items, "r5").?);
        }
        const ns = clock() - start;
        const after = usage.allocated_bytes - usage.freed_bytes;
        if (bench) std.debug.print("rows={d} changes=68 elapsed_ns={d} store_live_bytes: before={d} after={d} delta={d}\n", .{ count, ns, before, after, after - before });
        try testing.expect(after - before < 2 * 1024 * 1024);
        try testing.expectError(error.StaleRevision, store.base(1));
        try store.undo();
        try testing.expectEqual(67, (try j.field(values(store.current()), "level")).integer);
        try store.redo();
        try testing.expectEqual(68, (try j.field(values(store.current()), "level")).integer);
        try testing.expect(same(shared, try j.field(values(store.current()), "tracks")));
        store.deinit();
        active = false;
        try testing.expectEqual(0, (try j.field(values(first.value), "level")).integer);
        try testing.expectEqual(5, Directory.find(first.rowIndex("1").?, shared.array.items, "r5").?);
    }
    try testing.expectEqual(usage.allocated_bytes, usage.freed_bytes);
}

fn proposal(a: A, spec: V, base: V, patches: j.S) !V {
    return schema.normalizeEditAt(a, spec, try merge.patch(a, base, try json(a, patches)), base, null);
}

test "shared branches reject invalid edits, changed lengths, duplicate keys and dangling selected rows" {
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const spec = try json(a,
        \\{"type":"object","fields":{"selected":{"type":"local","target":"/tracks"},
        \\"tracks":{"type":"array","identity":true,"minItems":2,"items":{"type":"object","fields":{
        \\"gain":{"type":"integer","min":0},"groups":{"type":"array","identity":true,"items":{"type":"object",
        \\"fields":{"x":{"type":"integer","max":5},"y":{"type":"integer"}}}}}}}}}
    );
    try schema.check(spec);
    const source =
        \\{"selected":"b","tracks":[{"$id":"a","groups":[{"$id":"x"}]},{"$id":"b","groups":[{"$id":"x"}]}]}
    ;
    const base = try schema.normalize(a, spec, try json(a, source));
    var short = try j.copy(a, base);
    short.object.getPtr("tracks").?.array.items.len = 1;
    try testing.expectError(error.ArrayLengthOutOfBounds, schema.normalizeEditAt(a, spec, short, base, null));
    try testing.expectError(error.ImmutableRowKey, proposal(a, spec, base,
        \\[{"op":"replace","path":"/tracks/@a/gain","value":4},{"op":"replace","path":"/tracks/@b/$id","value":"z"}]
    ));
    try testing.expectError(error.DuplicateRowKey, proposal(a, spec, base,
        \\[{"op":"add","path":"/tracks/-","value":{"$id":"b"}}]
    ));
    try testing.expectError(error.DanglingLocal, proposal(a, spec, base,
        \\[{"op":"remove","path":"/tracks/@b"},{"op":"add","path":"/tracks/-","value":{"$id":"c"}}]
    ));
    try testing.expectError(error.AboveMaximum, proposal(a, spec, base,
        \\[{"op":"replace","path":"/tracks/@a/groups/@x/x","value":6}]
    ));
    const one = try proposal(a, spec, base,
        \\[{"op":"replace","path":"/tracks/@a/groups/@x/x","value":2},{"op":"replace","path":"/tracks/@b/gain","value":3}]
    );
    const two = try proposal(a, spec, base,
        \\[{"op":"replace","path":"/tracks/@a/groups/@x/y","value":9}]
    );
    const merged = try merge.merge(a, spec, base, one, two);
    try testing.expectEqual(2, (try merge.at(a, merged, "/tracks/@a/groups/@x/x")).integer);
    try testing.expectEqual(9, (try merge.at(a, merged, "/tracks/@a/groups/@x/y")).integer);
    try testing.expectEqual(3, (try merge.at(a, merged, "/tracks/@b/gain")).integer);
    const other = try proposal(a, spec, base,
        \\[{"op":"replace","path":"/tracks/@a/groups/@x/x","value":3}]
    );
    try testing.expectError(error.Conflict, merge.merge(a, spec, base, one, other));
    try testing.expect(merge.equal(base, try schema.normalize(a, spec, try json(a, source))));
}

fn failCapture(a: A, input: V) !void {
    var store = try Store.blank(a);
    defer store.deinit();
    var arena = std.heap.ArenaAllocator.init(a);
    defer arena.deinit();
    const temp = arena.allocator();
    try replace(temp, &store, input);
    var updated = try j.copy(temp, values(store.current()));
    try updated.object.put(temp, "second", try j.field(input, "tracks"));
    try replace(temp, &store, updated);
}

test "shared and fresh branches release on every failed allocation" {
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const input = try j.obj(a, .{ .tracks = try rows(a, 20) });
    try testing.checkAllAllocationFailures(testing.allocator, failCapture, .{input});
}

test "shared array detaches across growth, removal and subsequent writes in one batch" {
    var setup = std.heap.ArenaAllocator.init(testing.allocator);
    defer setup.deinit();
    const a = setup.allocator();
    const base = try json(a,
        \\{"left":[{"$id":"a","name":"first"},{"$id":"b","name":"second"}]}
    );
    // Even a borrowed alias does not allow writes through another field.
    var aliased = try j.copy(a, base);
    try aliased.object.put(a, "right", try j.field(base, "left"));
    var edits = std.json.Array.init(a);
    try edits.append(try json(a,
        \\{"op":"replace","path":"/left/@a/name","value":"changed"}
    ));
    try edits.append(try json(a,
        \\{"op":"remove","path":"/left/@a"}
    ));
    const append = try json(a,
        \\{"op":"add","path":"/left/-","value":3}
    );
    for (0..1024) |_| try edits.append(append);
    try edits.append(try json(a,
        \\{"op":"replace","path":"/left/@b/name","value":"after"}
    ));
    const result = try merge.patch(a, aliased, .{ .array = edits });
    try testing.expectEqualStrings("after", (try merge.at(a, result, "/left/@b/name")).string);
    try testing.expectEqual(1025, (try j.field(result, "left")).array.items.len);
    try testing.expect(same(try j.field(result, "right"), try j.field(base, "left")));
    try testing.expectEqualStrings("first", (try merge.at(a, result, "/right/@a/name")).string);
    try testing.expectEqualStrings("second", (try merge.at(a, result, "/right/@b/name")).string);
}
