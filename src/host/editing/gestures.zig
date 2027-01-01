// An editor sees only its own uncommitted stroke. Never keep a request or a
// Store snapshot alive by accident: retain the revision, and re-borrow on use.
const std = @import("std");
const j = @import("../values.zig");
const merge = @import("merge.zig");
const views = @import("../views/views.zig");
const bindings = @import("../views/bindings.zig");
const jobs = @import("../execution/jobs.zig");
const eval = @import("../evaluation/evaluate.zig");
const Graph = eval.Graph;
const Modules = @import("../registry/modules.zig").Modules;
const A = j.A;
const S = j.S;
const V = j.V;
const eq = j.eq;
const field = j.field;
const heap = std.heap.c_allocator;
const Arena = std.heap.ArenaAllocator;
const Slot = @import("../views/slot.zig").Slot;
const selection_rules = @import("../views/selection.zig");
const gesture_state = @import("gesture_state.zig");
const Frame = gesture_state.Frame;
const Context = gesture_state.Context;
const Ticket = gesture_state.Ticket;
const pointer_input = @import("pointer.zig");

pub const Gestures = struct {
    contexts: std.ArrayList(*Context) = .empty,
    serial: i64 = 0,
    pending: std.ArrayList(*Ticket) = .empty,
    ticket: ?*Ticket = null,
    // A worker proposes an instance patch, never a replacement view.
    focus_change: ?views.Focus = null,
    focus_owner: ?*Context = null,
    instance_patch: V = j.empty,
    position_patch: ?V = null,
    position_base: V = j.empty,
    target_id: i64 = 0,

    /// Acquire only instances declared by this editor. No live registry
    /// pointer, editor manifest or state value is used outside the gate.
    pub fn captureBindings(self: *Gestures, registry: *const views.Registry, modules: *const Modules, args: V, editor: S) !void {
        const t = self.ticket orelse return;
        if (!t.slot.shared) return;
        const record = registry.get(t.slot.space, t.slot.observer, t.slot.view_id) orelse return;
        t.mounted = record.id;
        if (editor.len != 0) {
            if (try j.id(try field(args, "id")) != record.id) return;
            t.refs = try j.clone(t.a, bindings.declarations(modules, editor));
            t.position = try j.clone(t.a, record.position);
        } else {
            const token = try j.id(j.get(args, "observation") orelse return);
            for (self.contexts.items) |c| {
                if (c.id == record.id and c.owns(token, t.slot.actor)) {
                    t.refs = try j.clone(t.a, c.refs);
                    break;
                }
            }
        }
        for (t.refs.object.values()) |ref| {
            const key = try j.str(ref, "instance");
            const state = j.get(record.states, key) orelse continue;
            try t.states.object.put(t.a, key, try j.clone(t.a, state));
        }
    }

    pub fn currentStates(self: *Gestures, registry: ?*const views.Registry, slot: Slot, id: i64) ?V {
        if (!slot.shared) return null;
        if (self.ticket) |t| return if (t.mounted == id) t.states else j.empty;
        const r = registry orelse return j.empty;
        const row = r.get(slot.space, slot.observer, slot.view_id) orelse return j.empty;
        return if (row.id == id) row.states else j.empty;
    }

    fn currentPosition(self: *Gestures, registry: *const views.Registry, slot: Slot, id: i64) V {
        if (!slot.shared) return j.empty;
        if (self.ticket) |t| return if (t.mounted == id) t.position else j.empty;
        const row = registry.get(slot.space, slot.observer, slot.view_id) orelse return j.empty;
        return if (row.id == id) row.position else j.empty;
    }

    pub fn checkPosition(registry: *const views.Registry, slot: Slot, id: i64, initial: V, next: V) !void {
        const live = registry.get(slot.space, slot.observer, slot.view_id) orelse return error.StaleView;
        if (live.id != id) return error.StaleView;
        if (!merge.equal(initial, live.position) and !merge.equal(live.position, next)) return error.StaleView;
    }

    pub fn prepareUpdates(self: *Gestures, a: A, registry: *views.Registry) !?views.Change {
        if (self.instance_patch.object.count() == 0 and self.position_patch == null)
            return registry.prepareFocus(a, self.focus_change);
        const t = self.ticket orelse return error.MissingView;
        if (self.position_patch) |next| try checkPosition(registry, t.slot, self.target_id, self.position_base, next);
        return registry.prepareBindings(a, t.slot, self.target_id, self.instance_patch, self.focus_change, self.position_patch);
    }

    /// Repaint only consumers of the changed instances. This also expires
    /// previously issued hit tokens that used the old coordinate system.
    pub fn statesChanged(self: *Gestures, slot: Slot, patch: V) void {
        if (patch.object.count() == 0) return;
        var invalidated = false;
        for (self.contexts.items) |c| {
            if (!c.slot.matches(slot) or !bindings.uses(c.refs, patch)) continue;
            c.clear();
            c.generation +%= 1;
            invalidated = true;
        }
        for (self.pending.items) |t| {
            if (!t.slot.matches(slot)) continue;
            // A write ticket contains *all* its slot's idle handles.
            if ((invalidated and t.access == .write) or bindings.uses(t.refs, patch)) t.valid = false;
        }
    }

    pub fn activateFocus(self: *Gestures, registry: *const views.Registry) void {
        const c = self.focus_owner orelse return;
        const s = c.slot;
        const record = registry.get(s.space, s.observer, s.view_id) orelse return;
        // Another composition can be inspected through this connection.
        // Only a gesture on the mounted target can activate its editor.
        if (c.id == record.id and c.focus != .selected) self.selectContext(c);
    }

    /// Capture only the caller's view. A ticket exists even before the
    /// very first editor has produced a context. A later request or a
    /// close can therefore invalidate that first frame while it computes.
    pub fn fork(self: *Gestures, a: A, slot: Slot) !Gestures {
        return self.capture(a, slot, false, null);
    }

    const Target = struct { id: i64, editor: S };

    /// An editor paint may publish one connection's hit metrics. It never
    /// reserves the slot for editing or replaces anyone else's canvas.
    pub fn forkDraw(self: *Gestures, a: A, slot: Slot, id: i64, editor: S) !Gestures {
        return self.capture(a, slot, false, .{ .id = id, .editor = editor });
    }

    /// An inspector can sample the active draft while a pointer is in
    /// flight. Sampling never creates a hit target or supersedes input.
    pub fn forkPreview(self: *Gestures, a: A, slot: Slot) !Gestures {
        return self.capture(a, slot, true, null);
    }

    fn capture(self: *Gestures, a: A, slot: Slot, reading: bool, target: ?Target) !Gestures {
        const passive = reading or self.hasForeignStroke(slot) or (target != null and self.writing(slot));
        if (!passive and self.serial == 9007199254740991) return error.OutOfIds;
        const t = try a.create(Ticket);
        t.* = .{ .a = a, .slot = try slot.clone(a), .access = if (passive) .sample else if (target != null) .draw else .write };
        var local = Gestures{ .serial = self.serial, .ticket = t };
        errdefer local.deinit();
        for (self.contexts.items) |c| {
            if (!slot.matches(c.slot)) continue;
            if (target) |draw| if (draw.id != c.id or !eq(draw.editor, c.editor)) continue;
            try local.contexts.ensureUnusedCapacity(heap, 1);
            local.contexts.appendAssumeCapacity(try c.fork(t.access == .write));
        }
        try self.pending.ensureUnusedCapacity(heap, 1);
        // At most one new observation per operation, globally unique even
        // when two views finish drawing in reverse order.
        if (t.access == .write) self.invalidate(slot);
        if (!passive) self.serial += 1;
        self.pending.appendAssumeCapacity(t);
        return local;
    }

    fn invalidate(self: *Gestures, slot: Slot) void {
        for (self.pending.items) |t| if (t.slot.matches(slot)) {
            t.valid = false;
        };
    }
    /// Must run with the current space still mounted. Reserve before
    /// publishing any content so adopting the view cannot fail afterwards.
    pub fn checkSlot(self: *Gestures, local: *Gestures, a: A, snapshot: V, detail: *?S) !void {
        const t = local.ticket orelse return;
        if (!t.valid) return error.StaleInput;
        t.checked = true;
        if (t.hit) |*hit| try hit.verify(a, snapshot, detail);
        if (t.reads) |*reads| {
            const against = if (t.preview) |draft| try draft.draft(a, snapshot, reads.id) else snapshot;
            try reads.verify(a, against, detail);
        }
        // A slow first paint can outlive recent history. Its evidence
        // proves the same hit is valid now. Preserve the public revision,
        // but borrow today's equivalent baseline for the first press.
        // Never re-anchor a stroke in progress.
        if (t.painted) |c| {
            const f = c.frame.?;
            f.baseline = try j.number(try field(snapshot, "revision"));
            for (self.contexts.items) |old| {
                if (old.id != c.id or !eq(old.editor, c.editor) or !old.slot.matches(t.slot)) continue;
                if (old.active() != null or old.newerHit(f) or old.generation > c.generation) return error.StaleInput;
                if (old.generation == c.generation and (!merge.equal(c.settings, old.settings) or !merge.equal(c.sources, old.sources)))
                    return error.StaleInput;
                try old.reserveHit(t.slot.actor);
                t.destination = old;
                return;
            }
            try self.contexts.ensureUnusedCapacity(heap, 1);
        }
        if (t.access == .write) try self.contexts.ensureUnusedCapacity(heap, local.contexts.items.len);
    }

    /// No callbacks, no allocation, no borrowed pointers into the worker.
    pub fn mergeSlot(self: *Gestures, local: *Gestures) void {
        const t = local.ticket orelse return;
        std.debug.assert(t.valid and t.checked);
        if (t.access != .write) {
            const c = t.painted orelse return;
            // Adopt exactly this draw. Peer hits may have been delivered
            // or released while we were outside the session gate.
            if (t.destination) |dst| {
                if (dst.generation != c.generation) {
                    // Normalization repaired a selection after a source change.
                    dst.clear();
                    std.mem.swap(Arena, &dst.settings_arena, &c.settings_arena);
                    dst.settings = c.settings;
                    dst.sources = c.sources;
                    dst.generation = c.generation;
                }
                dst.publishReserved(c.frame.?);
                c.frame = null;
            } else {
                std.debug.assert(local.contexts.items.len == 1);
                self.contexts.appendAssumeCapacity(c);
                local.contexts.clearRetainingCapacity();
            }
            return;
        }
        if (t.lost_hits) {
            for (local.contexts.items) |c| {
                for (self.contexts.items) |old| {
                    if (old.id == c.id and eq(old.editor, c.editor) and old.slot.matches(t.slot)) {
                        c.reconcileHits(old, t.slot.actor);
                        break;
                    }
                }
            }
        }
        var n = self.contexts.items.len;
        while (n != 0) {
            n -= 1;
            if (self.contexts.items[n].slot.matches(t.slot)) self.contexts.swapRemove(n).destroy();
        }
        self.contexts.appendSliceAssumeCapacity(local.contexts.items);
        local.contexts.clearRetainingCapacity();
        // A passive sample that started while the pointer was computing
        // still carries the previous draft, so expire it on publication.
        self.invalidate(t.slot);
    }

    /// Always run on the owner, including failed or superseded requests.
    /// A cancelled view cannot clear a newer stroke that reused the slot.
    pub fn retire(self: *Gestures, local: *Gestures) void {
        const t = local.ticket orelse return;
        for (self.pending.items, 0..) |p, i| if (p == t) {
            _ = self.pending.swapRemove(i);
            break;
        };
        local.ticket = null;
        if (t.anchor) |snapshot| snapshot.release();
        if (!t.valid or (!t.checked and !t.failed)) return;
        const token = t.pointer orelse return;
        for (self.contexts.items) |c| {
            if (c.slot.matches(t.slot) and c.frame != null and c.frame.?.token == token) {
                self.invalidate(t.slot);
                c.clear();
            }
        }
    }

    pub fn deinit(self: *Gestures) void {
        std.debug.assert(self.pending.items.len == 0);
        self.pending.deinit(heap);
        for (self.contexts.items) |c| c.destroy();
        self.contexts.deinit(heap);
        self.* = .{};
    }
    pub fn close(self: *Gestures, space: S) void {
        for (self.pending.items) |t| if (eq(t.slot.space, space)) {
            t.valid = false;
        };
        var i = self.contexts.items.len;
        while (i > 0) {
            i -= 1;
            if (eq(self.contexts.items[i].slot.space, space)) self.contexts.swapRemove(i).destroy();
        }
    }
    pub fn disconnect(self: *Gestures, client: S) void {
        if (client.len == 0) return;
        for (self.pending.items) |t| if (eq(t.slot.client, client)) {
            t.valid = false;
        };
        var i = self.contexts.items.len;
        while (i > 0) {
            i -= 1;
            if (eq(self.contexts.items[i].slot.client, client)) self.contexts.swapRemove(i).destroy();
        }
    }
    pub fn hasForeignStroke(self: *const Gestures, slot: Slot) bool {
        if (!slot.shared) return false;
        for (self.contexts.items) |c| {
            if (!c.slot.matches(slot)) continue;
            if (c.active()) |f| if (!eq(f.owner, slot.actor)) return true;
        }
        return false;
    }
    fn writing(self: *const Gestures, slot: Slot) bool {
        for (self.pending.items) |t| {
            if (t.valid and t.access == .write and t.slot.matches(slot)) return true;
        }
        return false;
    }
    pub fn busy(self: *const Gestures, slot: Slot) S {
        if (self.writing(slot)) return "writing";
        for (self.contexts.items) |c| {
            if (c.slot.matches(slot) and c.active() != null) return "gesture";
        }
        return "";
    }

    /// Check ownership before forking so even a failed request cannot
    /// supersede the originating caller's in-flight pointer transaction.
    pub fn checkAccess(self: *const Gestures, slot: Slot, op: S, args: V) !void {
        if (eq(op, "pointer")) {
            const token = try j.id(try field(args, "observation"));
            for (self.contexts.items) |c| {
                if (c.slot.matches(slot) and c.owns(token, slot.actor)) break;
            } else return error.InvalidObservation;
        }
        if (eq(op, "state") or eq(op, "candidates") or eq(op, "nav.state")) return;
        if (eq(op, "observe")) return;
        if (self.hasForeignStroke(slot)) return error.GestureInProgress;
        for (self.pending.items) |t| {
            if (t.valid and t.access == .write and t.slot.matches(slot) and !eq(t.slot.actor, slot.actor))
                return error.ViewBusy;
        }
    }

    pub fn cancelClient(self: *Gestures, slot: Slot, actor: S) void {
        var cancelled_stroke = false;
        var released = false;
        for (self.contexts.items) |c| {
            if (!c.slot.matches(slot)) continue;
            if (c.active()) |f| if (eq(f.owner, actor)) {
                cancelled_stroke = true;
            };
            if (c.releaseOwner(actor)) released = true;
        }
        for (self.pending.items) |t| {
            if (!t.slot.matches(slot)) continue;
            if (cancelled_stroke or eq(t.slot.actor, actor)) {
                t.valid = false;
            } else if (released) t.lost_hits = true;
        }
    }

    pub fn cancelLocal(self: *Gestures, slot: Slot) void {
        self.cancelClient(slot, "");
        if (!slot.shared) {
            var shared = slot;
            shared.shared = true;
            self.cancelClient(shared, "");
        }
    }
    pub fn dropSlot(self: *Gestures, slot: Slot) void {
        self.invalidate(slot);
        var i = self.contexts.items.len;
        while (i != 0) {
            i -= 1;
            if (self.contexts.items[i].slot.matches(slot)) self.contexts.swapRemove(i).destroy();
        }
    }
    /// Build a detached set. Only the mounted layer will be activated by
    /// retarget() after the entire document has been checked.
    pub fn stageEditor(self: *Gestures, slot: Slot, id: i64, editor: S, active: bool, refs: V, settings: V, sources: V) !void {
        const c = try self.context(slot, id, editor);
        try c.remember(refs);
        try c.save(settings, sources);
        c.configured = true;
        c.focus = if (active) .parked else .inactive;
    }
    /// Capacity for all documents is reserved together, before any change.
    /// Even identical settings must invalidate pre-replacement hit tokens.
    pub fn replaceSlot(self: *Gestures, slot: Slot, prepared: *Gestures) void {
        for (prepared.contexts.items) |c| {
            c.generation = self.editorGeneration(slot.space, slot.observer, slot.view_id, c.id, c.editor) +% 1;
        }
        self.dropSlot(slot);
        self.contexts.appendSliceAssumeCapacity(prepared.contexts.items);
        prepared.contexts.clearRetainingCapacity();
    }
    pub fn retarget(self: *Gestures, slot: Slot, id: i64) void {
        self.cancelSlot(slot);
        for (self.contexts.items) |c| {
            if (!c.slot.matches(slot) or c.focus == .inactive) continue;
            c.focus = if (c.id == id) .selected else .parked;
        }
    }
    pub fn registered(self: *const Gestures, space: S, observer: S, view_id: S, id: i64, editor: S) ?*const Context {
        for (self.contexts.items) |c| {
            if (c.slot.shared and c.id == id and eq(c.slot.space, space) and eq(c.slot.observer, observer) and
                eq(c.slot.view_id, view_id) and eq(c.editor, editor)) return c;
        }
        return null;
    }
    /// Borrowed under the session gate through the next mutation. Does not
    /// select the editor, revalidate its settings or supersede a gesture.
    pub fn savedSettings(self: *const Gestures, space: S, observer: S, view_id: S, id: i64, editor: S) ?V {
        return (self.registered(space, observer, view_id, id, editor) orelse return null).settings;
    }
    pub fn boundSettings(self: *Gestures, a: A, session: anytype, space: S, observer: S, view_id: S, id: i64, editor: S) !?V {
        const c = self.registered(space, observer, view_id, id, editor) orelse return null;
        if (c.refs.object.count() == 0) return c.settings;
        const states = self.currentStates(&session.views, c.slot, id);
        var result = try bindings.read(a, c.refs, c.settings, states);
        const opened = session.spaces.get(space) orelse return error.MissingSpace;
        for (c.refs.object.keys(), c.refs.object.values()) |name, ref| {
            if (result.object.contains(name)) continue;
            const spec = try views.stateSchema(&opened.modules, try j.str(ref, "type"));
            try result.object.put(a, name, try @import("../validator/schema.zig").fill(a, spec, null, false));
        }
        return result;
    }
    pub fn editorGeneration(self: *const Gestures, space: S, observer: S, view_id: S, id: i64, editor: S) u64 {
        return (self.registered(space, observer, view_id, id, editor) orelse return 0).generation;
    }

    /// A parked editor can keep its settings, never a stale hit target or draft.
    pub fn cancelSlot(self: *Gestures, slot: Slot) void {
        self.invalidate(slot);
        for (self.contexts.items) |c| if (c.slot.matches(slot)) c.clear();
    }
    pub fn cancelObserver(self: *Gestures, space: S, observer: S) void {
        self.invalidateObserver(space, observer);
        for (self.contexts.items) |c| {
            if (!c.slot.shared and c.slot.client.len == 0 and eq(c.slot.space, space) and eq(c.slot.observer, observer)) c.clear();
        }
    }
    fn invalidateObserver(self: *Gestures, space: S, observer: S) void {
        for (self.pending.items) |t| {
            if (!t.slot.shared and t.slot.client.len == 0 and eq(t.slot.space, space) and eq(t.slot.observer, observer)) t.valid = false;
        }
    }
    pub fn selectedEditor(self: *Gestures, slot: Slot, id: i64) ?S {
        for (self.contexts.items) |c| {
            if (c.id == id and c.focus != .inactive and c.slot.matches(slot)) return c.editor;
        }
        return null;
    }
    /// Use the same settings validation and stale-selection repair as view().
    /// Removing an external editor while away must not trap a caller in a child.
    pub fn navigate(self: *Gestures, g: *Graph, slot: Slot, id: i64, saved: ?S, path: ?S) !void {
        var args = j.empty;
        if (saved orelse self.selectedEditor(slot, id)) |name| {
            const comp = try j.comp(g.a, g.snapshot, id);
            if (name.len == 0 or j.has(try g.modules.editorsFor(g.a, try j.str(comp, "plugin")), name))
                try args.object.put(g.a, "editor", j.string(name));
        }
        _ = try self.view(g, slot, id, args, path, null);
        self.cancelSlot(slot);
    }
    /// The desktop can mount an editor in its own canvas after entering.
    /// Never propagate the selection to other observers or future canvases.
    pub fn focusMember(self: *Gestures, session: anytype, a: A, space: S, observer: S, view_id: S, id: i64, editor: S, selection_path: S) !void {
        const opened = session.spaces.get(space) orelse return error.MissingSpace;
        var detail: ?S = null;
        var g = Graph{ .a = a, .snapshot = opened.store.current(), .pinned = opened.store.head, .modules = &opened.modules, .detail = &detail };
        defer g.deinit();
        var slot = Slot{ .space = space, .observer = observer, .view_id = view_id };
        slot.shared = session.views.attached(slot);
        // A delayed auto-focus is optional. It must not change a view if
        // another connection has grabbed the canvas in the meantime.
        if (slot.shared) self.checkAccess(slot, "view", j.empty) catch |err| switch (err) {
            error.GestureInProgress, error.ViewBusy => return,
            else => return err,
        };
        const entry = try g.editor(id, editor);
        if (j.get(entry, "focus") == null) return;
        const values = try field(try j.comp(a, g.snapshot, id), "values");
        _ = merge.at(a, values, selection_path) catch |err| switch (err) {
            error.PathNotFound => return,
            else => return err,
        };
        _ = try self.view(&g, slot, id, try j.obj(a, .{ .editor = j.string(editor) }), selection_path, null);
    }
    pub fn followSelection(self: *Gestures, session: anytype, a: A, slot: Slot, record: views.Record) !void {
        return self.applySelection(session, a, slot, record, false);
    }
    pub fn removedSelection(self: *Gestures, session: anytype, a: A, slot: Slot, record: views.Record) !void {
        const current = self.selected(slot) orelse return;
        if (current.id == record.id) try self.applySelection(session, a, slot, record, true);
    }
    fn applySelection(self: *Gestures, session: anytype, a: A, slot: Slot, record: views.Record, removed: bool) !void {
        const editor = self.selectedEditor(slot, record.id) orelse return;
        if (editor.len == 0) return;
        const opened = session.spaces.get(slot.space) orelse return error.MissingSpace;
        var detail: ?S = null;
        var g = Graph{ .a = a, .snapshot = opened.store.current(), .pinned = opened.store.head, .modules = &opened.modules, .detail = &detail };
        defer g.deinit();
        const entry = g.editor(record.id, editor) catch |err| switch (err) {
            error.MissingPackage, error.MissingDependency, error.UnknownEditor => return,
            else => return err,
        };
        const values = try field(try j.comp(a, g.snapshot, record.id), "values");
        const p = try selection_rules.selectionPath(&g, entry, values, record, true) orelse return;
        if (!removed) {
            if (self.writing(slot)) return error.ViewBusy;
            if (self.busy(slot).len != 0) return error.GestureInProgress;
        }
        _ = try self.view(&g, slot, record.id, try j.obj(a, .{ .editor = j.string(editor) }), p, null);
    }
    pub fn dropObserver(self: *Gestures, space: S, observer: S) void {
        self.invalidateObserver(space, observer);
        var i = self.contexts.items.len;
        while (i > 0) {
            i -= 1;
            const slot = self.contexts.items[i].slot;
            if (!slot.shared and slot.client.len == 0 and eq(slot.space, space) and eq(slot.observer, observer)) self.contexts.swapRemove(i).destroy();
        }
    }
    pub fn remove(self: *Gestures, name: S) void {
        self.dropEditors(null, name);
    }
    /// Only in one space, which is about to work with another version.
    pub fn release(self: *Gestures, space: S, name: S) void {
        self.dropEditors(space, name);
    }
    fn dropEditors(self: *Gestures, space: ?S, name: S) void {
        var i = self.contexts.items.len;
        while (i > 0) {
            i -= 1;
            if (space) |key| if (!eq(self.contexts.items[i].slot.space, key)) continue;
            const editor = self.contexts.items[i].editor;
            const slash = std.mem.findScalar(u8, editor, '/') orelse continue;
            if (eq(editor[0..slash], name)) {
                self.invalidate(self.contexts.items[i].slot);
                self.contexts.swapRemove(i).destroy();
            }
        }
    }
    pub fn prune(self: *Gestures, space: S, snapshot: V) void {
        const comps = j.get(snapshot, "comps") orelse return;
        var i = self.contexts.items.len;
        while (i > 0) {
            i -= 1;
            const c = self.contexts.items[i];
            if (!eq(c.slot.space, space)) continue;
            var buf: [32]u8 = undefined;
            const key = std.fmt.bufPrint(&buf, "{d}", .{c.id}) catch unreachable;
            if (j.get(comps, key) == null) {
                self.invalidate(c.slot);
                self.contexts.swapRemove(i).destroy();
            }
        }
    }

    /// Repair committed member selections before a view.read, autosave or
    /// undo can use them. A parked layer can name an indirect source too.
    pub fn refreshMembers(self: *Gestures, session: anytype, a: A, space: S, snapshot: V) void {
        const opened = session.spaces.get(space) orelse return;
        var detail: ?S = null;
        var g = Graph{ .a = a, .snapshot = snapshot, .pinned = opened.store.head, .modules = &opened.modules, .detail = &detail };
        defer g.deinit();
        for (self.contexts.items) |c| {
            if (!c.slot.shared or c.sources.object.count() == 0 or !eq(c.slot.space, space)) continue;
            self.refreshMemberSettings(&g, c) catch |err| {
                self.invalidate(c.slot);
                c.clear();
                if (err != error.MissingComposition and err != error.MissingPackage and err != error.MissingDependency)
                    std.log.warn("failed to refresh member selection ({s})", .{@errorName(err)});
            };
        }
    }

    fn refreshMemberSettings(self: *Gestures, g: *Graph, c: *Context) !void {
        const entry = try g.editor(c.id, c.editor);
        const spec = try field(entry, "schema");
        const values = try field(try j.comp(g.a, g.snapshot, c.id), "values");
        const sources = try selection_rules.sourceIds(g, spec, values);
        const settings = try selection_rules.restored(g, spec, c.settings, values, c.sources, sources);
        if (merge.equal(settings, c.settings) and merge.equal(sources, c.sources)) return;
        try c.save(settings, sources);
        self.invalidate(c.slot);
        c.clear();
    }
    pub fn selected(self: *Gestures, slot: Slot) ?*Context {
        for (self.contexts.items) |c| if (c.focus == .selected and c.slot.matches(slot)) return c;
        return null;
    }
    /// Read a retained form without creating or selecting a context. A menu
    /// query must never cancel a stroke, even when inspecting another editor.
    pub fn inspectSettings(self: *const Gestures, g: *Graph, args: V, id: i64, editor: S, spec: V, values: V) !V {
        const slot = try Slot.parse(args);
        for (self.contexts.items) |c| {
            if (c.id == id and eq(c.editor, editor) and c.slot.matches(slot)) {
                const own = if (slot.shared) spec else try bindings.expanded(g.a, g.modules, try g.editor(id, editor));
                return selection_rules.restored(g, own, c.settings, values, c.sources, try selection_rules.sourceIds(g, own, values));
            }
        }
        return j.empty;
    }
    pub fn currentView(self: *Gestures, a: A, args: V, modules: *Modules, pinned: *const @import("../environment/store.zig").Snapshot, registry: *views.Registry) !V {
        const snap = pinned.value;
        const c = self.selected(try Slot.parse(args)) orelse return j.empty;
        if (c.editor.len != 0) {
            var detail: ?S = null;
            var g = Graph{ .a = a, .snapshot = snap, .pinned = pinned, .modules = modules, .detail = &detail };
            defer g.deinit();
            const entry = g.editor(c.id, c.editor) catch |err| switch (err) {
                error.MissingDependency, error.MissingPackage, error.MissingComposition => {
                    self.invalidate(c.slot);
                    c.clear();
                    c.focus = .inactive;
                    return j.empty;
                },
                else => return err,
            };
            const spec = try bindings.expanded(a, modules, entry);
            const refs = j.get(entry, "bindings") orelse j.empty;
            const values = try field(try j.comp(a, snap, c.id), "values");
            const sources = try selection_rules.sourceIds(&g, spec, values);
            const mounted = try bindings.read(a, refs, c.settings, self.currentStates(registry, c.slot, c.id));
            const value = try selection_rules.restored(&g, spec, mounted, values, c.sources, sources);
            const own = try bindings.split(a, refs, c.slot.shared, value, null);
            if (!merge.equal(c.settings, own.private) or !merge.equal(c.sources, sources)) {
                self.invalidate(c.slot);
                if (c.active() == null) c.clear();
            }
            const result = try j.obj(a, .{ .id = j.int(c.id), .editor = j.string(try a.dupe(u8, c.editor)), .settings = try j.clone(a, value) });
            try c.save(own.private, sources);
            return result;
        }
        return c.describe(a);
    }
    pub fn context(self: *Gestures, slot: Slot, id: i64, editor: S) !*Context {
        for (self.contexts.items) |c| if (c.id == id and eq(c.editor, editor) and c.slot.matches(slot)) return c;
        const c = try Context.create(slot, id, editor);
        errdefer c.destroy();
        try self.contexts.append(heap, c);
        return c;
    }
    fn view(self: *Gestures, g: *Graph, slot: Slot, id: i64, args: V, path: ?S, registry: ?*views.Registry) !V {
        const comp = try j.comp(g.a, g.snapshot, id);
        const editors = try g.modules.selectEditors(g.a, try j.str(comp, "plugin"), .standalone);
        const current = self.selected(slot);
        const editor = if (j.get(args, "editor")) |s| try j.text(s) else if (current != null and current.?.id == id)
            current.?.editor
        else if (editors.array.items.len > 0) editors.array.items[0].string else "";
        const settings = j.get(args, "settings");
        if (editor.len == 0 and settings != null) return error.MissingEditor;
        const entry = if (editor.len != 0) try g.editor(id, editor) else null;
        const spec = if (entry) |e| try bindings.expanded(g.a, g.modules, e) else null;
        const refs = j.get(entry orelse .null, "bindings") orelse j.empty;
        const c = try self.context(slot, id, editor);
        try c.remember(refs);
        const values = try field(comp, "values");
        const sources = if (spec) |s| try selection_rules.sourceIds(g, s, values) else j.empty;
        const mounted = try bindings.read(g.a, refs, c.settings, self.currentStates(registry, slot, id));
        var value = if (spec) |s|
            if (settings) |provided|
                try selection_rules.submitted(g, s, mounted, try bindings.inherit(g.a, entry.?, mounted, provided), values, c.sources, sources)
            else
                try selection_rules.restored(g, s, mounted, values, c.sources, sources)
        else
            j.empty;
        var pending: ?views.Change = null;
        defer if (pending) |*p| p.deinit();
        const own = try bindings.split(g.a, refs, slot.shared, value, if (settings != null) mounted else null);
        if (entry) |e| {
            var hint = path;
            if (registry) |r| {
                if (settings != null) {
                    const focus = try selection_rules.focusChange(slot, id, e, if (current == c) c.settings else j.empty, value);
                    pending = try r.prepareBindings(g.a, slot, id, own.changes, focus, null);
                } else if (r.get(slot.space, slot.observer, slot.view_id)) |record| {
                    if (record.id == id) hint = try selection_rules.selectionPath(g, e, values, record.*, false);
                }
            }
            if (hint) |p| value = try selection_rules.focused(g, e, p, value, values, sources);
        }
        const saved = if (settings == null) (try bindings.split(g.a, refs, slot.shared, value, null)).private else own.private;
        const changed = current != c or !merge.equal(c.settings, saved) or !merge.equal(c.sources, sources);
        var result = try j.obj(g.a, .{ .id = j.int(id), .editor = j.string(try g.a.dupe(u8, editor)), .settings = try j.clone(g.a, value) });
        try result.object.put(g.a, "editors", editors);
        try c.save(saved, sources);
        c.configured = true;
        if (pending) |*p| {
            p.commit();
            self.statesChanged(slot, own.changes);
        }
        if (changed) self.invalidate(slot);
        if (changed) self.selectContext(c);
        return result;
    }
    fn selectContext(self: *Gestures, c: *Context) void {
        for (self.contexts.items) |other| {
            if (!other.slot.matches(c.slot)) continue;
            other.clear();
            if (other.id == c.id) {
                other.focus = if (other == c) .selected else .inactive;
            } else if (other.focus == .selected) other.focus = .parked;
        }
    }
    fn preview(self: *Gestures, slot: Slot, id: i64) !?*Frame {
        var found: ?*Frame = null;
        var ambiguous = false;
        for (self.contexts.items) |c| {
            if (c.id != id or !c.slot.matches(slot)) continue;
            const f = c.active() orelse continue;
            if (c.focus == .selected) return f;
            if (found != null) ambiguous = true;
            found = f;
        }
        if (ambiguous) return error.AmbiguousPreview;
        return found;
    }
    fn observe(self: *Gestures, g: *Graph, store: anytype, slot: Slot, id: i64, args: V, registry: *views.Registry) !V {
        if (j.get(args, "settings") != null) return error.UseViewForSettings;
        const editor = try j.optionalString(args, "editor");
        const player = try j.optionalString(args, "player");
        const request = j.get(args, "request") orelse j.empty;
        if (editor.len == 0) {
            g.checkpoints_disabled = true;
            g.sharing = .off;
            const f = try self.preview(slot, id);
            if (f) |active| {
                const anchor = try store.snapshotAt(active.baseline);
                g.pinned = anchor;
                g.snapshot = try active.draft(g.a, anchor.value, id);
            }
            if (self.ticket) |t| t.observing(g, id, f);
            var out = if (player.len == 0) try g.observation(id, request) else try g.play(id, request, player);
            try out.object.put(g.a, "preview", .{ .bool = f != null });
            return out;
        }
        if (player.len > 0) return error.AmbiguousPresentation;
        const entry = try g.editor(id, editor);
        const spec = try bindings.expanded(g.a, g.modules, entry);
        const refs = j.get(entry, "bindings") orelse j.empty;
        const enabled = j.get(entry, "pointer") orelse V{ .bool = false };
        const monitor = Graph.monitorAudio(entry, request);
        const audio_only = monitor or eq(try j.str(entry, "as"), "audio");
        const c = try self.context(slot, id, editor);
        try c.remember(refs);
        // An exact monitor read uses the same committed view as playback.
        // It cannot adopt an unfinished stroke or replace the canvas hit.
        const active = if (monitor) null else c.active();
        var view_value = c.settings;
        if (active) |f| {
            g.checkpoints_disabled = true;
            g.sharing = .off;
            const anchor = store.snapshotAt(f.baseline) catch |err| {
                c.clear();
                return err;
            };
            g.pinned = anchor;
            g.snapshot = try f.draft(g.a, anchor.value, id);
            view_value = f.stroke.?.view;
        } else {
            const values = try field(try j.comp(g.a, g.snapshot, id), "values");
            const sources = try selection_rules.sourceIds(g, spec, values);
            const mounted = try bindings.read(g.a, refs, c.settings, self.currentStates(registry, slot, id));
            view_value = try selection_rules.restored(g, spec, mounted, values, c.sources, sources);
            if (!monitor) {
                const own = try bindings.split(g.a, refs, slot.shared, view_value, null);
                try c.save(own.private, sources);
            }
        }
        // Repainting a stroke must not replace its hit-test request or install
        // a new token. A projection or display-only editor never grants one.
        var pending: ?*Frame = null;
        defer if (pending) |f| f.destroy();
        var reads: jobs.Reads = undefined;
        const foreign = if (self.ticket) |t| t.access == .sample else self.hasForeignStroke(slot);
        const interactive = enabled.bool and !foreign and !audio_only;
        if (active == null and interactive) {
            if (self.serial == 9007199254740991) return error.OutOfIds;
            self.serial += 1;
            pending = try Frame.create(self.serial, try j.number(try field(g.snapshot, "revision")));
            pending.?.owner = try pending.?.arena.allocator().dupe(u8, slot.actor);
            reads = pending.?.tracker(g.snapshot, id, g.modules);
            reads.pinned = g.pinned;
            if (c.sources.object.count() != 0) try selection_rules.trackSources(&reads, spec, view_value);
            g.scope = eval.Scope.tracking(&reads);
        } else if (self.ticket) |t| t.observing(g, id, active);
        if (j.get(request, "position") != null) return error.InvalidViewScope;
        var paint_request = try j.copy(g.a, request);
        if (!monitor) {
            const position = if (active) |f| try field(f.request, "position") else self.currentPosition(registry, slot, id);
            try paint_request.object.put(g.a, "position", position);
        }
        var out = try g.draw(id, paint_request, editor, view_value);
        const token = if (!interactive) 0 else if (active orelse pending) |f| f.token else 0;
        try out.object.put(g.a, "observation", j.int(token));
        try out.object.put(g.a, "preview", .{ .bool = active != null });
        try out.object.put(g.a, "pointer", .{ .bool = interactive });
        if (pending) |f| {
            f.inputs = reads.inputs;
            f.request = try j.clone(f.arena.allocator(), try field(out, "request"));
            if (j.get(out, "plot")) |plot| f.plot = try j.clone(f.arena.allocator(), plot);
            if (self.ticket) |t| {
                t.reads = reads;
                t.painted = c;
            }
            try c.publish(f);
            pending = null;
        }
        return out;
    }

    pub fn call(self: *Gestures, session: anytype, a: A, op: S, args: V, detail: *?S) !V {
        const slot = try Slot.parse(args);
        const space = session.spaces.get(slot.space) orelse return error.MissingSpace;
        const store = &space.store;
        var g = Graph{ .a = a, .modules = &space.modules, .snapshot = store.current(), .pinned = store.head, .detail = detail, .raw = session.raw_out, .cancel = session.render_cancel };
        defer g.deinit();
        if (eq(op, "pointer")) return pointer_input.dispatch(self, session, &g, store, slot, args);
        const id = try j.id(try field(args, "id"));
        if (eq(op, "view")) return self.view(&g, slot, id, args, null, if (slot.shared) &session.views else null);
        if (eq(op, "observe")) {
            if (j.get(args, "appearance")) |value| g.appearance = try j.text(value);
            try g.measure(args);
            g.warm = session.warm.lane(slot.space);
            errdefer if (g.warm) |lane| lane.clear();
            const seen = try self.observe(&g, store, slot, id, args, &session.views);
            if (g.warm) |lane| lane.finish(&g.pool, store.head, g.snapshot);
            return seen;
        }
        return error.UnknownOperation;
    }
};

test {
    _ = @import("gestures_test.zig");
    _ = views;
    _ = @import("../views/document.zig");
}
