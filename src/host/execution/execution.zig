//! Operations are prepared and published by the session owner. Between those
//! two points only immutable revisions, private state and retained code exist.
const std = @import("std");
const host = @import("../session.zig");
const j = host.j;
const eq = j.eq;
const A = j.A;
const S = j.S;
const V = j.V;
const Snapshot = @import("../environment/store.zig").Snapshot;
const Reads = @import("../editing/reads.zig").Reads;
const Slot = @import("../views/slot.zig").Slot;
const Graph = @import("../evaluation/evaluate.zig").Graph;
const merge = @import("../editing/merge.zig");
const Cancel = ?*const std.atomic.Value(bool);

fn check(cancel: Cancel) !void {
    if (cancel) |c| if (c.load(.acquire)) return error.Cancelled;
}

fn oneOf(op: S, names: []const S) bool {
    for (names) |name| if (eq(name, op)) return true;
    return false;
}

pub fn handles(op: S) bool {
    return oneOf(op, &.{ "graph.references", "asset.import", "observe", "preview", "pointer", "create", "create.plan", "delete", "patch", "batch", "write", "action", "locate", "job.commit", "job.observe", "job.snapshot" }) or oneOf(op, &.{ "nav.enter", "nav.back", "transaction", "impact", "capabilities" });
}

fn same(x: V, y: V) bool {
    if (x == .object and y == .object and x.object.values().ptr == y.object.values().ptr and x.object.count() == y.object.count()) return true;
    return merge.equal(x, y);
}

// The two graphs have already passed local validation. Recheck their edges
// together, validating only a genuinely new combination of field values.
fn rebase(a: A, base: V, proposal: V, against: *const Snapshot, last: V, modules: *host.Modules, detail: *?S) !V {
    const current = against.value;
    var draft = try j.copy(a, current);
    inline for (.{ "assets", "next", "folders" }) |key| {
        const old = try j.field(base, key);
        const new = try j.field(proposal, key);
        if (!same(old, new)) {
            if (!same(old, try j.field(current, key))) return error.StaleRevision;
            try draft.object.put(a, key, new);
        }
    }
    const before = try j.field(base, "comps");
    const next = try j.field(proposal, "comps");
    var merged = try j.copy(a, try j.field(current, "comps"));
    var verified = try j.copy(a, merged);
    for (before.object.keys(), before.object.values()) |key, old| {
        const new = j.get(next, key);
        if (new != null and same(old, new.?)) continue;
        const latest = j.get(merged, key) orelse return error.MissingComposition;
        if (new == null) {
            if (!same(old, latest)) return error.StaleInput;
            _ = merged.object.orderedRemove(key);
            continue;
        }
        if (!eq(try j.str(latest, "plugin"), try j.str(old, "plugin"))) return error.TargetMismatch;
        var row = try j.copy(a, latest);
        const schema = try j.field(modules.manifest(try j.str(old, "plugin")) orelse return error.MissingPackage, "schema");
        const original = try j.field(old, "values");
        const value = try j.field(new.?, "values");
        const now = try j.field(latest, "values");
        try row.object.put(a, "values", if (same(original, now)) value else try merge.mergeWithPath(a, schema, original, value, now, detail));
        try merged.object.put(a, key, row);
        try verified.object.put(a, key, j.get(try j.field(last, "comps"), key) orelse new.?);
    }
    for (next.object.keys(), next.object.values()) |key, new| if (j.get(before, key) == null) {
        if (j.get(merged, key) != null) return error.StaleRevision;
        try merged.object.put(a, key, new);
        try verified.object.put(a, key, new);
    };
    try draft.object.put(a, "comps", merged);
    var graph = Graph{ .a = a, .modules = modules, .snapshot = draft, .pinned = against, .detail = detail };
    defer graph.deinit();
    const checked = try j.obj(a, .{ .comps = verified });
    try draft.object.put(a, "packages", try graph.verifyChange(checked));
    try @import("../editing/origins.zig").rebase(a, modules, base, proposal, current, draft, detail);
    return draft;
}

fn calculate(local: *host.Session, a: A, op: S, args: V, detail: *?S) !V {
    const value = if (eq(op, "job.snapshot"))
        try local.jobs.preview(local, a, try j.str(args, "space"), try j.str(args, "job"), detail)
    else
        try local.call(a, op, args, detail);
    // Graph.present detaches raw media before retiring shared pages.
    // Includes editor replies borrowing settings, declarations or the head.
    return j.clone(a, value);
}

fn prepared(live: *host.Session, local: *host.Session, a: A, op: S, args: V, detail: *?S) !V {
    const gate = live.gate.?;
    gate.unlock(live.io);
    defer gate.lockUncancelable(live.io);
    defer local.warm.deinit();
    return calculate(local, a, op, args, detail) catch |err| {
        detail.* = try a.dupe(u8, detail.* orelse local.modules.diagnostic);
        return err;
    };
}

/// Caller holds the session mutex on entry and on return, including errors.
/// No live Space, view, Store or module table is consulted while unlocked.
pub fn run(live: *host.Session, a: A, op: S, input: V, detail: *?S, raw: ?*host.media.Raw, cancelled: Cancel) anyerror!V {
    try check(cancelled);
    const args = try j.clone(a, input);
    const key = try j.str(args, "space");
    const source = live.spaces.get(key) orelse return error.MissingSpace;
    const base = source.store.head.retain();
    defer base.release();
    if (raw) |out| if (out.stamp) |stamp| stamp.bind(base);
    var work = host.Space{
        .environment = source.environment,
        .store = undefined,
        .arena = .init(std.heap.page_allocator),
        .modules = try source.modules.fork(a),
    };
    work.store = source.store.branch();
    defer work.store.deinit();
    defer work.modules.deinit();
    var local = host.Session{
        .io = live.io,
        .permanent = a,
        .home = live.home,
        .modules = work.modules,
        .library = .{ .io = live.io, .packages = "", .incoming = "", .cache_dir = work.modules.cache_dir, .compiler = work.modules.runtime },
        .raw_out = raw,
        .render_cancel = cancelled,
    };

    try local.spaces.put(a, key, &work);
    const nav = std.mem.startsWith(u8, op, "nav.");
    const locating = nav or eq(op, "locate");
    const editor_key: S = j.str(args, "editor") catch "";
    const flag = j.get(args, "preview") orelse V{ .bool = false };
    const editor = eq(op, "observe") and (editor_key.len != 0 or (flag == .bool and flag.bool));
    const gesture = nav or editor or eq(op, "pointer");
    const job = std.mem.startsWith(u8, op, "job.");
    if (gesture) {
        const slot = try Slot.parse(args);
        local.gestures = if (!editor)
            try live.gestures.fork(a, slot)
        else if (editor_key.len != 0)
            try live.gestures.forkDraw(a, slot, try j.id(try j.field(args, "id")), editor_key)
        else
            try live.gestures.forkPreview(a, slot);
    }
    defer local.gestures.deinit();
    defer live.gestures.retire(&local.gestures);
    if (gesture and !nav) try local.gestures.captureBindings(&live.views, &work.modules, args, if (editor) editor_key else "");
    if (nav) {
        local.navigation = try live.navigation.fork(a, try Slot.parse(args));
    } else if (locating) {
        // A pure locate has its own read evidence but cannot access or
        // change the view. Do not copy any suspended views under the gate.
        local.navigation.slot = try Slot.parse(args);
    }
    defer local.navigation.deinit();
    if (nav) {
        const slot = local.navigation.slot.?;
        if (slot.shared) {
            const view = live.views.get(slot.space, slot.observer, slot.view_id) orelse return error.MissingView;
            const generation = view.generation;
            local.navigation.view_id = view.id;
            local.navigation.view_position = try j.clone(a, view.position);
            // A desktop command can wait for a worker after the click.
            if (j.get(args, "_viewGeneration")) |base_view| if (try j.id(base_view) != generation) return error.StaleView;
            local.navigation.view_generation = generation;
        }
    }
    if (job) local.jobs = try live.jobs.fork(a, args);
    defer local.jobs.deinit();

    var reads = Reads{ .a = a, .modules = &work.modules, .base = base.value, .pinned = base, .id = if (eq(op, "action")) try j.id(try j.field(args, "id")) else 0 };
    const structural = eq(op, "transaction");
    if (!gesture and !locating and !structural) local.tracking = &reads;
    var against = base.retain();
    defer against.release();
    var result = try prepared(live, &local, a, op, args, detail);
    // Replay only declarative steps at the caller's original revision.
    // Concurrent creations may have claimed our provisional IDs. Resolve
    // them again in both the graph and the receipt, outside the gate.
    if (structural) for (0..16) |_| {
        try check(cancelled);
        const dst = live.spaces.get(key) orelse return error.MissingSpace;
        if (dst != source or !work.modules.validFor(&dst.modules)) return error.StaleInput;
        if (against == dst.store.head) break;
        // Never label sampled content with another revision. An explicit
        // retry also avoids re-running a slow projection on every edit.
        if (j.get(args, "target") != null) return error.StaleRevision;
        against.release();
        against = dst.store.head.retain();
        work.store.deinit();
        work.store = dst.store.branch();
        local.warm = .{};
        result = try prepared(live, &local, a, op, args, detail);
    } else return error.StaleRevision;
    const writes = work.store.head != against;
    const preview = eq(op, "preview") or eq(op, "job.observe");
    const comparing = eq(op, "preview") and (try @import("../validator/schema.zig").flag(args, "compare"));
    const original = if (preview) reads.base else work.store.current();
    var candidate = original;
    var ready = work.store.head.retain();
    defer ready.release();
    // Usually one pass. A concurrent commit may require rechecking a new
    // combination of values. Never rerun an action or repeat a pointer event.
    for (0..16) |_| {
        try check(cancelled);
        const dst = live.spaces.get(key) orelse return error.MissingSpace;
        if (dst != source or !work.modules.validFor(&dst.modules)) return error.StaleInput;
        const latest = dst.store.current();
        if (eq(op, "job.snapshot") and base != dst.store.head) return error.StaleInput;
        if ((eq(op, "impact") or eq(op, "capabilities") or comparing) and base != dst.store.head) return error.StaleRevision;
        // The user is copying the source exactly as inspected, including
        // the member identities used by this particular occurrence.
        if (eq(op, "create") and j.get(args, "rebind") != null and base != dst.store.head) return error.StaleRevision;
        if (local.tracking != null and !preview and base != dst.store.head) try reads.verify(a, latest, detail);
        if (locating) try local.navigation.verify(a, latest);
        if (job) try live.jobs.checkResult(&local.jobs, a, latest, detail);
        if (gesture) try live.gestures.checkSlot(&local.gestures, a, latest, detail);
        if ((writes or preview) and against != dst.store.head) {
            const prior = against;
            defer prior.release();
            against = dst.store.head.retain();
            var branch = dst.store.branch();
            defer branch.deinit();
            {
                const gate = live.gate.?;
                gate.unlock(live.io);
                defer gate.lockUncancelable(live.io);
                candidate = try rebase(a, base.value, original, against, candidate, &work.modules, detail);
                if (writes) {
                    try branch.commitVerified(candidate, &work.store.head.blobs, &work.modules);
                    ready.release();
                    ready = branch.head.retain();
                }
            }
            continue;
        }
        if (preview and base != dst.store.head) try reads.verify(a, candidate, detail);
        if (cancelled != null and eq(op, "observe")) try result.object.put(a, "checkedRevision", try j.field(latest, "revision"));
        var focus = try local.gestures.prepareUpdates(a, &live.views);
        defer if (focus) |*f| f.deinit();
        if (nav) {
            try live.navigation.checkSlot(&local.navigation);
            try local.navigation.publishView(&live.views, local.navigation.slot.?);
        }
        if (writes) {
            try dst.store.publishPrepared(against, ready);
            if (eq(op, "delete")) live.gestures.prune(key, dst.store.current());
            if (result == .object) if (result.object.getPtr("revision")) |r| {
                r.* = dst.store.current().object.get("revision").?;
            };
        }
        if (focus) |*f| f.commit();
        local.gestures.activateFocus(&live.views);
        if (gesture) live.gestures.mergeSlot(&local.gestures);
        if (nav) live.navigation.mergeSlot(&local.navigation);
        if (job) live.jobs.mergeResult(&local.jobs);
        return result;
    }
    return error.StaleRevision;
}
