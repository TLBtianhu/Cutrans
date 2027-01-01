//! Decoders and tables that a paused picture can use again. Every state keeps
//! evidence of what it was computed from, one composition at a time. Moving a
//! fader drops the mixer's own state and leaves the decoder below it alone.
//!
//! Nothing here is part of the work. A lane may be dropped at any moment, and
//! the next evaluation then starts from the same empty state as before.
const std = @import("std");
const j = @import("../values.zig");
const pool_file = @import("../execution/bridge_pool.zig");
const reads_file = @import("../editing/reads.zig");
const Modules = @import("../registry/modules.zig").Modules;
const Snapshot = @import("../environment/store.zig").Snapshot;
const heap = std.heap.c_allocator;
const A = j.A;
const S = j.S;
const V = j.V;

fn digest(h: *std.hash.Wyhash, v: V) void {
    h.update(&.{@backingInt(std.meta.activeTag(v))});
    switch (v) {
        .null => {},
        .bool => |b| h.update(&.{@intFromBool(b)}),
        .integer => |n| h.update(std.mem.asBytes(&n)),
        .float => |n| h.update(std.mem.asBytes(&n)),
        .string, .number_string => |s| {
            h.update(std.mem.asBytes(&s.len));
            h.update(s);
        },
        .array => |list| {
            h.update(std.mem.asBytes(&list.items.len));
            for (list.items) |x| digest(h, x);
        },
        .object => |map| {
            const n = map.count();
            h.update(std.mem.asBytes(&n));
            for (map.keys(), map.values()) |key, x| {
                h.update(std.mem.asBytes(&key.len));
                h.update(key);
                digest(h, x);
            }
        },
    }
}

fn mark(v: V) [2]u64 {
    var out: [2]u64 = undefined;
    for (&out, [_]u64{ 0x9e37_79b9_7f4a_7c15, 0x51_7cc1_b727_220a }) |*x, seed| {
        var h = std.hash.Wyhash.init(seed);
        digest(&h, v);
        x.* = h.final();
    }
    return out;
}

const Evidence = struct {
    arena: std.heap.ArenaAllocator = .init(heap),
    inputs: std.StringArrayHashMapUnmanaged(Known) = .empty,
    used: u64 = 0,
    has_packages: bool = false,

    const Known = struct { input: reads_file.Input, mark: [2]u64 };

    fn create() !*Evidence {
        const e = try heap.create(Evidence);
        e.* = .{};
        return e;
    }

    fn destroy(e: *Evidence) void {
        e.arena.deinit();
        heap.destroy(e);
    }

    fn put(e: *Evidence, key: S, known: Known) !void {
        if (e.inputs.contains(key)) return;
        const a = e.arena.allocator();
        var copy = known;
        if (known.input.kind == .package) e.has_packages = true;
        copy.input.path = try a.dupe(u8, known.input.path);
        if (known.input.params != .null) copy.input.params = try j.clone(a, known.input.params);
        try e.inputs.put(a, try a.dupe(u8, key), copy);
    }
};

/// One editing space. All its observers share decoders, because a state is
/// named by the composition that owns it and not by who happens to look.
pub const Lane = struct {
    cache: pool_file.Cache = .{},
    evidence: std.StringArrayHashMapUnmanaged(*Evidence) = .empty,
    /// The snapshot the evidence was last checked against. Retained so that
    /// an unchanged composition can be recognized by its address alone.
    base: ?*Snapshot = null,
    clock: u64 = 0,
    open: bool = false,

    pub fn deinit(lane: *Lane) void {
        lane.clear();
        lane.evidence.deinit(heap);
    }

    pub fn clear(lane: *Lane) void {
        lane.cache.deinit();
        for (lane.evidence.keys(), lane.evidence.values()) |key, e| {
            e.destroy();
            heap.free(key);
        }
        lane.evidence.clearRetainingCapacity();
        if (lane.base) |s| s.release();
        lane.base = null;
        lane.open = false;
    }

    fn drop(lane: *Lane, key: S) void {
        const entry = lane.evidence.fetchSwapRemove(key) orelse return;
        entry.value.destroy();
        heap.free(entry.key);
    }

    // The same values object in both snapshots means no field below it moved.
    fn unchanged(lane: *Lane, snapshot: V, id: i64) bool {
        const base = lane.base orelse return false;
        var buf: [32]u8 = undefined;
        const key = std.fmt.bufPrint(&buf, "{d}", .{id}) catch return false;
        const old = j.get(j.get(base.value, "comps") orelse return false, key) orelse return false;
        const new = j.get(j.get(snapshot, "comps") orelse return false, key) orelse return false;
        const x = j.get(old, "values") orelse return false;
        const y = j.get(new, "values") orelse return false;
        return x == .object and y == .object and x.object.count() == y.object.count() and x.object.count() != 0 and
            x.object.values().ptr == y.object.values().ptr;
    }

    fn valid(lane: *Lane, a: A, snapshot: V, modules: *Modules, e: *const Evidence) bool {
        const same = if (lane.base) |head| head.value.object.values().ptr == snapshot.object.values().ptr else false;
        if (same and !e.has_packages) return true;
        var check = reads_file.Check{ .a = a, .pinned = lane.base };
        for (e.inputs.values()) |known| {
            if (same and known.input.kind != .package) continue;
            if (known.input.kind != .asset and known.input.kind != .package and lane.unchanged(snapshot, known.input.id)) continue;
            const now = check.observe(known.input, snapshot, modules) catch return false;
            if (!std.mem.eql(u64, &known.mark, &mark(now))) return false;
        }
        return true;
    }

    /// Move the states that still hold into this evaluation. The caller must
    /// finish or fail before another evaluation may start on this lane.
    pub fn begin(lane: *Lane, a: A, snapshot: V, modules: *Modules, pool: *pool_file.Pool) void {
        lane.open = true;
        lane.clock += 1;
        {
            var i = lane.evidence.count();
            while (i > 0) {
                i -= 1;
                const key = lane.evidence.keys()[i];
                if (lane.valid(a, snapshot, modules, lane.evidence.values()[i])) continue;
                _ = lane.cache.pool.states.remove(key);
                lane.drop(key);
            }
        }
        lane.cache.restore(pool, a);
    }

    /// Capture inputs of reused state before it can be evicted. Every result
    /// owns its complete evidence even if the state expires in finish().
    pub fn inherit(lane: *Lane, key: S, reads: *reads_file.Reads) !void {
        const saved = lane.evidence.get(key) orelse return;
        for (saved.inputs.keys(), saved.inputs.values()) |name, known| try reads.remember(name, known.input);
    }

    /// Once the plugin has returned we know whether it actually kept state.
    /// Parent/child propagation and memo hits use the very same read sets.
    pub fn remember(lane: *Lane, key: S, pool: *const pool_file.Pool, reads: *const reads_file.Reads) !void {
        if (!pool.states.contains(key)) return;
        const slot = try lane.evidence.getOrPut(heap, key);
        if (!slot.found_existing) {
            errdefer _ = lane.evidence.swapRemove(key);
            slot.key_ptr.* = try heap.dupe(u8, key);
            errdefer heap.free(slot.key_ptr.*);
            slot.value_ptr.* = try Evidence.create();
        }
        const saved = slot.value_ptr.*;
        saved.used = lane.clock;
        var check = reads_file.Check{ .a = reads.a, .pinned = reads.pinned };
        for (reads.inputs.keys(), reads.inputs.values()) |name, input| {
            if (saved.inputs.getPtr(name)) |known| {
                if (input.mask & ~known.input.mask != 0) {
                    known.input.mask |= input.mask;
                    known.mark = mark(try check.observe(known.input, reads.base, reads.modules));
                }
                continue;
            }
            try saved.put(name, .{ .input = input, .mark = mark(try check.observe(input, reads.base, reads.modules)) });
        }
    }

    const budget = 384 * 1024 * 1024;

    /// Take the states back. Only a picture of the committed head can vouch
    /// for whole compositions by address. After a private preview every mark
    /// is compared again, so nothing from a cancelled stroke survives it.
    pub fn finish(lane: *Lane, pool: *pool_file.Pool, head: *Snapshot, shown: V) void {
        if (!lane.open) return;
        lane.open = false;
        // Evidence without a state protects nothing.
        var i = lane.evidence.count();
        while (i > 0) {
            i -= 1;
            const key = lane.evidence.keys()[i];
            // A plugin may ask a different question for every sample. Bound
            // what one state can make us remember.
            if (lane.evidence.values()[i].arena.queryCapacity() > 1024 * 1024) _ = pool.states.remove(key);
            if (!pool.states.contains(key)) lane.drop(key);
        }
        while (pool.states.count() != 0 and cost(pool) > budget) {
            var oldest: ?usize = null;
            for (lane.evidence.values(), 0..) |e, k| {
                if (oldest == null or e.used < lane.evidence.values()[oldest.?].used) oldest = k;
            }
            const key = lane.evidence.keys()[oldest orelse break];
            _ = pool.states.remove(key);
            lane.drop(key);
        }
        lane.cache.capture(pool);
        if (lane.cache.pool.states.count() == 0) return lane.clear();
        const old = lane.base;
        const committed = shown.object.values().ptr == head.value.object.values().ptr;
        lane.base = if (committed) head.retain() else null;
        if (old) |s| s.release();
    }

    /// Bytes held by handles that some state still names.
    fn cost(pool: *const pool_file.Pool) usize {
        var total: usize = 0;
        var it = pool.states.valueIterator();
        while (it.next()) |value| total +|= held(pool, value.*);
        return total;
    }

    fn held(pool: *const pool_file.Pool, v: V) usize {
        var total: usize = 0;
        switch (v) {
            .object => |map| for (map.values()) |x| {
                total +|= held(pool, x);
            },
            .array => |list| for (list.items) |x| {
                total +|= held(pool, x);
            },
            .number_string => if (pool.lookup(v)) |leaf| if (leaf == .resource) {
                total +|= leaf.resource.cost;
            },
            else => {},
        }
        return total;
    }
};

pub const Warm = struct {
    lanes: std.StringArrayHashMapUnmanaged(*Lane) = .empty,

    pub fn deinit(self: *Warm) void {
        self.clear();
        self.lanes.deinit(heap);
    }

    /// Call before any package leaves the registry. A handle's release code
    /// lives in that package.
    pub fn clear(self: *Warm) void {
        for (self.lanes.keys(), self.lanes.values()) |key, item| {
            item.deinit();
            heap.destroy(item);
            heap.free(key);
        }
        self.lanes.clearRetainingCapacity();
    }

    pub fn close(self: *Warm, space: S) void {
        const entry = self.lanes.fetchOrderedRemove(space) orelse return;
        entry.value.deinit();
        heap.destroy(entry.value);
        heap.free(entry.key);
    }

    /// Null while the same lane is already evaluating, for example when an
    /// action inside a preview asks for a picture of its own.
    pub fn lane(self: *Warm, space: S) ?*Lane {
        if (self.lanes.get(space)) |known| return if (known.open) null else known;
        if (self.lanes.count() >= 2) self.close(self.lanes.keys()[0]);
        const next = heap.create(Lane) catch return null;
        next.* = .{};
        const key = heap.dupe(u8, space) catch {
            heap.destroy(next);
            return null;
        };
        self.lanes.put(heap, key, next) catch {
            heap.free(key);
            heap.destroy(next);
            return null;
        };
        return next;
    }
};

test "marks follow content, not the order of evaluation or the address" {
    const t = std.testing;
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const x = try std.json.parseFromSliceLeaky(V, a, "{\"a\":[1,2,\"x\"],\"b\":{\"c\":true}}", .{});
    const y = try j.clone(a, x);
    try t.expectEqual(mark(x), mark(y));
    y.object.getPtr("a").?.array.items[1] = .{ .integer = 3 };
    try t.expect(!std.meta.eql(mark(x), mark(y)));
}

test "a frame keeps inherited inputs after its decoder is evicted at the budget" {
    const t = std.testing;
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const snap = try std.json.parseFromSliceLeaky(V, a,
        \\{"revision":1,"comps":{"1":{"plugin":"sample","values":{"src":8}}}}
    , .{});
    var modules: Modules = undefined;
    var shell = Snapshot{ .arena = .init(t.allocator), .value = snap };
    var pool = pool_file.Pool{};
    defer pool.deinit();
    var lane = Lane{};
    defer lane.deinit();
    lane.begin(a, snap, &modules, &pool);
    var evidence = reads_file.Reads{ .a = a, .base = snap, .id = 1, .modules = &modules };
    // No plugin required. Use the same immutable evidence and state record
    // paths as the bridge. The cost is a declaration, not an allocation.
    var token: u8 = 0;
    const res = try pool.own(a, "decoder", &token, 1, null, null);
    try pool.saveState(a, "1", try pool.put(a, .{ .resource = res }));
    try evidence.remember("src", .{ .id = 1, .path = "/src", .kind = .field });
    try lane.remember("1", &pool, &evidence);
    lane.finish(&pool, &shell, snap);
    try t.expectEqual(1, lane.evidence.count());
    pool.deinit();

    var new_snap = try j.copy(a, snap);
    try new_snap.object.put(a, "revision", j.int(2));
    lane.begin(a, new_snap, &modules, &pool);
    var frame = reads_file.Reads{ .a = a, .base = new_snap, .id = 1, .modules = &modules };
    try lane.inherit("1", &frame);
    try t.expectEqual(1, frame.inputs.count());
    pool.resources.?.cost = Lane.budget + 1;
    lane.finish(&pool, &shell, new_snap);
    try t.expectEqual(0, lane.evidence.count());
    var detail: ?S = null;
    var after = try j.clone(a, new_snap);
    after.object.getPtr("comps").?.object.getPtr("1").?.object.getPtr("values").?.object.getPtr("src").?.* = j.int(9);
    try t.expectError(error.StaleInput, frame.verify(a, after, &detail));
    try t.expectEqual(1, shell.refs.load(.acquire));
}
