//! Follow one concrete ref in one observer's view. Each entry retains the
//! occurrence and two content positions, never a snapshot, pixels or a clock.
//! The ordinary way back works even with a constant or non-invertible map.
const std = @import("std");
const j = @import("../values.zig");
const merge = @import("../editing/merge.zig");
const Slot = @import("../views/slot.zig").Slot;
const Gestures = @import("../editing/gestures.zig").Gestures;
const Graph = @import("../evaluation/evaluate.zig").Graph;
const locate = @import("locate.zig");
const views = @import("../views/views.zig");
const document = @import("../views/document.zig");
const origins = @import("../views/member_sources.zig");
const catalog = @import("../registry/catalog.zig");
const protocol = @import("../protocol.zig");
const schema = @import("../validator/schema.zig");
const Reads = @import("../editing/reads.zig").Reads;
const Modules = @import("../registry/modules.zig").Modules;
const A = j.A;
const S = j.S;
const V = j.V;
const heap = std.heap.c_allocator;

// The locator owns all domain rules (including intervals). Only its
// explicit ambiguity and the candidate ordinal cross the navigation API.
fn choose(result: V, choice: ?V) !?V {
    const positions = try j.list(try j.field(result, "positions"));
    if (positions.len == 0) return error.NoLocation;
    const i = if (choice) |c| try j.number(c) else 0;
    if (i < 0 or i >= positions.len) return error.InvalidChoice;
    const p = positions[@intCast(i)];
    if (choice == null and (positions.len != 1 or try schema.flag(p, "confirm"))) return null;
    return p;
}

fn ambiguous(a: A, result: V, depth: usize) !V {
    var out = try j.copy(a, result);
    try out.object.put(a, "depth", j.int(@intCast(depth)));
    try out.object.put(a, "ambiguous", .{ .bool = true });
    return out;
}

// A locator speaks in public collection/key pairs. Only after entering
// the producer can the editor use its corresponding private row path.
fn selection(g: *Graph, id: i64, out: *V) !void {
    const member = j.get(out.*, "member") orelse return;
    const origin = try catalog.resolve(g.a, g.snapshot, g.modules, id, try j.str(member, "collection"));
    if (origin.hops.len != 0) return;
    const path = try g.a.print("{s}/@{s}", .{ origin.path, try j.str(member, "key") });
    try out.object.put(g.a, "selectionPath", j.string(path));
}

const source_fields = [_]S{ "requestSources", "hitSources" };

fn memberSources(a: A, snap: V, modules: *const Modules, parent: i64, source: i64, q: V, hit: V) !V {
    var result = j.empty;
    for (source_fields, [_]i64{ parent, source }, [_]V{ q, hit }) |name, id, pos| {
        if (j.get(pos, "member")) |member| {
            const chain = try origins.chain(a, snap, modules, id, try j.str(member, "collection"));
            try result.object.put(a, name, chain);
        }
    }
    return result;
}

const Step = struct {
    arena: std.heap.ArenaAllocator = .init(heap),
    saved: views.Saved = .{},
    slot: Slot,
    previous: ?*Step,
    depth: usize,
    parent: i64,
    source: i64,
    path: S,
    editor: ?S,
    return_entry: ?S = null,
    revision: V,
    query: V,
    hit: V,
    sources: V = j.empty,
    cursor: V = j.empty,
    cursor_arena: std.heap.ArenaAllocator = .init(heap),
    mapped: bool,
    stamp: u64 = 0,

    fn create(slot: Slot, prev: ?*Step, editor: ?S, result: V, query: V, pos: ?V) !*Step {
        const step = try heap.create(Step);
        errdefer heap.destroy(step);
        step.* = .{
            .previous = prev,
            .depth = if (prev) |p| p.depth + 1 else 1,
            .parent = try j.id(try j.field(result, "id")),
            .source = try j.id(try j.field(result, "source")),
            .revision = try j.field(result, "revision"),
            .mapped = pos != null,
            .slot = undefined,
            .path = undefined,
            .editor = undefined,
            .query = undefined,
            .hit = undefined,
        };
        errdefer step.arena.deinit();
        const a = step.arena.allocator();
        step.slot = try slot.clone(a);
        step.path = try a.dupe(u8, try j.str(result, "path"));
        step.editor = if (editor) |key| try a.dupe(u8, key) else null;
        step.query = try j.clone(a, query);
        step.hit = try j.clone(a, pos orelse j.empty);
        step.cursor = j.get(step.hit, "position") orelse j.empty;
        return step;
    }

    fn destroy(self: *Step) void {
        self.saved.deinit();
        self.cursor_arena.deinit();
        self.arena.deinit();
        heap.destroy(self);
    }

    fn duplicate(self: *const Step) !*Step {
        const copy = try heap.create(Step);
        errdefer heap.destroy(copy);
        copy.* = self.*;
        copy.previous = null;
        copy.arena = .init(heap);
        errdefer copy.arena.deinit();
        const a = copy.arena.allocator();
        copy.slot = try self.slot.clone(a);
        copy.path = try a.dupe(u8, self.path);
        if (self.editor) |key| copy.editor = try a.dupe(u8, key);
        if (self.return_entry) |key| copy.return_entry = try a.dupe(u8, key);
        copy.query = try j.clone(a, self.query);
        copy.hit = try j.clone(a, self.hit);
        copy.sources = try j.clone(a, self.sources);
        copy.cursor_arena = .init(heap);
        copy.cursor = try j.clone(a, self.cursor);
        if (self.slot.shared) copy.saved = try self.saved.clone();
        return copy;
    }

    fn linked(self: *const Step, a: A, snapshot: V, modules: *const Modules) !bool {
        const parent = j.comp(a, snapshot, self.parent) catch |err| switch (err) {
            error.MissingComposition => return false,
            else => return err,
        };
        const actual = merge.at(a, try j.field(parent, "values"), self.path) catch |err| switch (err) {
            error.PathNotFound => return false,
            else => return err,
        };
        if ((j.number(actual) catch return false) != self.source) return false;
        if (self.sources.object.count() == 0) return true;
        const current = memberSources(a, snapshot, modules, self.parent, self.source, self.query, self.hit) catch |err| switch (err) {
            error.OutOfMemory => return err,
            else => return false,
        };
        return merge.equal(current, self.sources);
    }

    fn observeMembers(self: *const Step, reads: *Reads) !void {
        try locate.verifyMember(reads, self.parent, self.query);
        try locate.verifyMember(reads, self.source, self.hit);
    }

    fn describe(self: *const Step, a: A, snapshot: V, modules: *const Modules) !V {
        return j.obj(a, .{
            .id = j.int(self.parent),
            .source = j.int(self.source),
            .path = j.string(try a.dupe(u8, self.path)),
            .revision = self.revision,
            .request = try j.clone(a, self.query),
            .hit = try j.clone(a, self.hit),
            .mapped = V{ .bool = self.mapped },
            .linked = V{ .bool = try self.linked(a, snapshot, modules) },
        });
    }

    fn capture(self: *const Step, session: anytype, a: A, slot: Slot) !V {
        // An explicit enter may have started from a blank view. In that case
        // ordinary back uses the entry position, just as it does without a file.
        const record = if (self.saved.status.id == self.parent) self.saved.status else views.Record{
            .id = self.parent,
            .position = try j.field(self.query, "position"),
        };
        var layer = try document.captureLayer(session, a, slot, record, self.editor);
        try layer.object.put(a, "path", j.string(try a.dupe(u8, self.path)));
        try layer.object.put(a, "source", j.int(self.source));
        try layer.object.put(a, "mapped", .{ .bool = self.mapped });
        try layer.object.put(a, "request", try j.clone(a, self.query));
        try layer.object.put(a, "hit", try j.clone(a, self.hit));
        for (self.sources.object.keys(), self.sources.object.values()) |name, ids| {
            try layer.object.put(a, try a.dupe(u8, name), try j.clone(a, ids));
        }
        if (self.return_entry) |key| try layer.object.put(a, "returnEntry", j.string(try a.dupe(u8, key)));
        return layer;
    }

    fn reply(self: *const Step, a: A, rev: V, back: bool, is_linked: bool, pos: V) !V {
        var out = try j.clone(a, pos);
        if (!back and !self.mapped) try out.object.put(a, "position", j.empty);
        try out.object.put(a, "id", j.int(if (back) self.parent else self.source));
        try out.object.put(a, "revision", rev);
        try out.object.put(a, "depth", j.int(@intCast(if (back) self.depth - 1 else self.depth)));
        try out.object.put(a, "path", j.string(try a.dupe(u8, self.path)));
        try out.object.put(a, "mapped", .{ .bool = self.mapped });
        try out.object.put(a, "linked", .{ .bool = is_linked });
        return out;
    }

    // A new coordinate can move within an occurrence. The reverse query
    // must still use the path, branch and member that led into that occurrence.
    fn queryAt(self: *const Step, a: A, back: bool, position: V) !V {
        if (!self.mapped) return error.NoLocation;
        var q = if (back) try j.obj(a, .{
            .reverse = V{ .bool = true },
            .anchor = try j.field(self.query, "position"),
        }) else try j.copy(a, self.query);
        try q.object.put(a, "position", position);
        if (j.get(self.hit, "branch") orelse j.get(self.query, "branch")) |v| try q.object.put(a, "branch", v);
        if (back) if (j.get(self.hit, "member")) |v| try q.object.put(a, "member", v);
        return q;
    }

    fn reverse(self: *const Step, session: anytype, a: A, position: V, detail: *?S) !V {
        return locate.call(session, a, try j.obj(a, .{
            .space = j.string(self.slot.space),
            .id = j.int(self.parent),
            .path = j.string(self.path),
            .request = try self.queryAt(a, true, position),
        }), detail);
    }

    // Signal a change of occurrence, independent of edits to the saved
    // framing, playhead, title or entry that happen to rebuild this stack.
    fn route(self: *const Step) u64 {
        var digest = std.hash.Wyhash.init(0);
        var item: ?*const Step = self;
        while (item) |step| : (item = step.previous) {
            digest.update(std.mem.asBytes(&step.parent));
            digest.update(std.mem.asBytes(&step.source));
            digest.update(std.mem.asBytes(&step.mapped));
            digest.update(step.path);
            digest.update("\x00");
            digest.update(j.str(step.hit, "branch") catch "");
            digest.update("\x00");
            for ([_]V{ step.query, step.hit }) |q| {
                const member = j.get(q, "member") orelse j.empty;
                digest.update(j.str(member, "collection") catch "");
                digest.update("\x00");
                digest.update(j.str(member, "key") catch "");
                digest.update("\x00");
            }
            for (step.sources.object.values()) |ids| {
                for (ids.array.items) |id| digest.update(std.mem.asBytes(&id.integer));
                digest.update("\x00");
            }
        }
        return digest.final();
    }
};

/// Restore a recorded occurrence, without replaying the locator. Its result
/// describes the original entry, not the user's current position on either side.
fn checkOccurrence(session: anytype, a: A, slot: Slot, item: V, request: V, hit: V, mapped: bool) !struct { edge: V, sources: V } {
    _ = try j.field(request, "position");
    if (try schema.flag(request, "reverse")) return error.InvalidDirection;
    if (hit != .object or (!mapped and hit.object.count() != 0)) return error.InvalidLocationResult;
    var args = try j.obj(a, .{
        .space = j.string(slot.space),
        .id = try j.field(item, "target"),
        .path = try j.field(item, "path"),
        .request = request,
    });
    var detail: ?S = null;
    const edge = try locate.resolve(session, a, args, &detail, false);
    if (!merge.equal(try j.field(edge, "source"), try j.field(item, "source"))) return error.StaleReference;
    const space = session.spaces.get(slot.space) orelse return error.MissingSpace;
    const snapshot = space.store.current();
    const parent = try j.id(try j.field(item, "target"));
    const source = try j.id(try j.field(item, "source"));
    const mode = try j.str(edge, "mode");
    if (mapped and j.eq(mode, "identity")) {
        const owner = try j.comp(a, snapshot, parent);
        const manifest = space.modules.manifest(try j.str(owner, "plugin")) orelse return error.MissingPackage;
        if (j.get(request, "branch") != null or !merge.equal(hit, try locate.identity(a, manifest, try j.str(item, "path"), request)))
            return error.InvalidLocationResult;
    } else if (mapped and j.eq(mode, "custom")) {
        var positions = try std.json.Array.initCapacity(a, 1);
        positions.appendAssumeCapacity(hit);
        try locate.checkPositions(.{ .array = positions }, request);
        if (j.get(hit, "member")) |member| {
            // The saved request names a member of the parent. The hit names
            // one on the other side. Check each in its own public collection.
            try args.object.put(a, "request", try j.obj(a, .{ .reverse = V{ .bool = true }, .member = member }));
            _ = try locate.resolve(session, a, args, &detail, false);
        }
    } else if (mapped) return error.InvalidLocationResult;
    const expected = try memberSources(a, snapshot, &space.modules, parent, source, request, hit);
    for (source_fields) |name| {
        if (j.get(item, name)) |ids| try origins.checkChain(ids, false);
        if (!merge.equal(j.valueOrNull(item, name), j.valueOrNull(expected, name))) return error.StaleReference;
    }
    return .{ .edge = edge, .sources = expected };
}

pub const Navigation = struct {
    pub const Key = Slot;

    heads: std.ArrayList(*Step) = .empty,
    serial: u64 = 0,
    // Only a detached task has a slot. Its read set borrows that task's
    // request arena and pinned snapshot. No such borrow crosses publication.
    slot: ?Slot = null,
    original: u64 = 0,
    changed: bool = false,
    evidence: ?Reads = null,
    view_generation: ?u64 = null,
    // Captured while holding the gate. A detached worker must never dereference
    // a live view during a callback.
    view_id: i64 = 0,
    view_position: V = j.empty,
    destination: ?struct { view: views.Saved, entering: ?*Step } = null,

    pub const Top = struct {
        depth: usize = 0,
        parent: i64 = 0,
        mapped: bool = false,
        parent_generation: u64 = 0,
        route: u64 = 0,
    };

    fn find(self: *const Navigation, slot: Slot) ?usize {
        for (self.heads.items, 0..) |entry, i| if (entry.slot.matches(slot)) return i;
        return null;
    }

    /// Called after publishing nav.enter, while the session owns the gate.
    pub fn markReturn(self: *Navigation, slot: Slot, entry: S) !void {
        if (entry.len == 0 or std.mem.findScalar(u8, entry, 0) != null) return error.InvalidViewName;
        const step = self.heads.items[self.find(slot) orelse return error.NavigationMismatch];
        if (step.return_entry) |prior| {
            if (j.eq(prior, entry)) return;
        }
        step.return_entry = try step.arena.allocator().dupe(u8, entry);
        self.touch(step);
    }

    pub fn captureTrail(self: *const Navigation, session: anytype, a: A, slot: Slot) !V {
        var step: ?*Step = if (self.find(slot)) |i| self.heads.items[i] else null;
        var trail = try std.json.Array.initCapacity(a, if (step) |s| s.depth else 0);
        while (step) |s| : (step = s.previous) trail.appendAssumeCapacity(try s.capture(session, a, slot));
        std.mem.reverse(V, trail.items);
        return .{ .array = trail };
    }

    /// Prepare the replacement chain off to the side. A live document edit
    /// is atomic. Opening an old file may stop on the parent of a broken edge,
    /// leaving the unreachable suffix and its editor settings unmounted.
    pub fn prepareTrail(self: *const Navigation, session: anytype, a: A, slot: Slot, trail: V, target: i64, local: *Gestures, check: document.Validation, active: *V) !Navigation {
        const items = try j.list(trail);
        var next = Navigation{
            .slot = try slot.clone(a),
            .original = if (self.find(slot)) |i| self.heads.items[i].stamp else 0,
            .changed = true,
        };
        errdefer next.deinit();
        if (items.len != 0) try next.heads.ensureUnusedCapacity(heap, 1);
        var previous: ?*Step = null;
        for (items, 0..) |item, i| {
            var layer = try j.copy(a, item);
            for ([_]S{ "path", "source", "mapped", "request", "hit" }) |field| {
                if (!layer.object.orderedRemove(field)) return error.MissingField;
            }
            for (source_fields) |field| _ = layer.object.orderedRemove(field);
            if (j.get(item, "returnEntry")) |key| {
                const name = try j.text(key);
                if (name.len == 0 or std.mem.findScalar(u8, name, 0) != null) return error.InvalidViewName;
                _ = layer.object.orderedRemove("returnEntry");
            }
            const source = try j.id(try j.field(item, "source"));
            const expected = if (i + 1 < items.len) try j.id(try j.field(items[i + 1], "target")) else target;
            if (source != expected) return error.NavigationMismatch;
            const request = try j.field(item, "request");
            const hit = try j.field(item, "hit");
            const mapped = try schema.flag(item, "mapped");
            const occurrence = checkOccurrence(session, a, slot, item, request, hit, mapped) catch |err| switch (err) {
                error.MissingComposition, error.MissingLocationMember, error.InvalidReferencePath, error.NotReference, error.PathNotFound, error.StaleReference => {
                    if (!check.restore) return err;
                    try check.at(i, true).warn(a, "path", "", try a.print("{s} → {d}", .{ try j.str(item, "path"), source }), err);
                    active.* = layer;
                    break;
                },
                else => return err,
            };
            var prepared = try document.prepareLayer(session, a, slot, layer, local, check.at(i, true));
            errdefer prepared.saved.deinit();
            const step = try Step.create(slot, previous, prepared.editor, occurrence.edge, request, if (mapped) hit else null);
            errdefer step.destroy();
            step.sources = try j.clone(step.arena.allocator(), occurrence.sources);
            if (j.get(item, "returnEntry")) |key| step.return_entry = try step.arena.allocator().dupe(u8, key.string);
            step.saved = prepared.saved;
            if (previous == null) next.heads.appendAssumeCapacity(step) else next.heads.items[0] = step;
            previous = step;
        }
        return next;
    }

    /// Inspect the already published stack while the UI owns the gate.
    /// Publication may precede the worker's completion notification.
    pub fn topFor(self: *const Navigation, slot: Slot) Top {
        const i = self.find(slot) orelse return .{};
        const step = self.heads.items[i];
        return .{ .depth = step.depth, .parent = step.parent, .mapped = step.mapped, .parent_generation = step.saved.status.generation, .route = step.route() };
    }

    /// Ordinary back parks the still-live outer steps even when an inner
    /// rebind invalidated their member. Reopening them from disk would
    /// stop at the first broken edge instead of returning exactly one step.
    pub fn linkedTrail(self: *const Navigation, slot: Slot, a: A, snap: V, modules: *const Modules) !bool {
        var cursor: ?*const Step = self.heads.items[self.find(slot) orelse return true];
        while (cursor) |step| : (cursor = step.previous) {
            if (!try step.linked(a, snap, modules)) return false;
        }
        return true;
    }

    const Path = struct {
        head: *const Step,
        outer: *const Step,
        back: bool,
    };

    fn pathBetween(self: *const Navigation, slot: Slot, from: i64, to: i64) ?Path {
        const head = self.heads.items[self.find(slot) orelse return null];
        const back = head.source == from;
        if (!back and head.source != to) return null;
        const parent = if (back) to else from;
        var item: ?*const Step = head;
        while (item) |step| : (item = step.previous) {
            if (!step.mapped) return null;
            if (step.parent == parent) return .{ .head = head, .outer = step, .back = back };
        }
        return null;
    }

    /// A cheap check for offering a stream. Only a fresh lookup can confirm
    /// that the reference is still linked and the position has one answer.
    pub fn hasPath(self: *const Navigation, slot: Slot, from: i64, to: i64) bool {
        return from == to or self.pathBetween(slot, from, to) != null;
    }

    /// Caller holds the session gate on entry and on return. Only the cursor
    /// supplied by the GUI is replaced. Intermediate positions belong to
    /// their respective providers and may use entirely different units.
    pub fn mapPosition(self: *const Navigation, session: anytype, a: A, slot: Slot, from: i64, to: i64, cursor: S, value: f64) !f64 {
        if (!std.math.isFinite(value)) return error.NoLocation;
        if (from == to) return value;
        const route = self.pathBetween(slot, from, to) orelse return error.NoLocation;
        const stamp = route.head.stamp;
        const key = try slot.clone(a);
        const field = try a.dupe(u8, cursor);
        const start = if (route.back) route.head.hit else route.outer.query;
        var position = try j.clone(a, try j.field(start, "position"));
        try position.object.put(a, field, .{ .float = value });
        const legs = try a.alloc(Leg, route.head.depth - route.outer.depth + 1);
        var item = route.head;
        for (0..legs.len) |i| {
            legs[if (route.back) i else legs.len - i - 1] = .{
                .parent = item.parent,
                .source = item.source,
                .path = try a.dupe(u8, item.path),
                .query = try j.clone(a, try item.queryAt(a, route.back, j.empty)),
                .member = try j.clone(a, j.valueOrNull(if (route.back) item.query else item.hit, "member")),
            };
            if (i + 1 < legs.len) item = item.previous.?;
        }

        const space = session.spaces.get(key.space) orelse return error.MissingSpace;
        const base = space.store.head.retain();
        defer base.release();
        var modules = try space.modules.fork(a);
        defer modules.deinit();
        var reads = Reads{ .a = a, .base = base.value, .pinned = base, .id = from, .modules = &modules };
        // Capture both endpoints before releasing the gate. A custom
        // reverse locator need not repeat the member in its answer.
        item = route.head;
        for (0..legs.len) |i| {
            if (!try item.linked(a, base.value, &modules)) return error.StaleReference;
            try item.observeMembers(&reads);
            if (i + 1 < legs.len) item = item.previous.?;
        }
        var detail: ?S = null;
        {
            if (session.gate) |gate| gate.unlock(session.io);
            defer if (session.gate) |gate| gate.lockUncancelable(session.io);
            var member: V = .null;
            for (legs) |*leg| {
                reads.id = leg.parent;
                try leg.query.object.put(a, "position", position);
                if (member != .null) {
                    if (j.get(leg.query, "member")) |expected| if (!merge.equal(expected, member)) return error.StaleReference;
                    try leg.query.object.put(a, "member", member);
                }
                const result = try locate.resolveAt(&reads, leg.path, leg.source, leg.query, &detail, true);
                const hit = try choose(result, null) orelse return error.AmbiguousLocation;
                member = j.valueOrNull(hit, "member");
                if (leg.member != .null and !merge.equal(leg.member, member)) return error.StaleReference;
                position = try j.field(hit, "position");
            }
        }
        const now = session.spaces.get(key.space) orelse return error.MissingSpace;
        if (now != space or !modules.validFor(&now.modules)) return error.StaleInput;
        if (self.heads.items[self.find(key) orelse return error.StaleNavigation].stamp != stamp) return error.StaleNavigation;
        try reads.verify(a, now.store.current(), &detail);
        return switch (j.get(position, field) orelse return error.NoLocation) {
            .integer => |n| @floatFromInt(n),
            .float => |n| if (std.math.isFinite(n)) n else error.NoLocation,
            else => error.NoLocation,
        };
    }

    const Leg = struct { parent: i64, source: i64, path: S, query: V, member: V };

    /// The isolated owner publishes here directly. A worker waits until
    /// the owner has verified its fork, including the original view generation.
    pub fn publishView(self: *Navigation, registry: *views.Registry, slot: Slot) !void {
        const next = if (self.destination) |*d| d else return;
        try registry.navigate(slot, self.view_generation, &next.view);
        if (next.entering) |step| {
            if (next.view.status.id == step.parent) std.mem.swap(views.Saved, &step.saved, &next.view);
        }
        next.view.deinit();
        self.destination = null;
    }

    fn touch(self: *Navigation, head: ?*Step) void {
        self.changed = true;
        self.serial += 1;
        if (head) |s| s.stamp = self.serial;
    }

    /// Fork only this observer's history. A worker can enter/back/clear
    /// without leaving pointers to live steps, even when the view closes.
    pub fn fork(self: *const Navigation, a: A, slot: Slot) !Navigation {
        var local = Navigation{ .slot = try slot.clone(a) };
        errdefer local.deinit();
        const index = self.find(slot) orelse return local;
        var item = self.heads.items[index];
        local.original = item.stamp;
        try local.heads.ensureUnusedCapacity(heap, 1);
        var copy = try item.duplicate();
        local.heads.appendAssumeCapacity(copy);
        while (item.previous) |prev| {
            item = prev;
            copy.previous = try item.duplicate();
            copy = copy.previous.?;
        }
        return local;
    }

    pub fn beginReads(self: *Navigation, a: A, pinned: *const @import("../environment/store.zig").Snapshot, id: i64, modules: *Modules) ?*Reads {
        if (self.slot == null) return null;
        self.evidence = .{ .a = a, .base = pinned.value, .pinned = pinned, .id = id, .modules = modules };
        return &self.evidence.?;
    }

    pub fn verify(self: *const Navigation, a: A, snap: V) !void {
        var detail: ?S = null;
        if (self.evidence) |*reads| try reads.verify(a, snap, &detail);
    }

    /// Complete all fallible work under the publication lock, then move
    /// the private chain with mergeSlot. Other slots may have been reordered.
    pub fn checkSlot(self: *Navigation, local: *const Navigation) !void {
        const slot = local.slot orelse return;
        if (!local.changed) return;
        const index = self.find(slot);
        const stamp = if (index) |i| self.heads.items[i].stamp else 0;
        if (stamp != local.original or local.heads.items.len > 1 or
            (local.heads.items.len == 1 and !local.heads.items[0].slot.matches(slot))) return error.StaleNavigation;
        if (index == null and local.heads.items.len != 0) try self.heads.ensureUnusedCapacity(heap, 1);
    }

    pub fn mergeSlot(self: *Navigation, local: *Navigation) void {
        const slot = local.slot orelse return;
        if (!local.changed) return;
        if (self.find(slot)) |i| self.remove(i);
        const head = local.heads.pop();
        if (head) |entry| self.heads.appendAssumeCapacity(entry);
        self.touch(head);
        local.changed = false;
    }

    fn remove(self: *Navigation, index: usize) void {
        var head: ?*Step = self.heads.swapRemove(index);
        while (head) |step| {
            head = step.previous;
            step.destroy();
        }
    }

    pub fn deinit(self: *Navigation) void {
        if (self.destination) |*next| next.view.deinit();
        while (self.heads.items.len != 0) self.remove(self.heads.items.len - 1);
        self.heads.deinit(heap);
        self.* = .{};
    }

    pub fn dropSlot(self: *Navigation, slot: Slot) void {
        if (self.find(slot)) |index| self.remove(index);
    }

    pub fn close(self: *Navigation, space: S) void {
        var i = self.heads.items.len;
        while (i != 0) {
            i -= 1;
            if (j.eq(self.heads.items[i].slot.space, space)) self.remove(i);
        }
    }

    pub fn disconnect(self: *Navigation, client: S) void {
        if (client.len == 0) return;
        var i = self.heads.items.len;
        while (i != 0) {
            i -= 1;
            if (j.eq(self.heads.items[i].slot.client, client)) self.remove(i);
        }
    }

    fn current(self: *const Navigation, session: anytype, slot: Slot, id: i64, head: ?*Step) V {
        if (slot.shared) {
            if (self.view_generation != null) {
                if (self.view_id == id) return self.view_position;
            } else if (session.views.get(slot.space, slot.observer, slot.view_id)) |record| {
                if (record.id == id) return record.position;
            }
        }
        return if (head) |s| s.cursor else j.empty;
    }

    fn state(a: A, snapshot: V, modules: *const Modules, head: ?*Step, position: V) !V {
        const depth = if (head) |s| s.depth else 0;
        var history = try std.json.Array.initCapacity(a, depth);
        var item = head;
        while (item) |step| {
            history.appendAssumeCapacity(try step.describe(a, snapshot, modules));
            item = step.previous;
        }
        std.mem.reverse(V, history.items);
        var out = try j.obj(a, .{
            .depth = j.int(@intCast(depth)),
            .revision = try j.field(snapshot, "revision"),
            .history = V{ .array = history },
        });
        if (head) |step| {
            try out.object.put(a, "id", j.int(step.source));
            try out.object.put(a, "position", try j.clone(a, position));
        }
        return out;
    }

    pub fn call(self: *Navigation, session: anytype, a: A, op: S, args: V, detail: *?S) !V {
        const slot = try Slot.parse(args);
        const space = session.spaces.get(slot.space) orelse return error.MissingSpace;
        const snap = space.store.current();
        const revision = try j.field(snap, "revision");
        if (j.get(args, "revision")) |v| if (try j.number(v) != revision.integer) return error.StaleRevision;
        if (self.slot) |owned| if (!owned.matches(slot)) return error.NavigationMismatch;
        const index = self.find(slot) orelse self.heads.items.len;
        const head = if (index == self.heads.items.len) null else self.heads.items[index];
        if (j.eq(op, "nav.state")) return state(a, snap, &space.modules, head, if (head) |s| self.current(session, slot, s.source, head) else j.empty);
        if (j.eq(op, "nav.clear")) {
            const out = try state(a, snap, &space.modules, null, j.empty);
            session.gestures.cancelSlot(slot);
            if (head != null) self.remove(index);
            self.touch(null);
            return out;
        }
        const request = j.get(args, "request") orelse j.empty;
        if (request != .object) return error.ExpectedRequest;
        const choice = j.get(request, "choice");
        var graph = Graph{ .a = a, .snapshot = snap, .pinned = space.store.head, .modules = &space.modules, .detail = detail };
        defer graph.deinit();

        if (j.eq(op, "nav.enter")) {
            const id = try j.id(try j.field(args, "id"));
            if (head) |step| if (step.source != id) return error.NavigationMismatch;
            var q = try j.copy(a, request);
            if (try schema.flag(q, "reverse")) return error.InvalidDirection;
            const only = try schema.flag(q, "openOnly");
            _ = q.object.orderedRemove("openOnly");
            _ = q.object.orderedRemove("choice");
            if (!q.object.contains("position")) try q.object.put(a, "position", self.current(session, slot, id, head));
            var continued: ?*const Step = null;
            if (!only) if (head) |previous| {
                if (j.get(previous.hit, "member")) |member| {
                    const owner = try j.comp(a, snap, id);
                    const manifest = space.modules.manifest(try j.str(owner, "plugin")) orelse return error.MissingPackage;
                    if (locate.forwards(manifest, try j.str(args, "path"), member) and
                        merge.equal(member, j.get(q, "member") orelse member))
                    {
                        if (!try previous.linked(a, snap, &space.modules)) return error.StaleReference;
                        try q.object.put(a, "member", member);
                        continued = previous;
                    }
                }
            };
            var input = try j.copy(a, args);
            try input.object.put(a, "request", q);
            const hit = try locate.resolve(session, a, input, detail, !only);
            if (continued) |previous| if (self.evidence) |*reads| {
                try reads.observe(previous.parent, previous.path, .field);
                try previous.observeMembers(reads);
            };
            const mode = try j.str(hit, "mode");
            const mapped = !only and (j.eq(mode, "identity") or j.eq(mode, "custom"));
            if (!mapped and choice != null) return error.InvalidChoice;
            const selected = if (!mapped) null else try choose(hit, choice) orelse
                return ambiguous(a, hit, if (head) |s| s.depth else 0);
            const editor = session.gestures.selectedEditor(slot, id);
            const step = try Step.create(slot, head, editor, hit, q, selected);
            errdefer step.destroy();
            const sources = try memberSources(a, snap, &space.modules, id, step.source, q, step.hit);
            step.sources = try j.clone(step.arena.allocator(), sources);
            var out = try step.reply(a, revision, false, true, step.hit);
            try selection(&graph, step.source, &out);
            if (head == null) try self.heads.ensureUnusedCapacity(heap, 1);
            const focus = if (j.get(out, "selectionPath")) |path| path.string else null;
            if (slot.shared) {
                var next = try views.Saved.source(out);
                errdefer next.deinit();
                next.status.id = step.source;
                try next.setPosition(try j.field(out, "position"));
                self.destination = .{ .view = next, .entering = step };
            }
            errdefer if (self.destination) |*next| {
                next.view.deinit();
                self.destination = null;
            };
            try session.gestures.navigate(&graph, slot, step.source, null, focus);
            if (self.slot == null) try self.publishView(&session.views, slot);
            if (head == null) self.heads.appendAssumeCapacity(step) else self.heads.items[index] = step;
            self.touch(step);
            return out;
        }
        if (!j.eq(op, "nav.back")) return error.UnknownOperation;
        const top = head orelse return error.NoNavigation;
        const sync = try schema.flag(request, "sync");
        const allowed: []const S = if (sync) &protocol.sync_fields else &protocol.back_fields;
        for (request.object.keys()) |key| {
            for (allowed) |field| {
                if (j.eq(key, field)) break;
            } else return error.InvalidNavigationRequest;
        }
        _ = try j.comp(a, snap, top.parent);
        const is_linked = try top.linked(a, snap, &space.modules);
        // Sampling a different position to enter a child is allowed. Ordinary
        // back restores the actual parked view rather than that sample.
        const parked = slot.shared and top.saved.status.id == top.parent;
        const original = if (parked) top.saved.status.position else try j.field(top.query, "position");
        var pos = try j.obj(a, .{ .position = original });
        if (sync) {
            if (!is_linked) return error.StaleReference;
            const position = j.get(request, "position") orelse self.current(session, slot, top.source, head);
            const hit = try top.reverse(session, a, position, detail);
            if (self.evidence) |*reads| try top.observeMembers(reads);
            pos = try choose(hit, choice) orelse return ambiguous(a, hit, top.depth);
        } else if (self.beginReads(a, space.store.head, top.parent, &space.modules)) |reads| {
            try reads.owner(top.parent);
            if (is_linked) try reads.observe(top.parent, top.path, .field);
        }
        const out = try top.reply(a, revision, true, is_linked, pos);
        const next_position = try j.field(out, "position");
        // Reserve all new storage before publishing. An anonymous step may
        // be revisited many times. Replace its cursor instead of accumulating
        // every child position in the parent's long-lived arena.
        var cursor_arena = std.heap.ArenaAllocator.init(heap);
        defer cursor_arena.deinit();
        const cursor = if (top.previous != null) try j.clone(cursor_arena.allocator(), next_position) else j.empty;
        if (slot.shared and (sync or !parked)) try top.saved.setPosition(next_position);
        try session.gestures.navigate(&graph, slot, top.parent, top.editor, null);
        if (slot.shared) {
            self.destination = .{ .view = top.saved, .entering = null };
            top.saved = .{};
            self.destination.?.view.status.id = top.parent;
            if (self.slot == null) try self.publishView(&session.views, slot);
        }
        if (top.previous) |prev| {
            std.mem.swap(std.heap.ArenaAllocator, &cursor_arena, &prev.cursor_arena);
            prev.cursor = cursor;
            self.heads.items[index] = prev;
        } else _ = self.heads.swapRemove(index);
        self.touch(top.previous);
        top.destroy();
        return out;
    }
};

test "navigation fork isolates histories and rejects a stale publication" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var live = Navigation{};
    defer live.deinit();
    const slot = Slot{ .space = "s", .view_id = "v", .observer = "me" };
    const second = Slot{ .space = "s", .view_id = "v", .observer = "you" };
    const result = try j.obj(a, .{ .id = j.int(1), .source = j.int(2), .path = j.string("/x"), .revision = j.int(4) });
    const point = try j.obj(a, .{ .position = try j.obj(a, .{ .metres = j.int(7) }) });
    try live.heads.ensureUnusedCapacity(heap, 2);
    for ([_]Slot{ slot, second }) |here| {
        const first = try Step.create(here, null, "test/editor", result, point, point);
        live.heads.appendAssumeCapacity(first);
        const next = try Step.create(here, first, null, result, point, point);
        live.heads.items[live.heads.items.len - 1] = next;
        live.touch(next);
    }
    var pending = try live.fork(a, slot);
    defer pending.deinit();
    var stale = try live.fork(a, slot);
    defer stale.deinit();
    var other = try live.fork(a, second);
    defer other.deinit();
    other.remove(0);
    other.touch(null);
    try pending.heads.items[0].previous.?.cursor.object.put(a, "metres", j.int(10));
    pending.touch(pending.heads.items[0]);
    try std.testing.expect((try j.field(live.heads.items[0].previous.?.cursor, "metres")).integer == 7);
    try live.checkSlot(&other);
    live.mergeSlot(&other);
    try live.checkSlot(&pending);
    live.mergeSlot(&pending);
    try std.testing.expect(live.heads.items.len == 1 and (try j.field(live.heads.items[0].previous.?.cursor, "metres")).integer == 10);
    stale.touch(stale.heads.items[0]);
    try std.testing.expectError(error.StaleNavigation, live.checkSlot(&stale));
    live.close("s");
    try std.testing.expect((try j.field(stale.heads.items[0].previous.?.cursor, "metres")).integer == 7);
    try std.testing.expectError(error.StaleNavigation, live.checkSlot(&stale));
}
