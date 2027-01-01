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

    fn check(pin: Pin) Failure!void {
        if (pin.valid) |valid| if (!valid(pin.source orelse return error.Invalid)) return error.Unavailable;
    }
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
    // The synchronous caller's own result. Never retained by an Entry.
    observed: ?*const ?anyerror = null,

    pub fn cancelled(self: Cancellation) bool {
        if (self.cancel) |flag| if (flag.load(.acquire)) return true;
        if (self.stopped) |check| return check(self.user);
        return false;
    }

    fn observedCancellation(self: Cancellation) bool {
        const result = self.observed orelse return false;
        const failure = result.* orelse return false;
        return failure == error.Cancelled;
    }

    fn checkUnlocked(self: Cancellation) bool {
        unlock();
        defer lock();
        return self.cancelled();
    }
};

pub const Status = enum(u32) { ok, budget, cancelled, failed, invalid, unavailable };

pub const Spec = struct {
    provider: Str,
    digest: Str,
    kind: Str,
    key: Str,
    mode: u32 = 0,
    hint_bytes: usize = 0,
    shrink: ?Shrink = null,
    status: ?*u32 = null,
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
    const State = enum { creating, active, idle, shrinking, destroying, failed };
    instance: usize,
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
    state: State = .creating,
    pending_shrink: bool = false,
    build_over_budget: bool = false,
    pool: ?memory.PoolSample = null,
    idle_shrink: bool = false,
    reductions: ShrinkReport = .{},
    retired: bool = false,
    leases: usize = 0,
    last_use: u64 = 0,
    ready: std.Io.Condition = .init,
    waiters: usize = 0,
    awaiting_builder: bool = false,
    pending_trim: u64 = 0,

    fn reserve(spec: Spec) !*Entry {
        if (last_instance == std.math.maxInt(u53)) return error.InstanceIdsExhausted;
        const e = try heap.create(Entry);
        errdefer heap.destroy(e);
        const bytes = try std.mem.concat(heap, u8, &.{ spec.provider, spec.digest, spec.kind, spec.key });
        e.* = .{ .instance = last_instance + 1, .spec = spec, .identity = bytes, .pin = undefined, .destroy = undefined };
        // Status belongs to the current caller, including on a shared hit.
        e.spec.status = null;
        errdefer heap.free(bytes);
        e.spec.packages = try heap.dupe([64]u8, spec.packages);
        e.owner.hooks = .{ .context = e, .claim = charge, .refund = refund, .report = reportPool };
        e.owner.ledger = &ledger;
        e.owner.state_bytes = &totals.creatingBytes;
        e.api = e.owner.api();
        var offset: usize = 0;
        inline for (.{ "provider", "digest", "kind", "key" }) |name| {
            const len = @field(spec, name).len;
            @field(e.spec, name) = bytes[offset..][0..len];
            offset += len;
        }
        entries[count] = e;
        count += 1;
        totals.creating += 1;
        last_instance = e.instance;
        return e;
    }

    // The registry mutex excludes concurrent changes to owner.totals and
    // state_bytes. Move a live object as a unit, including when a waiter
    // takes over or a worker is allocating in the background.
    fn transition(e: *Entry, next: State) void {
        if (e.state == next) return;
        switch (e.state) {
            .failed => unreachable,
            inline else => |state| @field(totals, @tagName(state)) -= 1,
        }
        const bytes = e.owner.totals.bytes;
        e.owner.state_bytes.* -= bytes;
        e.state = next;
        switch (next) {
            .failed => unreachable,
            inline else => |state| {
                @field(totals, @tagName(state)) += 1;
                e.owner.state_bytes = &@field(totals, @tagName(state) ++ "Bytes");
                e.owner.state_bytes.* += bytes;
            },
        }
    }

    fn remove(e: *Entry) void {
        const i = std.mem.findScalar(*Entry, entries[0..count], e).?;
        switch (e.state) {
            .creating => totals.creating -= 1,
            .destroying => totals.destroying -= 1,
            else => unreachable,
        }
        count -= 1;
        // Preserve creation order so a continuation survives removals.
        std.mem.copyForwards(*Entry, entries[i..count], entries[i + 1 ..][0 .. count - i]);
        std.debug.assert(e.charged == 0 and e.owner.totals.bytes == 0);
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
        if (bytes > totals.budgetBytes) return e.budgetDenied();
        while (!budget.claim(bytes, totals.budgetBytes)) {
            if (e.state == .destroying or e.state == .shrinking) return false;
            const deficit = budget.bytes() - (totals.budgetBytes - bytes);
            evict(victim(deficit, e) orelse return e.budgetDenied());
        }
        e.charged += bytes;
        // A pooled object may have its own worker growing a cache while no
        // caller holds a lease. Start the idle timer on that path as well.
        if (e.state == .idle and budget.bytes() > keep_idle) schedule(e);
        return true;
    }

    // This is the exact allocator that failed. A denial elsewhere, an
    // invalid request or an OS allocation failure cannot set this flag.
    fn budgetDenied(e: *Entry) bool {
        if (e.state == .creating) e.build_over_budget = true;
        return false;
    }

    fn buildFailure(e: *const Entry) Failure {
        return if (e.build_over_budget) error.Budget else error.Failed;
    }

    fn refund(ptr: *anyopaque, bytes: usize) void {
        const e: *Entry = @ptrCast(@alignCast(ptr));
        lock();
        defer unlock();
        e.charged -= bytes;
        budget.refund(bytes);
    }

    // This sample may describe the very same pages as one or more charged
    // instances. Publish it coherently without counting any of them twice.
    fn reportPool(ptr: *anyopaque, sample: memory.PoolSample) void {
        const e: *Entry = @ptrCast(@alignCast(ptr));
        lock();
        defer unlock();
        const prior = if (e.pool) |p| p.reports else 0;
        e.pool = sample;
        e.pool.?.reports = prior +| 1;
        if (e.idleDeadline() != null) schedule(e);
    }

    fn idleDeadline(e: *const Entry) ?u64 {
        if (e.state != .idle or e.retired or e.pending_trim != 0 or !e.idle_shrink) return null;
        const sample = e.pool orelse return null;
        if (sample.idleDelayMs == 0 or sample.reclaimableBytes == 0) return null;
        return e.last_use +| @as(u64, sample.idleDelayMs) * std.time.ns_per_ms;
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

    // Only the queue survives a cancelled constructor. Bind the current
    // caller's code and callbacks before leaving the registry lock.
    fn create(e: *Entry, spec: Spec, pin: Pin, arg: ?*anyopaque, build: Create, destroy: Destroy, cancellation: ?Cancellation) Attempt {
        e.awaiting_builder = false;
        e.pin = .{ .context = pin.context, .retain = pin.retain, .release = pin.release };
        e.spec.shrink = spec.shrink;
        e.spec.hint_bytes = spec.hint_bytes;
        e.destroy = destroy;
        unlock();
        in_callback = true;
        e.pin.retain(e.pin.context);
        const started = now();
        const object = build(arg, e.api);
        const elapsed = now() -| started;
        const abandoned = object == null and cancellation != null and cancellation.?.observedCancellation();
        if (object == null) {
            e.owner.deinit();
            e.pin.release(e.pin.context);
        }
        in_callback = false;
        lock();

        if (object == null) {
            if (abandoned) totals.cancelled +|= 1 else totals.failures +|= 1;
            // Keep the queue registered across the gap. A reader may be
            // checking cancellation outside the lock during the entire next
            // construction and must still receive its result or failure.
            if (abandoned and e.waiters != 0) {
                e.awaiting_builder = true;
                e.build_over_budget = false;
                e.pool = null;
                e.pin = undefined;
                e.destroy = undefined;
                e.spec.shrink = null;
                e.ready.broadcast(sync);
                return error.Cancelled;
            }
            e.remove();
            e.state = .failed;
            const reason = if (abandoned) error.Cancelled else e.buildFailure();
            if (e.waiters == 0) e.free() else e.ready.broadcast(sync);
            return reason;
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
        e.transition(.active);
        e.pending_trim = 0;
        e.leases = creator + e.waiters;
        totals.leases += e.leases;
        e.hits +|= e.waiters;
        totals.hits +|= e.waiters;
        e.ready.broadcast(sync);
    }

    fn preparing(e: *const Entry) bool {
        return e.state == .creating or e.state == .shrinking;
    }

    fn reduce(e: *Entry) usize {
        std.debug.assert(e.state == .idle and !e.retired and e.leases == 0);
        // A pressure pass and an idle timer can race to the same object.
        // Do not re-arm the timer until a new lease has been returned.
        e.pending_shrink = false;
        e.idle_shrink = false;
        e.transition(.shrinking);
        const before = e.owner.totals.bytes;
        unlock();
        in_callback = true;
        e.spec.shrink.?(e.object, e.api);
        in_callback = false;
        lock();
        const reduced = before -| e.owner.totals.bytes;
        e.reductions.count +|= 1;
        e.reductions.bytes +|= reduced;
        totals.shrinks +|= 1;
        totals.shrinkBytes +|= reduced;
        if (e.waiters != 0) {
            e.publish(0);
        } else if (e.retired or e.pending_trim != 0 or sessions == 0 or system_critical) {
            e.transition(.destroying);
            e.dispose();
        } else {
            // Maintenance is not a new use. Keep the old idle deadline.
            e.transition(.idle);
            if (budget.bytes() > keep_idle) schedule(null);
        }
        return reduced;
    }

    fn leaveHandoff(e: *Entry) void {
        if (!e.awaiting_builder or e.waiters != 0) return;
        e.remove();
        e.free();
    }

    // null elects this caller to construct on the existing queue.
    fn borrow(e: *Entry, cancellation: ?Cancellation) Failure!?Lease {
        e.pending_shrink = false;
        if (e.preparing()) {
            totals.waits +|= 1;
            totals.waiting += 1;
            defer totals.waiting -= 1;
            e.waiters += 1;
            while (e.preparing()) {
                if (!e.awaiting_builder) {
                    if (cancellation == null) {
                        e.ready.waitUncancelable(sync, &ledger.mutex);
                        continue;
                    }
                    // Cancellation flags have no notification hook. Poll only
                    // these waiters and keep their registration throughout.
                    e.ready.waitTimeout(sync, &ledger.mutex, .{ .duration = .{
                        .clock = .awake,
                        .raw = .fromMilliseconds(10),
                    } }) catch {};
                    if (!e.preparing()) break;
                }
                const stopped = if (cancellation) |signal| signal.checkUnlocked() else false;
                // A completed operation has already reserved our lease.
                if (!e.preparing()) break;
                if (stopped) {
                    totals.cancelled +|= 1;
                    e.waiters -= 1;
                    e.leaveHandoff();
                    return error.Cancelled;
                }
                if (e.awaiting_builder) break;
            }
            e.waiters -= 1;
            if (e.awaiting_builder) return null;
            if (e.state == .failed) {
                const reason = e.buildFailure();
                if (e.waiters == 0) e.free();
                return reason;
            }
        } else {
            e.transition(.active);
            e.pending_trim = 0;
            e.leases += 1;
            totals.leases += 1;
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
        totals.leases -= 1;
        if (e.leases != 0) return;
        if (e.retired or sessions == 0 or system_critical) {
            e.transition(.destroying);
            e.dispose();
        } else {
            e.transition(.idle);
            e.last_use = now();
            e.idle_shrink = e.spec.shrink != null;
            if (budget.bytes() > keep_idle or e.idleDeadline() != null) schedule(null);
        }
    }
};

// Even a zero-byte instance retains a key and a code pin.
var budget: memory.Budget = .{};
var entries: [limit]*Entry = undefined;
var count: usize = 0;
var last_instance: usize = 0;
var sessions: usize = 0;
var totals: Stats = .{};
var ledger: memory.Ledger = .{};
threadlocal var in_callback = false;
var configured = false;
var worker: ?std.Thread = null;
var generation: u64 = 0;
var changed: std.Io.Condition = .init;
var pressure_pass = false;
var trim_round: u64 = 0;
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
    ledger.mutex.lockUncancelable(sync);
    configure();
}
fn unlock() void {
    ledger.mutex.unlock(sync);
}

const Failure = error{ Budget, Cancelled, Failed, Invalid, Unavailable };
const Attempt = Failure!Lease;

fn reject(reason: Failure) Failure {
    totals.rejected +|= 1;
    return reason;
}

fn deliver(spec: Spec, result: Attempt) ?Lease {
    if (spec.status) |status| {
        const outcome: Status = if (result) |_| .ok else |err| switch (err) {
            error.Budget => .budget,
            error.Cancelled => .cancelled,
            error.Failed => .failed,
            error.Invalid => .invalid,
            error.Unavailable => .unavailable,
        };
        status.* = @backingInt(outcome);
    }
    return result catch null;
}

pub fn acquire(spec: Spec, pin: Pin, arg: ?*anyopaque, create: Create, destroy: Destroy) ?Lease {
    return deliver(spec, claim(spec, pin, arg, create, destroy, null));
}

pub fn acquireCancelable(spec: Spec, pin: Pin, arg: ?*anyopaque, create: Create, destroy: Destroy, signal: Cancellation) ?Lease {
    if (signal.cancel == null and signal.stopped == null) return acquire(spec, pin, arg, create, destroy);
    if (signal.cancelled()) {
        lock();
        defer unlock();
        totals.requests +|= 1;
        totals.cancelled +|= 1;
        return deliver(spec, error.Cancelled);
    }
    const lease = claim(spec, pin, arg, create, destroy, signal) catch |err| return deliver(spec, err);
    if (!signal.cancelled()) return deliver(spec, lease);
    // A synchronous builder must still publish to peers that need its
    // result. Only this caller's lease ends on cancellation.
    lock();
    totals.cancelled +|= 1;
    unlock();
    lease.release();
    return deliver(spec, error.Cancelled);
}

fn claim(spec: Spec, pin: Pin, arg: ?*anyopaque, create: Create, destroy: Destroy, cancellation: ?Cancellation) Attempt {
    lock();
    defer unlock();
    totals.requests +|= 1;
    // Never wait for a peer's initializer while in another plugin callback,
    // even for different providers. Two workers could be building a cycle.
    if (in_callback or !spec.valid()) return reject(error.Invalid);
    if (totals.budgetBytes == 0) return reject(error.Budget);

    while (true) {
        pin.check() catch |err| return reject(err);
        for (entries[0..count]) |e| {
            if (e.retired or !spec.matches(e.spec)) continue;
            if (spec.mode != 0 and e.state != .idle) continue;
            if (e.state == .destroying) return reject(error.Unavailable);
            if (try e.borrow(cancellation)) |lease| return lease;
            // No lock gap between a successful election and rebinding. A
            // retired provider or an invalid requester cannot revive a key.
            if (e.retired or spec.hint_bytes > totals.budgetBytes) {
                const reason: Failure = if (e.retired) error.Unavailable else error.Budget;
                e.leaveHandoff();
                return reject(reason);
            }
            pin.check() catch |err| {
                e.leaveHandoff();
                return reject(err);
            };
            return e.create(spec, pin, arg, create, destroy, cancellation);
        } else {
            // A hint is neither a reservation nor an argument to matching.
            if (spec.hint_bytes > totals.budgetBytes) return reject(error.Budget);
            if (count < limit) {
                const e = Entry.reserve(spec) catch return reject(error.Unavailable);
                return e.create(spec, pin, arg, create, destroy, cancellation);
            }
            evict(victim(0, null) orelse return reject(error.Unavailable));
        }
        // After an eviction, do not keep pointers
        // into the previous scan while consulting the caller's subscribers.
        if (cancellation) |signal| if (signal.checkUnlocked()) {
            totals.cancelled +|= 1;
            return error.Cancelled;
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

/// Both global retention and provider-chosen idle delays use one worker.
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
        const action = nextMaintenance() orelse {
            changed.waitUncancelable(sync, &ledger.mutex);
            continue;
        };
        const remaining = action.deadline -| now();
        if (remaining == 0) {
            if (action.shrink) {
                _ = action.entry.reduce();
            } else {
                evict(action.entry);
            }
        } else {
            changed.waitTimeout(sync, &ledger.mutex, .{ .duration = .{
                .clock = .awake,
                .raw = .fromNanoseconds(remaining),
            } }) catch {};
        }
    }
}

const Maintenance = struct { entry: *Entry, deadline: u64, shrink: bool };

fn nextMaintenance() ?Maintenance {
    var next: ?Maintenance = null;
    if (excess()) |e| next = .{
        .entry = e,
        .deadline = e.last_use +| totals.idleMs * std.time.ns_per_ms,
        .shrink = false,
    };
    for (entries[0..count]) |e| {
        const deadline = e.idleDeadline() orelse continue;
        if (next == null or deadline < next.?.deadline)
            next = .{ .entry = e, .deadline = deadline, .shrink = true };
    }
    return next;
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
    e.transition(.destroying);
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
        e.pending_shrink = e.state == .idle and !e.retired and e.pending_trim == 0 and e.spec.shrink != null;

    // Walking backwards keeps every unvisited candidate in the remaining
    // prefix, even if another thread removes earlier rows in a callback.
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
    // A scan owns only a mark. Borrowing cancels it, and another scan
    // may take it over. Do not pin a later object behind a slow destructor.
    trim_round +%= 1;
    if (trim_round == 0) trim_round = 1;
    const pass = trim_round;
    for (entries[0..count]) |e| {
        if (only_retired and !e.retired) continue;
        if (e.state != .idle and e.state != .shrinking) continue;
        e.pending_trim = pass;
        e.pending_shrink = false;
    }
    // Like shrinkReport, scan backwards after every unlocked callback.
    var remaining = count;
    var n: usize = 0;
    while (remaining != 0) {
        remaining -= 1;
        if (remaining >= count) continue;
        const e = entries[remaining];
        if (e.pending_trim != pass or e.state != .idle) continue;
        e.transition(.destroying);
        n += 1;
        e.dispose();
    }
    return n;
}

const categories = .{ "bytes", "managedBytes", "knownBytes", "estimatedBytes", "unknownCount" };

fn statsLocked() Stats {
    var out = totals;
    out.peakBytes = budget.peakBytes();
    inline for (categories) |field| @field(out, field) = @field(ledger.totals, field);
    out.allocationDenied = ledger.totals.denied;
    return out;
}

pub fn stats() Stats {
    lock();
    defer unlock();
    return statsLocked();
}

fn number(n: usize) V {
    return .{ .integer = @intCast(@min(n, std.math.maxInt(i64))) };
}

fn memoryReport(a: std.mem.Allocator, info: anytype) !V {
    var row: V = .{ .object = .empty };
    const fields = @typeInfo(@TypeOf(info)).@"struct".field_names;
    try row.object.ensureTotalCapacity(a, fields.len);
    inline for (fields) |field| {
        try row.object.put(a, field, number(@field(info, field)));
    }
    return row;
}

pub const Page = struct {
    provider: ?Str = null,
    instance: ?usize = null,
    after: usize = 0,
    size: usize = limit,

    fn matches(page: Page, e: *const Entry) bool {
        if (page.instance) |id| if (id != e.instance) return false;
        if (page.provider) |name| if (!std.mem.eql(u8, name, e.spec.provider)) return false;
        return true;
    }
};

// A row must survive concurrent trim and unload. Copy only public identity
// bytes, never a private key, a plugin pointer or an owning registry entry.
const Row = struct {
    instance: usize,
    provider: Str,
    digest: Str,
    kind: Str,
    mode: Str,
    usage: memory.Stats,
    create_ns: u64,
    hits: usize,
    leases: usize,
    can_shrink: bool,
    reductions: ShrinkReport,
    state: Entry.State,
    pool: ?memory.PoolSample,

    fn copy(a: std.mem.Allocator, e: *const Entry) !Row {
        const spec = e.spec;
        const first = spec.provider.len;
        const second = first + spec.digest.len;
        const names = try a.dupe(u8, e.identity[0 .. second + spec.kind.len]);
        return .{
            .instance = e.instance,
            .provider = names[0..first],
            .digest = names[first..second],
            .kind = names[second..],
            .mode = if (spec.mode == 0) "shared" else "exclusive",
            .usage = e.owner.totals,
            .create_ns = e.create_ns,
            .hits = e.hits,
            .leases = e.leases,
            .can_shrink = spec.shrink != null,
            .reductions = e.reductions,
            .state = e.state,
            .pool = e.pool,
        };
    }

    fn json(e: Row, a: std.mem.Allocator) !V {
        var row: V = .{ .object = .empty };
        try row.object.ensureTotalCapacity(a, categories.len + 14);
        try row.object.put(a, "instance", number(e.instance));
        inline for (.{ "provider", "digest", "kind", "mode" }) |field|
            try row.object.put(a, field, .{ .string = @field(e, field) });
        inline for (categories) |field| try row.object.put(a, field, number(@field(e.usage, field)));
        try row.object.put(a, "createNs", number(e.create_ns));
        try row.object.put(a, "hits", number(e.hits));
        try row.object.put(a, "leases", number(e.leases));
        try row.object.put(a, "canShrink", .{ .bool = e.can_shrink });
        try row.object.put(a, "shrinks", number(e.reductions.count));
        try row.object.put(a, "shrinkBytes", number(e.reductions.bytes));
        try row.object.put(a, "allocationDenied", number(e.usage.denied));
        try row.object.put(a, "status", .{ .string = @tagName(e.state) });
        try row.object.put(a, "pool", if (e.pool) |sample| try memoryReport(a, sample) else .null);
        return row;
    }
};

const Snapshot = struct {
    info: Stats,
    transient: memory.Snapshot,
    rows: []const Row = &.{},
    total: usize = 0,
    offset: usize = 0,

    fn capture(a: std.mem.Allocator, query: ?Page) !Snapshot {
        lock();
        defer unlock();
        var result: Snapshot = .{ .info = statsLocked(), .transient = memory.snapshot() };
        const page = query orelse return result;
        const rows = try a.alloc(Row, @min(count, if (page.instance != null) 1 else page.size));
        var n: usize = 0;
        for (entries[0..count]) |e| {
            if (!page.matches(e)) continue;
            result.total += 1;
            if (e.instance <= page.after) {
                result.offset += 1;
            } else if (n < rows.len) {
                rows[n] = try Row.copy(a, e);
                n += 1;
            }
        }
        result.rows = rows[0..n];
        return result;
    }
};

/// Only the requested rows are copied while the pool is locked. JSON
/// construction and delivery never hold up another borrow or allocation.
pub fn report(a: std.mem.Allocator, query: ?Page) !V {
    const snapshot = try Snapshot.capture(a, query);
    var result = try memoryReport(a, snapshot.info);
    try result.object.put(a, "scratch", try memoryReport(a, snapshot.transient.scratch));
    try result.object.put(a, "detached", try memoryReport(a, snapshot.transient.detached));
    if (query != null) {
        var rows = try std.json.Array.initCapacity(a, snapshot.rows.len);
        for (snapshot.rows) |row| rows.appendAssumeCapacity(try row.json(a));
        var page = try memoryReport(a, .{ .total = snapshot.total, .offset = snapshot.offset });
        const end = snapshot.offset + snapshot.rows.len;
        try page.object.put(a, "nextAfter", if (end < snapshot.total) number(snapshot.rows[snapshot.rows.len - 1].instance) else .null);
        try result.object.put(a, "entryPage", page);
        try result.object.put(a, "entries", .{ .array = rows });
    }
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
