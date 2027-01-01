//! Process-wide, disposable plugin instances. Keep the creating code alive
//! through destruction, independently of the module set of any later caller.
const std = @import("std");
const memory = @import("memory.zig");
const Str = []const u8;
const V = std.json.Value;
const heap = std.heap.c_allocator;
const sync = std.Io.Threaded.global_single_threaded.io();

pub const max_key = 4096;
const limit = 1024;
const mib = 1024 * 1024;
const keep_idle = 128 * mib;

pub const Pin = struct {
    context: *anyopaque,
    retain: *const fn (*anyopaque) void,
    release: *const fn (*anyopaque) void,
    // Only valid for this request. The check runs under the pool lock and
    // may read atomic installation flags but must never take a session lock.
    source: ?*const anyopaque = null,
    valid: ?*const fn (*const anyopaque) bool = null,
};

pub const Create = *const fn (?*anyopaque, *memory.Memory) callconv(.c) ?*anyopaque;
pub const Destroy = *const fn (?*anyopaque, *memory.Memory) callconv(.c) void;
pub const Shrink = *const fn (?*anyopaque, *memory.Memory) callconv(.c) void;

/// The host can use a caller flag or consult the remaining subscribers of
/// a shared computation. The latter may need its own lock.
pub const Cancellation = struct {
    user: *anyopaque,
    cancel: ?*const std.atomic.Value(bool) = null,
    stopped: ?*const fn (*anyopaque) bool = null,

    pub fn cancelled(self: Cancellation) bool {
        if (self.cancel) |flag| if (flag.load(.acquire)) return true;
        if (self.stopped) |check| return check(self.user);
        return false;
    }

    fn checkUnlocked(self: Cancellation) bool {
        unlock();
        defer lock();
        return self.cancelled();
    }
};

pub const Spec = struct {
    provider: Str,
    digest: Str,
    kind: Str,
    key: Str,
    mode: u32 = 0,
    hint_bytes: usize = 0,
    shrink: ?Shrink = null,
    // Individual package digests for retirement. Matching uses digest,
    // the content identity of the whole provider dependency graph.
    packages: []const [64]u8 = &.{},

    fn valid(s: Spec) bool {
        return s.kind.len > 0 and s.kind.len <= 128 and std.unicode.utf8ValidateSlice(s.kind) and
            s.key.len <= max_key and s.mode <= 1;
    }

    fn matches(s: Spec, other: Spec) bool {
        return s.mode == other.mode and std.mem.eql(u8, s.kind, other.kind) and
            std.mem.eql(u8, s.provider, other.provider) and std.mem.eql(u8, s.digest, other.digest) and
            std.mem.eql(u8, s.key, other.key);
    }
};

pub const Stats = struct {
    limit: usize = limit,
    budgetBytes: usize = keep_idle,
    idleMs: usize = 60_000,
    bytes: usize = 0,
    peakBytes: usize = 0,
    managedBytes: usize = 0,
    knownBytes: usize = 0,
    estimatedBytes: usize = 0,
    unknownCount: usize = 0,
    creatingBytes: usize = 0,
    shrinkingBytes: usize = 0,
    destroyingBytes: usize = 0,
    activeBytes: usize = 0,
    idleBytes: usize = 0,
    active: usize = 0,
    idle: usize = 0,
    creating: usize = 0,
    shrinking: usize = 0,
    destroying: usize = 0,
    leases: usize = 0,
    requests: usize = 0,
    hits: usize = 0,
    creates: usize = 0,
    failures: usize = 0,
    waits: usize = 0,
    waiting: usize = 0,
    cancelled: usize = 0,
    rejected: usize = 0,
    allocationDenied: usize = 0,
    shrinks: usize = 0,
    shrinkBytes: usize = 0,
    evictions: usize = 0,
    destroys: usize = 0,
};

const Entry = struct {
    spec: Spec,
    identity: Str,
    owner: memory.Owner = .{},
    api: *memory.Memory = undefined,
    charged: usize = 0,
    create_ns: u64 = 0,
    hits: usize = 0,
    pin: Pin,
    destroy: Destroy,
    object: ?*anyopaque = null,
    state: enum { creating, active, idle, shrinking, destroying, failed } = .creating,
    pending_shrink: bool = false,
    reductions: ShrinkReport = .{},
    retired: bool = false,
    leases: usize = 0,
    last_use: u64 = 0,
    ready: std.Io.Condition = .init,
    waiters: usize = 0,
    next_drop: ?*Entry = null,

    fn reserve(spec: Spec, pin: Pin, destroy: Destroy) !*Entry {
        const e = try heap.create(Entry);
        errdefer heap.destroy(e);
        const bytes = try std.mem.concat(heap, u8, &.{ spec.provider, spec.digest, spec.kind, spec.key });
        e.* = .{ .spec = spec, .identity = bytes, .pin = pin, .destroy = destroy };
        errdefer heap.free(bytes);
        e.spec.packages = try heap.dupe([64]u8, spec.packages);
        e.pin.source = null;
        e.pin.valid = null;
        e.owner.hooks = .{ .context = e, .claim = charge, .refund = refund };
        e.api = e.owner.api();
        var offset: usize = 0;
        inline for (.{ "provider", "digest", "kind", "key" }) |name| {
            const len = @field(spec, name).len;
            @field(e.spec, name) = bytes[offset..][0..len];
            offset += len;
        }
        entries[count] = e;
        count += 1;
        return e;
    }

    fn remove(e: *Entry) void {
        const i = std.mem.findScalar(*Entry, entries[0..count], e).?;
        // Live entries contribute denials directly to each snapshot.
        // Keep their final total once the owner leaves the registry.
        totals.allocationDenied +|= e.owner.stats().denied;
        count -= 1;
        entries[i] = entries[count];
        std.debug.assert(e.charged == 0);
    }

    fn free(e: *Entry) void {
        heap.free(e.spec.packages);
        heap.free(e.identity);
        heap.destroy(e);
    }

    // Owner hooks run outside the owner lock. A destructor may allocate,
    // but cannot start a chain of evictions while other entries are closing.
    fn charge(ptr: *anyopaque, bytes: usize) bool {
        const e: *Entry = @ptrCast(@alignCast(ptr));
        lock();
        defer unlock();
        if (bytes > totals.budgetBytes) return false;
        while (!budget.claim(bytes, totals.budgetBytes)) {
            if (e.state == .destroying or e.state == .shrinking) return false;
            const deficit = budget.bytes() - (totals.budgetBytes - bytes);
            evict(victim(deficit, e) orelse return false);
        }
        e.charged += bytes;
        // A pooled object may have its own worker growing a cache while no
        // caller holds a lease. Start the idle timer on that path as well.
        if (e.state == .idle and budget.bytes() > keep_idle) schedule(e);
        return true;
    }

    fn refund(ptr: *anyopaque, bytes: usize) void {
        const e: *Entry = @ptrCast(@alignCast(ptr));
        lock();
        defer unlock();
        e.charged -= bytes;
        budget.refund(bytes);
    }

    // Calls into the plugin, final frees and pin release may reenter the
    // pool. Keep this entry visible until all three steps finish.
    fn dispose(e: *Entry) void {
        std.debug.assert(e.state == .destroying and e.leases == 0);
        unlock();
        const was_in_callback = in_callback;
        in_callback = true;
        e.destroy(e.object, e.api);
        e.owner.deinit();
        e.pin.release(e.pin.context);
        in_callback = was_in_callback;
        lock();
        totals.destroys +|= 1;
        e.remove();
        e.free();
    }

    fn create(e: *Entry, arg: ?*anyopaque, build: Create) ?Lease {
        unlock();
        in_callback = true;
        e.pin.retain(e.pin.context);
        const started = now();
        const object = build(arg, e.api);
        const elapsed = now() -| started;
        if (object == null) {
            e.owner.deinit();
            e.pin.release(e.pin.context);
        }
        in_callback = false;
        lock();

        if (object == null) {
            totals.failures +|= 1;
            // A later request can retry immediately. Existing followers
            // observe this attempt's failure and own its condition until then.
            e.remove();
            e.state = .failed;
            if (e.waiters == 0) e.free() else e.ready.broadcast(sync);
            return null;
        }
        e.create_ns = elapsed;
        e.object = object;
        totals.creates +|= 1;
        e.publish(1);
        return .{ .entry = e, .object = object.? };
    }

    fn publish(e: *Entry, creator: usize) void {
        // Reserve all followers' leases before publishing, even if the
        // initiator returns immediately and another thread trims the pool.
        e.state = .active;
        e.leases = creator + e.waiters;
        e.hits +|= e.waiters;
        totals.hits +|= e.waiters;
        e.ready.broadcast(sync);
    }

    fn preparing(e: *const Entry) bool {
        return e.state == .creating or e.state == .shrinking;
    }

    fn reduce(e: *Entry) usize {
        std.debug.assert(e.state == .idle and !e.retired and e.leases == 0);
        e.state = .shrinking;
        const before = e.owner.stats().bytes;
        unlock();
        in_callback = true;
        e.spec.shrink.?(e.object, e.api);
        in_callback = false;
        lock();
        const reduced = before -| e.owner.stats().bytes;
        e.reductions.count +|= 1;
        e.reductions.bytes +|= reduced;
        totals.shrinks +|= 1;
        totals.shrinkBytes +|= reduced;
        if (e.waiters != 0) {
            e.publish(0);
        } else if (e.retired or sessions == 0 or system_critical) {
            e.state = .destroying;
            e.dispose();
        } else {
            // Maintenance is not a new use. Keep the old idle deadline.
            e.state = .idle;
            if (budget.bytes() > keep_idle) schedule(null);
        }
        return reduced;
    }

    fn borrow(e: *Entry, cancellation: ?Cancellation) ?Lease {
        e.pending_shrink = false;
        if (e.preparing()) {
            totals.waits +|= 1;
            totals.waiting += 1;
            defer totals.waiting -= 1;
            e.waiters += 1;
            while (e.preparing()) {
                const signal = cancellation orelse {
                    e.ready.waitUncancelable(sync, &mutex);
                    continue;
                };
                // Cancellation flags have no notification hook. Poll only
                // these waiters. The registration protects the entry while
                // checking subscribers outside the instance lock.
                e.ready.waitTimeout(sync, &mutex, .{ .duration = .{
                    .clock = .awake,
                    .raw = .fromMilliseconds(10),
                } }) catch {};
                if (!e.preparing()) break;
                if (signal.checkUnlocked() and e.preparing()) {
                    totals.cancelled +|= 1;
                    e.waiters -= 1;
                    return null;
                }
                // Completion during the unlocked check already reserved our
                // lease. The caller will return it if cancellation won.
            }
            e.waiters -= 1;
            if (e.state == .failed) {
                if (e.waiters == 0) e.free();
                return null;
            }
        } else {
            e.state = .active;
            e.leases += 1;
            e.hits +|= 1;
            totals.hits +|= 1;
        }
        return .{ .entry = e, .object = e.object.? };
    }
};

pub const Lease = struct {
    entry: *Entry,
    object: *anyopaque,

    pub fn release(lease: Lease) void {
        lock();
        defer unlock();
        const e = lease.entry;
        std.debug.assert(e.state == .active and e.leases > 0);
        e.leases -= 1;
        if (e.leases != 0) return;
        if (e.retired or sessions == 0 or system_critical) {
            e.state = .destroying;
            e.dispose();
        } else {
            e.state = .idle;
            e.last_use = now();
            if (budget.bytes() > keep_idle) schedule(null);
        }
    }
};

// Even a zero-byte instance retains a key and a code pin.
var budget: memory.Budget = .{};
var entries: [limit]*Entry = undefined;
var count: usize = 0;
var sessions: usize = 0;
var totals: Stats = .{};
var mutex: std.Io.Mutex = .init;
threadlocal var in_callback = false;
var configured = false;
var worker: ?std.Thread = null;
var generation: u64 = 0;
var changed: std.Io.Condition = .init;
var pressure_pass = false;
var system_critical = false;

fn option(name: [*:0]const u8, fallback: usize) usize {
    const raw = std.c.getenv(name) orelse return fallback;
    const text = std.mem.span(raw);
    for (text) |b| if (!std.ascii.isDigit(b)) return fallback;
    return std.fmt.parseUnsigned(u63, text, 10) catch fallback;
}

fn configure() void {
    if (configured) return;
    configured = true;
    const ram = std.process.totalSystemMemory() catch 0;
    const share: usize = @intCast(@min(ram / 8, 8192 * mib));
    totals.budgetBytes = option("CUTRANS_INSTANCE_BYTES", if (share != 0) share else keep_idle);
    totals.idleMs = @min(option("CUTRANS_INSTANCE_IDLE_MS", totals.idleMs), std.math.maxInt(u32));
}

fn lock() void {
    mutex.lockUncancelable(sync);
    configure();
}
fn unlock() void {
    mutex.unlock(sync);
}

fn reject() ?Lease {
    totals.rejected +|= 1;
    return null;
}

pub fn acquire(spec: Spec, pin: Pin, arg: ?*anyopaque, create: Create, destroy: Destroy) ?Lease {
    return claim(spec, pin, arg, create, destroy, null);
}

pub fn acquireCancelable(spec: Spec, pin: Pin, arg: ?*anyopaque, create: Create, destroy: Destroy, signal: Cancellation) ?Lease {
    if (signal.cancel == null and signal.stopped == null) return acquire(spec, pin, arg, create, destroy);
    if (signal.cancelled()) {
        lock();
        defer unlock();
        totals.requests +|= 1;
        totals.cancelled +|= 1;
        return null;
    }
    const lease = claim(spec, pin, arg, create, destroy, signal) orelse return null;
    if (!signal.cancelled()) return lease;
    // A synchronous builder must still publish to peers that need its
    // result. Only this caller's lease ends on cancellation.
    lock();
    totals.cancelled +|= 1;
    unlock();
    lease.release();
    return null;
}

fn claim(spec: Spec, pin: Pin, arg: ?*anyopaque, create: Create, destroy: Destroy, cancellation: ?Cancellation) ?Lease {
    lock();
    defer unlock();
    totals.requests +|= 1;
    // Never wait for a peer's initializer while in another plugin callback,
    // even for different providers. Two workers could be building a cycle.
    if (in_callback or !spec.valid() or totals.budgetBytes == 0) return reject();

    while (true) {
        if (pin.valid) |valid| if (!valid(pin.source orelse return reject())) return reject();
        for (entries[0..count]) |e| {
            if (e.retired or !spec.matches(e.spec)) continue;
            if (e.state == .idle) return e.borrow(cancellation);
            if (spec.mode == 0) {
                if (e.state == .destroying) return reject();
                return e.borrow(cancellation);
            }
        }
        // A hint is neither a reservation nor an argument to matching.
        if (spec.hint_bytes > totals.budgetBytes) return reject();
        if (count < limit) {
            const e = Entry.reserve(spec, pin, destroy) catch return reject();
            return e.create(arg, create);
        }
        evict(victim(0, null) orelse return reject());
        if (cancellation) |signal| if (signal.checkUnlocked()) {
            totals.cancelled +|= 1;
            return null;
        };
        // Other callers could have claimed the key or space during disposal.
    }
}

/// Latch OS pressure before the caller sweeps existing idle instances.
/// Manual trims are one-shot operations and never change this policy.
/// Live users and followers waiting for construction still share the object.
pub fn systemCritical(active: bool) void {
    lock();
    defer unlock();
    system_critical = active;
}

pub fn open() void {
    lock();
    defer unlock();
    sessions += 1;
}

pub fn close() void {
    lock();
    sessions -= 1;
    if (sessions != 0) return unlock();
    const joining = worker;
    worker = null;
    generation += 1;
    changed.broadcast(sync);
    for (entries[0..count]) |e| e.retired = true;
    _ = collect(true);
    unlock();
    if (joining) |thread| thread.join();
}

fn now() u64 {
    return @intCast(std.Io.Timestamp.now(sync, .awake).toNanoseconds());
}

/// The background worker exists only after a large working set is returned.
/// It sleeps until a real deadline or a change, never polls or calls create.
fn schedule(allocating: ?*Entry) void {
    if (worker == null) {
        worker = std.Thread.spawn(.{}, maintain, .{generation}) catch {
            // Never synchronously join an object from its own allocation.
            while (excess()) |e| {
                if (e == allocating) break;
                evict(e);
            }
            return;
        };
    }
    changed.signal(sync);
}

fn maintain(owner: u64) void {
    lock();
    defer unlock();
    while (owner == generation) {
        const e = excess() orelse {
            changed.waitUncancelable(sync, &mutex);
            continue;
        };
        const remaining = totals.idleMs * std.time.ns_per_ms -| (now() -| e.last_use);
        if (remaining == 0) {
            evict(e);
        } else {
            changed.waitTimeout(sync, &mutex, .{ .duration = .{
                .clock = .awake,
                .raw = .fromNanoseconds(remaining),
            } }) catch {};
        }
    }
}

// Favor entries that saved expensive work repeatedly, per retained byte.
// Age discounts stale popularity. Floor sub-ms timings to suppress noise.
fn value(e: *const Entry, at: u64) f64 {
    const cost: f64 = @floatFromInt(@max(std.time.ns_per_ms, e.create_ns));
    const reuse: f64 = @floatFromInt(1 + @min(e.hits, 1023));
    const bytes: f64 = @floatFromInt(@max(e.charged, 1));
    const age: f64 = @floatFromInt((at -| e.last_use) +| std.time.ns_per_s);
    return cost * reuse / (bytes * age);
}

// If even all the idle objects together cannot satisfy the request, leave
// them intact. A zero deficit asks for an index slot, not storage.
fn victim(deficit: usize, exclude: ?*Entry) ?*Entry {
    const at = now();
    var available: usize = 0;
    var choice: ?*Entry = null;
    for (entries[0..count]) |e| {
        if (e == exclude or e.state != .idle or (deficit != 0 and e.charged == 0)) continue;
        available += e.charged;
        if (choice == null or value(e, at) < value(choice.?, at)) choice = e;
    }
    return if (available >= deficit) choice else null;
}

fn excess() ?*Entry {
    const at = now();
    const timeout = totals.idleMs * std.time.ns_per_ms;
    var idle: usize = 0;
    var oldest: ?*Entry = null;
    var expired: ?*Entry = null;
    for (entries[0..count]) |e| {
        if (e.state != .idle or e.charged == 0) continue;
        idle += e.charged;
        if (oldest == null or e.last_use < oldest.?.last_use) oldest = e;
        if (at -| e.last_use < timeout) continue;
        if (expired == null or value(e, at) < value(expired.?, at)) expired = e;
    }
    if (idle <= keep_idle) return null;
    return expired orelse oldest;
}

fn evict(e: *Entry) void {
    totals.evictions +|= 1;
    e.state = .destroying;
    e.dispose();
}

pub const ShrinkReport = struct {
    count: usize = 0,
    bytes: usize = 0,
};

/// Coalesce overlapping notifications. Mark candidates without pinning or
/// blocking them all behind one slow callback. A new lease clears its mark.
/// Never keep pointers to other entries while outside the lock.
pub fn shrinkReport() ShrinkReport {
    lock();
    defer unlock();
    if (pressure_pass or in_callback) return .{};
    pressure_pass = true;
    defer pressure_pass = false;
    for (entries[0..count]) |e|
        e.pending_shrink = e.state == .idle and !e.retired and e.spec.shrink != null;

    // Entry.remove moves the tail into a lower slot. Walking backwards
    // keeps every unvisited candidate in the remaining prefix, even when
    // other threads retire entries while a callback runs.
    var pass: ShrinkReport = .{};
    var remaining = count;
    while (remaining != 0) {
        remaining -= 1;
        if (remaining >= count) continue;
        const e = entries[remaining];
        if (!e.pending_shrink) continue;
        e.pending_shrink = false;
        if (e.state != .idle or e.retired) continue;
        pass.bytes +|= e.reduce();
        pass.count += 1;
    }
    return pass;
}

pub fn shrink() usize {
    return shrinkReport().count;
}

/// Release the objects idle at this instant. New users may continue working.
pub fn trim() usize {
    if (in_callback) return 0;
    lock();
    defer unlock();
    return collect(false);
}

/// Mark while the session is still excluding a reinstall. Finish dropping
/// idle objects after that lock is gone. Busy ones die on the last return.
pub fn markRetired(digest: [64]u8) void {
    lock();
    defer unlock();
    for (entries[0..count]) |e| {
        for (e.spec.packages) |package| {
            if (!std.mem.eql(u8, &digest, &package)) continue;
            e.retired = true;
            break;
        }
    }
}

pub fn collectRetired() usize {
    lock();
    defer unlock();
    return collect(true);
}

fn collect(only_retired: bool) usize {
    var pending: ?*Entry = null;
    var n: usize = 0;
    for (entries[0..count]) |e| {
        // An explicit full trim racing with a shrink takes precedence.
        // Let the callback and previously reserved readers finish first.
        if (e.state == .shrinking and !only_retired) e.retired = true;
        if (e.state != .idle or (only_retired and !e.retired)) continue;
        e.state = .destroying;
        e.next_drop = pending;
        pending = e;
        n += 1;
    }
    while (pending) |e| {
        pending = e.next_drop;
        e.dispose();
    }
    return n;
}

const categories = .{ "bytes", "managedBytes", "knownBytes", "estimatedBytes", "unknownCount" };

// Read each owner once, so the totals and the diagnostic rows always agree.
fn account(out: *Stats, e: *Entry, usage: memory.Stats) void {
    inline for (categories) |field| @field(out, field) +|= @field(usage, field);
    out.allocationDenied +|= usage.denied;
    switch (e.state) {
        .creating => {
            out.creating += 1;
            out.creatingBytes += usage.bytes;
        },
        .shrinking => {
            out.shrinking += 1;
            out.shrinkingBytes += usage.bytes;
        },
        .destroying => {
            out.destroying += 1;
            out.destroyingBytes += usage.bytes;
        },
        .failed => unreachable,
        .active => {
            out.active += 1;
            out.leases += e.leases;
            out.activeBytes += usage.bytes;
        },
        .idle => {
            out.idle += 1;
            out.idleBytes += usage.bytes;
        },
    }
}

pub fn stats() Stats {
    lock();
    defer unlock();
    var out = totals;
    out.peakBytes = budget.peakBytes();
    for (entries[0..count]) |e| account(&out, e, e.owner.stats());
    return out;
}

fn number(n: usize) V {
    return .{ .integer = @intCast(@min(n, std.math.maxInt(i64))) };
}

fn memoryReport(a: std.mem.Allocator, info: memory.Stats) !V {
    var row: V = .{ .object = .empty };
    inline for (@typeInfo(memory.Stats).@"struct".field_names) |field| {
        try row.object.put(a, field, number(@field(info, field)));
    }
    return row;
}

/// Copy all names under the same lock as the counters. Keys may contain
/// private binary data and are deliberately absent from diagnostics.
pub fn report(a: std.mem.Allocator) !V {
    lock();
    defer unlock();
    var info = totals;
    info.peakBytes = budget.peakBytes();
    var result: V = .{ .object = .empty };
    // Transfers from an instance or a call to detached storage must be
    // visible exactly once in this report. Hold owner locks only for copying.
    var owners: [limit]*memory.Owner = undefined;
    for (entries[0..count], 0..) |e, i| owners[i] = &e.owner;
    const usage_rows = try a.alloc(memory.Stats, count);
    defer a.free(usage_rows);
    const snapshot = memory.snapshot(owners[0..count], usage_rows);
    var rows = try std.json.Array.initCapacity(a, count);
    for (entries[0..count], usage_rows) |e, usage| {
        var row: V = .{ .object = .empty };
        try row.object.put(a, "provider", .{ .string = try a.dupe(u8, e.spec.provider) });
        try row.object.put(a, "digest", .{ .string = try a.dupe(u8, e.spec.digest) });
        try row.object.put(a, "kind", .{ .string = try a.dupe(u8, e.spec.kind) });
        try row.object.put(a, "mode", .{ .string = if (e.spec.mode == 0) "shared" else "exclusive" });
        account(&info, e, usage);
        inline for (categories) |field| try row.object.put(a, field, number(@field(usage, field)));
        try row.object.put(a, "createNs", number(e.create_ns));
        try row.object.put(a, "hits", number(e.hits));
        try row.object.put(a, "leases", number(e.leases));
        try row.object.put(a, "canShrink", .{ .bool = e.spec.shrink != null });
        try row.object.put(a, "shrinks", number(e.reductions.count));
        try row.object.put(a, "shrinkBytes", number(e.reductions.bytes));
        try row.object.put(a, "allocationDenied", number(usage.denied));
        try row.object.put(a, "status", .{ .string = @tagName(e.state) });
        rows.appendAssumeCapacity(row);
    }
    inline for (@typeInfo(Stats).@"struct".field_names) |field| {
        try result.object.put(a, field, number(@field(info, field)));
    }
    try result.object.put(a, "scratch", try memoryReport(a, snapshot.scratch));
    try result.object.put(a, "detached", try memoryReport(a, snapshot.detached));
    try result.object.put(a, "entries", .{ .array = rows });
    return result;
}

test "retention rewards build cost and reuse and discounts size and time idle" {
    const at = 10 * std.time.ns_per_s;
    var sample: Entry = undefined;
    sample.create_ns = std.time.ns_per_ms;
    sample.hits = 1;
    sample.charged = mib;
    sample.last_use = at;
    const baseline = value(&sample, at);
    sample.create_ns *= 2;
    try std.testing.expect(value(&sample, at) > baseline);
    sample.create_ns /= 2;
    sample.hits += 1;
    try std.testing.expect(value(&sample, at) > baseline);
    sample.hits -= 1;
    sample.charged *= 2;
    try std.testing.expect(value(&sample, at) < baseline);
    sample.charged /= 2;
    sample.last_use -= std.time.ns_per_s;
    try std.testing.expect(value(&sample, at) < baseline);
}

test {
    _ = @import("instances_test.zig");
}
