//! Optional providers are resolved out of the work's reference graph.
//! Pin each implementation's static closure, compile on the calling lane,
//! and never keep a coordinator lock while running foreign code.
const std = @import("std");
const j = @import("../values.zig");
const Modules = @import("modules.zig").Modules;
const bridge = @import("../execution/bridge.zig");
const S = j.S;
const A = j.A;
const V = j.V;
const heap = std.heap.c_allocator;
const validName = @import("../validator/manifest.zig").validName;

/// Keys are exact service names. Folding case or replacing punctuation
/// would merge unrelated services and accidentally read host settings.
fn preferences(a: A) !V {
    const text = std.c.getenv("CUTRANS_PROVIDERS") orelse return j.empty;
    const map = std.json.parseFromSliceLeaky(V, a, std.mem.span(text), .{ .duplicate_field_behavior = .@"error" }) catch |err| {
        if (err == error.OutOfMemory) return err;
        return error.InvalidProviders;
    };
    if (map != .object) return error.InvalidProviders;
    for (map.object.keys(), map.object.values()) |key, value| {
        validName(key) catch return error.InvalidProviders;
        if (value != .string) return error.InvalidProviders;
        validName(value.string) catch return error.InvalidProviders;
    }
    return map;
}

fn lookup(map: V, key: S) ?S {
    return if (j.get(map, key)) |v| v.string else null;
}

pub fn chosen(a: A, service: S, explicit: ?S) !?S {
    try validName(service);
    if (explicit) |one| return one;
    return lookup(try preferences(a), service);
}

const Issue = struct { err: anyerror, detail: S };
const Offer = struct {
    service: S,
    name: S,
    uses: []const S,
    issue: ?Issue,

    fn before(_: void, l: Offer, r: Offer) bool {
        if (j.eq(l.name, r.name)) return std.mem.lessThan(u8, l.service, r.service);
        return std.mem.lessThan(u8, l.name, r.name);
    }
};

/// One set of choices for the whole registry. A dependent cannot silently
/// dispatch to a different provider than service.call would for that service.
const Providers = struct {
    const Choice = struct {
        pin: ?S,
        winner: ?*const Offer = null,
        first: ?*const Offer = null,
        seen: bool = false,
    };
    const Step = struct { offer: *const Offer, next: usize = 0 };
    a: A,
    pins: V,
    offers: std.ArrayList(Offer) = .empty,
    choices: std.StringArrayHashMapUnmanaged(Choice) = .empty,
    stack: []Step = &.{},

    fn mention(p: *Providers, service: S) !void {
        const entry = try p.choices.getOrPut(p.a, service);
        if (!entry.found_existing) entry.value_ptr.* = .{ .pin = lookup(p.pins, service) };
    }

    fn init(mods: *Modules, a: A) !Providers {
        var p = Providers{ .a = a, .pins = try preferences(a) };
        // Only the static package closure is probed here. An unavailable
        // provider is local to this query and must not poison the session.
        var probe = mods.*;
        probe.a = a;
        for (mods.packages.values()) |e| {
            const pkg = e.pkg;
            if (pkg.services.len == 0) continue;
            var issue: ?Issue = null;
            if (!mods.enabled(pkg.name)) {
                issue = .{ .err = error.PluginDisabled, .detail = pkg.name };
            } else {
                probe.require(pkg.name) catch |err| {
                    if (err == error.OutOfMemory) return err;
                    issue = .{ .err = err, .detail = probe.diagnostic };
                };
            }
            for (pkg.uses) |service| try p.mention(service);
            for (pkg.services) |service| {
                try p.mention(service);
                try p.offers.append(a, .{ .service = service, .name = pkg.name, .uses = pkg.uses, .issue = issue });
            }
        }
        try p.select();
        return p;
    }

    fn missing(p: *const Providers, o: *const Offer) ?S {
        for (o.uses) |key| if (p.choices.get(key).?.winner == null) return key;
        return null;
    }

    /// Existing winners form a DAG. Replacing one edge can only make a
    /// cycle through this particular service. An explicit stack also gives
    /// us a concrete path for diagnostics in arbitrarily deep declarations.
    fn cycle(p: *Providers, root: *const Offer) []const Step {
        const winner = p.choices.get(root.service).?.winner orelse return &.{};
        if (winner == root or root.uses.len == 0) return &.{};
        for (p.choices.values()) |*s| s.seen = false;
        var depth: usize = 1;
        p.stack[0] = .{ .offer = root };
        while (depth > 0) {
            const step = &p.stack[depth - 1];
            if (step.next == step.offer.uses.len) {
                depth -= 1;
                continue;
            }
            const key = step.offer.uses[step.next];
            step.next += 1;
            if (j.eq(key, root.service)) return p.stack[0..depth];
            const s = p.choices.getPtr(key).?;
            if (s.seen) continue;
            s.seen = true;
            p.stack[depth] = .{ .offer = s.winner.? };
            depth += 1;
        }
        return &.{};
    }

    fn select(p: *Providers) !void {
        std.mem.sort(Offer, p.offers.items, {}, Offer.before);
        p.stack = try p.a.alloc(Step, p.choices.count());
        // Each successful pass either supplies a missing service or improves
        // a package name. In particular a broken first offer cannot mask a
        // later independent implementation that breaks a dependency cycle.
        var changed = true;
        while (changed) {
            changed = false;
            for (p.offers.items) |*o| {
                const s = p.choices.getPtr(o.service).?;
                if (s.pin) |pin| {
                    if (!j.eq(pin, o.name)) continue;
                } else if (o.issue != null and o.issue.?.err == error.PluginDisabled) continue;
                if (s.first == null) s.first = o;
                if (o.issue != null) continue;
                if (s.winner) |w| if (!Offer.before({}, o.*, w.*)) continue;
                if (p.missing(o) != null or p.cycle(o).len != 0) continue;
                s.winner = o;
                changed = true;
            }
        }
    }

    fn candidate(p: *const Providers, service: S, explicit: ?S) ?*const Offer {
        const s = p.choices.get(service) orelse return null;
        if (explicit) |name| {
            for (p.offers.items) |*o| if (j.eq(o.service, service) and j.eq(o.name, name)) return o;
            return null;
        }
        return s.winner orelse s.first;
    }

    fn diagnose(p: *Providers, service: S, explicit: ?S, candidate_offer: ?*const Offer) !?Issue {
        if (candidate_offer) |o| {
            if (p.choices.get(service).?.winner == o) return null;
            if (o.issue == null and p.missing(o) == null) {
                const loop = p.cycle(o);
                if (loop.len == 0) return null;
                var names: std.ArrayList(S) = .empty;
                for (loop) |step| try names.appendSlice(p.a, &.{ step.offer.service, step.offer.name });
                try names.append(p.a, service);
                return .{ .err = error.ServiceDependencyCycle, .detail = try std.mem.join(p.a, " → ", names.items) };
            }
        }
        // Follow one unsatisfied path. No LLVM compilation or invocation is
        // needed to explain an absent, disabled or cyclic implementation.
        for (p.choices.values()) |*s| s.seen = false;
        var path: std.ArrayList(S) = .empty;
        var key = service;
        var offer = candidate_offer;
        const failure = while (true) {
            try path.append(p.a, key);
            const s = p.choices.getPtr(key);
            if (s) |slot| {
                if (slot.seen) break error.ServiceDependencyCycle;
                slot.seen = true;
            }
            const o = offer orelse {
                const pin = if (path.items.len == 1) explicit orelse lookup(p.pins, service) else s.?.pin;
                if (pin) |name| try path.append(p.a, name);
                break error.MissingService;
            };
            if (o.issue) |issue| {
                if (!std.mem.startsWith(u8, issue.detail, o.name)) try path.append(p.a, o.name);
                try path.append(p.a, issue.detail);
                break issue.err;
            }
            try path.append(p.a, o.name);
            key = p.missing(o).?;
            offer = p.choices.get(key).?.first;
        };
        return .{ .err = failure, .detail = try std.mem.join(p.a, " → ", path.items) };
    }
};

fn resolve(mods: *Modules, a: A, service: S, explicit: ?S, detail: *?S) !S {
    try validName(service);
    var p = try Providers.init(mods, a);
    const o = p.candidate(service, explicit);
    if (try p.diagnose(service, explicit, o)) |issue| {
        detail.* = issue.detail;
        return issue.err;
    }
    try mods.authoring(o.?.name);
    return o.?.name;
}

pub fn provider(mods: *Modules, a: A, service: S, explicit: ?S) !S {
    var detail: ?S = null;
    return resolve(mods, a, service, explicit, &detail);
}

pub fn list(mods: *Modules, a: A, args: V) !V {
    const filter = if (j.get(args, "service")) |s| try j.text(s) else null;
    var rows = std.json.Array.init(a);
    var all = std.json.Array.init(a);
    var p = try Providers.init(mods, a);
    for (p.offers.items) |*o| {
        if (filter) |f| if (!j.eq(f, o.service)) continue;
        const issue = try p.diagnose(o.service, o.name, o);
        const service = j.string(try a.dupe(u8, o.service));
        const name = j.string(try a.dupe(u8, o.name));
        if (issue == null) try rows.append(try j.obj(a, .{ .service = service, .name = name }));
        try all.append(try j.obj(a, .{
            .service = service,
            .name = name,
            .enabled = V{ .bool = mods.enabled(o.name) },
            .available = V{ .bool = issue == null },
            .selected = V{ .bool = p.choices.get(o.service).?.winner == o },
            .@"error" = if (issue) |failure| j.string(@errorName(failure.err)) else V.null,
            .detail = if (issue) |failure| j.string(failure.detail) else V.null,
        }));
    }
    return j.obj(a, .{ .services = V{ .array = rows }, .providers = V{ .array = all } });
}

fn noComposition(_: *anyopaque, _: i64, _: V) anyerror!V {
    return error.NoComposition;
}

fn run(modules: *Modules, package: S, load_lock: ?*std.c.pthread_mutex_t, function: *const anyopaque, a: A, service: S, input: V, detail: *?S, pool: ?*bridge.Pool) !V {
    var local: bridge.Pool = .{};
    defer local.deinit();
    var owner: u8 = 0;
    const request = try j.obj(a, .{ .service = j.string(service) });
    var scope = modules.callScope(package);
    scope.load_lock = load_lock;
    const result = try bridge.invoke(a, .{
        .user = &owner,
        .read = noComposition,
        .scope = scope,
        .message = detail,
        .pool = pool orelse &local,
    }, function, "ct_service", input, request, null, .null);
    if (pool == null) try local.requireJson(result);
    return result;
}

pub fn invokeWithPool(modules: *Modules, a: A, service: S, name: ?S, input: V, detail: *?S, pool: ?*bridge.Pool) !V {
    const package = try resolve(modules, a, service, name, detail);
    return run(modules, package, null, try modules.symbol(package, "ct_service"), a, service, input, detail, pool);
}

pub fn invoke(modules: *Modules, a: A, service: S, name: ?S, input: V, detail: *?S) !V {
    return invokeWithPool(modules, a, service, name, input, detail, null);
}

/// Bindings own their compiler and native image until all concurrent calls finish.
pub const Binding = struct {
    refs: std.atomic.Value(usize) = .init(1),
    arena: std.heap.ArenaAllocator = .init(std.heap.page_allocator),
    modules: Modules = undefined,
    name: S,
    service: S,
    automatic: bool = false,
    load_lock: std.c.pthread_mutex_t = .{},
    entry: ?*const anyopaque = null,

    pub fn retain(b: *Binding) *Binding {
        _ = b.refs.fetchAdd(1, .monotonic);
        return b;
    }
    pub fn release(b: *Binding) void {
        if (b.refs.fetchSub(1, .acq_rel) != 1) return;
        b.modules.deinit();
        b.arena.deinit();
        heap.destroy(b);
    }
    fn function(b: *Binding) !*const anyopaque {
        _ = std.c.pthread_mutex_lock(&b.load_lock);
        defer _ = std.c.pthread_mutex_unlock(&b.load_lock);
        if (b.entry == null) b.entry = try b.modules.symbol(b.name, "ct_service");
        return b.entry.?;
    }
    pub fn callWithPool(b: *Binding, a: A, input: V, detail: *?S, pool: *bridge.Pool) !V {
        return run(&b.modules, b.name, &b.load_lock, try b.function(), a, b.service, input, detail, pool);
    }
    pub fn call(b: *Binding, a: A, input: V, detail: *?S) !V {
        return run(&b.modules, b.name, &b.load_lock, try b.function(), a, b.service, input, detail, null);
    }
};

/// Only matching provider names are cached. A request cannot populate this
/// table by inventing service names. The owner serializes acquire / reset.
pub const Cache = struct {
    items: std.ArrayList(*Binding) = .empty,

    pub fn deinit(cache: *Cache) void {
        for (cache.items.items) |binding| binding.release();
        cache.items.deinit(heap);
        cache.* = .{};
    }
    pub fn acquire(cache: *Cache, modules: *Modules, a: A, service: S, explicit: ?S, detail: *?S) !*Binding {
        for (cache.items.items) |b| {
            if (!j.eq(b.service, service)) continue;
            if (if (explicit) |name| j.eq(b.name, name) else b.automatic) return b.retain();
        }
        const selected = try resolve(modules, a, service, explicit, detail);
        for (cache.items.items) |b| if (j.eq(b.service, service) and j.eq(b.name, selected)) {
            b.automatic = true;
            return b.retain();
        };
        const b = try heap.create(Binding);
        errdefer heap.destroy(b);
        b.* = .{ .service = "", .name = "", .automatic = explicit == null };
        errdefer b.arena.deinit();
        // Only hard package dependencies supply code to this invocation.
        // Other services acquire their own bindings when actually dispatched.
        var pins = j.empty;
        try modules.include(a, &pins, selected, 0);
        b.modules = try modules.snapshot(b.arena.allocator(), pins);
        errdefer b.modules.deinit();
        b.service = try b.arena.allocator().dupe(u8, service);
        b.name = try b.arena.allocator().dupe(u8, selected);
        try cache.items.append(heap, b);
        return b.retain();
    }
};

pub fn dispatch(session: anytype, a: A, args: V, detail: *?S) !V {
    const service = try j.str(args, "service");
    const input = try j.field(args, "input");
    const explicit = if (j.get(args, "name")) |v| try j.text(v) else null;
    const binding = try session.service_cache.acquire(&session.modules, a, service, explicit, detail);
    defer binding.release();
    if (session.gate) |g| g.unlock(session.io);
    defer if (session.gate) |g| g.lockUncancelable(session.io);
    const value = try binding.call(a, input, detail);
    return j.obj(a, .{ .value = value });
}

test "service selection agrees with dependency closure for every three-service graph with fallbacks" {
    // Six possible directed edges between distinct services and three
    // independent fallback implementations. Check all 512 combinations.
    const t = std.testing;
    const keys = [_]S{ "first", "second", "third" };
    const primary = [_]S{ "a.first", "a.second", "a.third" };
    const fallback = [_]S{ "z.first", "z.second", "z.third" };
    for (0..512) |mask| {
        var arena = std.heap.ArenaAllocator.init(t.allocator);
        defer arena.deinit();
        const a = arena.allocator();
        var p = Providers{ .a = a, .pins = j.empty };
        var known = (mask >> 6) & 7;
        var needs: [3]usize = @splat(0);
        var edge: usize = 1;
        for (keys, 0..) |key, index| {
            try p.mention(key);
            var uses: std.ArrayList(S) = .empty;
            for (keys, 0..) |other, target| {
                if (index == target) continue;
                if ((mask & edge) != 0) {
                    needs[index] |= @as(usize, 1) << @intCast(target);
                    try uses.append(a, other);
                }
                edge <<= 1;
            }
            if (known & (@as(usize, 1) << @intCast(index)) != 0) {
                try p.offers.append(a, .{ .service = key, .name = fallback[index], .uses = &.{}, .issue = null });
            }
            try p.offers.append(a, .{ .service = key, .name = primary[index], .uses = uses.items, .issue = null });
        }
        for (0..keys.len) |_| {
            for (needs, 0..) |required, index| {
                if (required & ~known == 0) known |= @as(usize, 1) << @intCast(index);
            }
        }
        try p.select();
        for (keys, 0..) |key, index| {
            const expected = known & (@as(usize, 1) << @intCast(index)) != 0;
            const s = p.choices.get(key).?;
            try t.expectEqual(expected, s.winner != null);
            const failure = try p.diagnose(key, null, p.candidate(key, null));
            if (!expected) try t.expectEqual(error.ServiceDependencyCycle, failure.?.err);
            // If a fallback had to win, replacing it by the preferred
            // provider would necessarily close a loop.
            const preferred = try p.diagnose(key, primary[index], p.candidate(key, primary[index]));
            if (s.winner) |w| try t.expectEqual(j.eq(w.name, primary[index]), preferred == null);
        }
    }
}
