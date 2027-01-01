//! Run under dev_task with the SDK's packed tests/system/fixtures/demo.rows:
//! CUTRANS_TEST_LLVM=<dylib> CUTRANS_TEST_MODULES_DIR=<cti dir> \
//! zig test src/host/bench.zig -lc -O ReleaseFast --test-filter 'read evidence cost'
const std = @import("std");
const bridge = @import("../execution/bridge.zig");
const Reads = @import("reads.zig").Reads;
const Modules = @import("../registry/modules.zig").Modules;
const j = @import("../values.zig");
const t = std.testing;
const V = j.V;
const S = j.S;

fn env(name: [:0]const u8) !S {
    return std.mem.span(std.c.getenv(name) orelse return error.MissingEnvironment);
}

fn unavailable(_: *anyopaque, _: i64, _: V) anyerror!V {
    return error.UnexpectedRead;
}

fn now() i64 {
    return @intCast(std.Io.Timestamp.now(t.io, .awake).toNanoseconds());
}

test "read evidence cost at 100, 1000 and 10000 rows" {
    var setup = std.heap.ArenaAllocator.init(std.heap.c_allocator);
    defer setup.deinit();
    const a = setup.allocator();
    const dir = std.Io.Dir.cwd();
    var nonce: [12]u8 = undefined;
    t.io.random(&nonce);
    const cache = try a.print("{s}/cost-cache-{x}", .{ try env("CUTRANS_SCRATCH_DIR"), nonce });
    try dir.createDir(t.io, cache, .default_dir);
    defer dir.deleteTree(t.io, cache) catch @panic("test cache cleanup failed");
    var modules = try Modules.init(a, try env("CUTRANS_TEST_LLVM"), cache);
    defer modules.deinit();
    const package = try a.print("{s}/demo.rows.cti", .{try env("CUTRANS_TEST_MODULES_DIR")});
    _ = try modules.install(try dir.readFileAlloc(t.io, package, a, .unlimited));
    try modules.require("demo.rows");
    const args = try j.obj(a, .{ .source = j.string("r0"), .destination = j.string("r1") });
    const rounds = 35;
    for ([_]usize{ 100, 1000, 10000 }) |size| {
        var rows = try std.json.Array.initCapacity(a, size);
        for (0..size) |index| {
            const key = j.string(try a.print("r{d}", .{index}));
            rows.appendAssumeCapacity(try j.obj(a, .{ .@"$id" = key, .name = key, .level = V{ .float = 0.5 } }));
        }
        const values = try j.obj(a, .{ .rows = V{ .array = rows }, .factor = V{ .float = 0.5 } });
        const comp = try j.obj(a, .{ .id = j.int(1), .plugin = j.string("demo.rows"), .values = values });
        const snap = try j.obj(a, .{ .comps = try j.obj(a, .{ .@"1" = comp }) });
        var edited = try j.clone(a, snap);
        const other = edited.object.getPtr("comps").?.object.getPtr("1").?.object.getPtr("values").?.object.getPtr("rows").?.array.items;
        other[size - 1].object.getPtr("name").?.* = j.string("renamed");
        for ([_]S{ "ct_render", "ct_action" }) |entry| {
            const bulk = j.eq(entry, "ct_render");
            const fnptr = try modules.symbol("demo.rows", entry);
            var base: [rounds]i64 = undefined;
            var traced: [rounds]i64 = undefined;
            var checked: [rounds]i64 = undefined;
            var facts: usize = 0;
            var retained: usize = 0;
            for (0..rounds + 5) |round| {
                for (0..2) |step| {
                    const enabled = (round + step) % 2 == 0;
                    var frame = std.heap.ArenaAllocator.init(std.heap.c_allocator);
                    defer frame.deinit();
                    var evidence = std.heap.ArenaAllocator.init(std.heap.c_allocator);
                    defer evidence.deinit();
                    const scratch = frame.allocator();
                    var reads = Reads{ .a = evidence.allocator(), .base = snap, .id = 1, .modules = &modules };
                    const ctx = bridge.Context{ .user = &reads, .read = unavailable, .trace = if (enabled) Reads.capture else null };
                    const start = now();
                    const output = try bridge.invoke(scratch, ctx, fnptr, entry, values, j.empty, if (bulk) null else "copy", args);
                    const stop = now();
                    if (bulk) {
                        try t.expectEqual(@as(f64, @floatFromInt(size)) / 2.0, output.object.get("sum").?.float);
                    } else {
                        try t.expectEqual(0.25, output.object.get("rows").?.array.items[1].object.get("level").?.float);
                    }
                    if (!enabled) {
                        if (round >= 5) base[round - 5] = stop - start;
                        continue;
                    }
                    var detail: ?S = null;
                    const verify_start = now();
                    try reads.verify(scratch, edited, &detail);
                    const verify_end = now();
                    if (round >= 5) {
                        traced[round - 5] = stop - start;
                        checked[round - 5] = verify_end - verify_start;
                    }
                    facts = reads.inputs.count();
                    retained = evidence.queryCapacity();
                }
            }
            std.mem.sort(i64, &base, {}, std.sort.asc(i64));
            std.mem.sort(i64, &traced, {}, std.sort.asc(i64));
            std.mem.sort(i64, &checked, {}, std.sort.asc(i64));
            const med = rounds / 2;
            std.debug.print("\n{s} rows={d} count={d} evidenceBytes={d} medianNs(off,on,verify)={d},{d},{d} p95Ns(off,on,verify)={d},{d},{d}", .{ entry, size, facts, retained, base[med], traced[med], checked[med], base[33], traced[33], checked[33] });
        }
    }
    std.debug.print("\n", .{});
}
