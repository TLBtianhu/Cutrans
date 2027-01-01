//! Storage belongs to a call (through join) or a reusable instance (through
//! drop). The address of the owner stays valid for that whole lifetime.
const std = @import("std");
const heap = std.heap.c_allocator;
const io = std.Io.Threaded.global_single_threaded.io();
const Counter = std.atomic.Value(usize);

pub const Storage = extern struct {
    context: ?*anyopaque,
    release: *const fn (?*const anyopaque) callconv(.c) void,
};

pub const Memory = extern struct {
    context: ?*anyopaque,
    alloc: *const fn (?*anyopaque, usize, usize) callconv(.c) ?*anyopaque,
    free: *const fn (?*anyopaque, ?*anyopaque) callconv(.c) void,
    external: *const fn (?*anyopaque, usize, u32) callconv(.c) ?*anyopaque,
    retain: *const fn (?*anyopaque, ?*anyopaque) callconv(.c) ?*Storage,
    reportPool: *const fn (*Memory, u64, u64, u64, u32) callconv(.c) void = report,

    // Observing the provider's view must never claim or refund a charge.
    // Unknown is distinct from measured zero. Reject the entire bad sample.
    fn report(m: *Memory, active: u64, idle: u64, reclaimable: u64, delay: u32) callconv(.c) void {
        const owner: *Owner = @ptrCast(@alignCast(m.context orelse return));
        if (m != &owner.table) return;
        const hooks = owner.hooks orelse return;
        const publish = hooks.report orelse return;
        if (reclaimable > idle or @max(active, idle) > std.math.maxInt(i64)) return;
        publish(hooks.context, .{
            .activeBytes = active,
            .idleBytes = idle,
            .reclaimableBytes = reclaimable,
            .idleDelayMs = delay,
        });
    }
};

pub const PoolSample = struct {
    activeBytes: u64,
    idleBytes: u64,
    reclaimableBytes: u64,
    idleDelayMs: u32,
    reports: usize = 0,
};

/// Reservations can outlive the table which first charged them. Atomics
/// account for space only; the object's own lifetime rules publish its data.
pub const Budget = struct {
    live: Counter = .init(0),
    peak: Counter = .init(0),

    pub fn claim(self: *Budget, n: usize, limit: usize) bool {
        var old = self.bytes();
        while (old <= limit and n <= limit - old) {
            const next = old + n;
            old = self.live.cmpxchgWeak(old, next, .monotonic, .monotonic) orelse {
                // The successful CAS captured the actual total, even if a
                // concurrent release has reduced live again by now.
                if (next > self.peakBytes()) _ = self.peak.fetchMax(next, .monotonic);
                return true;
            };
        }
        return false;
    }

    pub fn refund(self: *Budget, n: usize) void {
        const old = self.live.fetchSub(n, .monotonic);
        std.debug.assert(old >= n);
    }

    pub fn bytes(self: *const Budget) usize {
        return self.live.load(.monotonic);
    }

    pub fn peakBytes(self: *const Budget) usize {
        return self.peak.load(.monotonic);
    }
};

/// The initial reference belongs to the creator. Retain only from a live
/// reference or under the owner's lock. A reader count is a snapshot, not
/// permission to mutate the object while new readers can still acquire it.
pub const References = struct {
    count: Counter = .init(1),

    pub fn retain(self: *References) void {
        const old = self.count.fetchAdd(1, .monotonic);
        std.debug.assert(old != 0 and old != std.math.maxInt(usize));
    }

    /// Only the last holder is responsible for disposing of the backing.
    pub fn drop(self: *References) bool {
        const old = self.count.fetchSub(1, .acq_rel);
        std.debug.assert(old > 0);
        return old == 1;
    }

    pub fn readers(self: *const References) usize {
        return self.count.load(.acquire);
    }
};

pub const Hooks = struct {
    context: *anyopaque,
    claim: *const fn (*anyopaque, usize) bool,
    refund: *const fn (*anyopaque, usize) void,
    report: ?*const fn (*anyopaque, PoolSample) void = null,
};

const Charge = struct {
    kind: enum { managed, known, estimate, unknown },
    bytes: usize,
    alignment: std.mem.Alignment = .@"1",

    // A ticket needs only a unique live address. Never try to allocate the
    // external object's payload or to invoke foreign destructors on cleanup.
    fn size(c: Charge) usize {
        return if (c.kind == .managed) c.bytes else 1;
    }

    // Large, short-lived model buffers would otherwise occupy the system
    // allocator's large-object cache long after trim. Map the backing only.
    // Tickets, indices and small allocations stay on the regular heap.
    fn allocator(c: Charge) std.mem.Allocator {
        return if (c.size() >= 1024 * 1024) std.heap.page_allocator else heap;
    }

    fn dispose(c: Charge, token: *anyopaque) void {
        const p: [*]u8 = @ptrCast(token);
        c.allocator().rawFree(p[0..c.size()], c.alignment, @returnAddress());
    }
};

pub const Stats = struct {
    bytes: usize = 0,
    peakBytes: usize = 0,
    managedBytes: usize = 0,
    knownBytes: usize = 0,
    estimatedBytes: usize = 0,
    unknownCount: usize = 0,
    allocations: usize = 0,
    releases: usize = 0,
    denied: usize = 0,
    leaks: usize = 0,

    fn source(s: *Stats, c: Charge) *usize {
        return switch (c.kind) {
            .managed => &s.managedBytes,
            .known => &s.knownBytes,
            .estimate => &s.estimatedBytes,
            .unknown => &s.unknownCount,
        };
    }

    fn add(s: *Stats, c: Charge) void {
        s.allocations +|= 1;
        s.bytes += c.bytes;
        s.peakBytes = @max(s.peakBytes, s.bytes);
        s.source(c).* += if (c.kind == .unknown) 1 else c.bytes;
    }

    fn remove(s: *Stats, c: Charge, leaked: bool) void {
        s.releases +|= 1;
        s.leaks +|= @intFromBool(leaked);
        s.bytes -= c.bytes;
        s.source(c).* -= if (c.kind == .unknown) 1 else c.bytes;
    }
};

// Ordinary calls share only an atomic byte total and one of these short
// critical sections. Only a diagnostic snapshot needs all stripes at once.
const Stripe = struct {
    mutex: std.Io.Mutex align(std.atomic.cache_line) = .init,
    totals: Stats = .{},
};
var scratch: [32]Stripe = @splat(.{});
var current: Budget = .{};

pub const Snapshot = struct { scratch: Stats, detached: Stats };

/// The instance registry uses this mutex for state changes, reports and
/// the publication of actual allocations. Budget reservations alone never
/// become live bytes. Each instance still owns its own allocation index.
pub const Ledger = struct {
    mutex: std.Io.Mutex = .init,
    totals: Stats = .{},
};

/// The registry holds its ledger lock across this read. Freeze the call
/// stripes before detached so that a transfer cannot appear on both sides.
pub fn snapshot() Snapshot {
    for (&scratch) |*s| s.mutex.lockUncancelable(io);
    defer for (&scratch) |*s| s.mutex.unlock(io);
    var result: Stats = .{};
    for (&scratch) |*s| {
        inline for (@typeInfo(Stats).@"struct".field_names) |name| {
            @field(result, name) +|= @field(s.totals, name);
        }
    }
    result.peakBytes = current.peakBytes();
    return .{ .scratch = result, .detached = detached() };
}

pub fn summary() Stats {
    return snapshot().scratch;
}

// A retained allocation can move to detached at any time. Check that
// potential sum on first retain, when failure can still be reported.
var retained: Budget = .{};
var detached_totals: Stripe = .{};

pub fn detached() Stats {
    detached_totals.mutex.lockUncancelable(io);
    defer detached_totals.mutex.unlock(io);
    return detached_totals.totals;
}

const Block = struct {
    cost: Charge,
    shared: ?*Shared = null,
};

/// Only retained blocks need a control block. It has no pointer back to
/// the owner, its hooks, or plugin code. The owner holds one reference until
/// free/deinit and each successful retain grants one independent release.
const Shared = struct {
    handle: Storage,
    token: *anyopaque,
    cost: Charge,
    refs: References = .{},

    fn create(token: *anyopaque, cost: Charge) ?*Shared {
        const s = heap.create(Shared) catch return null;
        if (!retained.claim(cost.bytes, std.math.maxInt(isize))) {
            heap.destroy(s);
            return null;
        }
        s.* = .{ .token = token, .cost = cost, .handle = .{ .context = s, .release = release } };
        return s;
    }

    fn destroy(s: *Shared) void {
        s.cost.dispose(s.token);
        retained.refund(s.cost.bytes);
        heap.destroy(s);
    }

    // Serialized against retain by the owner. While this reference is
    // live, another thread can never take the final release path.
    fn detach(s: *Shared) void {
        if (s.refs.readers() == 1) return s.destroy();
        detached_totals.mutex.lockUncancelable(io);
        detached_totals.totals.add(s.cost);
        detached_totals.mutex.unlock(io);
        release(s);
    }

    fn release(ctx: ?*const anyopaque) callconv(.c) void {
        const s: *Shared = @ptrCast(@alignCast(@constCast(ctx orelse return)));
        if (!s.refs.drop()) return;
        detached_totals.mutex.lockUncancelable(io);
        detached_totals.totals.remove(s.cost, false);
        detached_totals.mutex.unlock(io);
        s.destroy();
    }
};

pub const Owner = struct {
    hooks: ?Hooks = null,
    ledger: ?*Ledger = null,
    // Current instance state's byte counter. Only read or changed with
    // the ledger locked, including when an idle worker grows a buffer.
    state_bytes: *usize = undefined,
    table: Memory = .{ .context = null, .alloc = allocate, .free = release, .external = external, .retain = retain },
    // A foreign or already returned token is never dereferenced. The same
    // index lets us retire any outstanding blocks after a failed build.
    blocks: std.AutoHashMapUnmanaged(*anyopaque, Block) = .empty,
    mutex: std.Io.Mutex = .init,
    totals: Stats = .{},

    /// Initialize at the final address before handing the table to workers.
    pub fn api(self: *Owner) *Memory {
        if (self.table.context == null) self.table.context = self;
        return &self.table;
    }

    fn stripe(self: *Owner) *Stripe {
        const addr = @intFromPtr(self);
        return &scratch[((addr >> 5) ^ (addr >> 14)) % scratch.len];
    }

    fn lock(self: *Owner) *std.Io.Mutex {
        const mutex = if (self.hooks != null) &self.mutex else &self.stripe().mutex;
        mutex.lockUncancelable(io);
        return mutex;
    }

    pub fn stats(self: *Owner) Stats {
        const mutex = self.lock();
        defer mutex.unlock(io);
        return self.totals;
    }

    fn deny(self: *Owner) ?*anyopaque {
        const mutex = self.lock();
        defer mutex.unlock(io);
        if (self.ledger) |l| {
            l.mutex.lockUncancelable(io);
            defer l.mutex.unlock(io);
            l.totals.denied +|= 1;
            self.totals.denied +|= 1;
            return null;
        }
        self.totals.denied +|= 1;
        if (self.hooks == null) self.stripe().totals.denied +|= 1;
        return null;
    }

    fn allocate(ctx: ?*anyopaque, n: usize, alignment: usize) callconv(.c) ?*anyopaque {
        const self: *Owner = @ptrCast(@alignCast(ctx orelse return null));
        if (n == 0 or n > std.math.maxInt(isize) or alignment == 0 or
            alignment > 1 << 20 or !std.math.isPowerOfTwo(alignment)) return self.deny();
        return self.request(.{ .bytes = n, .kind = .managed, .alignment = .fromByteUnits(alignment) });
    }

    fn external(ctx: ?*anyopaque, n: usize, kind: u32) callconv(.c) ?*anyopaque {
        const self: *Owner = @ptrCast(@alignCast(ctx orelse return null));
        if (n > std.math.maxInt(isize) or (kind == 2) != (n == 0)) return self.deny();
        return self.request(.{ .bytes = n, .kind = switch (kind) {
            0 => .known,
            1 => .estimate,
            2 => .unknown,
            else => return self.deny(),
        } });
    }

    // Instance hooks may evict other entries and call stats while holding
    // the pool lock. Never enter a hook with the owner's mutex held.
    fn request(self: *Owner, c: Charge) ?*anyopaque {
        if (self.hooks) |h| if (!h.claim(h.context, c.bytes)) return self.deny();
        if (c.allocator().rawAlloc(c.size(), c.alignment, @returnAddress())) |p| {
            if (self.record(p, c)) return p;
            c.dispose(p);
        }
        if (self.hooks) |h| h.refund(h.context, c.bytes);
        return self.deny();
    }

    fn record(self: *Owner, token: *anyopaque, c: Charge) bool {
        const mutex = self.lock();
        defer mutex.unlock(io);
        // Diagnostics encode counts as signed 64-bit numbers.
        const limit = std.math.maxInt(isize);
        if (c.bytes > limit - self.totals.bytes) return false;
        self.blocks.putNoClobber(heap, token, .{ .cost = c }) catch return false;
        if (self.hooks == null) {
            if (!current.claim(c.bytes, limit)) {
                _ = self.blocks.remove(token);
                return false;
            }
            self.stripe().totals.add(c);
        }
        // Always owner -> registry. Readers holding the registry can read
        // totals directly and must never wait for an owner lock.
        if (self.ledger) |l| {
            l.mutex.lockUncancelable(io);
            defer l.mutex.unlock(io);
            l.totals.add(c);
            self.state_bytes.* += c.bytes;
            self.totals.add(c);
            return true;
        }
        self.totals.add(c);
        return true;
    }

    fn retain(ctx: ?*anyopaque, ptr: ?*anyopaque) callconv(.c) ?*Storage {
        const self: *Owner = @ptrCast(@alignCast(ctx orelse return null));
        const token = ptr orelse return null;
        const mutex = self.lock();
        defer mutex.unlock(io);
        const block = self.blocks.getPtr(token) orelse return null;
        if (block.shared == null) block.shared = Shared.create(token, block.cost) orelse return null;
        const s = block.shared.?;
        // Only this owner can increment. Other threads can only decrement.
        if (s.refs.readers() == std.math.maxInt(usize)) return null;
        s.refs.retain();
        return &s.handle;
    }

    fn release(ctx: ?*anyopaque, ptr: ?*anyopaque) callconv(.c) void {
        const self: *Owner = @ptrCast(@alignCast(ctx orelse return));
        const token = ptr orelse return;
        const mutex = self.lock();
        const entry = self.blocks.fetchRemove(token) orelse {
            mutex.unlock(io);
            return;
        };
        // A reusable owner may stay alive long after a temporary burst.
        // Keep small indices warm, but avoid retaining a large empty map.
        if (self.blocks.count() == 0 and self.blocks.capacity() > std.heap.page_size_min / @sizeOf(Block))
            self.blocks.clearAndFree(heap);
        self.disposeLocked(mutex, token, entry.value, false);
    }

    fn disposeLocked(self: *Owner, mutex: *std.Io.Mutex, token: *anyopaque, block: Block, leaked: bool) void {
        const c = block.cost;
        // Return private backing outside the registry. A shared allocation's
        // transfer to detached and debit from its owner must be indivisible.
        if (block.shared == null) c.dispose(token);
        if (self.ledger) |l| {
            l.mutex.lockUncancelable(io);
            l.totals.remove(c, leaked);
            self.state_bytes.* -= c.bytes;
        }
        if (block.shared) |s| s.detach();
        self.totals.remove(c, leaked);
        if (self.ledger) |l| l.mutex.unlock(io);
        if (self.hooks == null) {
            self.stripe().totals.remove(c, leaked);
            current.refund(c.bytes);
        }
        mutex.unlock(io);
        if (self.hooks) |h| h.refund(h.context, c.bytes);
    }

    /// After all plugin workers have joined. Concurrent diagnostic reads of
    /// stats remain valid through cleanup. Preserve final totals for reporting.
    pub fn deinit(self: *Owner) void {
        var iter = self.blocks.iterator();
        while (iter.next()) |entry| self.disposeLocked(self.lock(), entry.key_ptr.*, entry.value_ptr.*, true);
        self.blocks.clearAndFree(heap);
    }
};

const t = std.testing;

test "managed allocations honor byte alignment, reject invalid calls and isolate owners" {
    const start = summary();
    var a: Owner = .{};
    var b: Owner = .{};
    defer b.deinit();
    const m = a.api();
    const other = b.api();
    try t.expectEqual(m, a.api());
    var blocks: [21]*anyopaque = undefined;
    for (&blocks, 0..) |*block, i| {
        const alignment = @as(usize, 1) << @intCast(i);
        block.* = m.alloc(m.context, 37, alignment) orelse return error.OutOfMemory;
        try t.expectEqual(0, @intFromPtr(block.*) % alignment);
        @memset(@as(*[37]u8, @ptrCast(block.*)), @intCast(i));
        other.free(other.context, block.*);
        try t.expect(other.retain(other.context, block.*) == null);
    }
    for ([_]usize{ 0, 3, 1 << 21, std.math.maxInt(usize) }) |bad|
        try t.expect(m.alloc(m.context, 1, bad) == null);
    try t.expect(m.alloc(m.context, 0, 1) == null);
    try t.expect(m.alloc(m.context, std.math.maxInt(usize), 1 << 20) == null);
    try t.expect(m.external(m.context, 0, 0) == null);
    try t.expect(m.external(m.context, 0, 1) == null);
    try t.expect(m.external(m.context, 1, 2) == null);
    try t.expect(m.external(m.context, 1, 3) == null);
    try t.expect(m.external(m.context, std.math.maxInt(usize), 0) == null);
    try t.expectEqual(11, a.stats().denied);
    try t.expectEqual(37 * blocks.len, a.stats().managedBytes);
    try t.expectEqual(start.bytes + 37 * blocks.len, summary().bytes);
    for (blocks, 0..) |block, i| {
        const buf: *[37]u8 = @ptrCast(block);
        for (buf) |v| try t.expectEqual(i, v);
        try t.expect(m.retain(m.context, &buf[1]) == null);
        m.free(m.context, block);
        m.free(m.context, block);
    }
    m.free(m.context, null);
    a.deinit();
    try t.expectEqual(blocks.len, a.stats().releases);
    try t.expectEqual(0, a.stats().leaks);
    try t.expectEqual(start.bytes, summary().bytes);
    try t.expectEqual(0, b.stats().releases);
}

const Pool = struct {
    budget: Budget = .{},
    limit: usize,
    owner: *Owner,
    canceled: std.atomic.Value(bool) = .init(false),

    fn hooks(pool: *Pool) Hooks {
        return .{ .context = pool, .claim = claim, .refund = refund };
    }

    fn claim(ctx: *anyopaque, n: usize) bool {
        const pool: *Pool = @ptrCast(@alignCast(ctx));
        _ = pool.owner.stats(); // reentry models a diagnostic under the pool lock
        if (pool.canceled.load(.acquire)) return false;
        return pool.budget.claim(n, pool.limit);
    }

    fn refund(ctx: *anyopaque, n: usize) void {
        const pool: *Pool = @ptrCast(@alignCast(ctx));
        _ = pool.owner.stats();
        pool.budget.refund(n);
    }
};

test "failed construction rolls back reservations and keeps retained bytes until last release" {
    const before = summary();
    const prior = detached();
    var owner: Owner = .{};
    var pool: Pool = .{ .limit = 67, .owner = &owner };
    owner.hooks = pool.hooks();
    const m = owner.api();
    const managed = m.alloc(m.context, 32, 16).?;
    const known = m.external(m.context, 21, 0).?;
    const estimate = m.external(m.context, 14, 1).?;
    const unknown = m.external(m.context, 0, 2).?;
    try t.expect(m.alloc(m.context, 1, 1) == null);
    const data: *[32]u8 = @ptrCast(managed);
    @memset(data, 205);
    const hold = m.retain(m.context, managed).?;
    const second = m.retain(m.context, managed).?;
    const ticket = m.retain(m.context, known).?;
    const hidden = m.retain(m.context, unknown).?;
    const brief = m.retain(m.context, estimate).?;
    brief.release(brief.context);
    try t.expectEqual(67, owner.stats().bytes);
    try t.expectEqual(1, owner.stats().unknownCount);
    try t.expectEqual(67, pool.budget.bytes());
    try t.expectEqual(14, owner.stats().estimatedBytes);
    try t.expectEqual(before, summary());
    try t.expectEqual(prior, detached());
    m.free(m.context, managed);
    try t.expectEqual(35, pool.budget.bytes());
    try t.expectEqual(prior.managedBytes + 32, detached().managedBytes);
    try t.expect(m.retain(m.context, managed) == null);
    pool.canceled.store(true, .release);
    try t.expect(m.external(m.context, 1, 0) == null);
    owner.deinit();
    try t.expectEqual(0, pool.budget.bytes());
    try t.expectEqual(67, pool.budget.peakBytes());
    try t.expectEqual(3, owner.stats().leaks);
    try t.expectEqual(4, owner.stats().releases);
    try t.expectEqual(2, owner.stats().denied);
    owner = undefined;
    pool = undefined;
    hold.release(hold.context);
    for (data) |v| try t.expectEqual(205, v);
    try t.expectEqual(prior.bytes + 53, detached().bytes);
    try t.expectEqual(prior.knownBytes + 21, detached().knownBytes);
    try t.expectEqual(prior.unknownCount + 1, detached().unknownCount);
    try t.expectEqual(prior.allocations + 3, detached().allocations);
    ticket.release(ticket.context);
    second.release(second.context);
    hidden.release(hidden.context);
    try t.expectEqual(prior.bytes, detached().bytes);
    try t.expectEqual(prior.unknownCount, detached().unknownCount);
    try t.expectEqual(prior.releases + 3, detached().releases);
}

test "reservations reject overflow, reduced limits, and unwind on ledger failure" {
    const limit = std.math.maxInt(usize);
    var budget: Budget = .{};
    try t.expect(budget.claim(limit - 1, limit));
    try t.expect(!budget.claim(2, limit));
    try t.expect(!budget.claim(1, 1));
    try t.expect(budget.claim(1, limit));
    try t.expectEqual(limit, budget.peakBytes());
    budget.refund(limit);
    try t.expectEqual(0, budget.bytes());
    var owner: Owner = .{};
    var pool: Pool = .{ .limit = limit, .owner = &owner };
    owner.hooks = pool.hooks();
    defer owner.deinit();
    const m = owner.api();
    const huge = m.external(m.context, std.math.maxInt(isize), 1).?;
    try t.expect(m.alloc(m.context, 1, 1) == null);
    try t.expectEqual(std.math.maxInt(isize), pool.budget.bytes());
    m.free(m.context, huge);
    try t.expectEqual(0, pool.budget.bytes());
}

test "one shared budget permits exactly three concurrent reservations and denies work after cancellation" {
    const Worker = struct {
        ready: std.Io.Event = .unset,

        fn run(w: *@This(), m: *Memory, start: *std.Io.Event, finish: *std.Io.Event) void {
            start.waitUncancelable(t.io);
            const block = m.alloc(m.context, 67, 64);
            w.ready.set(t.io);
            finish.waitUncancelable(t.io);
            m.free(m.context, block);
            m.free(m.context, m.alloc(m.context, 1, 1));
        }
    };
    var owner: Owner = .{};
    var pool: Pool = .{ .limit = 3 * 67, .owner = &owner };
    owner.hooks = pool.hooks();
    defer owner.deinit();
    const m = owner.api();
    var workers: [8]Worker = @splat(.{});
    var start: std.Io.Event = .unset;
    var finish: std.Io.Event = .unset;
    var threads: [workers.len]std.Thread = undefined;
    var spawned: usize = 0;
    {
        defer {
            start.set(t.io);
            finish.set(t.io);
            for (threads[0..spawned]) |th| th.join();
        }
        for (&threads, &workers) |*th, *worker| {
            th.* = try std.Thread.spawn(.{}, Worker.run, .{ worker, m, &start, &finish });
            spawned += 1;
        }
        start.set(t.io);
        for (&workers) |*worker| worker.ready.waitUncancelable(t.io);
        try t.expectEqual(201, pool.budget.bytes());
        try t.expectEqual(201, owner.stats().managedBytes);
        try t.expectEqual(5, owner.stats().denied);
        pool.canceled.store(true, .release);
    }
    try t.expectEqual(201, pool.budget.peakBytes());
    try t.expectEqual(0, pool.budget.bytes());
    try t.expectEqual(3, owner.stats().releases);
    try t.expectEqual(13, owner.stats().denied);
}

test "concurrent owner transfers and final releases count each backing exactly once" {
    const Record = struct {
        data: *[24]u8,
        first: *Storage,
        second: *Storage,

        fn drop(m: *Memory, gate: *std.Io.Event, items: []const @This()) void {
            gate.waitUncancelable(t.io);
            for (items) |item| m.free(m.context, item.data);
        }

        fn read(items: []const @This(), first: bool, errors: *Counter) void {
            for (items, 0..) |item, i| {
                for (item.data) |v| if (v != @as(u8, @truncate(i))) {
                    _ = errors.fetchAdd(1, .monotonic);
                };
                const hold = if (first) item.first else item.second;
                hold.release(hold.context);
            }
        }
    };
    const n = 1024;
    const initial = snapshot();
    var items: [2 * n]Record = undefined;
    var ledger: Ledger = .{};
    var active_bytes: usize = 0;
    var instance: Owner = .{ .ledger = &ledger, .state_bytes = &active_bytes };
    var pool: Pool = .{ .limit = n * 24, .owner = &instance };
    instance.hooks = pool.hooks();
    defer instance.deinit();
    var call: Owner = .{};
    defer call.deinit();
    for (&items, 0..) |*item, i| {
        const m = if (i < n) instance.api() else call.api();
        const token = m.alloc(m.context, 24, 8) orelse return error.OutOfMemory;
        item.* = .{ .data = @ptrCast(token), .first = m.retain(m.context, token).?, .second = m.retain(m.context, token).? };
        @memset(item.data, @truncate(i));
    }
    var gate: std.Io.Event = .unset;
    {
        const a = try std.Thread.spawn(.{}, Record.drop, .{ instance.api(), &gate, items[0..n] });
        defer {
            gate.set(t.io);
            a.join();
        }
        const b = try std.Thread.spawn(.{}, Record.drop, .{ call.api(), &gate, items[n..] });
        defer b.join();
        gate.set(t.io);
        for (0..256) |_| {
            ledger.mutex.lockUncancelable(io);
            defer ledger.mutex.unlock(io);
            const s = snapshot();
            try t.expectEqual(active_bytes, instance.totals.managedBytes);
            try t.expectEqual(active_bytes, ledger.totals.managedBytes);
            try t.expectEqual(initial.scratch.bytes + initial.detached.bytes + items.len * 24, active_bytes + s.scratch.bytes + s.detached.bytes);
        }
    }
    try t.expectEqual(0, pool.budget.bytes());
    const held = detached();
    try t.expectEqual(initial.detached.bytes + items.len * 24, held.bytes);
    try t.expectEqual(initial.detached.allocations + items.len, held.allocations);
    var errors = Counter.init(0);
    const reader = try std.Thread.spawn(.{}, Record.read, .{ &items, true, &errors });
    Record.read(&items, false, &errors);
    reader.join();
    try t.expectEqual(0, errors.load(.monotonic));
    try t.expectEqual(initial.detached.bytes, detached().bytes);
    try t.expectEqual(initial.detached.releases + items.len, detached().releases);
}

test "retained tickets race owner teardown without calling back into a dead owner" {
    const Release = struct {
        fn worker(gate: *std.Io.Event, holds: []const *Storage) void {
            gate.waitUncancelable(t.io);
            for (holds) |hold| hold.release(hold.context);
        }
    };
    const before = detached();
    var owner: Owner = .{};
    const m = owner.api();
    var holds: [1024]*Storage = undefined;
    for (&holds, 0..) |*hold, i| {
        const ticket = if (i % 2 == 0) m.external(m.context, 37, 1).? else m.external(m.context, 0, 2).?;
        hold.* = m.retain(m.context, ticket).?;
    }
    var gate: std.Io.Event = .unset;
    const th = try std.Thread.spawn(.{}, Release.worker, .{ &gate, &holds });
    gate.set(t.io);
    owner.deinit();
    th.join();
    try t.expectEqual(holds.len, owner.stats().leaks);
    try t.expectEqual(0, owner.stats().bytes);
    try t.expectEqual(0, owner.stats().unknownCount);
    const after = detached();
    try t.expectEqual(before.bytes, after.bytes);
    try t.expectEqual(before.unknownCount, after.unknownCount);
    try t.expectEqual(after.allocations - before.allocations, after.releases - before.releases);
}

test "managed page backings survive handoff at the heap boundary" {
    const start = summary();
    const mib = 1024 * 1024;
    for ([_]usize{ mib - 1, mib, mib + 1, 3 * mib + 257 }) |size| {
        var owner: Owner = .{};
        const m = owner.api();
        const token = m.alloc(m.context, size, 1 << 18) orelse return error.OutOfMemory;
        try t.expectEqual(0, @intFromPtr(token) % (1 << 18));
        const buffer: [*]u8 = @ptrCast(token);
        buffer[0] = 7;
        buffer[size - 1] = 9;
        const hold = m.retain(m.context, token).?;
        m.free(m.context, token);
        owner.deinit();
        try t.expectEqual(start.bytes, summary().bytes);
        try t.expectEqual(7, buffer[0]);
        try t.expectEqual(9, buffer[size - 1]);
        hold.release(hold.context);
    }
}
