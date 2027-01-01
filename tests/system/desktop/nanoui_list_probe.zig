// Timed section covers the CPU side only. Reuse one parsed revision and
// identical row labels for every path. Force frames, not idle redraws.
const std = @import("std");
const inspector = @import("inspector");
const bindings = inspector.bindings;
const Snapshot = @import("session").Snapshot;
const ui = @import("nanoui").ui;
const Value = std.json.Value;
const heap = std.heap.c_allocator;
const Kind = enum { list, bindings, full, last, layout };
const Board = struct {
    panel: inspector.Panel,
    schema: Value,
    logic: Value,
    index: bindings.Index,
    last: []const u8,
    layout: Value,
    count: usize,
    kind: Kind,

    fn view(s: *@This(), c: *ui.Context) void {
        switch (s.kind) {
            .list => {
                var rows = ui.list(c, .{ .count = s.count, .row_height = 26, .overscan = 1, .height = .{ .px = 136 }, .padding = .all(3) });
                defer rows.end();
                const items = s.logic.object.get("notes").?.array.items;
                while (rows.next()) |i| {
                    ui.key(c, items[i].object.get("$id").?.string);
                    ui.row(c, .{ .height = .{ .px = 26 } });
                    defer ui.end(c);
                    ui.text(c, items[i].object.get("name").?.string, .{});
                }
            },
            .bindings => {
                const fields = bindings.panel(c.alloc(), .{ .schema = s.schema, .values = s.logic, .index = s.index }, "", &.{}) catch @panic("bind");
                if (fields.len != 1 or fields[0].count() != s.count or fields[0].index == null or fields[0].rows.len != 0) @panic("unexpected binding");
                std.mem.doNotOptimizeAway(fields);
            },
            .full, .last, .layout => {
                const keys = [_][]const u8{s.last};
                _ = s.panel.show(c, .{
                    .id = "rows",
                    .title = "Notes",
                    .logic = s.logic,
                    .schema = s.schema,
                    .revision = 1,
                    .index = s.index,
                    .layout = if (s.kind == .layout) s.layout else null,
                    .selection = if (s.kind == .full) .{} else .{ .path = "/notes", .keys = &keys },
                }) catch @panic("show");
            },
        }
    }
};

fn capture(a: std.mem.Allocator, values: Value) !*Snapshot {
    var document = try std.json.parseFromSliceLeaky(Value, a,
        \\{"format":"cutrans/46","revision":1,"next":2,"assets":{},"folders":{},"packages":{},
        \\"comps":{"1":{"id":1,"plugin":"demo.rows","title":"Sheet","values":{}}}}
    , .{});
    document.object.getPtr("comps").?.object.getPtr("1").?.object.getPtr("values").?.* = values;
    return Snapshot.fromValue(heap, document, null);
}

fn borrowed(s: *const Snapshot, schema: Value) bindings.Logic {
    const comp = s.value.object.get("comps").?.object.get("1").?;
    return .{ .schema = schema, .values = comp.object.get("values").?, .index = bindings.Index.borrow(s.rowIndex("1")) };
}

fn measure(count: usize) !void {
    var arena = std.heap.ArenaAllocator.init(heap);
    defer arena.deinit();
    const a = arena.allocator();
    const schema = try std.json.parseFromSliceLeaky(Value, a,
        \\{"type":"object","fields":{"notes":{"type":"array","identity":true,"label":"name",
        \\"items":{"type":"object","fields":{"name":{"type":"string"}}}}}}
    , .{});
    var items = try std.json.Array.initCapacity(a, count);
    for (0..count) |i| {
        var row: Value = .{ .object = .empty };
        try row.object.put(a, "$id", .{ .string = try a.print("n{d}", .{i}) });
        try row.object.put(a, "name", .{ .string = "Track A" });
        items.appendAssumeCapacity(row);
    }
    var logic: Value = .{ .object = .empty };
    try logic.object.put(a, "notes", .{ .array = items });
    const layout = try std.json.parseFromSliceLeaky(Value, a,
        \\{"kind":"column","children":[{"kind":"list","path":"/notes"},{"kind":"field","path":"/notes/@/name"}]}
    , .{});
    const start_capture = ui.clock.now();
    const snapshot = try capture(a, logic);
    defer snapshot.release();
    const capture_ms = (ui.clock.now() - start_capture) * 1000;
    const source = borrowed(snapshot, schema);
    for ([_]Kind{ .list, .bindings, .full, .last, .layout }) |kind| {
        var s: Board = .{
            .panel = inspector.Panel.init(heap),
            .schema = source.schema,
            .logic = source.values,
            .index = source.index.?,
            .kind = kind,
            .count = count,
            .last = try a.print("n{d}", .{count - 1}),
            .layout = layout,
        };
        s.panel.reveal_selection = kind == .last or kind == .layout;
        defer s.panel.deinit();
        var t: ui.Tester = undefined;
        try t.init(heap, .init(&s, Board.view), .{ .width = 400, .height = 640, .scale = 2 });
        defer t.deinit();
        for (0..8) |_| t.frame();
        if (kind != .bindings and !t.hasText("Track A")) return error.ListNotVisible;
        var ms: [61]f64 = undefined;
        for (&ms) |*v| {
            const start = ui.clock.now();
            t.frame();
            v.* = (ui.clock.now() - start) * 1000;
        }
        std.mem.sort(f64, &ms, {}, std.sort.asc(f64));
        std.debug.print("{{\"rows\":{d},\"path\":\"{s}\",\"nodes\":{d},\"median_ms\":{d:.6},\"p95_ms\":{d:.6},\"capture_ms\":{d:.6}}}\n", .{
            count, @tagName(kind), t.ctx.nodes.items.len, ms[30], ms[57], capture_ms,
        });
    }
}
pub fn main() !void {
    for ([_]usize{ 100, 10_000, 100_000 }) |n| try measure(n);
}

const testing = std.testing;
const nested_schema =
    \\{"type":"object","fields":{"tracks":{"type":"array","identity":true,"items":{"type":"object","fields":{
    \\ "notes":{"type":"array","identity":true,"label":"name","items":{"type":"object","fields":{"name":{"type":"string"}}}}
    \\}}},"chosen":{"type":"local","target":"/tracks/@t1/notes"}}}
;
fn nested(a: std.mem.Allocator) !Value {
    var tracks = try std.json.Array.initCapacity(a, 20);
    for (0..20) |i| {
        var entries = try std.json.Array.initCapacity(a, 50);
        for (0..50) |j| {
            var entry: Value = .{ .object = .empty };
            try entry.object.put(a, "$id", .{ .string = try a.print("k{d}", .{j}) });
            try entry.object.put(a, "name", .{ .string = try a.print("track{d}", .{i}) });
            entries.appendAssumeCapacity(entry);
        }
        var track: Value = .{ .object = .empty };
        try track.object.put(a, "$id", .{ .string = try a.print("t{d}", .{i}) });
        try track.object.put(a, "notes", .{ .array = entries });
        tracks.appendAssumeCapacity(track);
    }
    var values: Value = .{ .object = .empty };
    try values.object.put(a, "tracks", .{ .array = tracks });
    try values.object.put(a, "chosen", .{ .string = "k49" });
    return values;
}

test "snapshot lookup is shared by two observers, scoped to parents and never by label" {
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const schema = try std.json.parseFromSliceLeaky(Value, a, nested_schema, .{});
    const original = try capture(a, try nested(a));
    const another = try Snapshot.fromValue(heap, original.value, original);
    defer another.release();
    try testing.expect(original.rowIndex("1").? == another.rowIndex("1").?);
    original.release();
    const source = borrowed(another, schema);
    const one = (try bindings.fieldAt(a, source, "/tracks/@t1/notes", "", &.{})).?;
    const two = (try bindings.fieldAt(a, source, "/tracks/@t2/notes", "", &.{})).?;
    try testing.expect(one.index != null and two.index != null);
    try testing.expect(one.rows.len == 0 and two.rows.len == 0);
    try testing.expectEqual(50, one.count());
    try testing.expectEqualStrings("track1", one.rowAt(one.position("k49").?).label);
    try testing.expectEqualStrings("track2", two.rowAt(two.position("k49").?).label);
    const menu = (try bindings.fieldAt(a, source, "/chosen", "", &.{})).?;
    const closed = try source.linked(a, menu, false);
    try testing.expectEqual(1, closed.rows.len);
    try testing.expectEqualStrings("track1 · @k49", closed.rows[0].label);
    const open = try source.linked(a, menu, true);
    try testing.expectEqual(50, open.rows.len);
    try testing.expectEqualStrings(closed.rows[0].label, open.rows[49].label);
    const fields = try bindings.panel(a, source, "/tracks/@t2/notes", &.{ "k49", "k0" });
    try testing.expectEqualStrings("/tracks/@t2/notes/@k49/name", fields[0].targets[0].path);
    try testing.expectEqualStrings("/tracks/@t2/notes/@k0/name", fields[0].targets[1].path);
    try testing.expectError(error.MissingTarget, bindings.panel(a, source, "/tracks/@t2/notes", &.{ "k49", "gone" }));
    try testing.expectError(error.DuplicateKey, bindings.panel(a, source, "/tracks/@t2/notes", &.{ "k0", "k0" }));
}

test "new revisions and preview arrays select by current key, press target stays captured" {
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const schema = try std.json.parseFromSliceLeaky(Value, a, nested_schema, .{});
    const values = try nested(a);
    const first = try capture(a, values);
    const old = borrowed(first, schema);
    const path = "/tracks/@t1/notes";
    const old_name = (try bindings.panel(a, old, path, &.{"k49"}))[0];
    const press = try old_name.snapshot(a);
    const entries = values.object.get("tracks").?.array.items[1].object.get("notes").?.array.items;
    std.mem.swap(Value, &entries[0], &entries[49]);
    try entries[0].object.put(a, "name", .{ .string = "new" });
    const next = try capture(a, values);
    defer next.release();
    const current = borrowed(next, schema);
    const updated = (try bindings.fieldAt(a, current, path, "", &.{})).?;
    try testing.expectEqual(0, updated.position("k49").?);
    try testing.expectEqualStrings("new", updated.rowAt(0).label);
    const previous = (try bindings.fieldAt(a, old, path, "", &.{})).?;
    try testing.expectEqual(49, previous.position("k49").?);
    try testing.expectEqualStrings("track1", previous.rowAt(49).label);

    // The preview is provided the old directory but has different storage.
    // It must validate its own keys, even those outside the viewport.
    const preview = bindings.Logic{ .schema = schema, .values = values, .index = old.index };
    const draft = (try bindings.fieldAt(a, preview, path, "", &.{})).?;
    try testing.expect(draft.index == null);
    try testing.expectEqual(0, draft.position("k49").?);
    try entries[48].object.put(a, "$id", .{ .string = "k49" });
    try testing.expectError(error.DuplicateKey, bindings.fieldAt(a, preview, path, "", &.{}));
    try testing.expectError(error.DuplicateRowKey, capture(a, values));
    try entries[48].object.put(a, "$id", .{ .string = "oops/bad" });
    try testing.expectError(error.InvalidKey, bindings.fieldAt(a, preview, path, "", &.{}));
    try testing.expectError(error.InvalidRowKey, capture(a, values));

    first.release();
    const patch = (try press.patches(a, .{ .absolute = .{ .string = "corrected" } })).array.items[0];
    try testing.expectEqualStrings("/tracks/@t1/notes/@k49/name", patch.object.get("path").?.string);
}

test "automatic and authored panels share the lookup but keep their own visible rows" {
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const parent = try std.json.parseFromSliceLeaky(Value, a, nested_schema, .{});
    const schema = parent.object.get("fields").?.object.get("tracks").?.object.get("items").?;
    const first = (try nested(a)).object.get("tracks").?.array.items[0];
    const values = try std.json.parseFromSliceLeaky(Value, a, "{\"notes\":[]}", .{});
    values.object.getPtr("notes").?.* = first.object.get("notes").?;
    const entries = values.object.get("notes").?.array.items;
    try entries[0].object.put(a, "name", .{ .string = "First row" });
    try entries[49].object.put(a, "name", .{ .string = "Last row" });
    const snapshot = try capture(a, values);
    defer snapshot.release();
    const source = borrowed(snapshot, schema);
    const layout = try std.json.parseFromSliceLeaky(Value, a,
        \\{"kind":"column","children":[{"kind":"list","path":"/notes"},{"kind":"field","path":"/notes/@/name"}]}
    , .{});
    var boards: [2]Board = undefined;
    var windows: [2]ui.Tester = undefined;
    var ready: usize = 0;
    defer for (0..ready) |i| {
        windows[i].deinit();
        boards[i].panel.deinit();
    };
    for (&boards, &windows, 0..) |*board, *window, i| {
        board.* = .{
            .panel = inspector.Panel.init(heap),
            .schema = schema,
            .logic = source.values,
            .index = source.index.?,
            .kind = if (i == 0) .last else .layout,
            .count = entries.len,
            .last = if (i == 0) "k0" else "k49",
            .layout = layout,
        };
        board.panel.reveal_selection = true;
        errdefer board.panel.deinit();
        try window.init(heap, .init(board, Board.view), .{ .width = 400, .height = 640, .scale = 2 });
        ready += 1;
    }
    for (0..8) |_| {
        windows[0].frame();
        windows[1].frame();
    }
    try testing.expect(windows[0].hasText("First row") and !windows[0].hasText("Last row"));
    try testing.expect(windows[1].hasText("Last row") and !windows[1].hasText("First row"));
    boards[1].last = "k0";
    boards[1].panel.reveal_selection = true;
    for (0..4) |_| windows[1].frame();
    try testing.expect(windows[1].hasText("First row") and !windows[1].hasText("Last row"));
}
