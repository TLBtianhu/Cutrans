//! Uses the same independent .cti fixtures and LLVM runtime as modules_test.
const std = @import("std");
const t = std.testing;
const eval = @import("evaluate.zig");
const Reads = @import("../editing/reads.zig").Reads;
const Modules = @import("../registry/modules.zig").Modules;
const schema = @import("../editing/schema.zig");
const j = @import("../values.zig");
const V = j.V;
const S = j.S;
const A = j.A;

fn env(name: [:0]const u8) !S {
    return std.mem.span(std.c.getenv(name) orelse return error.SkipZigTest);
}

fn comp(a: A, m: *Modules, id: i64, name: S, input: ?V) !V {
    const spec = try j.field(m.manifest(name) orelse return error.MissingPackage, "schema");
    return j.obj(a, .{
        .id = j.int(id),
        .plugin = j.string(name),
        .values = try schema.normalize(a, spec, input),
    });
}

fn saw(e: *Reads, id: i64, path: S, kind: @FieldType(@import("../editing/reads.zig").Input, "kind")) bool {
    for (e.inputs.values()) |input| if (input.id == id and input.kind == kind and j.eq(input.path, path)) return true;
    return false;
}

test "projection, player and editor use one graph without sharing logic with a viewer" {
    const runtime = try env("CUTRANS_TEST_LLVM");
    const dir = try env("CUTRANS_TEST_MODULES_DIR");
    const scratch = try env("CUTRANS_SCRATCH_DIR");
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var nonce: [12]u8 = undefined;
    t.io.random(&nonce);
    const cache = try a.print("{s}/evaluation-{x}", .{ scratch, nonce });
    const cwd = std.Io.Dir.cwd();
    try cwd.createDir(t.io, cache, .default_dir);
    defer cwd.deleteTree(t.io, cache) catch @panic("test cache cleanup failed");
    var modules = try Modules.init(a, runtime, cache);
    defer modules.deinit();
    for ([_]S{ "demo.dial", "demo.scale", "demo.readout", "demo.rows" }) |name| {
        const path = try a.print("{s}/{s}.cti", .{ dir, name });
        try t.expectEqualStrings(name, try modules.install(try cwd.readFileAlloc(t.io, path, a, .unlimited)));
    }
    var comps = j.empty;
    const dial = try comp(a, &modules, 1, "demo.dial", null);
    try comps.object.put(a, "1", dial);
    try comps.object.put(a, "2", try comp(a, &modules, 2, "demo.readout", try j.obj(a, .{ .source = j.int(1) })));
    const rows = try comp(a, &modules, 3, "demo.rows", null);
    try comps.object.put(a, "3", rows);
    const snap = try j.obj(a, .{ .revision = j.int(10), .comps = comps, .assets = j.empty });
    var detail: ?S = null;
    var evidence = Reads{ .a = a, .id = 0, .base = snap, .modules = &modules };
    var graph = eval.Graph{
        .a = a,
        .modules = &modules,
        .snapshot = snap,
        .detail = &detail,
        .scope = eval.Scope.tracking(&evidence),
    };
    defer graph.deinit();
    errdefer std.debug.print("plugin: {s}\n", .{detail orelse modules.diagnostic});
    try t.expectEqual(4, (try graph.verify()).object.count());
    const report = try graph.observation(2, j.empty);
    try t.expectEqual(25, try j.number(try j.field(try j.field(report, "value"), "percent")));
    try t.expect(saw(&evidence, 1, "", .exists) and saw(&evidence, 2, "", .exists));
    try t.expect(saw(&evidence, 2, "1", .ref));
    // A constant target in plugin code may have no /source field read.
    // Its membership check must still detect removal in a private draft.
    var membership = Reads{ .a = a, .id = 2, .base = snap, .modules = &modules };
    try membership.connection(2, 1, false);
    const draft = try j.clone(a, snap);
    var input = try j.field(try j.comp(a, draft, 2), "values");
    try membership.verify(a, draft, &detail);
    input.object.getPtr("source").?.* = j.int(0);
    try t.expectError(error.StaleInput, membership.verify(a, draft, &detail));
    detail = null;
    // Same composition and time as the nested read. A different format
    // argument must miss, and spelling out the default must hit.
    const direct = try graph.observation(1, j.empty);
    try t.expectEqual(0.25, (try j.field(try j.field(direct, "value"), "reading")).float);
    evidence.inputs.clearRetainingCapacity();
    const same = try graph.observation(1, try j.obj(a, .{ .unit = j.string("fraction") }));
    try t.expectEqual((try j.field(direct, "value")).object.values().ptr, (try j.field(same, "value")).object.values().ptr);
    try t.expect(saw(&evidence, 1, "/amount", .field)); // memo hits inherit their reads
    const req = try j.obj(a, .{ .width = j.int(8), .height = j.int(4) });
    // Comparing two observers needs only their pixels. Neither graph
    // installs a codec or requests a particular delivery encoding.
    var player_raw = eval.media.Raw{};
    defer player_raw.deinit();
    var raw = eval.media.Raw{};
    defer raw.deinit();
    graph.raw = &player_raw;
    const player = try graph.play(1, req, "demo.dial");
    graph.raw = &raw;
    const plain = try graph.draw(1, req, "demo.dial/main", try j.obj(a, .{ .guides = V{ .bool = false } }));
    try t.expect(j.get(player, "image") == null and j.get(plain, "image") == null);
    try t.expectEqual(8 * 4 * 4, player_raw.image.?.rgba.len);
    try t.expectEqualSlices(u8, player_raw.image.?.rgba, raw.image.?.rgba);
    try t.expectEqualStrings("fraction", try j.str(try j.field(plain, "request"), "unit"));
    try t.expectEqual(10, try j.number(try j.field(plain, "revision")));
    try t.expectError(error.PlayerFormatMismatch, graph.play(3, req, "demo.dial"));
    try t.expectError(error.EditorTargetMismatch, graph.draw(3, req, "demo.dial/main", j.empty));
    try t.expectError(error.ReadOnlyEditor, graph.interact(3, req, "demo.rows/main", j.empty, j.empty, j.empty));

    const guides = try graph.draw(1, req, "demo.dial/main", j.empty);
    try t.expect(j.get(guides, "image") == null);
    try t.expectEqualSlices(u8, &.{ 255, 216, 99, 255 }, raw.image.?.rgba[16..20]);
    const down = try j.obj(a, .{ .phase = j.string("down"), .width = j.int(8), .x = j.int(1) });
    const first = try graph.interact(1, req, "demo.dial/main", j.empty, down, j.empty);
    const up = try j.obj(a, .{ .phase = j.string("up"), .width = j.int(8), .x = j.int(6) });
    const last = try graph.interact(1, req, "demo.dial/main", j.empty, up, try j.field(first, "gesture"));
    try t.expectEqual(0.75, (try j.field(try j.field(last, "values"), "amount")).float);
    try t.expectEqual(0.25, (try j.field(try j.field(try graph.observation(1, j.empty), "value"), "fraction")).float);

    _ = try graph.observation(3, j.empty);
    try t.expect(saw(&evidence, 3, "", .exists) and saw(&evidence, 3, "/rows/0", .position));
    try t.expect(saw(&evidence, 3, "/rows/0/level", .field));
    evidence.inputs.clearRetainingCapacity();
    const args = try j.obj(a, .{ .source = j.string("a"), .destination = j.string("b") });
    _ = try graph.action(rows, "copy", args, j.empty);
    try t.expect(saw(&evidence, 3, "/factor", .field) and saw(&evidence, 3, "/rows/@a/level", .field));
    try t.expect(!saw(&evidence, 3, "/rows/@b/level", .field));
    try t.expect(!saw(&evidence, 3, "/rows/0", .position));
    graph.scope.?.background = true;
    try t.expectError(error.NotBackgroundAction, graph.checkAction(rows, "copy", args, j.empty));

    // The producer and the player must share one operation's evidence, but
    // the next action must not inherit any reads from that presentation.
    var observed = Reads{ .a = a, .id = 0, .base = snap, .modules = &modules };
    var player_graph = eval.Graph{
        .a = a,
        .modules = &modules,
        .snapshot = snap,
        .detail = &detail,
        .raw = &player_raw,
        .scope = eval.Scope.tracking(&observed),
    };
    defer player_graph.deinit();
    _ = try player_graph.play(1, req, "demo.dial");
    try t.expect(observed.inputs.count() != 0);
    var edited = Reads{ .a = a, .id = 3, .base = snap, .modules = &modules };
    var action_graph = eval.Graph{
        .a = a,
        .modules = &modules,
        .snapshot = snap,
        .detail = &detail,
        .scope = eval.Scope.tracking(&edited),
    };
    defer action_graph.deinit();
    _ = try action_graph.action(rows, "copy", args, j.empty);
    var changed = try j.clone(a, snap);
    changed.object.getPtr("revision").?.* = j.int(11);
    var changed_values = try j.field(try j.comp(a, changed, 1), "values");
    changed_values.object.getPtr("amount").?.* = .{ .float = 0.75 };
    try t.expectError(error.StaleInput, observed.verify(a, changed, &detail));
    detail = null;
    try edited.verify(a, changed, &detail);
    var changed_rows = try j.field(try j.field(try j.comp(a, changed, 3), "values"), "rows");
    changed_rows.array.items[1].object.getPtr("level").?.* = .{ .float = 0.5 };
    try edited.verify(a, changed, &detail);
    changed_rows.array.items[0].object.getPtr("level").?.* = .{ .float = 0.1 };
    try t.expectError(error.StaleInput, edited.verify(a, changed, &detail));
}
