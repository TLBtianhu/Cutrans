//! A press starts from one previously painted frame. Advance its private
//! draft, then commit the values and view changes together on release.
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
const selection_rules = @import("../views/selection.zig");
const schema = @import("schema.zig");
const merge = @import("merge.zig");
const bindings = @import("../views/bindings.zig");
const eval = @import("../evaluation/evaluate.zig");
const Graph = eval.Graph;
const Gestures = @import("gestures.zig").Gestures;
const state = @import("gesture_state.zig");
const Point = state.Point;
const Stroke = state.Stroke;

pub fn dispatch(self: *Gestures, session: anytype, g: *Graph, store: anytype, slot: Slot, args: V) !V {
    const token = try j.id(try field(args, "observation"));
    const phase = try j.str(args, "phase");
    const down = eq(phase, "down");
    const up = eq(phase, "up");
    const cancel = eq(phase, "cancel");
    if (!down and !up and !cancel and !eq(phase, "drag")) return error.InvalidPhase;
    const include = j.get(args, "includeValues") orelse V{ .bool = false };
    if (include != .bool) return error.ExpectedBoolean;
    const c = for (self.contexts.items) |ctx| {
        if (ctx.slot.matches(slot) and ctx.owns(token, slot.actor)) break ctx;
    } else return error.InvalidObservation;
    c.activate(token);
    var f = c.frame.?;
    if (j.get(args, "id")) |id| if (try j.id(id) != c.id) return error.InvalidObservation;
    if (j.get(args, "editor")) |s| if (!eq(try j.text(s), c.editor)) return error.InvalidObservation;
    if (down and f.stroke != null) return error.GestureInProgress;
    if (!down and f.stroke == null) return error.NoGesture;
    const a = g.a;
    const id = c.id;
    const current = g.snapshot;
    const revision = try field(current, "revision");
    if (cancel) {
        c.clear();
        return j.obj(a, .{ .id = j.int(id), .cancelled = V{ .bool = true }, .revision = revision });
    }
    // A failed active gesture is discarded, including staged outputs.
    // A miss on down does not consume the frame.
    var keep_frame = down;
    errdefer if (!keep_frame) {
        if (self.ticket) |t| {
            t.pointer = token;
            t.failed = true;
        }
        c.clear();
    };
    if (j.get(args, "revision")) |v| if (try j.number(v) != f.revision) return error.StaleRevision;
    const point = try Point.parse(args, f.request);
    if (down and point == null) return error.OutsideCanvas;
    keep_frame = false;
    if (self.ticket) |t| t.pointer = token;
    const snapshot = try store.snapshotAt(f.baseline);
    if (self.ticket) |t| if (up) {
        t.anchor = snapshot.retain();
    };
    const base = snapshot.value;
    f = try f.writable();
    c.frame = f;
    var reads = f.tracker(base, id, g.modules);
    reads.pinned = snapshot;
    var draft = try f.draft(a, base, id);
    if (down) {
        try reads.verify(a, current, g.detail);
        if (self.ticket) |t| t.hit = try t.save(reads);
        // Keep the identities underlying the hit. The gesture can carry
        // a key in private memory without reading the directory again.
        reads.keepOrigins();
    }
    const comp = try j.comp(a, draft, id);
    const before = try field(comp, "values");
    if (!up and point == null) return previewReply(a, id, token, revision, if (include.bool) before else null);
    const last = point orelse f.stroke.?.last;
    const editor_entry = try g.editor(id, c.editor);
    const refs = j.get(editor_entry, "bindings") orelse j.empty;
    const view_spec = try bindings.expanded(a, g.modules, editor_entry);
    const mounted = try bindings.read(a, refs, c.settings, self.currentStates(&session.views, slot, id));
    const initial = if (slot.shared and refs.object.count() != 0)
        try selection_rules.checked(g, view_spec, mounted, try field(try j.comp(a, base, id), "values"))
    else
        mounted;
    const view_value = if (f.stroke) |s| s.view else initial;
    const memory = if (f.stroke) |s| s.gesture else j.empty;
    var event = try last.event(a, phase, f.request);
    // A format may independently declare a request named plot. Only the
    // pressed drawing supplies event.plot, even during a changing preview.
    if (f.plot) |plot| {
        try event.object.put(a, "plot", plot);
    } else _ = event.object.orderedRemove("plot");
    const start = (try field(draft, "next")).integer;
    g.pinned = snapshot;
    g.snapshot = draft;
    const old_sources = try selection_rules.sourceIds(g, view_spec, before);
    g.draft = &draft;
    g.scope = eval.Scope.tracking(&reads);
    const reply = try g.interact(id, f.request, c.editor, view_value, event, memory);
    const manifest = g.modules.manifest(try j.str(comp, "plugin")) orelse return error.MissingPackage;
    const spec = try field(manifest, "schema");
    const values = if (j.get(reply, "values")) |v| try schema.normalizeAt(a, spec, v, null, g.detail) else before;
    const changed = !merge.equal(values, before);
    if (changed) try state.replace(a, &draft, id, values);
    const previous = g.snapshot;
    g.snapshot = draft;
    g.draft = null;
    g.scope = null;
    if (changed) _ = try g.verifyEdit(previous, &.{id});
    const sources = try selection_rules.sourceIds(g, view_spec, values);
    const settings = if (j.get(reply, "view")) |explicit|
        try selection_rules.submitted(g, view_spec, view_value, try bindings.inherit(a, editor_entry, view_value, explicit), values, old_sources, sources)
    else
        try selection_rules.restored(g, view_spec, view_value, values, old_sources, sources);
    if (sources.object.count() != 0) try selection_rules.trackSources(&reads, view_spec, settings);
    f.inputs = reads.inputs;
    if (self.ticket) |t| t.reads = if (up) try t.save(reads) else reads;
    try f.stage(start, draft);
    if (!up) {
        const result = try previewReply(a, id, token, revision, if (include.bool) values else null);
        const next = try Stroke.create(values, settings, j.get(reply, "gesture") orelse memory, last);
        if (f.stroke) |s| s.destroy();
        c.clearIdle();
        f.stroke = next;
        c.generation +%= 1;
        return result;
    }
    const original = try field(try j.comp(a, base, id), "values");
    const write = !merge.equal(original, values) or f.staged.object.count() != 0;
    // Allocate the new private view before committing. A failed merge must
    // neither publish the view nor consume a shared undo step.
    var next = Arena.init(heap);
    errdefer next.deinit();
    const own = try bindings.split(a, refs, slot.shared, settings, initial);
    const saved = try j.clone(next.allocator(), own.private);
    const saved_sources = try j.clone(next.allocator(), sources);
    const focus = try selection_rules.focusChange(slot, id, editor_entry, c.settings, saved);
    const position = if (slot.shared and j.get(reply, "position") != null)
        try j.clone(a, try field(reply, "position"))
    else
        null;
    if (position) |destination| {
        const observed = try field(f.request, "position");
        if (self.ticket != null) {
            self.position_base = try j.clone(a, observed);
        } else {
            try Gestures.checkPosition(&session.views, slot, id, observed, destination);
        }
    }
    var pending = if (self.ticket == null) try session.views.prepareBindings(a, slot, id, own.changes, focus, position) else null;
    defer if (pending) |*p| p.deinit();
    var result = try j.obj(a, .{ .id = j.int(id), .revision = revision });
    if (write or sources.object.count() != 0) try reads.verify(a, current, g.detail);
    if (write) {
        if (f.staged.object.count() > 0) {
            result = try session.jobResult(a, slot.space, snapshot, id, values, try f.outputs(a, draft), "job.commit", args, g.detail);
        } else {
            const edit = try j.obj(a, .{ .space = j.string(slot.space), .id = j.int(id), .revision = j.int(f.baseline), .values = values });
            result = try session.call(a, "write", edit, g.detail);
        }
    }
    // Finishing the stroke already invalidates the displayed frame,
    // including any saved settings coming from this same gesture.
    if (j.get(reply, "view") != null or !merge.equal(initial, settings)) c.configured = true;
    c.settings_arena.deinit();
    c.settings_arena = next;
    c.settings = saved;
    c.sources = saved_sources;
    if (focus != null) {
        self.focus_owner = c;
        if (self.ticket != null) {
            self.focus_change = focus;
        } else {
            self.activateFocus(&session.views);
            self.focus_owner = null;
        }
    }
    if (pending) |*p| p.commit();
    if (self.ticket != null) {
        self.instance_patch = own.changes;
        self.position_patch = position;
        self.target_id = id;
    }
    self.statesChanged(slot, own.changes);
    c.clear();
    return result;
}
fn previewReply(a: A, id: i64, token: i64, revision: V, values: ?V) !V {
    var result = try j.obj(a, .{
        .id = j.int(id),
        .revision = revision,
        .preview = V{ .bool = true },
        .observation = j.int(token),
    });
    // The stroke already owns its draft. A receipt need not copy it.
    if (values) |v| try result.object.put(a, "values", try j.clone(a, v));
    return result;
}
