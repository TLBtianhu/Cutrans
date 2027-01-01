//! Run via dev_task with zig test src/host/bench.zig -lc -O ReleaseFast
//! --test-filter 'link cost'. This measures declared connections only. The
//! synthetic sources are never evaluated or encoded.
const std = @import("std");
const Links = @import("link_index.zig");
const j = @import("../values.zig");
const Snapshot = @import("../environment/store.zig").Snapshot;
const Schema = @import("schema.zig");
const Assets = @import("../environment/assets.zig");
const V = j.V;
const t = std.testing;
fn now() i64 {
    return @intCast(std.Io.Timestamp.now(t.io, .awake).toNanoseconds());
}
const Mode = enum { lists, unpinned, pinned, sibling, scalar };
test "link cost" {
    var base = std.heap.ArenaAllocator.init(std.heap.c_allocator);
    defer base.deinit();
    const a = base.allocator();
    const spec = try std.json.parseFromSliceLeaky(V, a,
        \\{"type":"object","fields":{
        \\ "main":{"type":"ref","format":"test.main"},
        \\ "rows":{"type":"array","items":{"type":"object","fields":{
        \\ "source":{"type":"ref","format":["test.alt","test.main"]},"clip":{"type":"asset"}}}},
        \\ "gain":{"type":"number"}}}
    , .{});
    var draft = try std.json.parseFromSliceLeaky(V, a,
        \\{"format":"cutrans/49","revision":8,"next":20000,"assets":{},"folders":{},"packages":{"tool":"A"},
        \\ "comps":{"1":{"id":1,"title":"test","plugin":"tool","values":{"main":2,"gain":1,"rows":[]}}}}
    , .{});
    const size = 100000;
    var rows = try std.json.Array.initCapacity(a, size);
    for (0..size) |i| rows.appendAssumeCapacity(try j.obj(a, .{ .source = j.int(@intCast(10 + i % 1024)), .clip = j.int(@intCast(2000 + i % 8192)) }));
    draft.object.getPtr("comps").?.object.getPtr("1").?.object.getPtr("values").?.object.getPtr("rows").?.* = V{ .array = rows };
    const s = try Snapshot.fromValue(std.heap.c_allocator, draft, null);
    defer s.release();
    const c = try j.comp(a, s.value, 1);
    var sibling = try j.copy(a, s.value);
    var comps = try j.copy(a, try j.field(s.value, "comps"));
    var changed = try j.copy(a, c);
    var values = try j.copy(a, try j.field(c, "values"));
    try values.object.put(a, "gain", j.int(4));
    try changed.object.put(a, "values", values);
    try comps.object.put(a, "1", changed);
    try sibling.object.put(a, "comps", comps);
    const other = try Snapshot.fromValue(std.heap.c_allocator, sibling, s);
    defer other.release();
    const changed_c = try j.comp(a, other.value, 1);
    var refs: Links.Refs = .{};
    var assets: Links.Assets = .{};
    const t0 = now();
    const first = (try refs.get(a, s, c, spec, "A", 1033)).?;
    const t1 = now();
    try t.expect(try assets.get(a, s, c, spec, "A", 10191) != null);
    const t2 = now();
    var after: Links.Refs = .{};
    try t.expectEqual(first, (try after.get(a, other, changed_c, spec, "A", 1033)).?);
    std.debug.print("\nrows={d}, unique refs=1024, unique assets=8192, first ref={d} ns asset={d} ns\n", .{ size, t1 - t0, t2 - t1 });
    var data: [5][15]i64 = undefined;
    const modes = [_]Mode{ .lists, .unpinned, .pinned, .sibling, .scalar };
    for (0..17) |r| {
        for (0..5) |index| {
            const i = if (r % 2 == 0) index else 4 - index;
            const mode = modes[i];
            const rounds: usize = if (mode == .lists or mode == .unpinned) 1 else 500;
            const pin = if (mode == .unpinned) null else if (mode == .sibling) other else s;
            const object = if (mode == .sibling) changed_c else c;
            const start = now();
            for (0..rounds) |_| {
                var frame = std.heap.ArenaAllocator.init(std.heap.c_allocator);
                defer frame.deinit();
                const scratch = frame.allocator();
                if (mode == .lists) {
                    const v = try j.field(object, "values");
                    const rs = try Schema.references(scratch, spec, v);
                    const clips = try Assets.references(scratch, spec, v);
                    try t.expect(rs.len == size + 1 and clips.len == size);
                    try t.expect(rs[1024].id == 1033 and clips[8191] == 10191);
                } else {
                    var rr: Links.Refs = .{};
                    var aa: Links.Assets = .{};
                    const fmt = (try rr.get(scratch, pin, object, spec, "A", if (mode == .scalar) 2 else 1033)).?;
                    try t.expect(j.has(fmt.*, "test.main"));
                    if (mode != .scalar) try t.expect(try aa.get(scratch, pin, object, spec, "A", 10191) != null);
                }
            }
            const elapsed = now() - start;
            if (r >= 2) data[i][r - 2] = @divTrunc(elapsed, @as(i64, @intCast(rounds)));
        }
    }
    for (modes, 0..) |mode, i| {
        std.mem.sort(i64, &data[i], {}, std.sort.asc(i64));
        std.debug.print("{s} median ns={d} pmin={d} pmax={d}\n", .{ @tagName(mode), data[i][7], data[i][0], data[i][14] });
    }
}
