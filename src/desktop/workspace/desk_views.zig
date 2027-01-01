//! A native window mounts a named view. Only the identity and the last
//! observed generation live here. Focus, hover and drafts stay in the window.
const std = @import("std");
const nui = @import("nanoui");
const ui = nui.ui;
const host = @import("session");
const j = host.j;
const S = j.S;
const eq = j.eq;
const ctl = @import("../controls.zig");
const inspector = @import("inspector");

pub const Address = struct {
    observer: S,
    view_id: S,

    pub fn from(record: j.V) !Address {
        return .{ .observer = try j.str(record, "observer"), .view_id = try j.str(record, "viewId") };
    }

    pub fn eql(key: Address, other: Address) bool {
        return eq(key.observer, other.observer) and eq(key.view_id, other.view_id);
    }

    pub fn args(key: Address, a: j.A, space: S) !j.V {
        return j.obj(a, .{ .space = j.string(space), .observer = j.string(key.observer), .viewId = j.string(key.view_id) });
    }
};

/// A GUI maps control roles to fields of a named instance. Only the
/// declaration and its defaults survive a layout pass, never view data.
pub const Bindings = struct {
    monitor: ?struct { ref: Ref, aspect: S, source: S } = null,
    transport: ?struct { ref: Ref, origin: S, extent: S, position: S } = null,

    pub fn cursor(self: Bindings) ?S {
        return if (self.transport) |ctl_ref| ctl_ref.position else null;
    }

    const Ref = struct {
        kind: S,
        instance: S,
        defaults: j.V,

        fn parse(a: j.A, modules: *host.Modules, node: j.V) !Ref {
            const kind = try name(node, "type");
            const instance = try name(node, "instance");
            const defaults = try host.view_types.stateValue(a, modules, kind, j.empty);
            return .{ .kind = kind, .instance = instance, .defaults = try j.clone(a, defaults) };
        }

        fn field(ref: Ref, modules: *host.Modules, node: j.V, role: S, expected: S) !S {
            const key = try name(node, role);
            const schema = try host.view_types.stateSchema(modules, ref.kind);
            const spec = try j.field(try j.field(schema, "fields"), key);
            if (!eq(try j.str(spec, "type"), expected)) return error.InvalidBinding;
            return key;
        }

        fn value(ref: Ref, states: j.V) !j.V {
            const entry = j.get(states, ref.instance) orelse return ref.defaults;
            if (!eq(try j.str(entry, "type"), ref.kind)) return error.InvalidBinding;
            return try j.field(entry, "value");
        }

        fn set(ref: Ref, a: j.A, changes: *j.V, data: j.V) !void {
            try changes.object.put(a, ref.instance, try j.obj(a, .{ .type = j.string(ref.kind), .value = data }));
        }
    };

    fn name(node: j.V, key: S) !S {
        const text = try j.str(node, key);
        if (text.len == 0 or std.mem.indexOfScalar(u8, text, 0) != null) return error.InvalidBinding;
        return text;
    }

    pub fn parse(a: j.A, modules: ?*host.Modules, node: j.V, path: *S) !Bindings {
        const raw = j.get(node, "bindings") orelse return .{};
        path.* = "bindings";
        if (raw != .object) return error.InvalidBinding;
        const set = modules orelse return error.InvalidBinding;
        var result: Bindings = .{};
        for (raw.object.keys(), raw.object.values()) |key, spec| {
            path.* = try a.print("bindings.{s}", .{key});
            const ref = try Ref.parse(a, set, spec);
            if (eq(key, "monitor")) {
                result.monitor = .{
                    .ref = ref,
                    .aspect = try ref.field(set, spec, "aspect", "integer"),
                    .source = try ref.field(set, spec, "source", "string"),
                };
                if (spec.object.count() != 4) return error.InvalidBinding;
            } else if (eq(key, "transport")) {
                const origin = try ref.field(set, spec, "origin", "number");
                const extent = try ref.field(set, spec, "extent", "number");
                if (eq(origin, extent) or spec.object.count() != 5) return error.InvalidBinding;
                if (State.scalar(ref.defaults, extent, 0) <= 0) return error.InvalidDimension;
                result.transport = .{ .ref = ref, .origin = origin, .extent = extent, .position = try name(spec, "position") };
            } else return error.InvalidBinding;
        }
        if (result.monitor != null and result.transport != null and eq(result.monitor.?.ref.instance, result.transport.?.ref.instance))
            return error.InvalidBinding;
        return result;
    }
};

pub const State = struct {
    id: i64,
    t: f64,
    selection: inspector.Selection,
    selection_generation: u64 = 0,
    aspect: ?usize,
    extent: f64,
    origin: f64,
    source: S,
    bindings: Bindings = .{},

    fn changes(state: State, a: j.A, states: j.V) !j.V {
        var dirty = j.empty;
        if (state.bindings.monitor) |m| {
            const old = try m.ref.value(states);
            if (state.aspect != aspectIndex(old, m.aspect) or !eq(state.source, try j.str(old, m.source))) {
                var data = try j.copy(a, old);
                try data.object.put(a, m.aspect, if (state.aspect) |i| j.int(@intCast(i)) else j.int(-1));
                try data.object.put(a, m.source, j.string(state.source));
                try m.ref.set(a, &dirty, data);
            }
        }
        if (state.bindings.transport) |r| {
            const old = try r.ref.value(states);
            if (state.extent != scalar(old, r.extent, 0) or state.origin != scalar(old, r.origin, 0)) {
                var data = try j.copy(a, old);
                try data.object.put(a, r.extent, .{ .float = state.extent });
                try data.object.put(a, r.origin, .{ .float = state.origin });
                try r.ref.set(a, &dirty, data);
            }
        }
        return dirty;
    }

    fn moved(state: State, position: j.V) bool {
        const field = state.bindings.cursor() orelse return false;
        return state.t != scalar(position, field, 0);
    }

    pub fn needsRestore(state: State, a: j.A, states: j.V, new_cursor: ?j.V) !bool {
        if (new_cursor) |position| if (state.moved(position)) return true;
        return (try state.changes(a, states)).object.count() != 0;
    }

    fn writeSelection(state: State, a: j.A, args: *j.V) !void {
        const selected = state.selection;
        var keys = try std.json.Array.initCapacity(a, selected.keys.len);
        for (selected.keys) |key| keys.appendAssumeCapacity(j.string(key));
        try args.object.put(a, "focus", try j.obj(a, .{ .path = j.string(selected.path), .keys = j.V{ .array = keys } }));
    }

    fn sameSelection(self: State, record: anytype) bool {
        const keys = record.selection.array.items;
        if (!eq(self.selection.path, record.selection_path) or keys.len != self.selection.keys.len) return false;
        for (keys, self.selection.keys) |x, y| if (!eq(x.string, y)) return false;
        return true;
    }

    pub fn scalar(v: j.V, key: S, fallback: f64) f64 {
        const number = j.get(v, key) orelse return fallback;
        const n: f64 = switch (number) {
            .float => number.float,
            .integer => @floatFromInt(number.integer),
            else => return fallback,
        };
        return if (std.math.isFinite(n) and @abs(n) <= 1e9) n else fallback;
    }

    fn aspectIndex(v: j.V, key: S) ?usize {
        const index = j.number(j.get(v, key) orelse return null) catch return null;
        return if (index >= 0 and index < 5) @intCast(index) else null;
    }

    fn read(record: anytype, a: j.A, bindings: Bindings) !State {
        const keys = try a.alloc(S, record.selection.array.items.len);
        for (keys, record.selection.array.items) |*out, key| out.* = try a.dupe(u8, key.string);
        const desk = if (bindings.monitor) |m| try m.ref.value(record.states) else j.empty;
        const range = if (bindings.transport) |r| try r.ref.value(record.states) else j.empty;
        const extent = if (bindings.transport) |r| scalar(range, r.extent, 0) else 0;
        if (bindings.transport != null and extent <= 0) return error.InvalidDimension;
        return .{
            .id = record.id,
            .t = if (bindings.cursor()) |key| scalar(record.position, key, 0) else 0,
            .selection = .{ .path = try a.dupe(u8, record.selection_path), .keys = keys },
            .aspect = if (bindings.monitor) |m| aspectIndex(desk, m.aspect) else null,
            .extent = extent,
            .origin = if (bindings.transport) |r| scalar(range, r.origin, 0) else 0,
            .source = if (bindings.monitor) |m| try a.dupe(u8, try j.str(desk, m.source)) else "",
            .bindings = bindings,
        };
    }
};

fn call(session: *host.Session, a: j.A, name: S, args: j.V) !j.V {
    var detail: ?S = null;
    return session.call(a, name, args, &detail);
}

pub const Mount = struct {
    key: Address = .{ .observer = "", .view_id = "" },
    generation: ?u64 = null,
    selection_generation: u64 = 0,
    menu: bool = false,
    reads: u64 = 0,
    writes: u64 = 0,

    pub fn mounted(self: *const Mount) bool {
        return self.key.observer.len != 0;
    }

    fn remember(self: *Mount, key: Address) !void {
        const name = try std.heap.c_allocator.dupe(u8, key.observer);
        errdefer std.heap.c_allocator.free(name);
        self.key = .{ .observer = name, .view_id = try std.heap.c_allocator.dupe(u8, key.view_id) };
    }

    fn forget(self: *Mount) void {
        std.heap.c_allocator.free(self.key.observer);
        std.heap.c_allocator.free(self.key.view_id);
        self.* = .{};
    }

    pub fn create(self: *Mount, session: *host.Session, space: S, state: State, serial: *u64) !void {
        std.debug.assert(!self.mounted());
        var scratch = std.heap.ArenaAllocator.init(std.heap.page_allocator);
        defer scratch.deinit();
        const a = scratch.allocator();
        while (true) {
            serial.* += 1;
            const observer = try a.print("stage-{d}", .{serial.*});
            if (session.views.generation(space, observer, "stage") != null) continue;
            try self.remember(.{ .observer = observer, .view_id = "stage" });
            break;
        }
        errdefer self.forget();
        var args = try self.key.args(a, space);
        try args.object.put(a, "id", j.int(state.id));
        try state.writeSelection(a, &args);
        const reply = try call(session, a, "view.create", args);
        self.generation = @intCast(try j.id(try j.field(reply, "generation")));
        self.selection_generation = state.selection_generation;
        self.writes += 1;
    }

    pub fn attach(session: *host.Session, a: j.A, space: S, key: Address) !Mount {
        var next: Mount = .{};
        try next.remember(key);
        errdefer next.forget();
        _ = try call(session, a, "view.attach", try key.args(a, space));
        return next;
    }

    pub fn detach(self: *Mount, session: *host.Session, space: S) void {
        if (!self.mounted()) return;
        defer self.forget();
        if (!session.spaces.contains(space)) return;
        var scratch = std.heap.ArenaAllocator.init(std.heap.page_allocator);
        defer scratch.deinit();
        const a = scratch.allocator();
        const args = self.key.args(a, space) catch return;
        _ = call(session, a, "view.detach", args) catch |err|
            std.log.warn("无法断开视图 {s}", .{@errorName(err)});
    }

    // The caller holds the session gate. Nothing borrowed from the registry
    // escapes the gate, even when the inspector releases it for layout.
    pub fn pull(self: *Mount, session: *host.Session, a: j.A, space: S, bindings: Bindings) !?State {
        const record = session.views.get(space, self.key.observer, self.key.view_id) orelse return error.MissingView;
        if (self.generation == record.generation) return null;
        const state = try State.read(record, a, bindings);
        self.generation = record.generation;
        self.reads += 1;
        return state;
    }

    /// Submit only fields that changed. If another writer published while
    /// the inspector was computing layout, pull that view on the next pass.
    pub fn push(self: *Mount, session: *host.Session, a: j.A, space: S, state: State) !bool {
        const record = session.views.get(space, self.key.observer, self.key.view_id) orelse return error.MissingView;
        if (self.generation != record.generation) return false;
        const target = state.id != record.id;
        const cursor = !target and state.moved(record.position);
        const selection = !target and state.selection_generation != self.selection_generation and !state.sameSelection(record);
        // On target changes the old GUI still describes the previous layer.
        const updates = if (target) j.empty else try state.changes(a, record.states);
        self.selection_generation = state.selection_generation;
        if (!target and !cursor and !selection and updates.object.count() == 0) return true;
        var args = try self.key.args(a, space);
        try args.object.put(a, "generation", j.int(@intCast(record.generation)));
        if (target) try args.object.put(a, "id", j.int(state.id));
        if (cursor) {
            var position = try j.copy(a, record.position);
            try position.object.put(a, state.bindings.cursor().?, .{ .float = state.t });
            try args.object.put(a, "position", position);
        }
        if (selection) try state.writeSelection(a, &args);
        if (updates.object.count() != 0) try args.object.put(a, "states", updates);
        const generation = try session.views.commit(session, a, args);
        // A direct jump may have recalled an existing entry. Read its focus,
        // framing and cursor before allowing the new controls to publish.
        self.generation = if (target) null else generation;
        self.writes += 1;
        return true;
    }

    pub const Choice = union(enum) { files, view: Address };

    pub fn choose(self: *Mount, session: *host.Session, c: *ui.Context, space: S) !?Choice {
        const a = c.alloc();
        const key = self.key;
        const label = c.print("{s} · {s}", .{ key.observer, key.view_id });
        const it = ctl.disclosure(c, "协作视图", label, .menu_button, self.menu, ctl.target("studio", "views"));
        if (it.clicked) self.menu = !self.menu;
        if (!self.menu) return null;
        const result = try call(session, a, "view.list", try j.obj(a, .{ .space = j.string(space) }));
        const views = try j.list(try j.field(result, "views"));
        const items = try a.alloc(nui.kit.MenuItem, views.len + 2);
        items[0] = .{ .id = "files", .label = "管理视图…", .shortcut = "保存与恢复" };
        items[1] = .{ .separator = true };
        for (views, items[2..]) |record, *item| {
            const observer = try j.str(record, "observer");
            const id = try j.str(record, "viewId");
            const current = eq(observer, key.observer) and eq(id, key.view_id);
            const here = (try j.field(record, "attached")).bool;
            item.* = .{
                .id = c.print("{d}-{s}-{s}", .{ observer.len, observer, id }),
                .label = c.print("{s} · {s}", .{ observer, id }),
                .shortcut = if (here and !current) "其他窗口" else "",
                .checked = current,
            };
        }
        const index = nui.kit.menu(c, "mount", &self.menu, it.rect, items, .{ .width = 280 }) orelse return null;
        if (index == 0) return .files;
        if (index == 1 or items[index].checked == true) return null;
        return .{ .view = try Address.from(views[index - 2]) };
    }
};
