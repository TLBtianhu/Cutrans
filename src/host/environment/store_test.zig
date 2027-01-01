//! Exercise publication, retries, snapshot ownership and interrupted saves.
const std = @import("std");
const j = @import("../values.zig");
const A = j.A;
const V = j.V;
const get = j.valueOrNull;
const storage = @import("store.zig");
const Store = storage.Store;
const Snapshot = storage.Snapshot;
const limit = storage.limit;
const Id = @import("../documents.zig").Id;
const archive = @import("files.zig");
const folder = archive.folder;
const table_name = archive.table_name;
const next_name = archive.next_name;
const staging = archive.staging;
const reservedNext = archive.reservedNext;
const Links = @import("../editing/link_index.zig");
const assets = @import("assets.zig");
const testing = std.testing;
const test_io = testing.io;

const Fixture = struct {
    path: []const u8,

    fn init() !Fixture {
        const scratch = std.mem.span(std.c.getenv("CUTRANS_SCRATCH_DIR") orelse return error.SkipZigTest);
        var id: u64 = undefined;
        test_io.random(std.mem.asBytes(&id));
        const path = try std.fmt.allocPrint(testing.allocator, "{s}/store-{x}", .{ scratch, id });
        errdefer testing.allocator.free(path);
        try std.Io.Dir.cwd().createDir(test_io, path, .default_dir);
        return .{ .path = path };
    }

    fn deinit(self: Fixture) void {
        std.Io.Dir.cwd().deleteTree(test_io, self.path) catch unreachable;
        testing.allocator.free(self.path);
    }

    /// The first call makes the environment, later calls find it again.
    fn open(self: Fixture) !Store {
        return self.openWith(testing.allocator);
    }

    fn openWith(self: Fixture, a: A) !Store {
        return self.existing(a) catch |err| if (err == error.FileNotFound) Store.create(test_io, a, self.path) else err;
    }

    fn existing(self: Fixture, a: A) !Store {
        var arena = std.heap.ArenaAllocator.init(testing.allocator);
        defer arena.deinit();
        var detail: ?[]const u8 = null;
        return Store.open(test_io, a, self.path, .{ .a = arena.allocator(), .detail = &detail });
    }

    fn dir(self: Fixture) !std.Io.Dir {
        return std.Io.Dir.cwd().openDir(test_io, self.path, .{ .iterate = true });
    }

    /// Every file with its content, to compare whole folders.
    fn files(self: Fixture, a: A) !std.StringArrayHashMapUnmanaged([]const u8) {
        var out: std.StringArrayHashMapUnmanaged([]const u8) = .empty;
        const root = try self.dir();
        defer root.close(test_io);
        var walker = try root.walk(a);
        defer walker.deinit();
        while (try walker.next(test_io)) |entry| if (entry.kind == .file)
            try out.put(a, try a.dupe(u8, entry.path), try root.readFileAlloc(test_io, entry.path, a, .unlimited));
        return out;
    }
};

fn edit(s: *Store, n: i64) !void {
    const source =
        \\{"format":"cutrans/49","revision":0,"next":2,"comps":{"1":{"id":1,"plugin":"test","title":"纸","values":{"n":0}}},"assets":{},"folders":{},"packages":{}}
    ;
    const draft = try std.json.parseFromSlice(V, testing.allocator, source, .{});
    defer draft.deinit();
    const comp = get(get(draft.value, "comps"), "1");
    get(comp, "values").object.getPtr("n").?.* = .{ .integer = n };
    try s.commit(draft.value);
    try testing.expectEqual(0, get(draft.value, "revision").integer);
}

fn number(v: V) i64 {
    return get(get(get(get(v, "comps"), "1"), "values"), "n").integer;
}

test "store blank spaces keep independent edits and undo without a directory" {
    var left = try Store.blank(testing.allocator);
    defer left.deinit();
    var right = try Store.blank(testing.allocator);
    defer right.deinit();
    try edit(&left, 17);
    try left.undo();
    try left.redo();
    try testing.expect(left.dir == null and right.dir == null);
    try testing.expectEqual(17, number(left.current()));
    try testing.expectEqual(3, get(left.current(), "revision").integer);
    try testing.expectEqual(0, get(right.current(), "revision").integer);
}

test "store publishes private snapshots, keeps revision and next across undo and reopen" {
    const fixture = try Fixture.init();
    defer fixture.deinit();
    try testing.expectError(error.FileNotFound, fixture.existing(testing.allocator));
    {
        var s = try fixture.open();
        defer s.deinit();
        try testing.expectError(error.NoUndo, s.undo());
        try edit(&s, 7);
        try testing.expectError(error.EnvironmentBusy, fixture.open());
        try testing.expectEqual(7, number(s.current()));
        try s.undo();
        try testing.expectEqual(2, get(s.current(), "revision").integer);
        try testing.expectEqual(2, get(s.current(), "next").integer);
        try testing.expectEqual(1, get(try s.base(0), "next").integer);
        try testing.expectEqual(7, number(try s.base(1)));
        try s.commit(try s.base(0));
        try s.redo();
        try testing.expectEqual(3, get(s.current(), "revision").integer);
        try testing.expectEqual(7, number(s.current()));
        try s.undo();
    }
    var reopened = try fixture.existing(testing.allocator);
    defer reopened.deinit();
    try testing.expectEqual(4, get(reopened.current(), "revision").integer);
    try testing.expectEqual(2, get(reopened.current(), "next").integer);
    try testing.expectEqual(0, get(reopened.current(), "comps").object.count());
    try testing.expectError(error.StaleRevision, reopened.base(3));
    try testing.expectError(error.NoRedo, reopened.redo());
    try edit(&reopened, 8);
    try testing.expectEqual(5, get(reopened.current(), "revision").integer);
}

test "save failure preserves the durable revision, edits, history and retry" {
    const fixture = try Fixture.init();
    defer fixture.deinit();
    var s = try fixture.open();
    defer s.deinit();
    try edit(&s, 10);
    try edit(&s, 11);
    try s.undo();
    try s.flush();
    const dir = s.dir.?;
    try testing.expectEqual(0, std.c.fchmod(dir.handle, 0o555));
    try s.redo();
    try testing.expectError(error.AccessDenied, s.flush());
    try testing.expectEqual(11, number(s.current()));
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const status = try s.persistence(arena.allocator());
    try testing.expectEqual(3, get(status, "savedRevision").integer);
    try testing.expect(get(status, "pending").bool);
    try testing.expectEqualStrings("AccessDenied", get(status, "error").string);
    try s.undo();
    try edit(&s, 12);
    try testing.expectError(error.AccessDenied, s.flush());
    try testing.expectEqual(11, number(try s.base(4)));
    try testing.expectEqual(0, std.c.fchmod(dir.handle, 0o755));
    try s.flush();
    const recovered = try s.persistence(arena.allocator());
    try testing.expectEqual(6, get(recovered, "savedRevision").integer);
    try testing.expect(!get(recovered, "pending").bool and get(recovered, "error") == .null);
    try testing.expectError(error.NoRedo, s.redo());
}

test "store releases evicted revisions and bounds undo independently" {
    const fixture = try Fixture.init();
    defer fixture.deinit();
    var s = try fixture.open();
    defer s.deinit();
    for (0..limit + 2) |i| try edit(&s, @intCast(i));
    try testing.expectError(error.StaleRevision, s.base(1));
    try testing.expectEqual(1, number(try s.base(2)));
    for (0..limit) |_| try s.undo();
    try testing.expectEqual(1, number(s.current()));
    try testing.expectError(error.NoUndo, s.undo());
    for (0..limit) |_| try s.redo();
    try testing.expectEqual(limit + 1, number(s.current()));
    try testing.expectError(error.NoRedo, s.redo());
}

test "store refuses invalid files, names them and leaves them alone" {
    const fixture = try Fixture.init();
    defer fixture.deinit();
    {
        var s = try fixture.open();
        defer s.deinit();
        try edit(&s, 1);
    }
    const dir = try fixture.dir();
    defer dir.close(test_io);
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const text = "Compositions/1.cut";
    const table = try dir.readFileAlloc(test_io, table_name, a, .unlimited);
    const comp = try dir.readFileAlloc(test_io, text, a, .unlimited);
    for ([_]struct { []const u8, []const u8, anyerror }{
        .{ table_name, "invalid", error.InvalidEnvironment },
        .{ table_name, "{}", error.InvalidEnvironment },
        .{ table_name, try std.mem.replaceOwned(u8, a, table, "environment/1", "environment/0"), error.InvalidEnvironment },
        .{ table_name, try std.mem.replaceOwned(u8, a, table, "\"revision\": 1", "\"revision\": -1"), error.InvalidEnvironment },
        .{ table_name, try std.mem.replaceOwned(u8, a, table, "\"1\":", "\"01\":"), error.FileNotFound },
        .{ text, "{", error.InvalidComposition },
        .{ text, "{\"plugin\":\"test\",\"title\":\"纸\"}", error.InvalidComposition },
        .{ text, "{\"plugin\":\"test\",\"title\":\"纸\",\"values\":[]}", error.InvalidComposition },
    }) |case| {
        const name, const bad, const expected = case;
        try testing.expect(!std.mem.eql(u8, bad, table) and !std.mem.eql(u8, bad, comp));
        try dir.writeFile(test_io, .{ .sub_path = name, .data = bad });
        var detail: ?[]const u8 = null;
        try testing.expectError(expected, Store.open(test_io, testing.allocator, fixture.path, .{ .a = a, .detail = &detail }));
        try testing.expectEqualStrings(if (expected == error.FileNotFound) "Compositions/01.cut" else name, detail.?);
        try testing.expectEqualStrings(bad, try dir.readFileAlloc(test_io, name, a, .unlimited));
        try dir.writeFile(test_io, .{ .sub_path = table_name, .data = table });
        try dir.writeFile(test_io, .{ .sub_path = text, .data = comp });
    }
    var s = try fixture.open();
    defer s.deinit();
    try testing.expect(!s.edited and number(s.current()) == 1);
}

test "each composition is a text of its own and only changed ones are written" {
    const fixture = try Fixture.init();
    defer fixture.deinit();
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var id: Id = undefined;
    {
        var s = try fixture.open();
        defer s.deinit();
        id = s.id.?;
        try second(&s, 1, 2);
        try s.flush();
        const dir = s.dir.?;
        const first = try dir.statFile(test_io, "Compositions/1.cut", .{});
        try second(&s, 1, 3);
        try s.flush();
        const now = try dir.statFile(test_io, "Compositions/1.cut", .{});
        try testing.expectEqual(first.inode, now.inode);
        try testing.expectEqualStrings(
            \\{
            \\ "plugin": "test",
            \\ "title": "二",
            \\ "values": {
            \\  "n": 3
            \\ }
            \\}
            \\
        , try dir.readFileAlloc(test_io, "Compositions/2.cut", a, .unlimited));
        // Undo to the very text that is on disk already.
        try second(&s, 1, 4);
        try s.undo();
        try s.flush();
        try s.commit(try s.base(0));
        try s.flush();
        try testing.expectError(error.FileNotFound, dir.statFile(test_io, "Compositions/2.cut", .{}));
        try s.undo();
    }
    try testing.expectEqual(4, (try fixture.files(a)).count());
    var s = try fixture.open();
    defer s.deinit();
    try testing.expectEqualStrings(&id, &s.id.?);
    try testing.expect(!s.edited);
    try testing.expectEqual(3, get(get(get(get(s.current(), "comps"), "2"), "values"), "n").integer);
}

test "a text changed by hand becomes one revision without rewriting it" {
    const fixture = try Fixture.init();
    defer fixture.deinit();
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    {
        var s = try fixture.open();
        defer s.deinit();
        try second(&s, 1, 2);
    }
    const dir = try fixture.dir();
    defer dir.close(test_io);
    const mine = "{\"title\":\"二\",  \"values\":{\"n\":20},\"plugin\":\"test\"}";
    try dir.writeFile(test_io, .{ .sub_path = "Compositions/2.cut", .data = mine });
    {
        var s = try fixture.open();
        defer s.deinit();
        try testing.expect(s.edited);
        try s.adopt(j.empty, true);
        try testing.expectEqual(2, get(s.current(), "revision").integer);
        try testing.expectError(error.NoUndo, s.undo());
        try s.flush();
        try testing.expectEqualStrings(mine, try dir.readFileAlloc(test_io, "Compositions/2.cut", a, .unlimited));
        // Come back to the same object after another edit was saved over it.
        try second(&s, 1, 5);
        try s.flush();
        try s.undo();
    }
    var s = try fixture.open();
    defer s.deinit();
    try testing.expect(!s.edited);
    try testing.expectEqual(20, get(get(get(get(s.current(), "comps"), "2"), "values"), "n").integer);
}

fn second(s: *Store, one: i64, two: i64) !void {
    const source =
        \\{"format":"cutrans/49","revision":0,"next":3,"comps":{"1":{"id":1,"plugin":"test","title":"一","values":{"n":0}},"2":{"id":2,"plugin":"test","title":"二","values":{"n":0}}},"assets":{},"folders":{},"packages":{}}
    ;
    const draft = try std.json.parseFromSlice(V, testing.allocator, source, .{});
    defer draft.deinit();
    const comps = get(draft.value, "comps");
    get(get(comps, "1"), "values").object.getPtr("n").?.* = j.int(one);
    get(get(comps, "2"), "values").object.getPtr("n").?.* = j.int(two);
    // Only the changed one gets a new object, as in Session.edit().
    const same = get(s.current(), "comps").object.get("1");
    if (same) |old| if (get(get(old, "values"), "n").integer == one) {
        comps.object.getPtr("1").?.* = old;
    };
    try s.commit(draft.value);
}

test "a save cut off anywhere reopens as the old or the new revision" {
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const before = try Fixture.init();
    defer before.deinit();
    {
        var s = try before.open();
        defer s.deinit();
        try second(&s, 1, 2);
    }
    const old = try before.files(a);
    {
        var s = try before.open();
        defer s.deinit();
        try second(&s, 10, 20);
    }
    const new = try before.files(a);
    const texts = [_][]const u8{ "Compositions/1.cut", "Compositions/2.cut" };
    // 0..3 before the commit point: texts staged, the table half written.
    // 4..8 after it: texts moved one by one, then the table, then cleanup.
    for (0..9) |step| {
        const fixture = try Fixture.init();
        defer fixture.deinit();
        const dir = try fixture.dir();
        defer dir.close(test_io);
        try dir.createDir(test_io, folder, .default_dir);
        for (old.keys(), old.values()) |name, data| try dir.writeFile(test_io, .{ .sub_path = name, .data = data });
        try dir.createDir(test_io, staging, .default_dir);
        const committed = step >= 4;
        const staged = if (committed) 2 else @min(step, 2);
        for (texts[0..staged], 0..) |name, i| {
            const data = new.get(name).?;
            const cut = if (step == 1 and i == 0) data[0 .. data.len / 2] else data;
            const place = if (committed and step - 4 > i) name else try a.print("{s}/{s}", .{ staging, std.fs.path.basename(name) });
            try dir.writeFile(test_io, .{ .sub_path = place, .data = cut });
        }
        const table = new.get(table_name).?;
        if (step == 3) try dir.writeFile(test_io, .{ .sub_path = staging ++ "/random-name", .data = table[0 .. table.len / 2] });
        if (committed) try dir.writeFile(test_io, .{ .sub_path = if (step >= 7) table_name else staging ++ "/" ++ table_name, .data = table });
        if (step == 8) try dir.deleteTree(test_io, staging);
        {
            var s = try fixture.open();
            defer s.deinit();
            try testing.expect(!s.edited);
            try testing.expectEqual(@as(i64, if (committed) 10 else 1), number(s.current()));
        }
        const expected = if (committed) new else old;
        const found = try fixture.files(a);
        try testing.expectEqual(expected.count(), found.count());
        for (expected.keys(), expected.values()) |name, data| try testing.expectEqualStrings(data, found.get(name).?);
        try testing.expectError(error.FileNotFound, dir.statFile(test_io, staging, .{}));
    }
}

test "a copied folder can take an identity of its own" {
    const fixture = try Fixture.init();
    defer fixture.deinit();
    var s = try fixture.open();
    const first = s.id.?;
    try edit(&s, 3);
    s.deinit();
    s = try fixture.open();
    try s.renew();
    const other = s.id.?;
    try testing.expect(!std.mem.eql(u8, &first, &other));
    s.deinit();
    s = try fixture.open();
    defer s.deinit();
    try testing.expectEqualStrings(&other, &s.id.?);
    try testing.expectEqual(3, number(s.current()));
}

fn failAllocations(a: A) !void {
    const fixture = try Fixture.init();
    defer fixture.deinit();
    var s = try fixture.openWith(a);
    defer s.deinit();
    edit(&s, 4) catch |err| {
        try testing.expectEqual(0, get(s.current(), "revision").integer);
        try testing.expectError(error.NoUndo, s.undo());
        try testing.expectError(error.FileNotFound, s.dir.?.statFile(test_io, folder, .{}));
        return err;
    };
}

test "store allocation failures leave the last durable snapshot intact" {
    try testing.checkAllAllocationFailures(testing.allocator, failAllocations, .{});
}

test "pinned link indices track field identity, not the revision or array position" {
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const spec = try std.json.parseFromSliceLeaky(V, a,
        \\{"type":"object","fields":{
        \\ "main":{"type":"ref","format":"test.main"},
        \\ "rows":{"type":"array","items":{"type":"object","fields":{
        \\ "source":{"type":"ref","format":["test.alt","test.main"]},"clip":{"type":"asset"}}}},
        \\ "gain":{"type":"number"}}}
    , .{});
    const original = try std.json.parseFromSliceLeaky(V, a,
        \\{"format":"cutrans/49","revision":8,"next":30,"assets":{},"folders":{},"packages":{"tool":"A"},
        \\ "comps":{"1":{"id":1,"title":"test","plugin":"tool","values":{"main":2,"gain":1,"rows":[
        \\ {"source":2,"clip":0},{"source":3,"clip":7},{"source":4,"clip":8},
        \\ {"source":5,"clip":7},{"source":3,"clip":8},{"source":0,"clip":9}
        \\ ]}}}}
    , .{});
    const first = try Snapshot.fromValue(testing.allocator, original, null);
    defer first.release();
    const c = try j.comp(a, first.value, 1);
    const rows = first.comps.get("1").?.branches.get("rows").?;
    var refs: Links.Refs = .{};
    var files: Links.Assets = .{};
    const direct = (try refs.get(a, first, c, spec, "A", 2)).?;
    try testing.expectEqualStrings("test.main", direct.string);
    try testing.expect(rows.ref_index.ready.load(.acquire) == null);
    const nested = (try refs.get(a, first, c, spec, "A", 3)).?;
    try testing.expect(j.has(nested.*, "test.alt"));
    try testing.expectEqual(direct, (try refs.get(a, first, c, spec, "A", 2)).?);
    try testing.expect(rows.ref_index.ready.load(.acquire) != null);
    try testing.expect(rows.asset_index.ready.load(.acquire) == null);
    try testing.expect(try refs.get(a, first, c, spec, "A", 7) == null);
    try testing.expect(try files.get(a, first, c, spec, "A", 7) != null);
    try testing.expect(try files.get(a, first, c, spec, "A", 3) == null);
    try testing.expect(try files.get(a, first, c, spec, "A", 0) == null);

    var sibling = try j.copy(a, first.value);
    var comps = try j.copy(a, get(first.value, "comps"));
    var changed = try j.copy(a, c);
    var values = try j.copy(a, get(c, "values"));
    try values.object.put(a, "gain", j.int(3));
    try changed.object.put(a, "values", values);
    try comps.object.put(a, "1", changed);
    try sibling.object.put(a, "comps", comps);
    const revised = try Snapshot.fromValue(testing.allocator, sibling, first);
    defer revised.release();
    var reused: Links.Refs = .{};
    try testing.expectEqual(nested, (try reused.get(a, revised, try j.comp(a, revised.value, 1), spec, "A", 3)).?);

    // A private draft at the same revision can replace or remove rows. A
    // lookup against that draft must never see the committed field's index.
    const replacement = try std.json.parseFromSliceLeaky(V, a,
        \\[{"source":6,"clip":10},{"source":0,"clip":0}]
    , .{});
    try values.object.put(a, "rows", replacement);
    try changed.object.put(a, "values", values);
    var draft_refs: Links.Refs = .{};
    var draft_files: Links.Assets = .{};
    try testing.expect(try draft_refs.get(a, revised, changed, spec, "A", 3) == null);
    try testing.expect(try draft_refs.get(a, revised, changed, spec, "A", 6) != null);
    try testing.expect(try draft_files.get(a, revised, changed, spec, "A", 7) == null);
    try testing.expect(try draft_files.get(a, revised, changed, spec, "A", 10) != null);
    var restored: Links.Refs = .{};
    try testing.expectEqual(nested, (try restored.get(a, first, c, spec, "A", 3)).?);

    // A new declaration may interpret the very same numeric field differently.
    const other = try j.clone(a, spec);
    const row = get(get(get(other, "fields"), "rows"), "items");
    var field = get(get(row, "fields"), "source");
    try field.object.put(a, "format", j.string("test.other"));
    var swapped: Links.Refs = .{};
    try testing.expectEqualStrings("test.other", (try swapped.get(a, first, c, other, "B", 3)).?.string);
}

test "snapshot pin survives shared copies, concurrent releases, eviction and store teardown" {
    const Consumer = struct {
        snapshot: *Snapshot,
        ready: std.Io.Event = .unset,
        proceed: std.Io.Event = .unset,
        matches: bool = false,

        fn worker(r: *@This()) void {
            defer r.snapshot.release();
            r.ready.set(test_io);
            for (0..4096) |_| r.snapshot.retain().release();
            r.proceed.waitUncancelable(test_io);
            var arena = std.heap.ArenaAllocator.init(testing.allocator);
            defer arena.deinit();
            const data = assets.read(arena.allocator(), r.snapshot.value, 2) catch return;
            r.matches = std.mem.eql(u8, data, "test\xffpayload") and number(r.snapshot.value) == 3;
        }
    };

    var reader: Consumer = undefined;
    var thread: std.Thread = undefined;
    {
        var source = try Store.blank(testing.allocator);
        defer source.deinit();
        try edit(&source, 3);
        var temp = std.heap.ArenaAllocator.init(testing.allocator);
        defer temp.deinit();
        const a = temp.allocator();
        var draft = source.current();
        _ = try assets.store(a, &draft, "one", "test\xffpayload");
        _ = try assets.store(a, &draft, "duplicate", "test\xffpayload");
        try source.commit(draft);
        const before = try assets.read(a, source.current(), 2);
        try testing.expectEqual(before.ptr, (try assets.read(a, source.current(), 3)).ptr);
        try testing.expectEqual(1, source.head.blobs.items.count());
        var destination = try Store.blank(testing.allocator);
        defer destination.deinit();
        try destination.commitFrom(source.current(), source.head);
        try testing.expectEqual(before.ptr, (try assets.read(a, destination.current(), 2)).ptr);
        const preview = try Snapshot.fromValue(testing.allocator, source.current(), source.head);
        defer preview.release();
        try testing.expectEqual(before.ptr, (try assets.read(a, preview.value, 2)).ptr);
        try testing.expectEqual(source.head.comps.get("1").?, preview.comps.get("1").?);
        reader = .{ .snapshot = source.head.retain() };
        thread = std.Thread.spawn(.{}, Consumer.worker, .{&reader}) catch |err| {
            reader.snapshot.release();
            return err;
        };
        errdefer {
            reader.proceed.set(test_io);
            thread.join();
        }
        reader.ready.waitUncancelable(test_io);
        for (0..4096) |_| source.head.retain().release();
        for (0..limit + 2) |i| try edit(&source, @intCast(i));
        try testing.expectError(error.StaleRevision, source.snapshotAt(2));
    }
    reader.proceed.set(test_io);
    thread.join();
    try testing.expect(reader.matches);
}

fn failAssetCapture(a: A) !void {
    var source = try Store.blank(testing.allocator);
    defer source.deinit();
    try edit(&source, 3);
    var temp = std.heap.ArenaAllocator.init(testing.allocator);
    defer temp.deinit();
    var draft = source.current();
    _ = try assets.store(temp.allocator(), &draft, "one", "first");
    try source.commit(draft);
    draft = source.current();
    _ = try assets.store(temp.allocator(), &draft, "two", "second");
    const copy = try Snapshot.fromValue(a, draft, source.head);
    defer copy.release();
    try testing.expectEqual(2, copy.blobs.items.count());
}

test "partial capture releases shared and newly allocated blobs" {
    try testing.checkAllAllocationFailures(testing.allocator, failAssetCapture, .{});
}

test "failed ID reservation leaves both history and current snapshot untouched" {
    const fixture = try Fixture.init();
    defer fixture.deinit();
    var s = try fixture.open();
    defer s.deinit();
    const dir = s.dir.?;
    try dir.rename(next_name, dir, "saved-id", test_io);
    try dir.createDir(test_io, next_name, .default_dir);
    try testing.expectError(error.IsDir, edit(&s, 10));
    try testing.expectEqual(0, s.head.revision());
    try testing.expectEqual(1, get(s.current(), "next").integer);
    try testing.expectError(error.NoUndo, s.undo());
    try s.flush();
    try dir.deleteDir(test_io, next_name);
    try dir.rename("saved-id", dir, next_name, test_io);
    try edit(&s, 10);
    try s.flush();
    try testing.expectEqual(2, try reservedNext(.{ .io = test_io, .dir = dir }, 1));
}

test "private publication cannot reuse a stale base, overwrite a concurrent edit, or spend an extra revision" {
    var public = try Store.blank(testing.allocator);
    defer public.deinit();
    var local = public.branch();
    defer local.deinit();
    const base = public.head;
    var root = try local.current().object.clone(testing.allocator);
    defer root.deinit(testing.allocator);
    root.getPtr("next").?.* = j.int(3);
    try local.commit(.{ .object = root });
    try testing.expectEqual(@as(i64, 0), public.head.revision());
    try public.publishPrepared(base, local.head);
    try testing.expect(public.head == local.head);
    try testing.expectError(error.StaleRevision, public.publishPrepared(base, local.head));
    try testing.expectEqual(@as(i64, 1), public.head.revision());
    try public.undo();
    try testing.expectEqual(@as(i64, 3), get(public.current(), "next").integer);
}

test "a transferred audition retains existing media after source teardown without cloning bytes" {
    const a = testing.allocator;
    var sample: *Snapshot = undefined;
    {
        var store = try Store.blank(a);
        defer store.deinit();
        try edit(&store, 1);
        var temp = std.heap.ArenaAllocator.init(a);
        defer temp.deinit();
        const t = temp.allocator();
        var one = store.current();
        _ = try assets.store(t, &one, "existing", "shared sample");
        try store.commit(one);
        var draft = store.current();
        _ = try assets.store(t, &draft, "proposal", "unpublished");
        const diff = try j.clone(t, try Snapshot.previewDraft(t, draft, store.current()));
        try testing.expect(get(get(diff, "assets"), "2") == .null);
        try testing.expect(get(get(diff, "comps"), "1") == .null);
        sample = try Snapshot.fromValue(a, diff, store.head);
        errdefer sample.release();
        try testing.expectEqual((try assets.read(t, store.current(), 2)).ptr, (try assets.read(t, sample.value, 2)).ptr);
        try testing.expectEqual(store.head.comps.get("1"), sample.comps.get("1"));
        try store.undo();
        try testing.expectError(error.StaleRevision, Snapshot.fromValue(a, diff, store.head));
    }
    defer sample.release();
    var tmp = std.heap.ArenaAllocator.init(a);
    defer tmp.deinit();
    try testing.expectEqualStrings("shared sample", try assets.read(tmp.allocator(), sample.value, 2));
    try testing.expectEqualStrings("unpublished", try assets.read(tmp.allocator(), sample.value, 3));
}
