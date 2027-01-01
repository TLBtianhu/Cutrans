//! Runtime views outlive transport connections. The same (space, observer,
//! viewId) may have one desktop and several attached clients. Only the
//! connection that began a pointer operation can advance or release it.
const std = @import("std");
const j = @import("../values.zig");
const Slot = @import("slot.zig").Slot;
const Gestures = @import("../editing/gestures.zig").Gestures;
const equal = @import("../editing/merge.zig").equal;
const Snapshot = @import("../environment/store.zig").Snapshot;
const Directory = @import("../editing/row_index.zig").Directory;
const Modules = @import("../registry/modules.zig").Modules;
const schema = @import("../validator/schema.zig");
const manifest = @import("../validator/manifest.zig");
const protocol = @import("../protocol.zig");
const A = j.A;
const S = j.S;
const V = j.V;
const heap = std.heap.c_allocator;
const Arena = std.heap.ArenaAllocator;

const Key = struct {
    space: S,
    observer: S,
    view_id: S,

    fn parse(args: V) !Key {
        return .{
            .space = try name(try j.field(args, "space")),
            .observer = try name(try j.field(args, "observer")),
            .view_id = try name(try j.field(args, "viewId")),
        };
    }
    fn slot(k: Key) Slot {
        return .{ .space = k.space, .observer = k.observer, .view_id = k.view_id, .shared = true };
    }
    fn copy(k: Key, a: A) !Key {
        return .{
            .space = try a.dupe(u8, k.space),
            .observer = try a.dupe(u8, k.observer),
            .view_id = try a.dupe(u8, k.view_id),
        };
    }
    const Context = struct {
        pub fn hash(_: Context, k: Key) u64 {
            return std.hash.Wyhash.hash(std.hash.Wyhash.hash(std.hash.Wyhash.hash(0, k.space), k.observer), k.view_id);
        }
        pub fn eql(_: Context, l: Key, r: Key) bool {
            return j.eq(l.space, r.space) and j.eq(l.observer, r.observer) and j.eq(l.view_id, r.view_id);
        }
    };
};

fn name(v: V) !S {
    const s = try j.text(v);
    if (s.len == 0 or std.mem.indexOfScalar(u8, s, 0) != null) return error.InvalidViewName;
    return s;
}

pub fn stateSchema(modules: *const Modules, qualified: S) !V {
    const owner = try manifest.viewTypeName(qualified);
    const pkg = modules.manifest(owner.provider) orelse return error.MissingPackage;
    const types = j.get(pkg, "viewTypes") orelse return error.UnknownViewType;
    return j.get(types, owner.key) orelse error.UnknownViewType;
}

pub fn stateValue(a: A, modules: *const Modules, qualified: S, value: V) !V {
    return schema.fill(a, try stateSchema(modules, qualified), value, false);
}

/// External writes normalize once. Bindings already normalized by the
/// editor use the same instance and type checks at the transaction boundary.
fn mergeStates(a: A, modules: ?*const Modules, previous: V, changes: V, changed: *V) !V {
    if (changes != .object) return error.ExpectedObject;
    var next = previous;
    for (changes.object.keys(), changes.object.values()) |instance, item| {
        if (!schema.formatName(instance)) return error.InvalidViewName;
        const qualified = try j.str(item, "type");
        const value = try j.field(item, "value");
        if (item.object.count() != 2) return error.UnknownField;
        if (value != .object) return error.ExpectedObject;
        const before = j.get(previous, instance);
        if (before) |old| if (!j.eq(qualified, try j.str(old, "type"))) return error.ViewTypeMismatch;
        const checked = if (modules) |set| try stateValue(a, set, qualified, value) else value;
        if (before) |old| if (equal(try j.field(old, "value"), checked)) continue;
        const entry = try j.obj(a, .{ .type = j.string(qualified), .value = checked });
        if (changed.object.count() == 0) next = try j.copy(a, previous);
        try next.object.put(a, instance, entry);
        try changed.object.put(a, instance, entry);
    }
    return next;
}

const empty_selection: V = .{ .array = std.json.Array.init(heap) };

/// Navigation owns the parked data while the registry owns the visible
/// data. A move exchanges these arenas under the session gate.
pub const Saved = struct {
    data: Arena = .init(heap),
    position_data: Arena = .init(heap),
    status: Record = .{},

    pub fn deinit(self: *Saved) void {
        self.data.deinit();
        self.position_data.deinit();
        self.* = .{};
    }

    pub fn clone(self: *const Saved) !Saved {
        var saved = Saved{ .status = self.status };
        errdefer saved.deinit();
        const a = saved.data.allocator();
        saved.status.selection_path = try a.dupe(u8, self.status.selection_path);
        saved.status.selection = try j.clone(a, self.status.selection);
        saved.status.states = try j.clone(a, self.status.states);
        try saved.setPosition(self.status.position);
        return saved;
    }

    /// A position can change many times while all mounted state stays fixed.
    pub fn setPosition(self: *Saved, position: V) !void {
        if (position != .object) return error.ExpectedObject;
        var owned = Arena.init(heap);
        defer owned.deinit();
        self.status.position = try j.clone(owned.allocator(), position);
        std.mem.swap(Arena, &self.position_data, &owned);
    }

    pub fn source(result: V) !Saved {
        var saved = Saved{};
        errdefer saved.deinit();
        if (j.get(result, "selectionPath")) |member| {
            const path = try j.text(member);
            const slash = std.mem.findScalarLast(u8, path, '/') orelse return error.InvalidPath;
            if (slash == 0 or slash + 2 >= path.len or path[slash + 1] != '@') return error.InvalidPath;
            const a = saved.data.allocator();
            saved.status.selection_path = try a.dupe(u8, path[0..slash]);
            var keys = try std.json.Array.initCapacity(a, 1);
            keys.appendAssumeCapacity(j.string(try a.dupe(u8, path[slash + 2 ..])));
            saved.status.selection = .{ .array = keys };
            saved.status.tracks_rows = true;
        }
        return saved;
    }
};

pub const Record = struct {
    id: i64 = 0,
    position: V = j.empty,
    selection_path: S = "",
    selection: V = empty_selection,
    // Private lists supplied by a frontend can have arbitrary names. Only
    // follow deletions for a list we actually resolved to keyed logic rows.
    tracks_rows: bool = false,
    states: V = j.empty,
    generation: u64 = 0,

    pub fn edited(self: Record, a: A, snapshot: V, modules: *const Modules, args: V, changed: *V) !Record {
        const fields: []const S = if (self.generation == 0) &protocol.view_create_fields else &protocol.view_update_fields;
        for (args.object.keys()) |k| {
            if (!j.eq(k, "_client") and !manifest.contains(fields, k))
                return error.UnknownField;
        }
        if (j.get(args, "generation")) |expected| {
            if (try j.id(expected) != self.generation) return error.StaleView;
        }
        var out = self;
        if (j.get(args, "id")) |value| {
            const id = try j.number(value);
            if (id != 0) _ = try j.comp(a, snapshot, try j.id(value));
            if (id != self.id) out = .{ .id = id };
        }
        if (j.get(args, "position")) |position| {
            if (position != .object) return error.ExpectedObject;
            out.position = position;
        }
        if (j.get(args, "states")) |changes|
            out.states = try mergeStates(a, modules, out.states, changes, changed);
        if (j.get(args, "focus")) |focus| {
            const path = try j.str(focus, "path");
            const v = try j.field(focus, "keys");
            if (focus.object.count() != 2) return error.UnknownField;
            if (path.len > 0 and path[0] != '/') return error.InvalidPointer;
            out.selection_path = path;
            var seen: std.StringHashMapUnmanaged(void) = .empty;
            defer seen.deinit(a);
            for (try j.list(v)) |item| {
                const key = try name(item);
                if ((try seen.getOrPut(a, key)).found_existing) return error.DuplicateKey;
            }
            out.selection = v;
            out.tracks_rows = false;
            if (out.id != 0 and out.selection_path.len != 0 and out.selection.array.items.len != 0) {
                const values = j.get(try j.comp(a, snapshot, out.id), "values") orelse return out;
                const list = @import("../editing/merge.zig").at(a, values, out.selection_path) catch |err| switch (err) {
                    error.OutOfMemory => return err,
                    else => return out,
                };
                out.tracks_rows = list == .array and list.array.items.len != 0 and j.get(list.array.items[0], "$id") != null;
            }
        }
        return out;
    }
    fn dataMatches(self: Record, other: Record) bool {
        return self.tracks_rows == other.tracks_rows and j.eq(self.selection_path, other.selection_path) and
            equal(self.selection, other.selection) and equal(self.states, other.states);
    }
};

const Entry = struct {
    names: Arena = .init(heap),
    data: Arena = .init(heap),
    position_data: Arena = .init(heap),
    key: Key,
    status: Record = .{},
    // These belong to the live slot, never to a parked layer or a VIEW file.
    // A cursor move changes the public generation but leaves bindings alone.
    opened: u64 = 0,
    data_generation: u64 = 0,
    clients: std.StringHashMapUnmanaged(void) = .empty,

    fn create(key: Key) !*Entry {
        const e = try heap.create(Entry);
        e.* = .{ .key = undefined };
        errdefer e.destroy();
        e.key = try key.copy(e.names.allocator());
        return e;
    }
    fn destroy(e: *Entry) void {
        var it = e.clients.keyIterator();
        while (it.next()) |client| heap.free(client.*);
        e.clients.deinit(heap);
        e.names.deinit();
        e.data.deinit();
        e.position_data.deinit();
        heap.destroy(e);
    }
    fn attach(e: *Entry, client: S) !void {
        if (e.clients.contains(client)) return;
        const owned = try heap.dupe(u8, client);
        errdefer heap.free(owned);
        try e.clients.putNoClobber(heap, owned, {});
    }
    fn detach(e: *Entry, client: S) bool {
        const removed = e.clients.fetchRemove(client) orelse return false;
        heap.free(removed.key);
        return true;
    }

    fn prepare(e: *Entry, views: *Registry, value: Record) !?Change {
        const replace_data = !e.status.dataMatches(value);
        if (!replace_data and e.status.generation != 0 and equal(e.status.position, value.position) and e.status.id == value.id) return null;
        var next = Saved{ .status = value };
        if (replace_data) {
            next = try next.clone();
        } else {
            // Only copy the new position. Keep the (possibly large)
            // selection and state instances in their current arena.
            try next.setPosition(value.position);
        }
        return .{ .registry = views, .entry = e, .saved = next, .replace_data = replace_data };
    }

    fn apply(e: *Entry, views: *Registry, value: Record) !void {
        var change = try e.prepare(views, value) orelse return;
        defer change.deinit();
        change.commit();
    }

    fn describe(e: *const Entry, a: A, client: S, gestures: *const Gestures) !V {
        const busy = gestures.busy(e.key.slot());
        return j.obj(a, .{
            .space = j.string(try a.dupe(u8, e.key.space)),
            .observer = j.string(try a.dupe(u8, e.key.observer)),
            .viewId = j.string(try a.dupe(u8, e.key.view_id)),
            .id = j.int(e.status.id),
            .position = try j.clone(a, e.status.position),
            .focus = try j.obj(a, .{
                .path = j.string(try a.dupe(u8, e.status.selection_path)),
                .keys = try j.clone(a, e.status.selection),
            }),
            .states = try j.clone(a, e.status.states),
            .generation = j.int(@intCast(e.status.generation)),
            .attached = V{ .bool = e.clients.contains(client) },
            .connections = j.int(e.clients.count()),
            .ready = V{ .bool = busy.len == 0 },
            .busy = j.string(busy),
        });
    }
};

/// Allocate before a gesture or view edit can commit. A rejected edit
/// discards the selection at the same boundary, without advancing its serial.
pub const Change = struct {
    registry: *Registry,
    entry: *Entry,
    saved: Saved,
    replace_data: bool,

    pub fn deinit(c: *Change) void {
        c.saved.deinit();
    }
    pub fn commit(c: *Change) void {
        const e = c.entry;
        if (c.replace_data) {
            std.mem.swap(Arena, &e.data, &c.saved.data);
            e.status = c.saved.status;
        }
        std.mem.swap(Arena, &e.position_data, &c.saved.position_data);
        e.status.position = c.saved.status.position;
        e.status.id = c.saved.status.id;
        e.status.generation = c.registry.next();
        if (e.opened == 0) e.opened = e.status.generation;
        if (c.replace_data) e.data_generation = e.status.generation;
    }
};

pub const Focus = struct { slot: Slot, id: i64, target: S, key: S };

pub const Registry = struct {
    entries: std.HashMapUnmanaged(Key, *Entry, Key.Context, 80) = .empty,
    serial: u64 = 0,

    fn next(self: *Registry) u64 {
        self.serial += 1;
        return self.serial;
    }

    /// Valid only while holding the session gate, until the next mutation.
    pub fn mounted(self: *const Registry, space: S, observer: S, view_id: S) ?*const Entry {
        return self.entries.get(.{ .space = space, .observer = observer, .view_id = view_id });
    }
    pub fn get(self: *const Registry, space: S, observer: S, view_id: S) ?*const Record {
        return &(self.mounted(space, observer, view_id) orelse return null).status;
    }
    pub fn switched(self: *Registry, slot: Slot) void {
        const e = self.entries.get(.{ .space = slot.space, .observer = slot.observer, .view_id = slot.view_id }) orelse return;
        e.status.generation = self.next();
    }
    pub fn generation(self: *const Registry, space: S, observer: S, view_id: S) ?u64 {
        return (self.get(space, observer, view_id) orelse return null).generation;
    }
    pub fn prepareFocus(self: *Registry, a: A, change: ?Focus) !?Change {
        const f = change orelse return null;
        return self.prepareBindings(a, f.slot, f.id, j.empty, f, null);
    }
    pub fn prepareBindings(self: *Registry, a: A, slot: Slot, id: i64, states: V, focus: ?Focus, position: ?V) !?Change {
        if (!slot.shared) return null;
        const e = self.entries.get(.{ .space = slot.space, .observer = slot.observer, .view_id = slot.view_id }) orelse return null;
        if (e.status.id != id) return null;
        var out = e.status;
        if (position) |p| {
            if (p != .object) return error.ExpectedObject;
            out.position = p;
        }
        var changed = j.empty;
        out.states = try mergeStates(a, null, out.states, states, &changed);
        if (focus) |f| {
            if (f.id != id or !f.slot.matches(slot)) return error.InvalidViewScope;
            if (f.key.len != 0 or j.eq(e.status.selection_path, f.target)) {
                out.selection_path = f.target;
                out.tracks_rows = true;
                var keys = std.json.Array.init(a);
                if (f.key.len != 0) try keys.append(j.string(f.key));
                out.selection = .{ .array = keys };
            }
        }
        return e.prepare(self, out);
    }

    /// All fallible work precedes publication. The previous shared fields
    /// follow this particular occurrence back to its navigation step.
    pub fn navigate(self: *Registry, slot: Slot, expected: ?u64, next_view: *Saved) !void {
        const e = self.entries.get(.{ .space = slot.space, .observer = slot.observer, .view_id = slot.view_id }) orelse return error.MissingView;
        if (expected) |generation_at_start| if (generation_at_start != e.status.generation) return error.StaleView;
        std.mem.swap(Arena, &e.data, &next_view.data);
        std.mem.swap(Arena, &e.position_data, &next_view.position_data);
        std.mem.swap(Record, &e.status, &next_view.status);
        e.status.generation = self.next();
        e.data_generation = e.status.generation;
    }

    pub fn attached(self: *const Registry, slot: Slot) bool {
        const key = Key{ .space = slot.space, .observer = slot.observer, .view_id = slot.view_id };
        const e = self.entries.get(key) orelse return false;
        return e.clients.contains(slot.actor);
    }

    pub fn deinit(self: *Registry) void {
        var it = self.entries.valueIterator();
        while (it.next()) |entry| entry.*.destroy();
        self.entries.deinit(heap);
        self.* = .{};
    }
    pub fn close(self: *Registry, space: S) void {
        var it = self.entries.valueIterator();
        while (it.next()) |p| {
            const e = p.*;
            if (!j.eq(e.key.space, space)) continue;
            _ = self.entries.remove(e.key);
            e.destroy();
        }
    }
    pub fn disconnect(self: *Registry, gestures: anytype, client: S) void {
        var it = self.entries.valueIterator();
        while (it.next()) |p| {
            const e = p.*;
            if (e.detach(client)) gestures.cancelClient(e.key.slot(), client);
        }
    }
    // Run on a new content snapshot or restored navigation step, never on
    // clock ticks. As in the inspector, a missing key invalidates the whole
    // batch. A subsequent edit must never silently affect a smaller set.
    fn staleSelection(e: *Entry, a: A, values: V, directory: ?*const Directory) bool {
        const path = e.status.selection_path;
        const keys = e.status.selection.array.items;
        if (!e.status.tracks_rows or keys.len == 0) return false;
        const rows = @import("../editing/merge.zig").atIndexed(a, values, path, directory) catch |err| return err != error.OutOfMemory;
        if (rows != .array) return true;
        const list = rows.array.items;
        const index = if (directory) |d| d.bind(list) else null;
        for (keys) |k| {
            const exists = if (index) |idx| idx.find(k.string) != null else for (list) |row| {
                if (j.eq(j.str(row, "$id") catch continue, k.string)) break true;
            } else false;
            if (!exists) return true;
        }
        return false;
    }
    pub fn prune(self: *Registry, a: A, space: S, snapshot: V, pinned: ?*const Snapshot, session: anytype) void {
        const comps = j.get(snapshot, "comps") orelse return;
        session.gestures.refreshMembers(session, a, space, snapshot);
        var it = self.entries.valueIterator();
        while (it.next()) |p| {
            const e = p.*;
            if (!j.eq(e.key.space, space) or e.status.id == 0) continue;
            var buf: [32]u8 = undefined;
            const key = std.fmt.bufPrint(&buf, "{d}", .{e.status.id}) catch unreachable;
            if (j.get(comps, key)) |comp| {
                if (staleSelection(e, a, j.get(comp, "values") orelse continue, if (pinned) |pin| pin.rowIndex(key) else null)) {
                    e.status.selection = empty_selection;
                    e.status.generation = self.next();
                    // A delete followed immediately by undo must have the
                    // same outcome with or without an intervening repaint.
                    session.gestures.removedSelection(session, a, e.key.slot(), e.status) catch |err| {
                        // Content is already committed. Invalidate the old
                        // hit targets and let the next view restore settings.
                        session.gestures.cancelSlot(e.key.slot());
                        std.log.warn("failed to refresh view selection ({s})", .{@errorName(err)});
                    };
                }
            } else {
                session.navigation.dropSlot(e.key.slot());
                _ = e.data.reset(.free_all);
                _ = e.position_data.reset(.free_all);
                e.status = .{ .generation = self.next() };
            }
        }
    }

    /// Only session-owned lookups can select shared settings. A transport
    /// cannot manufacture a binding with a tool argument or a borrowed name.
    pub fn route(self: *const Registry, session: anytype, a: A, op: S, input: V) !V {
        if (session.gestures.ticket != null) return input; // already bound by the owning session
        if (j.get(input, "_shared") != null) return error.InvalidViewScope;
        const pointer = j.eq(op, "pointer");
        if (!pointer and !j.eq(op, "view") and !j.eq(op, "state") and !j.eq(op, "candidates") and
            !j.eq(op, "observe") and !std.mem.startsWith(u8, op, "nav.")) return input;
        if (self.entries.count() == 0) return input;
        if (j.eq(op, "observe")) {
            // A plain projection has no view state. Its computation runs
            // without a gesture ticket and can never inherit a draft.
            const editor = j.str(input, "editor") catch "";
            const preview = j.get(input, "preview") orelse V{ .bool = false };
            if (editor.len == 0 and !(preview == .bool and preview.bool)) return input;
        }
        const slot = try Slot.parse(input);
        if (!self.attached(slot)) return input; // unregistered private state remains isolated
        var args = try j.copy(a, input);
        try args.object.put(a, "_shared", V{ .bool = true });
        try session.gestures.checkAccess(try Slot.parse(args), op, args);
        return args;
    }

    fn update(self: *Registry, session: anytype, a: A, args: V, e: *Entry, snapshot: V) !u64 {
        if (@hasField(@TypeOf(session.*), "saved_views")) {
            if (try session.saved_views.switchTarget(session, a, args)) |generation_id| return generation_id;
        }
        var changed = j.empty;
        const open = session.spaces.get(e.key.space) orelse return error.MissingSpace;
        const updated = try e.status.edited(a, snapshot, &open.modules, args, &changed);
        const target_changed = e.status.id != updated.id;
        if (target_changed) try session.gestures.checkAccess(try Slot.parseShared(args), "view.update", args);
        var change = try e.prepare(self, updated) orelse return e.status.generation;
        defer change.deinit();
        if (target_changed or !j.eq(e.status.selection_path, updated.selection_path) or !equal(e.status.selection, updated.selection)) {
            var focus = updated;
            // Clearing the whole focus also releases the previous editor's
            // primary key. Keep the outgoing path solely for that notification.
            if (!target_changed and focus.selection_path.len == 0 and focus.selection.array.items.len == 0)
                focus.selection_path = e.status.selection_path;
            if (focus.selection_path.len != 0)
                try session.gestures.followSelection(session, a, try Slot.parseShared(args), focus);
        }
        change.commit();
        if (target_changed) {
            session.gestures.retarget(e.key.slot(), updated.id);
            session.navigation.dropSlot(e.key.slot());
        } else if (changed.object.count() != 0) {
            session.gestures.statesChanged(e.key.slot(), changed);
        }
        return e.status.generation;
    }

    /// Window-local hot path. It submits exactly the same operation but
    /// already has the shared state, so only returns the new serial.
    pub fn commit(self: *Registry, session: anytype, a: A, args: V) !u64 {
        const key = try Key.parse(args);
        const e = self.entries.get(key) orelse return error.MissingView;
        if (!e.clients.contains("") or j.get(args, "_client") != null) return error.ViewNotAttached;
        const space = session.spaces.get(key.space) orelse return error.MissingSpace;
        const before = e.status.generation;
        const after = try self.update(session, a, args, e, space.store.current());
        if (@hasDecl(@TypeOf(session.*), "viewChanged") and before != after)
            session.viewChanged(key.slot());
        return after;
    }

    pub fn call(self: *Registry, session: anytype, a: A, op: S, args: V) !V {
        const space = try j.str(args, "space");
        const open = session.spaces.get(space) orelse return error.MissingSpace;
        const client = if (j.get(args, "_client")) |v| try j.text(v) else "";
        if (j.eq(op, "view.list")) {
            const observer = if (j.get(args, "observer")) |v| try name(v) else null;
            const view_id = if (j.get(args, "viewId")) |v| try name(v) else null;
            var result = std.json.Array.init(a);
            var it = self.entries.valueIterator();
            while (it.next()) |p| {
                const e = p.*;
                if (j.eq(e.key.space, space) and (observer == null or j.eq(observer.?, e.key.observer)) and
                    (view_id == null or j.eq(view_id.?, e.key.view_id)))
                    try result.append(try e.describe(a, client, &session.gestures));
            }
            return j.obj(a, .{ .views = V{ .array = result } });
        }
        const key = try Key.parse(args);
        const found = self.entries.get(key);
        if (j.eq(op, "view.create")) {
            if (found != null) return error.ViewExists;
            const e = try Entry.create(key);
            errdefer e.destroy();
            var changed = j.empty;
            try e.apply(self, try e.status.edited(a, open.store.current(), &open.modules, args, &changed));
            try e.attach(client);
            const result = try e.describe(a, client, &session.gestures);
            try self.entries.putNoClobber(heap, e.key, e);
            return result;
        }
        const e = found orelse return error.MissingView;
        if (j.eq(op, "view.attach")) {
            try e.attach(client);
            return e.describe(a, client, &session.gestures);
        }
        if (!e.clients.contains(client)) return error.ViewNotAttached;
        if (j.eq(op, "view.update")) {
            _ = try self.update(session, a, args, e, open.store.current());
            return e.describe(a, client, &session.gestures);
        }
        if (j.eq(op, "view.detach") or j.eq(op, "view.close")) {
            const closing = j.eq(op, "view.close");
            if (closing and e.clients.count() > 1) return error.ViewInUse;
            var result = try e.describe(a, client, &session.gestures);
            _ = e.detach(client);
            if (closing) {
                session.gestures.dropSlot(key.slot());
                session.navigation.dropSlot(key.slot());
                _ = self.entries.remove(key);
                e.destroy();
            } else session.gestures.cancelClient(key.slot(), client);
            result.object.getPtr("attached").?.* = V{ .bool = false };
            result.object.getPtr("connections").?.* = j.int(if (closing) 0 else e.clients.count());
            const busy = session.gestures.busy(key.slot());
            result.object.getPtr("ready").?.* = V{ .bool = busy.len == 0 };
            result.object.getPtr("busy").?.* = j.string(busy);
            return result;
        }
        return error.UnknownOperation;
    }
};

test {
    _ = @import("monitor.zig");
}

test "named views outlive connections, isolate keys and reject stale updates atomically" {
    const t = std.testing;
    var arena = Arena.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const Space = struct {
        modules: @import("../registry/modules.zig").Modules = undefined,
        store: struct {
            head: *@import("../environment/store.zig").Snapshot = undefined,
            value: V,
            pub fn current(s: @This()) V {
                return s.value;
            }
        },
    };
    var session = struct {
        spaces: std.StringHashMapUnmanaged(*Space) = .empty,
        gestures: @import("../editing/gestures.zig").Gestures = .{},
        navigation: @import("../navigation/navigation.zig").Navigation = .{},
    }{};
    defer session.gestures.deinit();
    defer session.navigation.deinit();
    const snap = try std.json.parseFromSliceLeaky(V, a,
        \\{"comps":{"3":{"values":{"notes":[{"$id":"x"}]}},"4":{}}}
    , .{});
    var space = Space{ .store = .{ .value = snap } };
    try session.spaces.put(a, "s", &space);
    try session.spaces.put(a, "other", &space);
    var registry = Registry{};
    defer registry.deinit();
    const key = try j.obj(a, .{
        .space = j.string("s"),
        .observer = j.string("a"),
        .viewId = j.string("b"),
    });
    var assigned = try j.copy(a, key);
    try assigned.object.put(a, "id", j.int(3));
    try assigned.object.put(a, "position", try j.obj(a, .{ .station = j.int(12) }));
    var rows = std.json.Array.init(a);
    try rows.append(j.string("x"));
    try assigned.object.put(a, "focus", try j.obj(a, .{ .path = j.string("/notes"), .keys = V{ .array = rows } }));
    const old = try registry.call(&session, a, "view.create", assigned);
    const g0 = try j.id(try j.field(old, "generation"));
    try t.expectError(error.ViewExists, registry.call(&session, a, "view.create", assigned));
    var foreign = try j.copy(a, key);
    try foreign.object.put(a, "_client", j.string("mcp-2"));
    try t.expectError(error.ViewNotAttached, registry.call(&session, a, "view.update", foreign));
    try t.expect(!(try Slot.parse(try registry.route(&session, a, "view", foreign))).shared);
    for (0..3) |_| {
        const bound = try registry.call(&session, a, "view.attach", foreign);
        try t.expectEqual(2, (try j.field(bound, "connections")).integer);
    }
    try t.expectError(error.ViewInUse, registry.call(&session, a, "view.close", key));
    const named = try Slot.parse(try registry.route(&session, a, "view", foreign));
    try t.expect(j.get(try registry.route(&session, a, "observe", foreign), "_shared") == null);
    try t.expect(named.shared);
    try t.expectEqualStrings("mcp-2", named.actor);
    try t.expect(named.matches(try Slot.parse(try registry.route(&session, a, "view", key))));
    var extra = try j.copy(a, key);
    try extra.object.put(a, "_shared", .{ .bool = true });
    try t.expectError(error.InvalidViewScope, registry.route(&session, a, "view", extra));
    var update = try j.copy(a, foreign);
    try update.object.put(a, "position", try j.obj(a, .{ .station = j.int(15) }));
    try update.object.put(a, "generation", j.int(g0));
    const start = registry.get("s", "a", "b").?.selection.array.items.ptr;
    const result = try registry.call(&session, a, "view.update", update);
    try t.expectEqual(15, (try j.field(try j.field(result, "position"), "station")).integer);
    try t.expect(start == registry.get("s", "a", "b").?.selection.array.items.ptr);
    try t.expectError(error.StaleView, registry.call(&session, a, "view.update", update));
    try t.expectEqual(12, (try j.field(try j.field(old, "position"), "station")).integer);
    var move = try j.copy(a, key);
    try move.object.put(a, "position", j.int(1));
    try t.expectError(error.ExpectedObject, registry.commit(&session, a, move));
    _ = move.object.swapRemove("position");
    try move.object.put(a, "id", j.int(5));
    try t.expectError(error.MissingComposition, registry.commit(&session, a, move));
    try t.expectEqual(3, registry.get("s", "a", "b").?.id);
    try move.object.put(a, "id", j.int(4));
    const g1 = try registry.commit(&session, a, move);
    try t.expect(g1 > g0);
    try t.expectEqual(g1, try registry.commit(&session, a, move));
    const content = registry.get("s", "a", "b").?;
    try t.expectEqual(0, content.position.object.count());
    try t.expectEqual(0, content.selection.array.items.len);
    try t.expectEqual(0, content.states.object.count());
    registry.disconnect(&session.gestures, "mcp-2");
    const released = try registry.call(&session, a, "view.detach", key);
    try t.expectEqual(0, (try j.field(released, "connections")).integer);
    const restored = try registry.call(&session, a, "view.attach", foreign);
    try t.expectEqual(4, (try j.field(restored, "id")).integer);
    _ = try registry.call(&session, a, "view.close", foreign);
    try t.expect(registry.get("s", "a", "b") == null);
    _ = try registry.call(&session, a, "view.create", assigned);
    try t.expect(registry.generation("s", "a", "b").? > g1);
    registry.prune(a, "s", try j.obj(a, .{ .comps = j.empty }), null, &session);
    try t.expectEqual(0, registry.get("s", "a", "b").?.id);
    for (0..12) |i| {
        var other = try j.copy(a, key);
        try other.object.put(a, "viewId", j.string(try a.print("item{d}", .{i})));
        _ = try registry.call(&session, a, "view.create", other);
        try other.object.put(a, "space", j.string("other"));
        _ = try registry.call(&session, a, "view.create", other);
    }
    registry.close("s");
    try t.expectEqual(12, registry.entries.count());
    registry.close("other");
    try t.expectEqual(0, registry.entries.count());
}

test "named views keep typed instances and positions independent across navigation occurrences" {
    const t = std.testing;
    var arena = Arena.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const key = Key{ .space = "s", .observer = "a", .view_id = "map" };
    const slot = key.slot();
    var registry = Registry{};
    defer registry.deinit();
    const entry = try Entry.create(key);
    try registry.entries.put(heap, key, entry);
    try entry.apply(&registry, .{ .id = 7 });
    const first = try std.json.parseFromSliceLeaky(V, a,
        \\{"detail":{"type":"axes/range","value":{"start":12}},"overview":{"type":"axes/range","value":{"start":0}}}
    , .{});
    const station = try j.obj(a, .{ .station = j.string("A3") });
    var initial = (try registry.prepareBindings(a, slot, 7, first, null, station)).?;
    defer initial.deinit();
    initial.commit();
    const here = registry.get("s", "a", "map").?;
    const states_ptr = here.states.object.values().ptr;
    const other = try j.obj(a, .{ .station = j.string("A5") });
    var movement = (try registry.prepareBindings(a, slot, 7, j.empty, null, other)).?;
    defer movement.deinit();
    movement.commit();
    try t.expect(here.states.object.values().ptr == states_ptr);
    try t.expectEqualStrings("A5", try j.str(here.position, "station"));
    try t.expect((try registry.prepareBindings(a, slot, 7, first, null, other)) == null);
    const invalid = try std.json.parseFromSliceLeaky(V, a,
        \\{"detail":{"type":"axes/range","value":{"start":9}},"overview":{"type":"axes/another","value":{}}}
    , .{});
    try t.expectError(error.ViewTypeMismatch, registry.prepareBindings(a, slot, 7, invalid, null, station));
    try t.expect(equal(here.states, first));
    try t.expect(equal(here.position, other));

    var child = Saved{ .status = .{ .id = 8 } };
    defer child.deinit();
    try child.setPosition(station);
    try registry.navigate(slot, here.generation, &child);
    try t.expect(equal(here.position, station));
    try t.expectEqual(0, here.states.object.count());
    var parked = try child.clone();
    defer parked.deinit();
    child.deinit();
    try t.expectError(error.StaleView, registry.navigate(slot, parked.status.generation, &parked));
    try registry.navigate(slot, here.generation, &parked);
    try t.expectEqual(7, here.id);
    try t.expect(equal(here.position, other));
    try t.expect(equal(here.states, first));
}
