//! Each occurrence keeps a full document and mounts only the fields the
//! installed packages can interpret. Build replacements under the session
//! gate. No live entry, editor or navigation step changes during validation.
const std = @import("std");
const j = @import("../values.zig");
const selection_rules = @import("selection.zig");
const views = @import("views.zig");
const bindings = @import("bindings.zig");
const merge = @import("../editing/merge.zig");
const schema = @import("../validator/schema.zig");
const manifest = @import("../validator/manifest.zig");
const Graph = @import("../evaluation/evaluate.zig").Graph;
const Navigation = @import("../navigation/navigation.zig").Navigation;
const Slot = @import("slot.zig").Slot;
const Gestures = @import("../editing/gestures.zig").Gestures;
const A = j.A;
const S = j.S;
const V = j.V;
const heap = std.heap.c_allocator;

fn attached(session: anytype, args: V) !Slot {
    const slot = try Slot.parseShared(args);
    if (!session.spaces.contains(slot.space)) return error.MissingSpace;
    if (session.views.get(slot.space, slot.observer, slot.view_id) == null) return error.MissingView;
    if (!session.views.attached(slot)) return error.ViewNotAttached;
    return slot;
}

fn recordOf(session: anytype, slot: Slot) !views.Record {
    return (session.views.get(slot.space, slot.observer, slot.view_id) orelse return error.MissingView).*;
}

// Only a single key of this editor's declared list is represented by the
// shared focus. A multi-selection cannot be represented by a local scalar.
fn primary(entry: V, record: views.Record) !?S {
    const field = try j.text(j.get(entry, "focus") orelse return null);
    if (record.selection.array.items.len > 1) return null;
    if (record.selection_path.len != 0 and !j.eq(record.selection_path, try selection_rules.focusTarget(entry, field))) return null;
    return field;
}

fn singleKey(record: views.Record) V {
    const keys = record.selection.array.items;
    return if (keys.len == 1) keys[0] else j.string("");
}

fn declaration(modules: anytype, editor: S) !V {
    const name = manifest.viewTypeName(editor) catch return error.InvalidEditor;
    const provider = modules.manifest(name.provider) orelse return error.MissingPackage;
    return j.get(j.get(provider, "editors") orelse j.empty, name.key) orelse error.UnknownEditor;
}

const EditorState = struct {
    name: S,
    settings: V,
    sources: V,

    fn less(_: void, left: EditorState, right: EditorState) bool {
        return std.mem.lessThan(u8, left.name, right.name);
    }
};

/// Both the visible view and each parked occurrence have their own record.
/// Settings already exclude bindings. Never capture frames or stroke drafts.
pub fn captureLayer(session: anytype, a: A, slot: Slot, record: views.Record, editor: ?S) !V {
    const opened = session.spaces.get(slot.space) orelse return error.MissingSpace;
    var layer = try j.obj(a, .{
        .target = j.int(record.id),
        .position = try j.clone(a, record.position),
        .focus = try j.obj(a, .{
            .path = j.string(try a.dupe(u8, record.selection_path)),
            .keys = try j.clone(a, record.selection),
        }),
        .states = try j.clone(a, record.states),
    });
    if (editor) |full| if (full.len != 0) {
        try layer.object.put(a, "editor", j.string(try a.dupe(u8, full)));
    };
    // Closing a different view can reorder the context array. The document
    // and its version must still be identical for this view.
    var contexts: std.ArrayList(EditorState) = .empty;
    for (session.gestures.contexts.items) |c| {
        if (c.configured and c.id == record.id and c.slot.matches(slot) and c.editor.len != 0)
            try contexts.append(a, .{ .name = c.editor, .settings = c.settings, .sources = c.sources });
    }
    std.mem.sort(EditorState, contexts.items, {}, EditorState.less);
    var editors = j.empty;
    var sources = j.empty;
    for (contexts.items) |c| {
        const full = try a.dupe(u8, c.name);
        const entry = try declaration(&opened.modules, full);
        var settings = try j.clone(a, c.settings);
        if (try primary(entry, record)) |field| {
            if (!merge.equal(j.get(settings, field) orelse .null, singleKey(record)))
                try selection_rules.clearDependentSelections(a, entry, field, &settings);
            _ = settings.object.orderedRemove(field);
        }
        try editors.object.put(a, full, settings);
        if (c.sources.object.count() != 0) try sources.object.put(a, full, try j.clone(a, c.sources));
    }
    try layer.object.put(a, "editors", editors);
    if (sources.object.count() != 0) try layer.object.put(a, "sources", sources);
    return layer;
}

/// Used by the runtime's writer even after the last client detached.
pub fn captureSlot(session: anytype, a: A, slot: Slot) !V {
    const record = try recordOf(session, slot);
    const opened = session.spaces.get(slot.space) orelse return error.MissingSpace;
    var doc = try captureLayer(session, a, slot, record, session.gestures.selectedEditor(slot, record.id));
    try doc.object.put(a, "trail", try session.navigation.captureTrail(session, a, slot));
    if (opened.store.id) |id| try doc.object.put(a, "environment", j.string(try a.dupe(u8, &id)));
    return doc;
}

pub fn capture(session: anytype, a: A, args: V) !V {
    return captureSlot(session, a, try attached(session, args));
}

// The private schema is the authority for which strings denote rows or
// published members. An unrelated string with the same spelling is a tool.
fn clearSelections(spec: V, value: *V) anyerror!void {
    switch (try schema.kind(spec)) {
        .local, .member => value.* = j.string(""),
        .object => {
            const fields = try j.field(spec, "fields");
            for (value.object.keys(), value.object.values()) |name, *child| {
                if (j.eq(name, "$id")) continue; // Identity of the private row itself.
                try clearSelections(try j.field(fields, name), child);
            }
        },
        .array => for (value.array.items) |*child| try clearSelections(try j.field(spec, "items"), child),
        else => {},
    }
}

pub fn template(session: anytype, a: A, args: V) !V {
    const slot = try attached(session, args);
    const record = try recordOf(session, slot);
    const opened = session.spaces.get(slot.space) orelse return error.MissingSpace;
    var out = try captureLayer(session, a, slot, record, session.gestures.selectedEditor(slot, record.id));
    for ([_]S{ "target", "position", "focus", "sources" }) |key| _ = out.object.orderedRemove(key);
    const editors = try j.field(out, "editors");
    for (editors.object.keys(), editors.object.values()) |name, *settings| {
        const entry = try declaration(&opened.modules, name);
        try clearSelections(try j.field(entry, "schema"), settings);
    }
    return out;
}

fn unavailable(err: anyerror) bool {
    return switch (err) {
        error.MissingPackage, error.MissingDependency, error.UnknownViewType, error.UnknownEditor, error.PluginDisabled => true,
        else => false,
    };
}

const PackageChange = union(enum) { none, remove: S, disable: S };

/// Layer numbers count from the outer target. An enter/back moves a layer
/// between the document root and trail[n] without changing its number.
pub const Validation = struct {
    warnings: *std.json.Array,
    restore: bool,
    change: PackageChange = .none,
    layer: usize = 0,
    parked: bool = false,

    pub fn at(self: Validation, index: usize, parked: bool) Validation {
        var here = self;
        here.layer = index;
        here.parked = parked;
        return here;
    }

    pub fn warn(self: Validation, a: A, field: S, key: S, subject: S, err: anyerror) !void {
        try self.warnings.append(try j.obj(a, .{
            .path = j.string(try warningPath(a, self.layer, self.parked, field, key)),
            .layer = j.int(@intCast(self.layer)),
            .field = j.string(field),
            .key = j.string(try a.dupe(u8, key)),
            .subject = j.string(try a.dupe(u8, subject)),
            .code = j.string(@errorName(err)),
            .preserved = V{ .bool = unavailable(err) },
        }));
    }
};

fn warningPath(a: A, index: usize, parked: bool, field: S, key: S) !S {
    const base = if (parked) try a.print("/trail/{d}/{s}", .{ index, field }) else try a.print("/{s}", .{field});
    if (key.len == 0) return base;
    // Instance names contain no slashes. Editor names contain exactly one.
    const token = try std.mem.replaceOwned(u8, a, key, "/", "~1");
    return a.print("{s}/{s}", .{ base, token });
}

pub fn warningText(a: A, warning: V) !S {
    return a.print("{s} {s} ({s})", .{ try j.str(warning, "path"), try j.str(warning, "subject"), try j.str(warning, "code") });
}

/// Failure to confirm a target, a branch or a selection may have removed
/// data. Missing declarations alone leave the original field intact.
pub fn protected(warnings: V) bool {
    if (warnings == .array) for (warnings.array.items) |w| {
        if (!(schema.flag(w, "preserved") catch false)) return true;
    };
    return false;
}

fn providedBy(full: S, name: S) bool {
    const owner = manifest.viewTypeName(full) catch return false;
    return j.eq(owner.provider, name);
}

fn layerUses(layer: V, name: S) bool {
    if (providedBy(j.str(layer, "editor") catch "", name)) return true;
    if (j.get(layer, "editors")) |editors| {
        if (editors == .object) for (editors.object.keys()) |editor| {
            if (providedBy(editor, name)) return true;
        };
    }
    if (j.get(layer, "states")) |states| {
        if (states == .object) for (states.object.values()) |state| {
            if (providedBy(j.str(state, "type") catch "", name)) return true;
        };
    }
    return false;
}

fn parents(doc: V) ![]const V {
    return j.list(j.get(doc, "trail") orelse return &.{});
}

pub fn hasPackage(doc: V, name: S) bool {
    if (layerUses(doc, name)) return true;
    for (parents(doc) catch return false) |layer| if (layerUses(layer, name)) return true;
    return false;
}

// An editor may require a provider even when it has never written a bound
// instance. Walk the declarations while the retiring package is still here.
fn depends(a: A, modules: anytype, provider: S, name: S, seen: *std.StringHashMapUnmanaged(void)) anyerror!bool {
    if (j.eq(provider, name)) return true;
    if ((try seen.getOrPut(a, provider)).found_existing) return false;
    const pkg = modules.manifest(provider) orelse return false;
    const deps = j.get(pkg, "requires") orelse return false;
    for (try j.list(deps)) |dep| if (try depends(a, modules, try j.text(dep), name, seen)) return true;
    return false;
}

pub fn needsPackage(session: anytype, a: A, slot: Slot, doc: V, name: S) !bool {
    if (hasPackage(doc, name)) return true;
    const opened = session.spaces.get(slot.space) orelse return error.MissingSpace;
    var seen: std.StringHashMapUnmanaged(void) = .empty;
    const trail = try parents(doc);
    for (0..trail.len + 1) |i| {
        const layer = if (i == trail.len) doc else trail[i];
        if (j.get(layer, "editor")) |full| {
            const owner = try manifest.viewTypeName(try j.text(full));
            if (try depends(a, &opened.modules, owner.provider, name, &seen)) return true;
        }
        const editors = j.get(layer, "editors") orelse continue;
        if (editors != .object) return error.ExpectedObject;
        for (editors.object.keys()) |full| {
            const owner = try manifest.viewTypeName(full);
            if (try depends(a, &opened.modules, owner.provider, name, &seen)) return true;
        }
    }
    return false;
}

/// The same occurrence can become either the leaf or a parked parent. Only
/// its incoming path identifies it. Never copy values between two different
/// references which happen to reach the same target at the same depth.
fn commonLayers(old: V, next: V) !usize {
    const before = try parents(old);
    const after = try parents(next);
    var n: usize = 0;
    while (true) : (n += 1) {
        const l = if (n == before.len) old else before[n];
        const r = if (n == after.len) next else after[n];
        if (!merge.equal(try j.field(l, "target"), try j.field(r, "target"))) return n;
        if (n == before.len or n == after.len) return n + 1;
        for ([_]S{ "path", "source", "returnEntry" }) |field| {
            if (!merge.equal(j.get(l, field) orelse .null, j.get(r, field) orelse .null)) return n + 1;
        }
    }
}

const Direction = enum { capture, submit };

fn transferField(a: A, old: V, layer: *V, field: S, key: S, direction: Direction) !void {
    const saved = j.get(j.get(old, field) orelse j.empty, key);
    if (direction == .capture) {
        const value = saved orelse return;
        if (!layer.object.contains(field)) try layer.object.put(a, field, j.empty);
        try layer.object.getPtr(field).?.object.put(a, try a.dupe(u8, key), try j.clone(a, value));
    } else {
        const map = layer.object.getPtr(field) orelse {
            if (saved != null) return error.UnavailableViewField;
            return;
        };
        if (map.* != .object) return error.ExpectedObject;
        const supplied = j.get(map.*, key);
        if ((saved == null) != (supplied == null) or
            (saved != null and !merge.equal(saved.?, supplied.?))) return error.UnavailableViewField;
        _ = map.object.orderedRemove(key);
        if (map.object.count() == 0 and j.eq(field, "sources")) _ = layer.object.orderedRemove(field);
    }
}

/// Only the unavailable fields cross this boundary. In particular, ordinary
/// omissions and deletions of available fields must not resurrect old data.
fn transfer(a: A, original: V, candidate: V, warnings: V, direction: Direction) !V {
    if (warnings != .array or warnings.array.items.len == 0) return candidate;
    const common = try commonLayers(original, candidate);
    const before = try parents(original);
    var out = try j.clone(a, candidate);
    const after = try parents(out);
    for (warnings.array.items) |w| {
        if (!try schema.flag(w, "preserved")) continue;
        const depth: usize = @intCast(try j.number(try j.field(w, "layer")));
        if (depth >= common) {
            if (direction == .submit) return error.UnavailableViewField;
            continue;
        }
        const old = if (depth == before.len) original else before[depth];
        const layer = if (depth == after.len) &out else &out.object.getPtr("trail").?.array.items[depth];
        const field = try j.str(w, "field");
        if (j.eq(field, "states")) {
            try transferField(a, old, layer, field, try j.str(w, "key"), direction);
            continue;
        }
        const full = try j.str(w, "subject");
        for ([_]S{ "editors", "sources" }) |map| try transferField(a, old, layer, map, full, direction);
        if (direction == .capture) {
            if (!layer.object.contains("editor") and j.eq(j.str(old, "editor") catch "", full))
                try layer.object.put(a, "editor", j.string(try a.dupe(u8, full)));
        } else if (j.eq(j.str(layer.*, "editor") catch "", full)) {
            if (!j.eq(j.str(old, "editor") catch "", full)) return error.UnavailableViewField;
            _ = layer.object.orderedRemove("editor");
        }
    }
    return out;
}

/// Overlay opaque values on a fresh capture before storage or view.read.
pub fn preserve(a: A, original: V, live: V, warnings: V) !V {
    return transfer(a, original, live, warnings, .capture);
}

/// Validate a full text edit against the preserved fields, then submit the
/// known subset to the usual strict validator and transaction machinery.
pub fn editable(a: A, original: V, proposed: V, warnings: V) !V {
    return transfer(a, original, proposed, warnings, .submit);
}

/// An unloaded instance is absent from Record.states. Do not allow a second
/// type to claim its name through the incremental view.update entry point.
pub fn checkUpdate(_: A, original: V, updates: V, warnings: V) !void {
    const changes = j.get(updates, "states") orelse return;
    if (warnings != .array or warnings.array.items.len == 0) return;
    const current = (try parents(original)).len;
    for (warnings.array.items) |w| {
        if (try schema.flag(w, "preserved") and j.eq(try j.str(w, "field"), "states") and
            try j.number(try j.field(w, "layer")) == current and
            j.get(changes, try j.str(w, "key")) != null) return error.UnavailableViewField;
    }
}

fn statesFor(a: A, modules: anytype, states: V, check: Validation) !V {
    if (states != .object) return error.ExpectedObject;
    if (!check.restore) return states;
    var out = j.empty;
    for (states.object.keys(), states.object.values()) |instance, state| {
        if (!schema.formatName(instance)) return error.InvalidViewName;
        const qualified = try j.str(state, "type");
        if ((try j.field(state, "value")) != .object) return error.ExpectedObject;
        if (state.object.count() != 2) return error.UnknownField;
        if (check.change == .remove and providedBy(qualified, check.change.remove)) {
            try check.warn(a, "states", instance, qualified, error.MissingPackage);
            continue;
        }
        _ = views.stateSchema(modules, qualified) catch |err| {
            if (!unavailable(err)) return err;
            try check.warn(a, "states", instance, qualified, err);
            continue;
        };
        try out.object.put(a, instance, state);
    }
    return out;
}

fn checkFocus(g: *Graph, record: views.Record) !void {
    const keys = record.selection.array.items;
    if (keys.len == 0) return;
    if (record.id == 0 or record.selection_path.len == 0) return error.PathNotFound;
    const values = try j.field(try j.comp(g.a, g.snapshot, record.id), "values");
    const directory = g.pinned.?.rowIndexById(record.id);
    const resolved = try merge.resolve(g.a, values, record.selection_path, directory);
    if (!j.eq(resolved.stable, record.selection_path)) return error.UnstablePath;
    const rows = try j.list(resolved.value);
    const index = if (directory) |d| d.bind(rows) else null;
    for (keys) |key| {
        if (!schema.validKey(key.string)) return error.InvalidRowKey;
        if (index) |idx| {
            if (idx.find(key.string) == null) return error.PathNotFound;
        } else for (rows) |row| {
            if (j.eq(j.str(row, "$id") catch continue, key.string)) break;
        } else return error.PathNotFound;
    }
}

pub const Layer = struct { saved: views.Saved, editor: ?S };

fn prepareEditor(session: anytype, g: *Graph, slot: Slot, record: views.Record, name: S, private: V, saved: ?V, is_active: bool, local: *Gestures, check: Validation) !void {
    const a = g.a;
    const owner = manifest.viewTypeName(name) catch return error.InvalidEditor;
    if (private != .object) return error.ExpectedObject;
    if (saved) |sources| {
        if (sources != .object) return error.ExpectedObject;
        for (sources.object.values()) |id| if (try j.number(id) != 0) {
            _ = try j.id(id);
        };
    }
    switch (check.change) {
        .none => {},
        .disable => |pkg| if (j.eq(owner.provider, pkg)) return error.PluginDisabled,
        .remove => |pkg| {
            if (j.eq(owner.provider, pkg)) return error.MissingPackage;
            if (g.modules.enabled(owner.provider)) {
                var seen: std.StringHashMapUnmanaged(void) = .empty;
                if (try depends(a, g.modules, owner.provider, pkg, &seen)) return error.MissingDependency;
            }
        },
    }
    const entry = try g.editor(record.id, name);
    const spec = try j.field(entry, "schema");
    const refs = j.get(entry, "bindings") orelse j.empty;
    // Check the private fields before adding the shared values. Supplying
    // a second copy of a bound field would create two competing owners.
    for (refs.object.keys()) |field| if (private.object.contains(field)) return error.UnknownField;
    var supplied = private;
    if (try primary(entry, record)) |field| {
        supplied = try j.copy(a, private);
        if (j.get(private, field)) |scalar| {
            const key = try j.text(scalar);
            if (key.len != 0 and !schema.validKey(key)) return error.InvalidRowKey;
            // A multi-selection may have been narrowed while this editor
            // was unavailable. On restore the shared focus always wins.
            if (!check.restore) {
                // A patch narrowing a group still carries the previous
                // private scalar. Only accept this unmodified copy.
                const before = try recordOf(session, slot);
                if (before.id != record.id or before.selection.array.items.len < 2) return error.UnknownField;
                const prior = session.gestures.registered(slot.space, slot.observer, slot.view_id, record.id, name) orelse return error.UnknownField;
                if (!merge.equal(scalar, j.get(prior.settings, field) orelse .null)) return error.UnknownField;
            }
            if (!merge.equal(scalar, singleKey(record))) try selection_rules.clearDependentSelections(a, entry, field, &supplied);
        }
        try supplied.object.put(a, field, singleKey(record));
    }
    const values = try j.field(try j.comp(a, g.snapshot, record.id), "values");
    const sources = try selection_rules.sourceIds(a, spec, values);
    const old = saved orelse j.empty;
    for (old.object.keys()) |path| {
        if (!sources.object.contains(path)) return error.InvalidMemberSource;
    }
    const expanded = try bindings.expanded(a, g.modules, entry);
    const mounted = try bindings.read(a, refs, supplied, record.states);
    const normalized = try schema.fill(a, expanded, mounted, false);
    const checked = if (check.restore)
        try selection_rules.restored(g, expanded, normalized, values, old, sources)
    else blk: {
        if (!merge.equal(old, sources))
            try merge.requireViewBindings(a, spec, normalized, normalized, old, sources, g.detail);
        const proposed = try selection_rules.checked(g, expanded, normalized, values);
        if (session.gestures.registered(slot.space, slot.observer, slot.view_id, record.id, name)) |previous|
            try merge.requireViewBindings(a, spec, previous.settings, proposed, previous.sources, sources, g.detail);
        break :blk proposed;
    };
    if (!merge.equal(normalized, checked))
        try check.warn(a, "editors", name, name, error.StaleSelection);
    const own = try bindings.split(a, refs, true, checked, null);
    try local.stageEditor(slot, record.id, name, is_active, refs, own.private, sources);
}

pub fn prepareLayer(session: anytype, a: A, slot: Slot, layer: V, local: *Gestures, check: Validation) !Layer {
    const opened = session.spaces.get(slot.space) orelse return error.MissingSpace;
    if (layer != .object) return error.ExpectedObject;
    for (layer.object.keys()) |key| {
        if (!manifest.contains(&.{ "target", "position", "focus", "states", "editor", "editors", "sources" }, key))
            return error.UnknownField;
    }
    const id = try j.number(try j.field(layer, "target"));
    const states = try statesFor(a, &opened.modules, try j.field(layer, "states"), check);
    var input = try j.obj(a, .{ .id = j.int(id), .states = states });
    for ([_]S{ "position", "focus" }) |field| {
        if (j.get(layer, field)) |value| try input.object.put(a, field, value) else if (!check.restore) return error.MissingField;
    }
    const editors = try j.copy(a, try j.field(layer, "editors"));
    const sources = j.get(layer, "sources") orelse j.empty;
    if (sources != .object) return error.ExpectedObject;
    for (sources.object.keys()) |name| if (!editors.object.contains(name)) return error.InvalidMemberSource;
    var active: ?S = if (j.get(layer, "editor")) |value| try j.text(value) else null;
    var contexts = editors;
    if (active) |editor| if (!contexts.object.contains(editor)) try contexts.object.put(a, editor, j.empty);
    if (id == 0 and contexts.object.count() != 0) return error.MissingComposition;

    var detail: ?S = null;
    var modules = opened.modules;
    modules.a = a;
    var g = Graph{ .a = a, .snapshot = opened.store.current(), .pinned = opened.store.head, .modules = &modules, .detail = &detail };
    defer g.deinit();
    var changes = j.empty;
    var record = (views.Record{}).edited(a, g.snapshot, &modules, input, &changes) catch |err| {
        if (err != error.MissingComposition or !check.restore) return err;
        try check.warn(a, "target", "", try j.key(a, id), err);
        return .{ .saved = .{}, .editor = null };
    };
    checkFocus(&g, record) catch |err| {
        if (!check.restore or err != error.PathNotFound) return err;
        try check.warn(a, "focus", "", record.selection_path, err);
        record.selection = (views.Record{}).selection;
        record.tracks_rows = false;
    };
    for (contexts.object.keys(), contexts.object.values()) |name, settings| {
        const selected = if (active) |editor| j.eq(editor, name) else false;
        prepareEditor(session, &g, slot, record, name, settings, j.get(sources, name), selected, local, check) catch |err| {
            if (!check.restore or !unavailable(err)) return err;
            if (j.get(try j.field(layer, "editors"), name) != null)
                try check.warn(a, "editors", name, name, err)
            else
                try check.warn(a, "editor", "", name, err);
            if (selected) active = null;
        };
    }
    return .{ .saved = try (views.Saved{ .status = record }).clone(), .editor = active };
}

pub const Prepared = struct {
    slot: Slot,
    generation: u64,
    saved: views.Saved = .{},
    navigation: Navigation = .{},
    editors: Gestures = .{},
    result: V = j.empty,
    retargeting: bool = false,

    pub fn deinit(self: *Prepared) void {
        self.saved.deinit();
        self.navigation.deinit();
        self.editors.deinit();
    }
};

fn ready(session: anytype, slot: Slot) !void {
    const busy = session.gestures.busy(slot);
    if (j.eq(busy, "gesture")) return error.GestureInProgress;
    if (busy.len != 0) return error.ViewBusy;
}

pub fn prepare(session: anytype, a: A, args: V, doc: V, restore: bool) !Prepared {
    return prepareSlot(session, a, try attached(session, args), doc, restore, .none);
}

/// A deliberate target change supersedes this actor's unfinished visit.
/// Validate and reserve the destination first. replaceSlot invalidates the
/// old ticket on commit. Another actor's write remains protected.
pub fn prepareTarget(session: anytype, a: A, args: V, doc: V) !Prepared {
    const slot = try attached(session, args);
    try session.gestures.checkAccess(slot, "view.update", args);
    var pending = try validateSlot(session, a, slot, doc, true, .none);
    pending.retargeting = true;
    return pending;
}

/// An installed package is about to leave. Check exactly the input used
/// on cold open, masking the outgoing provider even before the registry swap.
pub fn retire(session: anytype, a: A, slot: Slot, doc: V, name: S) !Prepared {
    return prepareSlot(session, a, slot, doc, true, .{ .remove = name });
}

/// Disabling hides the package's editing entry points. Its declarations
/// and other editors depending on them remain available.
pub fn retireDisabled(session: anytype, a: A, slot: Slot, doc: V, name: S) !Prepared {
    return prepareSlot(session, a, slot, doc, true, .{ .disable = name });
}

fn prepareSlot(session: anytype, a: A, slot: Slot, doc: V, restore: bool, change: PackageChange) !Prepared {
    try ready(session, slot);
    return validateSlot(session, a, slot, doc, restore, change);
}

/// Inspect only the requested parked document. The temporary chain and
/// contexts are never published, even while the active editor is dragging.
pub fn parkedWarnings(session: anytype, a: A, slot: Slot, doc: V) !V {
    var inspection = try validateSlot(session, a, slot, doc, true, .none);
    defer inspection.deinit();
    return j.field(inspection.result, "warnings");
}

fn validateSlot(session: anytype, a: A, slot: Slot, doc: V, restore: bool, change: PackageChange) !Prepared {
    const record = try recordOf(session, slot);
    var next = Prepared{ .slot = slot, .generation = record.generation };
    errdefer next.deinit();
    var current = try j.copy(a, doc);
    const opened = session.spaces.get(slot.space) orelse return error.MissingSpace;
    if (j.get(doc, "environment")) |env| {
        _ = try @import("../documents.zig").validId(env);
        _ = current.object.orderedRemove("environment");
    } else if (!restore and opened.store.id != null) return error.MissingField;
    const trail = j.get(doc, "trail") orelse if (restore) V{ .array = std.json.Array.init(a) } else return error.MissingField;
    _ = current.object.orderedRemove("trail");
    const target = try j.number(try j.field(current, "target"));
    var warnings = std.json.Array.init(a);
    const check = Validation{ .warnings = &warnings, .restore = restore, .change = change };
    next.navigation = try session.navigation.prepareTrail(session, a, slot, trail, target, &next.editors, check, &current);
    const depth = next.navigation.topFor(slot).depth;
    const layer = try prepareLayer(session, a, slot, current, &next.editors, check.at(depth, depth < trail.array.items.len));
    next.saved = layer.saved;
    next.editors.retarget(slot, next.saved.status.id);
    next.result = try j.obj(a, .{ .warnings = V{ .array = warnings } });
    return next;
}

/// The caller holds one session gate from prepare through commit. Reserve
/// everyone's storage together so no later item can fail after publication.
pub fn commit(session: anytype, prepared: []Prepared) !void {
    return commitChecked(session, prepared, true);
}

/// The registry owns this transaction, including views without any
/// remaining attached client. User edits still require their attachment.
pub fn commitRetired(session: anytype, next: *Prepared) !void {
    return commitChecked(session, next[0..1], false);
}

fn commitChecked(session: anytype, prepared: []Prepared, require_attachment: bool) !void {
    var n_contexts: usize = 0;
    var n_heads: usize = 0;
    for (prepared, 0..) |*next, i| {
        for (prepared[0..i]) |prev| if (prev.slot.matches(next.slot)) return error.DuplicateView;
        const current = try recordOf(session, next.slot);
        if (next.generation != current.generation) return error.StaleView;
        if (require_attachment and !session.views.attached(next.slot)) return error.ViewNotAttached;
        if (next.retargeting) try session.gestures.checkAccess(next.slot, "view.update", j.empty) else try ready(session, next.slot);
        try session.navigation.checkSlot(&next.navigation);
        n_contexts += next.editors.contexts.items.len;
        n_heads += next.navigation.heads.items.len;
    }
    try session.gestures.contexts.ensureUnusedCapacity(heap, n_contexts);
    try session.navigation.heads.ensureUnusedCapacity(heap, n_heads);
    for (prepared) |*next| {
        session.views.navigate(next.slot, next.generation, &next.saved) catch unreachable;
        session.gestures.replaceSlot(next.slot, &next.editors);
        session.navigation.mergeSlot(&next.navigation);
    }
}

pub fn apply(session: anytype, a: A, args: V, doc: V, preview: bool, restore: bool) !V {
    var next = try prepare(session, a, args, doc, restore);
    defer next.deinit();
    if (!preview) try commit(session, (&next)[0..1]);
    return next.result;
}

test "VIEW round trips committed fields and validates all slots before publishing" {
    const t = std.testing;
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const Space = struct { store: @import("../environment/store.zig").Store, modules: @import("../registry/modules.zig").Modules };
    var space = Space{
        .store = try .blank(t.allocator),
        .modules = .{ .a = a, .runtime = undefined, .cache_dir = "" },
    };
    defer space.store.deinit();
    var session = struct {
        spaces: std.StringHashMapUnmanaged(*Space) = .empty,
        views: views.Registry = .{},
        gestures: Gestures = .{},
        navigation: Navigation = .{},
    }{};
    defer session.views.deinit();
    defer session.navigation.deinit();
    defer session.gestures.deinit();
    try session.spaces.put(a, "s", &space);

    // An in-memory declaration, no compiler, plugin entry or filesystem.
    var pkg: @import("../registry/modules_manifest.zig").Package = undefined;
    pkg.manifest = try std.json.parseFromSliceLeaky(V, a,
        \\{"editors":{"map":{"target":"test","focus":"row","schema":{"type":"object","fields":{
        \\ "row":{"type":"local","target":"/rows"},"level":{"type":"integer","min":0},
        \\ "other":{"type":"local","target":"/rows"}}},
        \\ "bindings":{"zoom":{"type":"test/window","instance":"main"}}},
        \\ "legend":{"target":"test","schema":{"type":"object","fields":{
        \\ "mark":{"type":"member","source":"/next","collection":"stops"}}}}},
        \\ "schema":{"type":"object","fields":{"rows":{"type":"array","identity":true},
        \\ "next":{"type":"ref","format":"demo","locate":"identity"}}},
        \\ "projection":"demo","formats":{"demo":{"collections":{"stops":{}}}},
        \\ "publish":{"stops":{"path":"/rows"}},
        \\ "viewTypes":{"window":{"type":"object","fields":{"span":{"type":"number","min":1,"default":5}}}}}
    , .{});
    pkg.name = "test";
    pkg.editors = (try j.field(pkg.manifest, "editors")).object;
    pkg.formats = (try j.field(pkg.manifest, "formats")).object;
    var entry: @TypeOf(space.modules.packages.values()[0].*) = .{ .pkg = &pkg, .origin = undefined, .ready = true };
    try space.modules.packages.put(a, "test", &entry);
    try space.modules.owners.put(a, "demo", &entry);
    var work = try j.copy(a, space.store.current());
    try work.object.put(a, "next", j.int(3));
    try work.object.put(a, "comps", try std.json.parseFromSliceLeaky(V, a,
        \\{"1":{"id":1,"plugin":"test","title":"Map","values":{"next":2,"rows":[{"$id":"a"},{"$id":"b"}]}},
        \\ "2":{"id":2,"plugin":"test","title":"Map","values":{"next":0,"rows":[{"$id":"a"}]}}}
    , .{}));
    try space.store.commit(work);
    const key = try j.obj(a, .{ .space = j.string("s"), .observer = j.string("who"), .viewId = j.string("one") });
    var other = try j.copy(a, key);
    try other.object.put(a, "viewId", j.string("two"));
    _ = try session.views.call(&session, a, "view.create", key);
    _ = try session.views.call(&session, a, "view.create", other);
    var peer = try j.copy(a, key);
    try peer.object.put(a, "_client", j.string("second"));
    try t.expectError(error.ViewNotAttached, capture(&session, a, peer));
    _ = try session.views.call(&session, a, "view.attach", peer);
    const empty = try capture(&session, a, peer);
    const doc = try std.json.parseFromSliceLeaky(V, a,
        \\{"target":1,"position":{"station":"west"},"focus":{"path":"/rows","keys":["a"]},
        \\ "states":{"main":{"type":"test/window","value":{"span":7.25}}},
        \\ "editor":"test/map","editors":{"test/map":{"level":2,"other":"b"}},"trail":[]}
    , .{});
    _ = try apply(&session, a, key, doc, true, false);
    try t.expect(merge.equal(empty, try capture(&session, a, key)));
    var batch = [2]Prepared{ try prepare(&session, a, key, doc, false), undefined };
    defer batch[0].deinit();
    batch[1] = try prepare(&session, a, other, doc, false);
    defer batch[1].deinit();
    _ = try apply(&session, a, other, empty, false, false);
    try t.expectError(error.StaleView, commit(&session, &batch));
    try t.expect(merge.equal(empty, try capture(&session, a, key)));
    batch[1].deinit();
    batch[1] = try prepare(&session, a, other, doc, false);
    try commit(&session, &batch);
    try t.expect(merge.equal(doc, try capture(&session, a, peer)));
    try t.expect(merge.equal(doc, try capture(&session, a, other)));
    const full = (try session.gestures.boundSettings(a, &session, "s", "who", "one", 1, "test/map")).?;
    try t.expectEqualStrings("a", try j.str(full, "row"));
    try t.expectEqual(7.25, (try j.field(try j.field(full, "zoom"), "span")).float);
    const general = try template(&session, a, key);
    try t.expect(j.get(general, "target") == null and j.get(general, "focus") == null);
    try t.expectEqualStrings("", try j.str(try j.field(try j.field(general, "editors"), "test/map"), "other"));
    var invalid = try j.clone(a, doc);
    var settings = try j.field(try j.field(invalid, "editors"), "test/map");
    settings.object.getPtr("level").?.* = j.int(-2);
    try t.expectError(error.BelowMinimum, apply(&session, a, key, invalid, false, false));
    try t.expect(merge.equal(doc, try capture(&session, a, key)));
    try invalid.object.put(a, "editors", try std.json.parseFromSliceLeaky(V, a,
        \\{"test/map":{"row":"b","level":2,"other":"b"}}
    , .{}));
    try invalid.object.put(a, "focus", try std.json.parseFromSliceLeaky(V, a,
        \\{"path":"/rows","keys":["a","b"]}
    , .{}));
    _ = try apply(&session, a, key, invalid, false, false);
    var single = try capture(&session, a, key);
    try single.object.put(a, "focus", try j.field(doc, "focus"));
    _ = try apply(&session, a, key, single, false, false);
    try t.expect(merge.equal(doc, try capture(&session, a, key)));
    try invalid.object.put(a, "focus", try std.json.parseFromSliceLeaky(V, a,
        \\{"path":"/rows","keys":["b","gone"]}
    , .{}));
    try t.expectError(error.PathNotFound, apply(&session, a, key, invalid, false, false));
    const report = try apply(&session, a, key, invalid, false, true);
    try t.expectEqual(1, (try j.field(report, "warnings")).array.items.len);
    try t.expectEqual(0, session.views.get("s", "who", "one").?.selection.array.items.len);
    const cleared = (try session.gestures.boundSettings(a, &session, "s", "who", "one", 1, "test/map")).?;
    try t.expectEqualStrings("", try j.str(cleared, "row"));
    try t.expectEqualStrings("b", try j.str(cleared, "other"));
    try t.expect(merge.equal(doc, try capture(&session, a, other)));

    var legend = try j.copy(a, doc);
    try legend.object.put(a, "editor", j.string("test/legend"));
    try legend.object.put(a, "editors", try std.json.parseFromSliceLeaky(V, a,
        \\{"test/legend":{"mark":"a"}}
    , .{}));
    try legend.object.put(a, "sources", try std.json.parseFromSliceLeaky(V, a,
        \\{"test/legend":{"/next":2}}
    , .{}));
    _ = try apply(&session, a, key, legend, false, false);
    try t.expect(merge.equal(legend, try capture(&session, a, peer)));
    const clean = try template(&session, a, peer);
    try t.expect(j.get(clean, "sources") == null);
    try t.expectEqualStrings("", try j.str(try j.field(try j.field(clean, "editors"), "test/legend"), "mark"));
    try legend.object.put(a, "sources", try std.json.parseFromSliceLeaky(V, a,
        \\{"test/legend":{"/next":1}}
    , .{}));
    try t.expectError(error.RebindRequired, apply(&session, a, key, legend, false, false));
    const degraded = try apply(&session, a, key, legend, false, true);
    try t.expectEqual(1, (try j.field(degraded, "warnings")).array.items.len);
    try t.expect(protected(try j.field(degraded, "warnings")));
    const repaired = try capture(&session, a, key);
    try t.expectEqualStrings("", try j.str(try j.field(try j.field(repaired, "editors"), "test/legend"), "mark"));

    // Entry and parked position differ. Preview must leave the previous
    // editor in place, and ordinary back restores the parent's own values.
    var routed = try j.copy(a, empty);
    try routed.object.put(a, "target", j.int(2));
    var parent = try j.copy(a, doc);
    _ = parent.object.orderedRemove("trail");
    try parent.object.put(a, "source", j.int(2));
    try parent.object.put(a, "path", j.string("/next"));
    try parent.object.put(a, "mapped", .{ .bool = true });
    try parent.object.put(a, "returnEntry", j.string("west"));
    const point = try j.obj(a, .{ .position = j.empty });
    try parent.object.put(a, "request", point);
    try parent.object.put(a, "hit", point);
    var trail = std.json.Array.init(a);
    try trail.append(parent);
    try routed.object.put(a, "trail", .{ .array = trail });
    const slot = try Slot.parseShared(key);
    var delayed = try session.gestures.forkDraw(a, slot, 1, "test/legend");
    defer delayed.deinit();
    defer session.gestures.retire(&delayed);
    var detail: ?S = null;
    _ = try apply(&session, a, key, routed, true, false);
    try t.expect(merge.equal(repaired, try capture(&session, a, peer)));
    try session.gestures.checkSlot(&delayed, a, space.store.current(), &detail);
    _ = try apply(&session, a, key, routed, false, false);
    try t.expectError(error.StaleInput, session.gestures.checkSlot(&delayed, a, space.store.current(), &detail));
    try t.expect(merge.equal(routed, try capture(&session, a, peer)));
    // A provider goes away while its settings are parked in the parent.
    // A registry change is independent of the initiating connection.
    try t.expect(hasPackage(routed, "test"));
    try t.expect(!try needsPackage(&session, a, slot, routed, "test.other"));
    var registry_slot = slot;
    registry_slot.actor = "not-attached";
    var disabled = try retireDisabled(&session, a, registry_slot, routed, "test");
    defer disabled.deinit();
    const hidden = (try j.field(disabled.result, "warnings")).array.items;
    try t.expectEqual(1, hidden.len); // The type in that same package stays readable.
    try t.expectEqualStrings("PluginDisabled", try j.str(hidden[0], "code"));
    var retirement = try retire(&session, a, registry_slot, routed, "test");
    defer retirement.deinit();
    const warnings = try j.field(retirement.result, "warnings");
    try t.expect(!protected(warnings));
    try t.expectEqual(2, warnings.array.items.len);
    try t.expectEqualStrings("/trail/0/states/main", try j.str(warnings.array.items[0], "path"));
    try t.expectEqualStrings("/trail/0/editors/test~1map", try j.str(warnings.array.items[1], "path"));
    try commitRetired(&session, &retirement);
    const live = try capture(&session, a, peer);
    const full_again = try preserve(a, routed, live, warnings);
    try t.expect(merge.equal(routed, full_again));
    try t.expect(merge.equal(live, try editable(a, full_again, routed, warnings)));
    const tampered = try merge.patch(a, routed, try std.json.parseFromSliceLeaky(V, a,
        \\[{"op":"remove","path":"/trail/0/editors/test~1map"}]
    , .{}));
    try t.expectError(error.UnavailableViewField, editable(a, full_again, tampered, warnings));
    // A parent warning cannot prevent a child using the same instance name.
    try checkUpdate(a, full_again, doc, warnings);
    try t.expectError(error.UnavailableViewField, checkUpdate(a, doc, doc, warnings));
    _ = try apply(&session, a, key, full_again, false, true);
    try session.navigation.markReturn(slot, "east");
    const renamed_route = try capture(&session, a, peer);
    try t.expectEqualStrings("east", try j.str((try j.field(renamed_route, "trail")).array.items[0], "returnEntry"));
    var named = try j.copy(a, key);
    try named.object.put(a, "_shared", .{ .bool = true });
    _ = try session.navigation.call(&session, a, "nav.back", named, &detail);
    try t.expect(merge.equal(doc, try capture(&session, a, peer)));
    try t.expectEqual(1, (try j.field(space.store.current(), "revision")).integer);
}

test "VIEW missing editor and source stay together on the original occurrence" {
    const t = std.testing;
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const saved = try std.json.parseFromSliceLeaky(V, a,
        \\{"target":2,"editor":"lost/map","editors":{"lost/map":{"pick":"station"}},
        \\ "sources":{"lost/map":{"/route":3}},"states":{"scale":{"type":"lost/range","value":{"x":3}}},
        \\ "trail":[{"target":1,"path":"/routes/@left/map","source":2}]}
    , .{});
    const mounted = try std.json.parseFromSliceLeaky(V, a,
        \\{"target":2,"editor":"new/map","editors":{"new/map":{"units":"cm"}},
        \\ "states":{"extra":{"type":"new/range","value":{"x":9}}},
        \\ "trail":[{"target":1,"path":"/routes/@left/map","source":2}]}
    , .{});
    var messages = std.json.Array.init(a);
    const check = Validation{ .warnings = &messages, .restore = true, .layer = 1 };
    try check.warn(a, "editors", "lost/map", "lost/map", error.MissingPackage);
    try check.warn(a, "states", "scale", "lost/range", error.UnknownViewType);
    const warnings = V{ .array = messages };
    const full = try preserve(a, saved, mounted, warnings);
    try t.expectEqualStrings("new/map", try j.str(full, "editor"));
    try t.expect(merge.equal(try j.field(saved, "sources"), try j.field(full, "sources")));
    try t.expectEqual(2, (try j.field(full, "editors")).object.count());
    try t.expectEqual(2, (try j.field(full, "states")).object.count());
    try t.expect(merge.equal(mounted, try editable(a, full, full, warnings)));
    const wrong_source = try merge.patch(a, full, try std.json.parseFromSliceLeaky(V, a,
        \\[{"op":"replace","path":"/sources/lost~1map/~1route","value":4}]
    , .{}));
    try t.expectError(error.UnavailableViewField, editable(a, full, wrong_source, warnings));
    const other = try merge.patch(a, mounted, try std.json.parseFromSliceLeaky(V, a,
        \\[{"op":"replace","path":"/trail/0/path","value":"/routes/@right/map"}]
    , .{}));
    try t.expect(merge.equal(other, try preserve(a, saved, other, warnings)));
}

test "VIEW template retains private row IDs when clearing selections" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const spec = try std.json.parseFromSliceLeaky(V, a,
        \\{"type":"array","identity":true,"items":{"type":"object","fields":{
        \\ "pick":{"type":"local","target":"/rows"},"label":{"type":"string"}}}}
    , .{});
    var value = try std.json.parseFromSliceLeaky(V, a,
        \\[{"$id":"same","pick":"same","label":"same"}]
    , .{});
    try clearSelections(spec, &value);
    const row = value.array.items[0];
    try std.testing.expectEqualStrings("same", try j.str(row, "$id"));
    try std.testing.expectEqualStrings("same", try j.str(row, "label"));
    try std.testing.expectEqualStrings("", try j.str(row, "pick"));
}
