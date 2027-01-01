//! Staged history for one evaluation. Readers see only completed renders.
//! Results own the memory and charge their usual ledger.
const std = @import("std");
const j = @import("../values.zig");
const results = @import("../evaluation/projection_cache.zig");
const Reads = @import("../editing/reads.zig").Reads;
const Pool = @import("../execution/bridge_pool.zig").Pool;

/// One observation owns this log. Copy the plugin's key during the call,
/// before the plugin can overwrite a stack buffer or return to its caller.
pub const Log = struct {
    events: std.json.Array,
    truncated: bool = false,

    pub const Reason = enum {
        notFound,
        allInvalid,
        dependencyMismatch,
        disabled,
        draft,
        ephemeral,
        cancelled,
        background,
        untracked,
        batchFull,
        tooManyInputs,
        memory,
        unavailable,
    };
    const Event = struct {
        op: enum { restore, checkpoint } = .restore,
        status: enum { hit, invalid, miss, staged, skipped },
        reason: ?Reason = null,
        position: ?u64 = null,
        bytes: usize = 0,
    };

    pub fn add(log: *Log, id: i64, key: j.S, at: u64, event: Event) void {
        if (log.truncated) return;
        if (log.events.items.len >= 128) {
            log.truncated = true;
            return;
        }
        // Diagnostics may be dropped; never change the restore/offer result.
        log.append(id, key, at, event) catch {
            log.truncated = true;
        };
    }

    fn append(log: *Log, id: i64, key: j.S, at: u64, event: Event) !void {
        const a = log.events.allocator;
        try log.events.append(try j.obj(a, .{
            .id = j.int(id),
            .key = j.string(try a.dupe(u8, key)),
            .op = j.string(@tagName(event.op)),
            .at = j.string(try a.print("{d}", .{at})),
            .position = if (event.position) |pos| j.string(try a.print("{d}", .{pos})) else j.V.null,
            .bytes = j.int(@intCast(event.bytes)),
            .status = j.string(@tagName(event.status)),
            .reason = if (event.reason) |why| j.string(@tagName(why)) else j.V.null,
        }));
    }
};

pub const Batch = struct {
    points: std.ArrayList(results.Point) = .empty,

    pub fn offer(b: *Batch, cache: *results.Cache, key: j.S, at: u64, bytes: j.S, reads: *const Reads, pool: *const Pool) bool {
        b.stage(cache, key, at, bytes, reads, pool) catch return false;
        return true;
    }

    pub fn stage(b: *Batch, cache: *results.Cache, key: j.S, at: u64, bytes: j.S, reads: *const Reads, pool: *const Pool) !void {
        if (b.points.items.len >= 32) return error.BatchFull;
        try b.points.ensureUnusedCapacity(reads.a, 1);
        b.points.appendAssumeCapacity(try cache.preparePoint(key, at, bytes, reads, pool));
    }

    pub fn finish(b: *Batch, cache: ?*results.Cache) void {
        if (cache) |dest| {
            for (b.points.items) |point| dest.publishPoint(point);
        } else {
            for (b.points.items) |point| point.release();
        }
        b.points.clearRetainingCapacity();
    }
};

test "unpublished history is private, stale cursor falls back and preserves only the correct reads" {
    const t = std.testing;
    const before = results.available();
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const cache = (try results.Cache.create()) orelse return error.SkipZigTest;
    var writer: Pool = .{};
    defer writer.deinit();
    var reader: Pool = .{};
    defer reader.deinit();
    var batch: Batch = .{};
    defer batch.finish(null);
    var modules: @import("../registry/modules.zig").Modules = undefined; // No package reads in this fixture.
    const snapshot = try j.obj(a, .{ .comps = try j.obj(a, .{ .@"1" = try j.obj(a, .{ .values = try j.obj(a, .{ .x = j.int(7), .y = j.int(9) }) }) }) });
    var original = Reads{ .id = 1, .modules = &modules, .base = snapshot, .a = a };
    var untouched = original;
    var found: u64 = undefined;
    try t.expect(batch.offer(cache, "run", 99, "aborted", &original, &writer));
    try t.expect(before > results.available());
    try t.expect(try cache.recoverPoint("run", 99, &found, &untouched, &reader, null) == null);
    batch.finish(null);
    try t.expectEqual(before, results.available());

    try original.observe(1, "/x", .presence);
    var bytes = "first".*;
    try t.expect(batch.offer(cache, "run", 10, &bytes, &original, &writer));
    @memset(&bytes, 0);
    try original.observe(1, "/y", .presence);
    try t.expect(batch.offer(cache, "run", 20, "second", &original, &writer));
    batch.finish(cache);
    try t.expect(try cache.lookup(j.string("run"), &untouched, &reader) == null);
    try t.expect(try cache.recoverPoint("run", 9, &found, &untouched, &reader, null) == null);
    const later = (try cache.recoverPoint("run", 99, &found, &untouched, &reader, null)).?;
    try t.expectEqual(20, found);
    try t.expectEqualStrings("second", reader.data(later).?);

    var revised = try j.clone(a, snapshot);
    _ = revised.object.getPtr("comps").?.object.getPtr("1").?.object.getPtr("values").?.object.swapRemove("y");
    var restored = Reads{ .id = 1, .modules = &modules, .base = revised, .a = a };
    var log = Log{ .events = std.json.Array.init(a) };
    const earlier = (try cache.recoverPoint("run", 99, &found, &restored, &reader, &log)).?;
    try t.expectEqual(2, log.events.items.len);
    const invalid = log.events.items[0];
    const hit = log.events.items[1];
    try t.expectEqualStrings("invalid", try j.str(invalid, "status"));
    try t.expectEqualStrings("dependencyMismatch", try j.str(invalid, "reason"));
    try t.expectEqualStrings("20", try j.str(invalid, "position"));
    try t.expectEqualStrings("hit", try j.str(hit, "status"));
    try t.expectEqualStrings("10", try j.str(hit, "position"));
    try t.expectEqual(5, (try j.field(hit, "bytes")).integer);
    try t.expectEqual(10, found);
    try t.expectEqual(1, restored.inputs.count());
    var detail: ?j.S = null;
    try restored.verify(a, snapshot, &detail);
    var changed = try j.clone(a, snapshot);
    _ = changed.object.getPtr("comps").?.object.getPtr("1").?.object.getPtr("values").?.object.swapRemove("x");
    try t.expectError(error.StaleInput, restored.verify(a, changed, &detail));

    const held = results.available();
    cache.release();
    try t.expectEqual(held, results.available());
    try t.expectEqualStrings("first", reader.data(earlier).?);
    reader.deinit();
    try t.expectEqual(before, results.available());
}

test "same cursor and root with a different implementation of a dependency cannot resume" {
    const t = std.testing;
    const registry = @import("../registry/modules.zig");
    const manifest = @import("../registry/modules_manifest.zig");
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const cache = (try results.Cache.create()) orelse return error.SkipZigTest;
    defer cache.release();
    var pool: Pool = .{};
    defer pool.deinit();
    var modules = registry.Modules{ .a = a, .runtime = undefined, .cache_dir = "" }; // declarations only
    defer modules.drop("base");
    defer modules.drop("producer");
    const declarations = [_]j.S{
        \\{"abi":46,"name":"producer","title":"Output","requires":["base"],"formats":{"producer.out":{}}}
        ,
        \\{"abi":46,"name":"base","title":"First","formats":{"base.v":{}}}
        ,
        \\{"abi":46,"name":"base","title":"Second","formats":{"base.v":{}}}
        ,
    };
    const snapshot = try j.obj(a, .{ .comps = try j.obj(a, .{ .@"1" = try j.obj(a, .{ .values = j.empty, .plugin = j.string("producer") }) }) });
    var reads = Reads{ .id = 1, .modules = &modules, .base = snapshot, .a = a };
    try reads.owner(1);
    var position: u64 = undefined;
    for (declarations, 0..) |raw, i| {
        const box = try std.json.Stringify.valueAlloc(a, .{
            .manifest = raw,
            .bitcode = "",
            .sha256 = &std.fmt.bytesToHex(manifest.bodyDigest(raw, ""), .lower),
        }, .{});
        var why: registry.Why = .{};
        const item = try registry.Installed.read(box, &why);
        defer item.release();
        try modules.swap(item);
        if (i == 1) {
            cache.publishPoint(try cache.preparePoint("sample", 42, "state", &reads, &pool));
            try t.expect(try cache.recoverPoint("sample", 42, &position, &reads, &pool, null) != null);
        }
    }
    try t.expect(try cache.recoverPoint("sample", 42, &position, &reads, &pool, null) == null);
}
