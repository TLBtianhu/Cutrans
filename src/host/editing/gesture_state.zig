//! An editor owns its committed settings, the idle hit frames per connection
//! and at most one active stroke. Forking keeps the paint evidence immutable.
const std = @import("std");
const j = @import("../values.zig");
const A = j.A;
const S = j.S;
const V = j.V;
const eq = j.eq;
const field = j.field;
const heap = std.heap.c_allocator;
const Arena = std.heap.ArenaAllocator;
const Slot = @import("../views/slot.zig").Slot;
const merge = @import("merge.zig");
const jobs = @import("../execution/jobs.zig");
const assets = @import("../environment/assets.zig");
const eval = @import("../evaluation/evaluate.zig");
const Graph = eval.Graph;
const Modules = @import("../registry/modules.zig").Modules;
const Inputs = std.StringArrayHashMapUnmanaged(@import("reads.zig").Input);

// Keep the evidence, never the snapshot or module registry used to collect it.
// Those belong to one computation, a gesture can outlive either of them.
fn copyInputs(a: A, from: Inputs) !Inputs {
    var out: Inputs = .empty;
    try out.ensureTotalCapacity(a, from.count());
    for (from.keys(), from.values()) |k, input| {
        var item = input;
        item.path = try a.dupe(u8, item.path);
        item.params = try j.clone(a, item.params);
        out.putAssumeCapacity(try a.dupe(u8, k), item);
    }
    return out;
}

pub const Point = struct {
    x: V,
    y: V,
    pressure: V,

    fn number(v: V) !f64 {
        return switch (v) {
            .integer => @floatFromInt(v.integer),
            .float => if (std.math.isFinite(v.float)) v.float else error.InvalidCoordinate,
            else => error.InvalidCoordinate,
        };
    }
    pub fn parse(args: V, req: V) !?Point {
        const x = try field(args, "x");
        const y = try field(args, "y");
        const px = try number(x);
        const py = try number(y);
        const p = j.get(args, "pressure") orelse j.int(1);
        if (try number(p) < 0 or try number(p) > 1) return error.InvalidPressure;
        if (px < 0 or py < 0 or px >= try number(try field(req, "width")) or py >= try number(try field(req, "height"))) return null;
        return .{ .x = x, .y = y, .pressure = p };
    }
    pub fn event(self: Point, a: A, phase: S, req: V) !V {
        var result = try j.copy(a, req);
        try result.object.put(a, "phase", j.string(phase));
        try result.object.put(a, "x", self.x);
        try result.object.put(a, "y", self.y);
        try result.object.put(a, "pressure", self.pressure);
        return result;
    }
};

// Only the latest values, view and gesture are retained, even during a long
// stroke. Staged output bytes and read evidence have a separate lifetime.
pub const Stroke = struct {
    arena: Arena = .init(heap),
    values: V,
    view: V,
    gesture: V,
    last: Point,

    pub fn create(values: V, view: V, gesture: V, last: Point) !*Stroke {
        const stroke = try heap.create(Stroke);
        stroke.* = .{ .values = undefined, .view = undefined, .gesture = undefined, .last = last };
        errdefer stroke.destroy();
        const a = stroke.arena.allocator();
        stroke.values = try j.clone(a, values);
        stroke.view = try j.clone(a, view);
        stroke.gesture = try j.clone(a, gesture);
        return stroke;
    }
    pub fn destroy(self: *Stroke) void {
        self.arena.deinit();
        heap.destroy(self);
    }
};

pub const Frame = struct {
    owner: S = "",
    arena: Arena = .init(heap),
    refs: std.atomic.Value(usize) = .init(1),
    token: i64,
    revision: i64,
    baseline: i64,
    request: V = j.empty,
    plot: ?V = null,
    stroke: ?*Stroke = null,
    inputs: Inputs = .empty,
    staged: V = j.empty,

    pub fn create(token: i64, revision: i64) !*Frame {
        const f = try heap.create(Frame);
        f.* = .{ .token = token, .revision = revision, .baseline = revision };
        return f;
    }
    pub fn retain(self: *Frame) *Frame {
        _ = self.refs.fetchAdd(1, .monotonic);
        return self;
    }
    // The owner and the worker may share a frame for painting. Copy the
    // potentially large draft only if a pointer is about to write to it.
    pub fn writable(self: *Frame) !*Frame {
        if (self.refs.load(.acquire) == 1) return self;
        const f = try create(self.token, self.revision);
        errdefer f.destroy();
        f.baseline = self.baseline;
        const a = f.arena.allocator();
        f.owner = try a.dupe(u8, self.owner);
        f.request = try j.clone(a, self.request);
        if (self.plot) |plot| f.plot = try j.clone(a, plot);
        f.inputs = try copyInputs(a, self.inputs);
        f.staged = try j.clone(a, self.staged);
        if (self.stroke) |s| f.stroke = try Stroke.create(s.values, s.view, s.gesture, s.last);
        self.destroy();
        return f;
    }
    pub fn destroy(self: *Frame) void {
        if (self.refs.fetchSub(1, .acq_rel) != 1) return;
        if (self.stroke) |stroke| stroke.destroy();
        self.arena.deinit();
        heap.destroy(self);
    }
    pub fn tracker(self: *Frame, base: V, id: i64, modules: *Modules) jobs.Reads {
        return .{ .a = self.arena.allocator(), .base = base, .id = id, .modules = modules, .inputs = self.inputs };
    }
    pub fn draft(self: *const Frame, a: A, base: V, id: i64) !V {
        var out = try j.copy(a, base);
        if (self.stroke) |stroke| {
            try replace(a, &out, id, stroke.values);
            if (self.staged.object.count() != 0) {
                var all = try j.copy(a, try field(base, "assets"));
                for (self.staged.object.keys(), self.staged.object.values()) |key, asset| try all.object.put(a, key, asset);
                try out.object.put(a, "assets", all);
                try out.object.put(a, "next", j.int((try field(base, "next")).integer + @as(i64, @intCast(self.staged.object.count()))));
            }
        }
        return out;
    }
    pub fn stage(self: *Frame, from: i64, after: V) !void {
        const a = self.arena.allocator();
        const all = try field(after, "assets");
        var id = from;
        while (id < (try field(after, "next")).integer) : (id += 1) {
            const key = try j.key(a, id);
            try self.staged.object.put(a, key, try j.clone(a, try field(all, key)));
        }
    }
    pub fn outputs(self: *Frame, a: A, draft_snapshot: V) ![]const jobs.Output {
        const result = try a.alloc(jobs.Output, self.staged.object.count());
        for (result, self.staged.object.values()) |*item, asset| {
            const id = try j.id(try field(asset, "id"));
            item.* = .{ .id = id, .title = try j.str(asset, "title"), .bytes = try assets.read(a, draft_snapshot, id) };
        }
        return result;
    }
};

pub fn replace(a: A, draft: *V, id: i64, values: V) !void {
    var comps = try j.copy(a, try field(draft.*, "comps"));
    const key = try j.key(a, id);
    var target = try j.copy(a, try field(comps, key));
    try target.object.put(a, "values", values);
    try comps.object.put(a, key, target);
    try draft.object.put(a, "comps", comps);
}

pub const Context = struct {
    arena: Arena = .init(heap),
    slot: Slot,
    id: i64,
    editor: S,
    // One editor per composition can be parked. Only one composition is
    // selected in a slot. Observing a different editor never changes focus.
    focus: enum { inactive, parked, selected } = .inactive,
    // An observation may create an idle hit target with default settings.
    // Only a chosen editor or a committed view edit belongs in a VIEW file.
    configured: bool = false,
    settings: V = j.empty,
    // Declarations alone survive a paint. Values belong to the view registry.
    refs: V = j.empty,
    sources: V = j.empty,
    settings_arena: Arena = .init(heap),
    frame: ?*Frame = null,
    generation: u64 = 0,
    // Keep each attached caller's own canvas metrics, bounded by the
    // number of connections. A stroke supersedes idle hit tokens.
    idle: std.ArrayList(*Frame) = .empty,

    pub fn create(slot: Slot, id: i64, editor: S) !*Context {
        const c = try heap.create(Context);
        c.* = .{ .slot = undefined, .id = id, .editor = undefined };
        errdefer c.destroy();
        const a = c.arena.allocator();
        c.slot = try slot.clone(a);
        c.editor = try a.dupe(u8, editor);
        return c;
    }
    pub fn fork(self: *const Context, keep_idle: bool) !*Context {
        const c = try create(self.slot, self.id, self.editor);
        errdefer c.destroy();
        c.focus = self.focus;
        c.configured = self.configured;
        try c.remember(self.refs);
        try c.save(self.settings, self.sources);
        c.generation = self.generation;
        if (if (keep_idle) self.frame else self.active()) |f| c.frame = f.retain();
        if (!keep_idle) return c;
        try c.idle.ensureUnusedCapacity(heap, self.idle.items.len);
        for (self.idle.items) |f| c.idle.appendAssumeCapacity(f.retain());
        return c;
    }
    pub fn remember(self: *Context, refs: V) !void {
        if (!self.slot.shared or self.refs.object.count() != 0 or refs.object.count() == 0) return;
        self.refs = try j.clone(self.arena.allocator(), refs);
    }
    pub fn clearIdle(self: *Context) void {
        for (self.idle.items) |f| f.destroy();
        self.idle.clearRetainingCapacity();
    }
    pub fn clear(self: *Context) void {
        if (self.active() != null) self.generation +%= 1;
        self.clearIdle();
        if (self.frame) |f| f.destroy();
        self.frame = null;
    }
    pub fn releaseOwner(self: *Context, actor: S) bool {
        if (self.frame) |f| if (eq(f.owner, actor)) {
            if (f.stroke != null) self.generation +%= 1;
            self.frame = null;
            f.destroy();
            return true;
        };
        for (self.idle.items, 0..) |f, i| if (eq(f.owner, actor)) {
            self.idle.swapRemove(i).destroy();
            return true;
        };
        return false;
    }
    pub fn reserveHit(self: *Context, actor: S) !void {
        if (self.frame) |old| if (!eq(old.owner, actor)) {
            try self.idle.ensureUnusedCapacity(heap, 1);
        };
    }
    pub fn publish(self: *Context, new_frame: *Frame) !void {
        try self.reserveHit(new_frame.owner);
        self.publishReserved(new_frame);
    }
    pub fn publishReserved(self: *Context, new_frame: *Frame) void {
        _ = self.releaseOwner(new_frame.owner);
        if (self.frame) |old| self.idle.appendAssumeCapacity(old);
        self.frame = new_frame;
    }
    pub fn newerHit(self: *const Context, candidate: *const Frame) bool {
        if (self.frame) |f| if (f.token > candidate.token and eq(f.owner, candidate.owner)) return true;
        for (self.idle.items) |f| if (f.token > candidate.token and eq(f.owner, candidate.owner)) return true;
        return false;
    }
    pub fn owns(self: *const Context, token: i64, actor: S) bool {
        if (self.frame) |f| if (f.token == token and eq(f.owner, actor)) return true;
        for (self.idle.items) |f| if (f.token == token and eq(f.owner, actor)) return true;
        return false;
    }
    /// A peer can disconnect while an off-thread operation owns a retained
    /// copy of this slot. Only adopt the caller's hits and surviving peer hits.
    pub fn reconcileHits(self: *Context, previous: *const Context, actor: S) void {
        if (self.frame) |f| if (!eq(f.owner, actor) and !previous.owns(f.token, f.owner)) {
            self.frame = null;
            f.destroy();
        };
        var n = self.idle.items.len;
        while (n > 0) {
            n -= 1;
            const f = self.idle.items[n];
            if (!eq(f.owner, actor) and !previous.owns(f.token, f.owner))
                self.idle.swapRemove(n).destroy();
        }
    }
    pub fn activate(self: *Context, token: i64) void {
        for (self.idle.items, 0..) |f, i| if (f.token == token) {
            if (self.frame) |old| self.idle.items[i] = old else _ = self.idle.swapRemove(i);
            self.frame = f;
            return;
        };
    }
    pub fn destroy(self: *Context) void {
        self.clear();
        self.idle.deinit(heap);
        self.settings_arena.deinit();
        self.arena.deinit();
        heap.destroy(self);
    }
    pub fn active(self: *const Context) ?*Frame {
        const f = self.frame orelse return null;
        return if (f.stroke != null) f else null;
    }
    pub fn save(self: *Context, value: V, sources: V) !void {
        if (merge.equal(value, self.settings) and merge.equal(sources, self.sources)) return;
        var next = Arena.init(heap);
        errdefer next.deinit();
        const next_sources = try j.clone(next.allocator(), sources);
        self.settings = try j.clone(next.allocator(), value);
        self.sources = next_sources;
        self.settings_arena.deinit();
        self.settings_arena = next;
        self.generation +%= 1;
    }
    pub fn describe(self: *const Context, a: A) !V {
        return j.obj(a, .{ .id = j.int(self.id), .editor = j.string(try a.dupe(u8, self.editor)), .settings = try j.clone(a, self.settings) });
    }
};

// One pending operation. Only the owner touches the validity bit. All
// evidence is request-local and is consumed before its arena is released.
pub const Ticket = struct {
    a: A,
    slot: Slot,
    access: enum { write, draw, sample },
    valid: bool = true,
    mounted: i64 = 0,
    refs: V = j.empty,
    states: V = j.empty,
    position: V = j.empty,
    lost_hits: bool = false,
    reads: ?jobs.Reads = null,
    // Committing a private proposal can evict the oldest entry from
    // the worker's recent history. Retain that baseline through adoption.
    anchor: ?*@import("../environment/store.zig").Snapshot = null,
    hit: ?jobs.Reads = null,
    preview: ?*const Frame = null,
    painted: ?*Context = null,
    destination: ?*Context = null,
    pointer: ?i64 = null,
    failed: bool = false,
    checked: bool = false,

    pub fn observing(self: *Ticket, g: *Graph, id: i64, draft: ?*Frame) void {
        self.reads = .{ .a = self.a, .id = id, .base = g.snapshot, .pinned = g.pinned, .modules = g.modules };
        self.preview = draft;
        g.scope = eval.Scope.tracking(&self.reads.?);
    }
    pub fn save(self: *Ticket, reads: jobs.Reads) !jobs.Reads {
        var kept = reads;
        kept.a = self.a;
        kept.inputs = try copyInputs(self.a, reads.inputs);
        return kept;
    }
};
