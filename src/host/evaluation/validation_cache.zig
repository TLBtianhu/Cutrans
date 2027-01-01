//! One disposable proof per recent composition. Only ct_validate is memoized.
//! The graph (schema, references, cycles and resources) is checked separately.
//! Proofs never borrow a snapshot, registry, operation arena or plugin handle.
const std = @import("std");
const j = @import("../values.zig");
const reads = @import("../editing/reads.zig");
const Modules = @import("../registry/modules.zig").Modules;
const equal = @import("../editing/merge.zig").equal;
const heap = std.heap.c_allocator;
const S = j.S;
const V = j.V;
const slots = 64;
const budget = 64 * 1024;

const Proof = struct {
    const Fact = struct { input: reads.Input, value: V };
    refs: std.atomic.Value(usize) = .init(1),
    arena: std.heap.ArenaAllocator = .init(heap),
    id: i64,
    package: S = "",
    code: std.StringArrayHashMapUnmanaged(S) = .empty,
    facts: []Fact = &.{},

    fn release(p: *Proof) void {
        if (p.refs.fetchSub(1, .acq_rel) != 1) return;
        p.arena.deinit();
        heap.destroy(p);
    }

    // A validator can call a linked or dynamically resolved pure function.
    // An unrelated installation is not a reason to repeat that validation.
    fn pin(p: *Proof, modules: *const Modules, name: S) !void {
        if (p.code.contains(name)) return;
        if (p.arena.queryCapacity() > budget) return error.ProofTooLarge;
        const a = p.arena.allocator();
        const entry = modules.installed(name) orelse return error.MissingPackage;
        try p.code.put(a, try a.dupe(u8, name), try a.dupe(u8, entry.digest()));
        for (entry.pkg.deps) |dep| try p.pin(modules, dep);
    }

    fn create(name: S, observed: *const reads.Reads) !*Proof {
        if (observed.inputs.count() > budget / @sizeOf(Fact)) return error.ProofTooLarge;
        const p = try heap.create(Proof);
        p.* = .{ .id = observed.id };
        errdefer p.release();
        const a = p.arena.allocator();
        p.package = try a.dupe(u8, name);
        try p.pin(observed.modules, name);
        p.facts = try a.alloc(Fact, observed.inputs.count());
        for (observed.inputs.values(), p.facts) |input, *fact| {
            const value = try input.observe(observed.a, observed.base, observed.modules);
            fact.* = .{ .input = input, .value = try j.clone(a, value) };
            fact.input.path = try a.dupe(u8, input.path);
            fact.input.params = try j.clone(a, input.params);
            if (p.arena.queryCapacity() > budget) return error.ProofTooLarge;
        }
        if (p.arena.queryCapacity() > budget) return error.ProofTooLarge;
        return p;
    }

    fn matches(p: *const Proof, name: S, candidate: *const reads.Reads) bool {
        if (candidate.id != p.id or !j.eq(p.package, name)) return false;
        for (p.code.keys(), p.code.values()) |pkg, digest| {
            if (!j.eq(candidate.modules.digest(pkg) orelse return false, digest)) return false;
        }
        for (p.facts) |fact| {
            const value = fact.input.observe(candidate.a, candidate.base, candidate.modules) catch return false;
            if (!equal(fact.value, value)) return false;
        }
        return true;
    }
};

/// Workers share immutable proofs. Lock only a pointer swap or retention.
/// Eviction, incomplete evidence or a cache allocation failure means a miss.
pub const Cache = struct {
    refs: std.atomic.Value(usize) = .init(1),
    mutex: std.c.pthread_mutex_t = .{},
    entries: [slots]?*Proof = @splat(null),

    pub fn create() !*Cache {
        const cache = try heap.create(Cache);
        cache.* = .{};
        return cache;
    }

    pub fn retain(cache: *Cache) *Cache {
        _ = cache.refs.fetchAdd(1, .monotonic);
        return cache;
    }

    pub fn release(cache: *Cache) void {
        if (cache.refs.fetchSub(1, .acq_rel) != 1) return;
        for (cache.entries) |item| if (item) |proof| proof.release();
        _ = std.c.pthread_mutex_destroy(&cache.mutex);
        heap.destroy(cache);
    }

    pub fn accepts(cache: *Cache, name: S, candidate: *const reads.Reads) bool {
        _ = std.c.pthread_mutex_lock(&cache.mutex);
        const item = cache.entries[@intCast(@mod(candidate.id, slots))];
        if (item) |proof| _ = proof.refs.fetchAdd(1, .monotonic);
        _ = std.c.pthread_mutex_unlock(&cache.mutex);
        const proof = item orelse return false;
        defer proof.release();
        return proof.matches(name, candidate);
    }

    pub fn remember(cache: *Cache, name: S, observed: *const reads.Reads) void {
        const proof = Proof.create(name, observed) catch return;
        const index: usize = @intCast(@mod(proof.id, slots));
        _ = std.c.pthread_mutex_lock(&cache.mutex);
        const old = cache.entries[index];
        cache.entries[index] = proof;
        _ = std.c.pthread_mutex_unlock(&cache.mutex);
        if (old) |previous| previous.release();
    }
};
