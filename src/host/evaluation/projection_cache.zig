//! Immutable, owned samples for independent readers of one editing space.
//! Keep the proof with the bytes. In particular, a hit in a lower node must
//! not hide its inputs from a cached parent or from an outstanding gesture.
//! Never store a draft, a native handle, a decoder, or a borrowed CTV here.
const std = @import("std");
const j = @import("../values.zig");
const equal = @import("../editing/merge.zig").equal;
const r = @import("../editing/reads.zig");
const Pool = @import("../execution/bridge_pool.zig").Pool;
const Modules = @import("../registry/modules.zig").Modules;
const heap = std.heap.c_allocator;
const S = j.S;
const V = j.V;
const slots = 96;
const limit = 96 * 1024 * 1024;

const process_limit = limit * 3;
const block_min = Pool.shared_min;
const Counter = std.atomic.Value(usize);
const accounting = @import("../execution/memory.zig");
const Budget = accounting.Budget;
const storage = @import("../execution/storage.zig");
var charged: Budget = .{};
var table = Counter.init(0);
var shared = Counter.init(0);

// Registration keeps only a link. Final destruction unlinks under this
// mutex before touching any state visible to a pressure pass. The only
// nested lock is the short table lock, never a session, worker or driver.
const sync_io = std.Io.Threaded.global_single_threaded.io();
var registry: std.Io.Mutex = .init;
var tables: std.DoublyLinkedList = .{};
var listeners: std.DoublyLinkedList = .{};
var constrained = std.atomic.Value(u8).init(0);
var resume_at = std.atomic.Value(u64).init(0);

pub const Pressure = enum(u8) { warning = 1, critical = 2 };

/// A worker owns its private cache. Post the strongest outstanding request
/// and wake the worker even when its owner has stopped presenting frames.
pub const PressureNotice = struct {
    node: std.DoublyLinkedList.Node = .{},
    level: std.atomic.Value(u8) = .init(0),
    wake: std.Io.Event = .unset,
    io: std.Io,

    pub fn register(n: *PressureNotice) void {
        registry.lockUncancelable(sync_io);
        defer registry.unlock(sync_io);
        listeners.append(&n.node);
    }

    pub fn unregister(n: *PressureNotice) void {
        registry.lockUncancelable(sync_io);
        defer registry.unlock(sync_io);
        listeners.remove(&n.node);
    }

    pub fn take(n: *PressureNotice) ?Pressure {
        const level = n.level.swap(0, .acq_rel);
        return if (level == 0) null else @fromBackingInt(@intCast(level));
    }
};

pub fn systemPressure(level: ?Pressure) void {
    constrained.store(if (level) |value| @backingInt(value) else 0, .release);
}

pub fn retentionAllowed() bool {
    return constrained.load(.acquire) != @backingInt(Pressure.critical);
}

pub fn predictionsAllowed() bool {
    if (constrained.load(.acquire) != 0) return false;
    const after = resume_at.load(.acquire);
    return after == 0 or clock() >= after;
}

/// One manual request backs off for two seconds. An OS notification owns
/// the pause until normal pressure returns. Only the index references are
/// removed here. An outstanding delivery or reader retains its own reference.
pub fn pressure(level: Pressure) usize {
    var retired: ?*Entry = null;
    registry.lockUncancelable(sync_io);
    if (constrained.load(.acquire) == 0) resume_at.store(clock() +| 2 * std.time.ns_per_s, .release);
    var owner = listeners.first;
    while (owner) |node| : (owner = node.next) {
        const notice: *PressureNotice = @fieldParentPtr("node", node);
        _ = notice.level.fetchMax(@backingInt(level), .acq_rel);
        notice.wake.set(notice.io);
    }
    var current = tables.first;
    while (current) |node| : (current = node.next) {
        const cache: *Cache = @fieldParentPtr("node", node);
        cache.detach(level, &retired);
    }
    registry.unlock(sync_io);
    var count: usize = 0;
    while (retired) |entry| {
        retired = entry.retiring;
        entry.release();
        count += 1;
    }
    return count;
}

pub fn available() usize {
    return process_limit - charged.bytes();
}

pub const Summary = struct {
    limitBytes: usize = process_limit,
    spaceLimitBytes: usize = limit,
    currentBytes: usize,
    peakBytes: usize,
    tableBytes: usize,
    inFlightBytes: usize,
    sharedBytes: usize,
    uniqueBytes: usize,
    outputBytes: usize,
    outputPeakBytes: usize,
};

/// A table borrower is already in tableBytes. Pending entries, direct
/// deliveries and removed entries with readers remain in flight. Shared
/// output allocations also consume admission budget, so their union costs
/// currentBytes - sharedBytes + outputBytes. These independent atomic samples
/// can straddle a concurrent admission or release. Never lock an evaluation.
pub fn summary() Summary {
    const current = charged.bytes();
    const resident = @min(current, table.load(.monotonic));
    const output = storage.output.bytes();
    const overlap = @min(current, output, shared.load(.monotonic));
    return .{
        .currentBytes = current,
        .peakBytes = @max(current, charged.peakBytes()),
        .tableBytes = resident,
        .inFlightBytes = current - resident,
        .sharedBytes = overlap,
        .uniqueBytes = current - overlap + output,
        .outputBytes = output,
        .outputPeakBytes = @max(output, storage.output.peakBytes()),
    };
}

// May outlive the table. Removing a result from the LRU cannot give back
// space while an evaluator is borrowing it.
const Ledger = struct {
    refs: accounting.References = .{},
    live: Budget = .{},

    fn account(l: *Ledger) storage.Account {
        return .{ .process = &charged, .process_limit = process_limit, .space = &l.live, .space_limit = limit };
    }

    fn release(l: *Ledger) void {
        if (l.refs.drop()) {
            std.debug.assert(l.live.bytes() == 0);
            heap.destroy(l);
        }
    }
};

pub fn clock() u64 {
    var now: std.c.timespec = undefined;
    if (std.c.clock_gettime(.MONOTONIC, &now) != 0) return 0;
    return @as(u64, @intCast(now.sec)) *% 1_000_000_000 +% @as(u64, @intCast(now.nsec));
}

// A bounded preflight examines descriptors, never pixels. Reserve each owned
// backing once even when a producer uses the same plane several times.
const Weight = struct {
    bound: usize = limit / 2,
    size: usize = 0,
    media: usize = 0,
    padding: usize = 0,
    count: usize = 0,
    blocks: [64]S = undefined,

    fn add(w: *Weight, n: usize) !void {
        if (n > w.bound - w.size) return error.SampleTooLarge;
        w.size += n;
    }
    fn visit(w: *Weight, v: V, pool: *const Pool) anyerror!void {
        try w.add(@sizeOf(V));
        switch (v) {
            .number_string => {
                const b = pool.data(v) orelse return error.OpaqueValue;
                const backing = pool.backing(b);
                if (b.len >= block_min or backing != null) {
                    for (w.blocks[0..w.count]) |prev| if (b.ptr == prev.ptr and b.len == prev.len) return;
                    // A borrowed asset or a borrowed cache hit belongs to its
                    // existing owner. Do not evict anything on its account.
                    const block = backing orelse return error.BorrowedBlock;
                    // A direct handoff can be in use without an LRU
                    // entry. Its owning pool holds a separate reference.
                    if (block.refs.readers() > 1) return error.BorrowedBlock;
                    if (w.count == w.blocks.len) return error.SampleTooLarge;
                    w.blocks[w.count] = b;
                    w.count += 1;
                    w.media += b.len;
                    // Includes the page rounding of promoted small planes.
                    w.padding += block.cost - b.len;
                }
                try w.add(b.len);
            },
            .array => |a| for (a.items) |child| try w.visit(child, pool),
            .object => |m| for (m.keys(), m.values()) |key, child| {
                try w.add(key.len);
                try w.visit(child, pool);
            },
            .string => |s| try w.add(s.len),
            else => {},
        }
    }
};

// Alias by exact source slice, never by its contents. Most AV results have
// only one small binary (PCM), so avoid a map allocation for that case.
// The lookup table lives in scratch, not in the retained entry.
const SmallCopies = struct {
    const Key = struct { ptr: [*]const u8, len: usize };
    scratch: j.A,
    first: ?struct { key: Key, bytes: S } = null,
    others: std.AutoHashMapUnmanaged(Key, S) = .empty,

    fn copy(c: *SmallCopies, a: j.A, to: *Pool, b: S) !S {
        const key: Key = .{ .ptr = b.ptr, .len = b.len };
        const dest = if (c.first) |first| blk: {
            if (first.key.ptr == key.ptr and first.key.len == key.len) return first.bytes;
            const slot = try c.others.getOrPut(c.scratch, key);
            if (slot.found_existing) return slot.value_ptr.*;
            break :blk slot.value_ptr;
        } else blk: {
            c.first = .{ .key = key, .bytes = undefined };
            break :blk &c.first.?.bytes;
        };
        const owned = try to.small.slice(a, b.len);
        @memcpy(owned, b);
        dest.* = owned;
        return owned;
    }
};

// A media leaf is a token private to its arena. Rebuild tokens as we move
// between pools. Resource leaves are deliberately uncacheable.
fn transfer(a: j.A, to: *Pool, from: *const Pool, v: V, saving: ?*SmallCopies) anyerror!V {
    switch (v) {
        .number_string => {
            const b = from.data(v) orelse return error.OpaqueValue;
            // A hit pins the cache entry (including arena leaves). Forward
            // known block identity as well so the terminal can retain just
            // the pixels without keeping that entry or its read proof alive.
            const copies = saving orelse {
                _ = try from.share(to, a, b);
                return to.putBytes(a, b);
            };
            if (to.backing(b) != null) return to.putBytes(a, b);
            std.debug.assert(b.len < block_min);
            return to.putBytes(a, try copies.copy(a, to, b));
        },
        .array => |items| {
            var out = try std.json.Array.initCapacity(a, items.items.len);
            for (items.items) |child| out.appendAssumeCapacity(try transfer(a, to, from, child, saving));
            return .{ .array = out };
        },
        .object => |map| {
            var out = j.empty;
            try out.object.ensureTotalCapacity(a, map.count());
            for (map.keys(), map.values()) |key, child| {
                out.object.putAssumeCapacity(try a.dupe(u8, key), try transfer(a, to, from, child, saving));
            }
            return out;
        },
        .string => |s| {
            return j.string(try a.dupe(u8, s));
        },
        else => return v,
    }
}

const Entry = struct {
    refs: accounting.References = .{},
    retiring: ?*Entry = null,
    arena: std.heap.ArenaAllocator,
    ledger: *Ledger,
    pool: Pool = .{},
    id: i64,
    request: V = .null,
    result: V = .null,
    code: std.StringArrayHashMapUnmanaged(S) = .empty,
    inputs: r.Inputs = .empty,
    observed: []V = &.{},
    media: usize,
    owner: storage.Owner,
    output_bytes: usize = 0,
    band: usize,
    // State points and ordinary projections share the ledger, eviction
    // order, proof and reader lifetime. A point is never a projection hit.
    point: ?struct { position: u64, bytes: []align(16) u8 } = null,
    fn unpin(ptr: ?*anyopaque) callconv(.c) void {
        const e: *Entry = @ptrCast(@alignCast(ptr.?));
        e.release();
    }

    fn retain(e: *Entry) *Entry {
        e.refs.retain();
        return e;
    }

    fn enterTable(e: *Entry) void {
        _ = table.fetchAdd(e.owner.bytes, .monotonic);
    }

    fn leaveTable(e: *Entry) void {
        _ = table.fetchSub(e.owner.bytes, .monotonic);
    }

    fn release(e: *Entry) void {
        if (!e.refs.drop()) return;
        const ledger = e.ledger;
        if (e.output_bytes != 0) _ = shared.fetchSub(e.output_bytes, .monotonic);
        e.pool.deinit();
        if (e.point) |point| e.owner.allocator().free(point.bytes);
        e.arena.deinit();
        var remaining = e.owner;
        heap.destroy(e);
        remaining.release();
        ledger.release();
    }

    fn pin(e: *Entry, modules: *const Modules, package: S) !void {
        if (e.code.contains(package)) return;
        const a = e.arena.allocator();
        const pkg = modules.installed(package) orelse return error.MissingPackage;
        try e.code.put(a, try a.dupe(u8, package), try a.dupe(u8, pkg.digest()));
        for (pkg.pkg.deps) |name| try e.pin(modules, name);
    }

    fn create(ledger: *Ledger, req: V, result: V, pool: *const Pool, record: *const r.Reads, weight: *const Weight) !*Entry {
        var owner: storage.Owner = .{ .account = ledger.account() };
        if (!owner.claim(@sizeOf(Entry) + weight.media + weight.padding)) return error.NoRoom;
        const e = heap.create(Entry) catch |err| {
            owner.release();
            return err;
        };
        ledger.refs.retain();
        e.* = .{ .id = record.id, .ledger = ledger, .owner = owner, .arena = .init(e.owner.allocator()), .media = weight.media, .band = bandFor(weight.size + weight.padding) };
        errdefer e.release();
        const a = e.arena.allocator();
        var stored = r.Reads{ .a = a, .id = record.id, .base = record.base, .modules = record.modules };
        try stored.absorb(record.inputs);
        e.inputs = stored.inputs;
        e.request = try j.clone(a, req);
        e.observed = try a.alloc(V, e.inputs.count());
        var scratch = std.heap.ArenaAllocator.init(heap);
        defer scratch.deinit();
        var check = r.Check{ .a = scratch.allocator(), .pinned = record.pinned };
        for (e.inputs.values(), e.observed) |input, *value| {
            const old = try check.observe(input, record.base, record.modules);
            if (input.kind == .exists) try e.pin(record.modules, try j.text(old));
            value.* = try j.clone(a, old);
            if (e.arena.queryCapacity() > 1024 * 1024) return error.TooManyInputs;
        }
        for (weight.blocks[0..weight.count]) |b| {
            if (!try pool.share(&e.pool, a, b)) return error.BorrowedBlock;
        }
        var copies: SmallCopies = .{ .scratch = scratch.allocator() };
        e.result = try transfer(a, &e.pool, pool, result, &copies);
        e.output_bytes = weight.media + weight.padding + e.pool.small.bytes;
        if (e.output_bytes != 0) _ = shared.fetchAdd(e.output_bytes, .monotonic);
        return e;
    }

    fn restore(e: *Entry, record: *r.Reads, pool: *Pool) !?V {
        var scratch = std.heap.ArenaAllocator.init(heap);
        defer scratch.deinit();
        var check = r.Check{ .a = scratch.allocator(), .pinned = record.pinned };
        for (e.code.keys(), e.code.values()) |name, digest| {
            if (!j.eq(record.modules.digest(name) orelse return null, digest)) return null;
        }
        for (e.inputs.values(), e.observed) |input, value| {
            const now = check.observe(input, record.base, record.modules) catch return null;
            if (!equal(now, value)) return null;
        }
        // Preserve the worker's package change checks, even on a hot hit.
        for (e.code.keys()) |name| try record.modules.require(name);
        try record.absorb(e.inputs);
        if (e.pool.leaves.count() != 0) {
            _ = try pool.own(record.a, "projection", e, 0, unpin, null);
            e.refs.retain();
        }
        return try transfer(record.a, pool, &e.pool, e.result, null);
    }
};

pub const Point = struct {
    entry: *Entry,

    pub fn release(self: Point) void {
        self.entry.release();
    }
};

fn bandFor(size: usize) usize {
    if (size <= block_min) return 0;
    if (size <= 1024 * 1024) return 1;
    if (size <= limit / 16) return 2;
    return 3;
}

// A fingerprint affects admission only. Reuse always requires exact request,
// dependencies and package identities. A ring keeps no values or references.
const Policy = struct {
    recent: [2 * slots]u64 = @splat(0),
    sizes: [2 * slots]usize = @splat(0),
    next: usize = 0,
    save_ns: [4]u64 = @splat(0),
    hit_ns: [4]u64 = @splat(0),

    fn sample(avg: *u64, ns: u64) void {
        avg.* = if (avg.* == 0) ns else avg.* - avg.* / 8 + ns / 8;
    }
    fn accept(p: *Policy, key: u64, size: usize, cost: u64) bool {
        const band = bandFor(size);
        // Small records get a cold entry. Large scans get just a fingerprint
        // until a recent request repeats. Between them, favour costly work.
        if (band == 0) return true;
        var repeats: u64 = 0;
        var distance: usize = size;
        var i = p.next;
        for (0..p.recent.len) |_| {
            if (i == 0) i = p.recent.len;
            i -= 1;
            if (p.recent[i] == 0) break;
            if (p.recent[i] == key) repeats += 1 else if (repeats == 0) {
                distance +|= p.sizes[i];
            }
        }
        p.recent[p.next] = key;
        p.sizes[p.next] = size;
        p.next = (p.next + 1) % p.recent.len;
        // If the intervening misses alone exceeded one space, admitting every
        // frame of a longer loop would evict each before its next reuse.
        if (band == 3 and (repeats == 0 or distance > limit)) return false;
        const reuse = @min(8, @max(1, repeats));
        const expected = (cost -| p.hit_ns[band]) *| reuse;
        // Initial price is 1 ns per 32 bytes retained, and rises for cold
        // requests. Measured validation and save costs refine this estimate.
        const rent = size / 32 * @as(usize, if (repeats == 0) 4 else 1);
        return expected > p.save_ns[band] +| rent;
    }
};

/// Registered only after ct_render has returned pending. By this point
/// the producer can no longer read another composition, so waiting cannot
/// introduce nested read cycles. The stack owns the job through join.
/// A completed, validated entry can go straight to the current waiters.
pub const Flight = struct {
    const Wait = @import("../execution/suspension.zig").Wait;
    const Cancel = ?*const std.atomic.Value(bool);
    const Subscriber = struct {
        cancel: Cancel = null,
        ticket: ?Wait = null,
        next: ?*Subscriber = null,
        delivery: ?*Entry = null,
        detached: bool = false,

        fn left(s: *const Subscriber) bool {
            return if (s.cancel) |flag| flag.load(.acquire) else false;
        }
    };
    first: Subscriber = .{},
    subscribers: ?*Subscriber = null,
    proof: ?*r.Evidence = null,
    stamp: ?*r.Stamp = null,
    cache: ?*Cache = null,
    next: ?*Flight = null,
    announced: bool = false,
    snapshot: V = .null,
    id: i64 = 0,
    request: V = .null,
    delivery: ?*Entry = null,

    // The first subscriber's stack also owns start/finish/join. Its
    // cancellation alone cannot invalidate another subscriber's result.
    // All flags are monotonic until their own registrations are removed.
    fn neededLocked(self: *Flight, include_first: bool) bool {
        var cursor = self.subscribers;
        while (cursor) |sub| : (cursor = sub.next) if ((include_first or sub != &self.first) and !sub.left()) return true;
        return false;
    }

    pub fn cancelled(self: *Flight) bool {
        if (!self.first.left()) return false;
        const c = self.cache orelse return true;
        c.lock();
        defer c.unlock();
        return !self.neededLocked(true);
    }

    pub fn announce(self: *Flight, reads: *const r.Reads, stamp: ?*r.Stamp, reusable: bool) void {
        self.stamp = stamp;
        if (!reusable or self.cache == null) {
            if (stamp) |s| s.publish(self.snapshot, reads, null);
            return;
        }
        self.proof = r.Evidence.capture(reads, false) catch null;
        if (stamp) |s| if (self.proof) |p| s.publish(self.snapshot, reads.caller, p);
        const c = self.cache orelse return;
        c.lock();
        defer c.unlock();
        self.subscribers = &self.first;
        self.announced = true;
        self.next = c.pending;
        c.pending = self;
    }

    pub fn close(self: *Flight) void {
        defer if (self.delivery) |e| e.release();
        defer if (self.proof) |p| p.release();
        defer if (self.stamp) |s| s.clear();
        if (!self.announced) return;
        const c = self.cache orelse return;
        c.lock();
        defer c.unlock();
        var it = &c.pending;
        while (it.*) |node| {
            if (node == self) {
                it.* = node.next;
                while (self.subscribers) |sub| {
                    self.subscribers = sub.next;
                    if (self.delivery) |e| if (sub != &self.first and !sub.left()) {
                        sub.delivery = e.retain();
                    };
                    sub.detached = true;
                    if (sub.ticket) |*ticket| ticket.notify();
                }
                _ = std.c.pthread_cond_broadcast(&c.changed);
                return;
            }
            it = &node.next;
        }
    }
};

pub const Cache = struct {
    node: std.DoublyLinkedList.Node = .{},
    pending: ?*Flight = null,
    changed: std.c.pthread_cond_t = .{},

    refs: accounting.References = .{},
    mutex: std.c.pthread_mutex_t = .{},
    entries: [slots]*Entry = undefined,
    len: usize = 0,
    ledger: *Ledger,
    policy: Policy = .{},
    stats: bool = false,
    hits: usize = 0,
    stores: usize = 0,
    skipped: usize = 0,
    refused: usize = 0,
    shared: usize = 0,
    borrowed: usize = 0,
    deliveries: usize = 0,
    transient: usize = 0,

    // Wait for a specific immutable snapshot, never just a revision number.
    // Transfer a reference before wakeup. Eviction cannot invalidate it.
    // Failed and non-shareable results leave a plain cache miss.
    fn awaitMatching(c: *Cache, req: V, record: *const r.Reads, cancel: Flight.Cancel, stamp: ?*r.Stamp) !?*Entry {
        const base = record.base;
        if (base != .object) return null;
        var proof: ?*r.Evidence = null;
        defer if (proof) |p| {
            stamp.?.clear();
            p.release();
        };
        var delivery: ?*Entry = null;
        errdefer if (delivery) |e| e.release();
        c.lock();
        defer c.unlock();
        var next = c.pending;
        while (next) |f| : (next = f.next) {
            if (record.id != f.id or f.snapshot != .object or
                f.snapshot.object.values().ptr != base.object.values().ptr or !equal(req, f.request)) continue;
            // A closing job may already have seen cancellation. A new
            // subscriber must start afresh, never revive that ticket.
            if (!f.neededLocked(true)) continue;
            var sub: Flight.Subscriber = .{ .cancel = cancel, .ticket = Flight.Wait.begin(cancel), .next = f.subscribers };
            if (sub.left()) return error.Cancelled;
            f.subscribers = &sub;
            // A thread waiting on the condition and a desktop fiber hold
            // identical subscriptions. close detaches each before retiring
            // f, so only a still-registered waiter may dereference f.
            defer {
                if (!sub.detached) {
                    var link = &f.subscribers;
                    while (link.* != &sub) link = &link.*.?.next;
                    link.* = sub.next;
                }
            }
            if (stamp != null) if (f.proof) |p| {
                proof = p.retain();
            };
            c.unlock();
            if (proof) |p| stamp.?.publish(base, record.caller, p);
            // The producer may be parked on this very same worker.
            if (sub.ticket) |*ticket| ticket.park();
            c.lock();
            while (!sub.detached) {
                if (cancel) |flag| {
                    if (flag.load(.acquire)) return error.Cancelled;
                    var t: std.c.timespec = undefined;
                    if (std.c.clock_gettime(.REALTIME, &t) != 0) return null;
                    t.nsec += 10 * std.time.ns_per_ms;
                    if (t.nsec >= std.time.ns_per_s) {
                        t.sec += 1;
                        t.nsec -= std.time.ns_per_s;
                    }
                    _ = std.c.pthread_cond_timedwait(&c.changed, &c.mutex, &t);
                } else _ = std.c.pthread_cond_wait(&c.changed, &c.mutex);
            }
            delivery = sub.delivery;
            if (sub.left()) return error.Cancelled;
            return delivery;
        }
        return null;
    }

    pub fn acquire(c: *Cache, req: V, record: *r.Reads, pool: *Pool, cancel: Flight.Cancel, stamp: ?*r.Stamp) !?V {
        if (try c.awaitMatching(req, record, cancel, stamp)) |e| {
            defer e.release();
            // A direct delivery goes through the very same proof and
            // package checks as a hit, outside the registration mutex.
            if (try e.restore(record, pool)) |v| {
                c.lock();
                c.borrowed +|= e.media;
                c.deliveries += 1;
                c.unlock();
                return v;
            }
        }
        return c.lookup(req, record, pool);
    }

    pub fn create() !?*Cache {
        if (std.c.getenv("CUTRANS_PROJECTION_CACHE")) |v| if (j.eq(std.mem.span(v), "0")) return null;
        const cache = try heap.create(Cache);
        errdefer heap.destroy(cache);
        const ledger = try heap.create(Ledger);
        ledger.* = .{};
        cache.* = .{ .ledger = ledger, .stats = std.c.getenv("CUTRANS_PROJECTION_STATS") != null };
        registry.lockUncancelable(sync_io);
        tables.append(&cache.node);
        registry.unlock(sync_io);
        return cache;
    }
    pub fn retain(cache: *Cache) *Cache {
        cache.refs.retain();
        return cache;
    }
    pub fn release(cache: *Cache) void {
        if (!cache.refs.drop()) return;
        registry.lockUncancelable(sync_io);
        tables.remove(&cache.node);
        registry.unlock(sync_io);
        if (cache.stats) std.debug.print("CUTRANS_PROJECTION_STATS {{\"hits\":{d},\"stores\":{d},\"peak_bytes\":{d},\"skipped\":{d},\"refused\":{d},\"shared_bytes\":{d},\"borrowed_bytes\":{d},\"handoffs\":{d},\"transient_bytes\":{d}}}\n", .{ cache.hits, cache.stores, cache.ledger.live.peakBytes(), cache.skipped, cache.refused, cache.shared, cache.borrowed, cache.deliveries, cache.transient });
        for (cache.entries[0..cache.len]) |e| {
            e.leaveTable();
            e.release();
        }
        cache.ledger.release();
        std.debug.assert(cache.pending == null);
        _ = std.c.pthread_cond_destroy(&cache.changed);
        _ = std.c.pthread_mutex_destroy(&cache.mutex);
        heap.destroy(cache);
    }
    fn lock(cache: *Cache) void {
        _ = std.c.pthread_mutex_lock(&cache.mutex);
    }
    fn unlock(cache: *Cache) void {
        _ = std.c.pthread_mutex_unlock(&cache.mutex);
    }

    fn detach(cache: *Cache, level: Pressure, retired: *?*Entry) void {
        cache.lock();
        defer cache.unlock();
        // On warning, preserve the hot half and any active borrower. On
        // critical, even borrowed entries can leave the table. Their bytes
        // are charged in flight until the last independent reader exits.
        var kept: usize = 0;
        for (cache.entries[0..cache.len], 0..) |e, index| {
            if (level == .critical or (index < cache.len / 2 and e.refs.readers() == 1)) {
                e.leaveTable();
                e.retiring = retired.*;
                retired.* = e;
            } else {
                cache.entries[kept] = e;
                kept += 1;
            }
        }
        cache.len = kept;
    }

    pub fn lookup(cache: *Cache, req: V, record: *r.Reads, pool: *Pool) !?V {
        // Newest first. Check evidence outside the mutex, so a large
        // projection cannot block unrelated readers or an arriving edit.
        var found: [slots]*Entry = undefined;
        var count: usize = 0;
        cache.lock();
        for (cache.entries[0..cache.len]) |e| {
            if (e.point != null or e.id != record.id) continue;
            e.refs.retain();
            found[count] = e;
            count += 1;
        }
        cache.unlock();
        defer for (found[0..count]) |e| e.release();
        while (count > 0) {
            const e = found[count - 1];
            if (equal(req, e.request)) {
                const start = clock();
                if (try e.restore(record, pool)) |v| {
                    cache.lock();
                    cache.hits += 1;
                    cache.borrowed +|= e.media;
                    Policy.sample(&cache.policy.hit_ns[e.band], clock() -| start);
                    for (cache.entries[0..cache.len], 0..) |item, i| if (item == e) {
                        std.mem.copyForwards(*Entry, cache.entries[i .. cache.len - 1], cache.entries[i + 1 .. cache.len]);
                        cache.entries[cache.len - 1] = e;
                        break;
                    };
                    cache.unlock();
                    return v;
                }
            }
            count -= 1;
            e.release();
        }
        return null;
    }

    /// Capture all reads made up to the offer, including nested projections,
    /// earlier checkpoints and warm state. Copy the bytes while the plugin
    /// owns the submitting frame. Pending points already consume budget.
    pub fn preparePoint(cache: *Cache, name: S, position: u64, bytes: S, record: *const r.Reads, pool: *const Pool) !Point {
        if (!retentionAllowed()) return error.NoRoom;
        if (pool.ephemeral or record.inputs.count() > 4096) return error.Uncacheable;
        const e = try Entry.create(cache.ledger, j.string(name), .null, pool, record, &.{});
        errdefer e.release();
        const b = try e.owner.allocator().alignedAlloc(u8, .@"16", bytes.len);
        e.point = .{ .position = position, .bytes = b };
        @memcpy(b, bytes);
        e.result = try e.pool.putBytes(e.arena.allocator(), b);
        return .{ .entry = e };
    }

    /// Up to a third of the table can contain historical positions.
    /// A repeated save at the same position replaces the old proof.
    pub fn publishPoint(cache: *Cache, point: Point) void {
        const e = point.entry;
        cache.lock();
        if (!retentionAllowed()) {
            cache.unlock();
            return point.release();
        }
        var points: usize = 0;
        var first: ?usize = null;
        var same: ?usize = null;
        for (cache.entries[0..cache.len], 0..) |item, i| {
            const saved = item.point orelse continue;
            if (first == null) first = i;
            points += 1;
            if (item.id == e.id and saved.position == e.point.?.position and j.eq(item.request.string, e.request.string)) {
                same = i;
                break;
            }
        }
        const remove = same orelse if (points >= slots / 3) first else if (cache.len == slots) @as(?usize, 0) else null;
        var retired: ?*Entry = null;
        if (remove) |i| {
            retired = cache.entries[i];
            retired.?.leaveTable();
            cache.len -= 1;
            std.mem.copyForwards(*Entry, cache.entries[i..cache.len], cache.entries[i + 1 .. cache.len + 1]);
        }
        cache.entries[cache.len] = e;
        cache.len += 1;
        e.enterTable();
        cache.unlock();
        if (retired) |item| item.release();
    }

    pub fn recoverPoint(cache: *Cache, name: S, position: u64, found: *u64, record: *r.Reads, pool: *Pool, diagnostics: ?*@import("../playback/checkpoints.zig").Log) !?V {
        var points: [slots / 3]*Entry = undefined;
        var count: usize = 0;
        cache.lock();
        for (cache.entries[0..cache.len]) |item| {
            const saved = item.point orelse continue;
            if (item.id != record.id or saved.position > position or !j.eq(name, item.request.string)) continue;
            item.refs.retain();
            points[count] = item;
            count += 1;
        }
        cache.unlock();
        defer for (points[0..count]) |item| item.release();
        // A stale nearest checkpoint must not hide a valid earlier one.
        std.mem.sort(*Entry, points[0..count], {}, struct {
            fn later(_: void, x: *Entry, y: *Entry) bool {
                return x.point.?.position > y.point.?.position;
            }
        }.later);
        for (points[0..count]) |e| {
            if (try e.restore(record, pool)) |value| {
                found.* = e.point.?.position;
                if (diagnostics) |log| log.add(record.id, name, position, .{
                    .status = .hit,
                    .position = found.*,
                    .bytes = e.point.?.bytes.len,
                });
                return value;
            }
            if (diagnostics) |log| log.add(record.id, name, position, .{
                .status = .invalid,
                .reason = .dependencyMismatch,
                .position = e.point.?.position,
                .bytes = e.point.?.bytes.len,
            });
        }
        if (diagnostics) |log| log.add(record.id, name, position, .{ .status = .miss, .reason = if (count == 0) .notFound else .allInvalid });
        return null;
    }

    // Do not evict a borrowed entry for space it cannot return. Never
    // release storage, verify proofs or copy buffers under the table lock.
    fn evict(cache: *Cache) bool {
        cache.lock();
        for (cache.entries[0..cache.len], 0..) |e, i| {
            if (e.refs.readers() != 1) continue;
            std.mem.copyForwards(*Entry, cache.entries[i .. cache.len - 1], cache.entries[i + 1 .. cache.len]);
            cache.len -= 1;
            e.leaveTable();
            cache.unlock();
            e.release();
            return true;
        }
        cache.unlock();
        return false;
    }

    pub fn save(cache: *Cache, req: V, result: V, pool: *const Pool, record: *const r.Reads, cost_ns: u64, flight: ?*Flight) void {
        if (pool.ephemeral or record.inputs.count() > 4096) return;
        const pending = if (flight != null and flight.?.announced) flight else null;
        var w: Weight = .{ .bound = if (pending != null) limit else limit / 2 };
        w.visit(result, pool) catch return;
        const size = w.size + w.padding;
        var key: u64 = 0;
        if (size > block_min) {
            var buf: [2048]u8 = undefined;
            var out = std.Io.Writer.fixed(&buf);
            if (std.json.Stringify.value(req, .{}, &out)) |_| {
                key = std.hash.Wyhash.hash(@bitCast(record.id), out.buffered()) | 1;
            } else |_| {}
        }
        cache.lock();
        const waiting = if (pending) |f| f.neededLocked(false) else false;
        // Current subscribers do not imply future reuse. A cold large
        // sample can be handed off without taking a permanent table slot.
        const keep = retentionAllowed() and size <= limit / 2 and (size <= block_min or key != 0) and cache.policy.accept(key, size, cost_ns);
        if (!keep) cache.skipped += 1;
        cache.unlock();
        if (!keep and !waiting) return;
        const start = clock();
        const need = @sizeOf(Entry) + size + 8192;
        // Another space cannot be evicted. Avoid draining this whole LRU
        // to make room for a sample that cannot possibly fit.
        if (need > limit or need > available() + cache.ledger.live.bytes()) {
            cache.lock();
            cache.refused += 1;
            cache.unlock();
            return;
        }
        var attempts: usize = slots;
        while (need > @min(available(), limit - cache.ledger.live.bytes()) and attempts != 0) : (attempts -= 1) {
            if (!cache.evict()) break;
        }
        const e = Entry.create(cache.ledger, req, result, pool, record, &w) catch {
            cache.lock();
            cache.refused += 1;
            cache.unlock();
            return;
        };
        cache.lock();
        // Pressure can arrive while the result is being copied. Publication
        // and eviction share the table lock, delivery owns a separate lease.
        const publish = keep and retentionAllowed();
        if (pending) |f| f.delivery = if (publish) e.retain() else e;
        if (!publish) {
            cache.transient +|= e.media;
            cache.unlock();
            if (pending == null) e.release();
            return;
        }
        var retired: ?*Entry = null;
        if (cache.len == slots) {
            retired = cache.entries[0];
            retired.?.leaveTable();
            std.mem.copyForwards(*Entry, cache.entries[0 .. slots - 1], cache.entries[1..]);
            cache.len -= 1;
        }
        cache.entries[cache.len] = e;
        cache.len += 1;
        e.enterTable();
        cache.stores += 1;
        cache.shared +|= e.media;
        Policy.sample(&cache.policy.save_ns[e.band], clock() -| start);
        cache.unlock();
        if (retired) |old| old.release();
    }
};

test "admission avoids scanning large results and compares sampled costs with reuse" {
    var p: Policy = .{};
    const frame = 3840 * 2160 * 4;
    for (1..100) |i| try std.testing.expect(!p.accept(i, frame, 100 * std.time.ns_per_ms));
    try std.testing.expect(p.accept(99, frame, 50 * std.time.ns_per_ms));
    try std.testing.expect(!p.accept(95, frame, 10));
    p.hit_ns[3] = 60 * std.time.ns_per_ms;
    try std.testing.expect(!p.accept(99, frame, 50 * std.time.ns_per_ms));
    try std.testing.expect(p.accept(1, 1024, 100));
    var looping: Policy = .{};
    for (0..20) |i| try std.testing.expect(!looping.accept(1 + i % 5, frame, 50 * std.time.ns_per_ms));
    try std.testing.expect(looping.accept(5, frame, 50 * std.time.ns_per_ms));
}

test "allocator rejects metadata above budget without consuming bytes" {
    const before = available();
    const l = try heap.create(Ledger);
    l.* = .{};
    defer l.release();
    var owner: storage.Owner = .{ .account = l.account() };
    try std.testing.expect(owner.claim(limit - 15));
    try std.testing.expectError(error.OutOfMemory, owner.allocator().alloc(u8, 16));
    const b = try owner.allocator().alloc(u8, 15);
    try std.testing.expectEqual(before - limit, available());
    owner.allocator().free(b);
    owner.release();
    try std.testing.expectEqual(before, available());
}

test "pressure across spaces preserves readers, hot indices and independently charged outputs" {
    const t = std.testing;
    const baseline = summary();
    systemPressure(.warning);
    defer systemPressure(null);
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const left = (try Cache.create()) orelse return error.SkipZigTest;
    defer left.release();
    const right = (try Cache.create()) orelse return error.SkipZigTest;
    defer right.release();
    var modules: Modules = undefined;
    var record = r.Reads{ .id = 1, .modules = &modules, .a = a, .base = j.empty };
    var producer: Pool = .{};
    defer producer.deinit();
    var reader: Pool = .{};
    defer reader.deinit();
    const plane = try producer.buffer(a, block_min);
    plane[0] = 79;
    const input = try producer.putBytes(a, plane);
    left.save(j.int(1), input, &producer, &record, std.time.ns_per_s, null);
    const value = (try left.lookup(j.int(1), &record, &reader)).?;
    producer.deinit();
    for (2..7) |i| left.save(j.int(@intCast(i)), j.empty, &producer, &record, 1, null);
    right.save(j.int(7), j.empty, &producer, &record, 1, null);
    try t.expectEqual(2, pressure(.warning));
    try t.expectEqual(4, left.len);
    try t.expectEqual(1, right.len);
    try t.expectEqual(@as(i64, 1), left.entries[0].request.integer);
    try t.expectEqual(@as(i64, 4), left.entries[1].request.integer);
    try t.expectEqual(5, pressure(.critical));
    try t.expectEqual(0, left.len + right.len);
    const held = summary();
    try t.expectEqual(baseline.tableBytes, held.tableBytes);
    try t.expect(held.inFlightBytes > baseline.inFlightBytes);
    try t.expect(held.sharedBytes > baseline.sharedBytes);
    try t.expectEqual(plane.ptr, reader.data(value).?.ptr);
    try t.expectEqual(79, reader.data(value).?[0]);
    reader.deinit();
    try t.expectEqual(baseline.currentBytes, summary().currentBytes);
    try t.expectEqual(baseline.outputBytes, summary().outputBytes);
}

test "system pressure stops retention without stranding subscribers or staged history" {
    const t = std.testing;
    defer systemPressure(null);
    const baseline = summary();
    const cache = (try Cache.create()) orelse return error.SkipZigTest;
    defer cache.release();
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    var modules: Modules = undefined;
    var record = r.Reads{ .id = 1, .modules = &modules, .a = arena.allocator(), .base = j.empty };
    var pool: Pool = .{};
    defer pool.deinit();
    const point = try cache.preparePoint("key", 1, "staged", &record, &pool);
    systemPressure(.critical);
    cache.publishPoint(point);
    try t.expectError(error.NoRoom, cache.preparePoint("key", 2, "new", &record, &pool));
    cache.save(j.empty, j.int(1), &pool, &record, 1, null);
    var flight: Flight = .{ .cache = cache, .id = record.id, .snapshot = j.empty, .request = j.empty };
    flight.announce(&record, null, true);
    var waiter: Flight.Subscriber = .{ .next = flight.subscribers };
    flight.subscribers = &waiter;
    cache.save(j.empty, j.int(2), &pool, &record, 1, &flight);
    flight.close();
    {
        const delivery = waiter.delivery orelse return error.DroppedDelivery;
        defer delivery.release();
        try t.expectEqual(2, (try delivery.restore(&record, &pool)).?.integer);
        try t.expectEqual(0, cache.len);
    }
    try t.expectEqual(baseline.currentBytes, summary().currentBytes);
    systemPressure(.warning);
    cache.save(j.empty, j.int(3), &pool, &record, 1, null);
    try t.expectEqual(1, cache.len);
    try t.expect(!predictionsAllowed());
}

test "pressure registration may race final owner release without stale callbacks" {
    const t = std.testing;
    systemPressure(.warning);
    defer systemPressure(null);
    const baseline = summary();
    const Run = struct {
        fn signal(start: *std.Io.Event) void {
            start.waitUncancelable(t.io);
            for (0..2048) |i| _ = pressure(if (i % 2 == 0) .critical else .warning);
        }
    };
    var start: std.Io.Event = .unset;
    {
        const thread = try std.Thread.spawn(.{}, Run.signal, .{&start});
        defer thread.join();
        start.set(t.io);
        var modules: Modules = undefined;
        var record = r.Reads{ .id = 1, .modules = &modules, .a = heap, .base = j.empty };
        for (0..256) |_| {
            const cache = (try Cache.create()) orelse return error.SkipZigTest;
            defer cache.release();
            var notice: PressureNotice = .{ .io = t.io };
            notice.register();
            defer notice.unregister();
            cache.save(j.empty, j.empty, &.{}, &record, 1, null);
        }
    }
    try t.expectEqual(baseline.currentBytes, summary().currentBytes);
    try t.expectEqual(baseline.tableBytes, summary().tableBytes);
}

test "manual pressure backs off temporarily and a system warning waits for an explicit recovery" {
    const t = std.testing;
    defer resume_at.store(0, .release);
    defer systemPressure(null);
    var notice: PressureNotice = .{ .io = t.io };
    notice.register();
    defer notice.unregister();
    _ = pressure(.critical);
    _ = pressure(.warning);
    try t.expect(notice.wake.isSet());
    try t.expectEqual(Pressure.critical, notice.take().?);
    try t.expect(notice.take() == null);
    try t.expect(!predictionsAllowed());
    systemPressure(.warning);
    resume_at.store(clock() -| 1, .release);
    try t.expect(!predictionsAllowed());
    systemPressure(null);
    try t.expect(predictionsAllowed());
}

test "process limit applies before storage is acquired across all spaces" {
    var ledgers: [4]Ledger = @splat(.{});
    const before = available();
    for (ledgers[0..3]) |*l| try std.testing.expect(l.account().claim(limit));
    try std.testing.expectEqual(0, available());
    try std.testing.expect(!ledgers[3].account().claim(1));
    for (ledgers[0..3]) |*l| l.account().refund(limit);
    try std.testing.expectEqual(before, available());
}

test "a shared image stays charged after table teardown until the final borrow ends" {
    const before = available();
    const baseline = summary();
    var a = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer a.deinit();
    const alloc = a.allocator();
    const cache = (try Cache.create()) orelse return error.SkipZigTest;
    var producer: Pool = .{};
    defer producer.deinit();
    var reader: Pool = .{};
    defer reader.deinit();
    var modules: Modules = undefined; // A constant result has no package or input reads.
    var record = r.Reads{ .id = 1, .modules = &modules, .a = alloc, .base = .null };
    const b = try producer.buffer(alloc, 8 * 1024 * 1024 + 1);
    b[330] = 233;
    const leaf = try producer.putBytes(alloc, b);
    const two = try j.obj(alloc, .{ .left = leaf, .right = leaf });
    const cost = 50 * std.time.ns_per_ms;
    cache.save(j.empty, two, &producer, &record, cost, null);
    try std.testing.expectEqual(0, cache.len); // cold pass
    cache.save(j.empty, two, &producer, &record, cost, null);
    try std.testing.expectEqual(1, cache.len);
    try std.testing.expectEqual(b.len, cache.shared);
    const remaining = available();
    const expected = std.mem.alignForward(usize, b.len, std.heap.pageSize());
    const stored = summary();
    try std.testing.expectEqual(expected, cache.entries[0].output_bytes);
    try std.testing.expectEqual(baseline.outputBytes + expected, stored.outputBytes);
    try std.testing.expectEqual(baseline.sharedBytes + expected, stored.sharedBytes);
    try std.testing.expectEqual(baseline.uniqueBytes + before - remaining, stored.uniqueBytes);
    try std.testing.expectEqual(baseline.tableBytes + before - remaining, stored.tableBytes);
    try std.testing.expectEqual(baseline.inFlightBytes, stored.inFlightBytes);
    try std.testing.expect(stored.peakBytes >= stored.currentBytes);
    try std.testing.expect(stored.outputPeakBytes >= stored.outputBytes);
    try std.testing.expect(remaining <= before - expected and remaining > before - expected - 65536);
    cache.save(j.empty, leaf, &producer, &record, cost, null);
    try std.testing.expectEqual(remaining, available()); // forwarded plane
    producer.deinit();
    const value = (try cache.lookup(j.empty, &record, &reader)).?;
    const left = reader.data(try j.field(value, "left")).?;
    const right = reader.data(try j.field(value, "right")).?;
    try std.testing.expect(left.ptr == b.ptr and right.ptr == b.ptr);
    try std.testing.expect(reader.backing(left).? == cache.entries[0].pool.backing(b).?);
    try std.testing.expect(!cache.evict());
    cache.release();
    try std.testing.expectEqual(remaining, available());
    const retired = summary();
    try std.testing.expectEqual(baseline.tableBytes, retired.tableBytes);
    try std.testing.expectEqual(baseline.inFlightBytes + before - remaining, retired.inFlightBytes);
    try std.testing.expectEqual(stored.outputBytes, retired.outputBytes);
    try std.testing.expectEqual(stored.sharedBytes, retired.sharedBytes);
    try std.testing.expectEqual(stored.uniqueBytes, retired.uniqueBytes);
    try std.testing.expectEqual(233, right[330]);
    reader.deinit();
    try std.testing.expectEqual(before, available());
    try std.testing.expectEqual(baseline.outputBytes, summary().outputBytes);
    try std.testing.expectEqual(baseline.sharedBytes, summary().sharedBytes);
}

test "a small AV raster promotes once across caches while equal-sized PCM stays arena-backed" {
    const media = @import("../delivery/media.zig");
    const pixels = @import("../delivery/pixel_block.zig");
    const baseline = pixels.stats();
    const initial = summary();
    const budget = available();
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var producer: Pool = .{};
    defer producer.deinit();
    var reader: Pool = .{};
    defer reader.deinit();
    var modules: Modules = undefined;
    var record = r.Reads{ .id = 1, .modules = &modules, .a = a, .base = .null };
    const n = 64 * 24 * 4;
    const req = try j.obj(a, .{ .width = j.int(64), .height = j.int(24), .rate = j.int(48000), .frames = j.int(n / 4) });
    const original = try producer.buffer(a, n);
    original[n - 1] = 117;
    const leaf = try producer.putBytes(a, original);
    const pcm = try producer.buffer(a, n);
    pcm[3] = 62;
    try std.testing.expectEqual(initial.outputBytes + n * 2, summary().outputBytes);
    const audio = try j.obj(a, .{ .channels = j.int(1), .latency = j.int(2), .pcm = try producer.putBytes(a, pcm) });
    const result = try j.obj(a, .{ .image = leaf, .audio = audio });
    try std.testing.expect((try media.check(&producer, "audio", req, audio, null)) == null);
    const image = (try media.check(&producer, "av", req, result, null)).?;
    try producer.promoteImage(a, image);
    try producer.promoteImage(a, image);
    try std.testing.expect(producer.backing(pcm) == null);
    const block = producer.backing(producer.data(leaf).?).?;
    try std.testing.expectEqual(std.mem.alignForward(usize, n, std.heap.pageSize()), block.cost);
    try std.testing.expectEqual(baseline.rgbaBytes + block.cost, pixels.stats().rgbaBytes);
    const cache = (try Cache.create()) orelse return error.SkipZigTest;
    cache.save(req, result, &producer, &record, std.time.ns_per_ms, null);
    try std.testing.expectEqual(n, cache.shared);
    try std.testing.expectEqual(block.cost + n, cache.entries[0].output_bytes);
    // The two original small allocations are still live, alongside the
    // promoted image and the actual PCM copy held in the result arena.
    try std.testing.expectEqual(initial.outputBytes + block.cost + 3 * n, summary().outputBytes);
    try std.testing.expectEqual(initial.sharedBytes + block.cost + n, summary().sharedBytes);
    producer.deinit();
    try std.testing.expectEqual(initial.outputBytes + block.cost + n, summary().outputBytes);
    const got = (try cache.lookup(req, &record, &reader)).?;
    const read = reader.data(try j.field(got, "image")).?;
    try std.testing.expect(reader.backing(read) == block);
    const restored_pcm = reader.data(try j.field(try j.field(got, "audio"), "pcm")).?;
    try std.testing.expectEqual(62, restored_pcm[3]);
    try std.testing.expectEqual(initial.outputBytes + block.cost + n, summary().outputBytes);
    try std.testing.expect(restored_pcm.ptr != pcm.ptr and reader.backing(restored_pcm) == null);
    var raw: media.Raw = .{};
    _ = try media.presentRaw(a, &reader, "av", req, got, &raw);
    try raw.detach(a, &reader);
    cache.release();
    reader.deinit();
    try std.testing.expectEqual(budget, available());
    try std.testing.expectEqual(initial.sharedBytes, summary().sharedBytes);
    try std.testing.expectEqual(initial.outputBytes + block.cost, summary().outputBytes);
    try std.testing.expect(raw.image.?.block == block);
    try std.testing.expectEqual(117, raw.image.?.rgba[n - 1]);
    try std.testing.expectEqual(baseline.copiedBytes + n, pixels.stats().copiedBytes);
    raw.deinit();
    try std.testing.expectEqual(initial.outputBytes, summary().outputBytes);
    try std.testing.expectEqual(baseline.rgbaBytes, pixels.stats().rgbaBytes);
}

test "an ephemeral sample and a foreign buffer never displace cached data" {
    var a = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer a.deinit();
    const alloc = a.allocator();
    const cache = (try Cache.create()) orelse return error.SkipZigTest;
    defer cache.release();
    var producer: Pool = .{ .ephemeral = true };
    defer producer.deinit();
    var modules: Modules = undefined;
    var record = r.Reads{ .id = 1, .modules = &modules, .a = alloc, .base = .null };
    const cost = 5 * std.time.ns_per_ms;
    cache.save(j.empty, j.empty, &producer, &record, cost, null);
    producer.ephemeral = false;
    const b = try alloc.alloc(u8, block_min);
    const leaf = try producer.putBytes(alloc, b);
    cache.save(j.empty, leaf, &producer, &record, cost, null);
    try std.testing.expectEqual(0, cache.len);
    try std.testing.expectEqual(0, cache.ledger.live.peakBytes());
}

test "cold 4K handoffs stay charged without an LRU slot until the final reader leaves" {
    const t = std.testing;
    const before = available();
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const cache = (try Cache.create()) orelse return error.SkipZigTest;
    var modules: Modules = undefined; // Results here have no inputs or package dependencies.
    const bytes = 3840 * 2160 * 4;
    const baseline = summary();
    const charge = std.mem.alignForward(usize, bytes, std.heap.pageSize());
    var readers: [3]Pool = @splat(.{});
    var samples: [3]V = undefined;
    for (0..4) |i| {
        var producer: Pool = .{};
        defer producer.deinit();
        const memory = try producer.buffer(a, bytes);
        memory[bytes - 1] = @intCast(i + 1);
        const leaf = try producer.putBytes(a, memory);
        var record = r.Reads{ .id = @intCast(i + 1), .modules = &modules, .a = a, .base = j.empty };
        var left = std.atomic.Value(bool).init(false);
        var f: Flight = .{ .cache = cache, .id = record.id, .snapshot = j.empty, .request = j.empty, .first = .{ .cancel = &left } };
        f.announce(&record, null, true);
        var one: Flight.Subscriber = .{ .next = f.subscribers };
        var two: Flight.Subscriber = .{ .next = &one };
        f.subscribers = &two;
        left.store(true, .release);
        try t.expect(!f.cancelled());
        cache.save(j.empty, leaf, &producer, &record, std.time.ns_per_s, &f);
        f.close();
        try t.expect(one.detached and two.detached);
        try t.expectEqual(0, cache.len);
        const status = summary();
        try t.expectEqual(baseline.tableBytes, status.tableBytes);
        try t.expectEqual(status.currentBytes - baseline.currentBytes, status.inFlightBytes - baseline.inFlightBytes);
        try t.expectEqual(baseline.outputBytes + (i + 1) * charge, status.outputBytes);
        try t.expectEqual(baseline.sharedBytes + @min(i + 1, readers.len) * charge, status.sharedBytes);
        if (i == readers.len) {
            // All space belongs to live readers. A fourth sample cannot
            // displace a loan, or claim memory outside the ledger.
            try t.expect(one.delivery == null and two.delivery == null);
            try t.expectEqual(1, cache.refused);
            break;
        }
        const e = one.delivery.?;
        defer e.release();
        defer two.delivery.?.release();
        try t.expect(two.delivery.? == e);
        samples[i] = (try e.restore(&record, &readers[i])).?;
        try t.expect(readers[i].data(samples[i]).?.ptr == memory.ptr);
        try t.expect(before - available() >= bytes * (i + 1));
    }
    cache.release();
    for (&readers, samples, 1..) |*reader, sample, mark| {
        try t.expectEqual(mark, reader.data(sample).?[bytes - 1]);
        reader.deinit();
    }
    try t.expectEqual(before, available());
    try t.expectEqual(baseline.outputBytes, summary().outputBytes);
    try t.expectEqual(baseline.sharedBytes, summary().sharedBytes);
}

test "a queued delivery survives table replacement before wakeup" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const cache = (try Cache.create()) orelse return error.SkipZigTest;
    defer cache.release();
    var modules: Modules = undefined;
    var record = r.Reads{ .id = 1, .modules = &modules, .a = a, .base = j.empty };
    var f: Flight = .{ .cache = cache, .id = record.id, .snapshot = j.empty, .request = j.empty };
    f.announce(&record, null, true);
    var waiter: Flight.Subscriber = .{ .next = f.subscribers };
    f.subscribers = &waiter;
    var pool: Pool = .{};
    defer pool.deinit();
    cache.save(j.empty, j.int(97), &pool, &record, 1000, &f);
    for (0..slots) |i| {
        record.id = @intCast(i + 2);
        cache.save(j.empty, j.int(0), &pool, &record, 1000, null);
    }
    record.id = 1;
    try std.testing.expect((try cache.lookup(j.empty, &record, &pool)) == null);
    f.close();
    defer waiter.delivery.?.release();
    try std.testing.expectEqual(97, (try waiter.delivery.?.restore(&record, &pool)).?.integer);
}

test "aliased small leaves retain a single copy of each source, even across tokens" {
    const t = std.testing;
    const before = summary();
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const cache = (try Cache.create()) orelse return error.SkipZigTest;
    var producer: Pool = .{};
    defer producer.deinit();
    var reader: Pool = .{};
    defer reader.deinit();
    var modules: Modules = undefined;
    var record = r.Reads{ .id = 1, .modules = &modules, .a = a, .base = j.empty };
    const n = 4096;
    const first = try producer.buffer(a, n);
    const second = try producer.buffer(a, n);
    first[0] = 17;
    second[0] = 17;
    const values = try j.obj(a, .{
        .a = try producer.putBytes(a, first),
        .b = try producer.putBytes(a, second),
        .c = try producer.putBytes(a, first),
        .d = try producer.putBytes(a, second),
        .e = try producer.putBytes(a, first[0..5]),
    });
    cache.save(j.empty, values, &producer, &record, std.time.ns_per_ms, null);
    try t.expectEqual(1, cache.len);
    producer.deinit();
    const got = (try cache.lookup(j.empty, &record, &reader)).?;
    const bytes = reader.data(try j.field(got, "a")).?;
    const other = reader.data(try j.field(got, "b")).?;
    try t.expect(bytes.ptr != first.ptr and bytes.ptr != other.ptr);
    try t.expectEqual(bytes.ptr, reader.data(try j.field(got, "c")).?.ptr);
    try t.expectEqual(other.ptr, reader.data(try j.field(got, "d")).?.ptr);
    try t.expectEqual(5, reader.data(try j.field(got, "e")).?.len);
    try t.expectEqual(before.sharedBytes + 2 * n + 5, summary().sharedBytes);
    try t.expectEqual(before.outputBytes + 2 * n + 5, summary().outputBytes);
    cache.release();
    try t.expectEqual(17, bytes[0]);
    try t.expectEqual(17, other[0]);
    reader.deinit();
    try t.expectEqual(before.outputBytes, summary().outputBytes);
    try t.expectEqual(before.currentBytes, summary().currentBytes);
}

test "checkpoint cancellation, publication, replacement and retirement keep exact arena costs" {
    const t = std.testing;
    const before = summary();
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const cache = (try Cache.create()) orelse return error.SkipZigTest;
    var producer: Pool = .{};
    defer producer.deinit();
    var reader: Pool = .{};
    defer reader.deinit();
    var modules: Modules = undefined;
    var record = r.Reads{ .id = 1, .modules = &modules, .a = a, .base = j.empty };
    const cancelled = try cache.preparePoint("key", 1, "cancel", &record, &producer);
    try t.expectEqual(before.inFlightBytes + cancelled.entry.owner.bytes, summary().inFlightBytes);
    cancelled.release();
    try t.expectEqual(before.currentBytes, summary().currentBytes);
    const first = try cache.preparePoint("key", 1, "previous", &record, &producer);
    const charge = first.entry.owner.bytes;
    cache.publishPoint(first);
    try t.expectEqual(before.inFlightBytes, summary().inFlightBytes);
    try t.expectEqual(before.tableBytes + charge, summary().tableBytes);
    var position: u64 = undefined;
    const old = (try cache.recoverPoint("key", 1, &position, &record, &reader, null)).?;
    const next = try cache.preparePoint("key", 1, "replacement", &record, &producer);
    cache.publishPoint(next);
    try t.expectEqual(before.inFlightBytes + charge, summary().inFlightBytes);
    try t.expectEqual(before.tableBytes + next.entry.owner.bytes, summary().tableBytes);
    cache.release();
    try t.expectEqual(before.tableBytes, summary().tableBytes);
    try t.expectEqual(before.currentBytes + charge, summary().currentBytes);
    try t.expectEqualStrings("previous", reader.data(old).?);
    reader.deinit();
    try t.expectEqual(before.currentBytes, summary().currentBytes);
    try t.expectEqual(before.inFlightBytes, summary().inFlightBytes);
    try t.expectEqual(before.outputBytes, summary().outputBytes);
}

test "parallel cache users retain one page per backing across misses, hits and table turnover" {
    const pixels = @import("../delivery/pixel_block.zig");
    const t = std.testing;
    const Worker = struct {
        err: ?anyerror = null,

        fn run(w: *@This(), cache: *Cache, id: i64) void {
            work(cache, id) catch |err| {
                w.err = err;
            };
        }

        fn work(cache: *Cache, id: i64) !void {
            var modules: Modules = undefined;
            for (0..64) |i| {
                var arena = std.heap.ArenaAllocator.init(heap);
                defer arena.deinit();
                const a = arena.allocator();
                var producer: Pool = .{};
                defer producer.deinit();
                var reader: Pool = .{};
                defer reader.deinit();
                var record = r.Reads{ .id = id, .modules = &modules, .a = a, .base = j.empty };
                const plane = try producer.buffer(a, block_min);
                const mark: u8 = @intCast(id);
                plane[0] = mark;
                producer.backing(plane).?.mark(0);
                const req = j.int(@intCast(i));
                const leaf = try producer.putBytes(a, plane);
                cache.save(req, leaf, &producer, &record, std.time.ns_per_s, null);
                // Another lane can retire this entry before lookup. Any
                // hit must still hold the same backing through verification.
                if (try cache.lookup(req, &record, &reader)) |value| {
                    producer.deinit();
                    const read = reader.data(value).?;
                    try t.expectEqual(plane.ptr, read.ptr);
                    try t.expectEqual(mark, read[0]);
                }
                const s = summary();
                try t.expectEqual(s.currentBytes, s.tableBytes + s.inFlightBytes);
                try t.expect(s.sharedBytes <= s.currentBytes and s.sharedBytes <= s.outputBytes);
                try t.expectEqual(s.currentBytes - s.sharedBytes + s.outputBytes, s.uniqueBytes);
                try t.expect(s.peakBytes >= s.currentBytes and s.outputPeakBytes >= s.outputBytes);
                if (i % 8 == 0) {
                    const image = pixels.stats();
                    try t.expectEqual(image.liveBytes, image.rgbaBytes + image.textureBytes + image.displayBytes + image.readbackBytes);
                }
            }
        }
    };
    const initial = summary();
    const images = pixels.stats();
    const cache = (try Cache.create()) orelse return error.SkipZigTest;
    var workers: [8]Worker = @splat(.{});
    var threads: [workers.len]std.Thread = undefined;
    var n: usize = 0;
    {
        defer for (threads[0..n]) |thread| thread.join();
        for (&threads, &workers, 1..) |*thread, *worker, i| {
            thread.* = try std.Thread.spawn(.{}, Worker.run, .{ worker, cache, @as(i64, @intCast(i)) });
            n += 1;
        }
    }
    for (workers) |w| if (w.err) |err| return err;
    const active = summary();
    try t.expect(cache.stores > slots and cache.hits > 0);
    const retained = cache.len * std.mem.alignForward(usize, block_min, std.heap.pageSize());
    try t.expectEqual(initial.outputBytes + retained, active.outputBytes);
    try t.expectEqual(initial.sharedBytes + retained, active.sharedBytes);
    try t.expectEqual(initial.inFlightBytes, active.inFlightBytes);
    try t.expectEqual(initial.tableBytes + cache.ledger.live.bytes(), active.tableBytes);
    cache.release();
    const ended = summary();
    try t.expectEqual(initial.currentBytes, ended.currentBytes);
    try t.expectEqual(initial.outputBytes, ended.outputBytes);
    try t.expectEqual(initial.sharedBytes, ended.sharedBytes);
    try t.expectEqual(images.liveBytes, pixels.stats().liveBytes);
}
