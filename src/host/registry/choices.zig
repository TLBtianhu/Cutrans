//! Inspector choices are a read of one committed snapshot. Verify the
//! complete draft again on submission, including the graph and ct_validate.
const std = @import("std");
const j = @import("../values.zig");
const schema = @import("../editing/schema.zig");
const catalog = @import("catalog.zig");
const Modules = @import("modules.zig").Modules;
const declaration = @import("../validator/schema.zig");
const merge = @import("../editing/merge.zig");
const Graph = @import("../evaluation/evaluate.zig").Graph;
const Gestures = @import("../editing/gestures.zig").Gestures;
const A = j.A;
const S = j.S;
const V = j.V;

/// Borrowed by one frame. Build the reverse graph only when a ref menu
/// opens, never for drawing the current title or playing a composition.
pub const Lookup = struct {
    snapshot: V,
    pinned: ?*const @import("../environment/store.zig").Snapshot = null,
    modules: *Modules,
    id: i64,

    /// Resource discovery reads manifests only. Probe dependencies without
    /// executing the provider, locking it into the work or opening its files.
    fn resources(self: *const Lookup, a: A, formats: V, only: ?S) !V {
        var out = j.empty;
        if (only) |key| {
            const item = self.resource(key) orelse return out;
            if (j.has(formats, try j.str(item, "format")))
                try out.object.put(a, key, try j.field(item, "title"));
            return out;
        }
        var probe = self.modules.*;
        probe.a = a;
        var keys: std.ArrayList(S) = .empty;
        providers: for (self.modules.packages.keys()) |name| {
            const exports = j.get(self.modules.manifest(name).?, "exports") orelse continue;
            if (!self.modules.enabled(name)) continue;
            var checked = false;
            for (exports.object.keys(), exports.object.values()) |key, item| {
                if (!j.has(formats, try j.str(item, "format"))) continue;
                if (!checked) {
                    probe.require(name) catch |err| {
                        if (err == error.OutOfMemory) return err;
                        continue :providers;
                    };
                    checked = true;
                }
                try keys.append(a, try a.print("{s}/{s}", .{ name, key }));
            }
        }
        std.mem.sort(S, keys.items, {}, struct {
            fn less(_: void, x: S, y: S) bool {
                return std.mem.lessThan(u8, x, y);
            }
        }.less);
        for (keys.items) |key| try out.object.put(a, key, try j.field(self.resource(key).?, "title"));
        return out;
    }

    fn resource(self: *const Lookup, key: S) ?V {
        const slash = std.mem.indexOfScalar(u8, key, '/') orelse return null;
        const manifest = self.modules.manifest(key[0..slash]) orelse return null;
        return j.get(j.get(manifest, "exports") orelse return null, key[slash + 1 ..]);
    }

    /// The inspector requests decoration only for the row being drawn.
    /// An absolute path is local to this frame and never exposed over MCP.
    pub fn decoration(raw: *anyopaque, a: A, key: S) anyerror!V {
        const self: *const Lookup = @ptrCast(@alignCast(raw));
        const item = self.resource(key) orelse return j.empty;
        var out = j.empty;
        if (j.get(item, "description")) |desc| try out.object.put(a, "description", desc);
        if (j.get(item, "avatar")) |avatar| {
            const name = key[0..std.mem.indexOfScalar(u8, key, '/').?];
            if (try self.modules.file(a, name, try j.text(avatar))) |file|
                try out.object.put(a, "avatar", j.string(file));
        }
        return out;
    }

    pub fn entries(raw: *anyopaque, a: A, kind: S, formats: V, source: i64, collection: S, only: ?S) anyerror!V {
        const self: *const Lookup = @ptrCast(@alignCast(raw));
        var out = j.empty;
        if (only) |key| if (key.len == 0) return out;
        if (j.eq(kind, "resource")) return self.resources(a, formats, only);
        if (j.eq(kind, "member")) {
            if (source == 0) return out;
            var query = j.empty;
            if (only) |key| {
                var keys = std.json.Array.init(a);
                try keys.append(j.string(key));
                query = try j.obj(a, .{ .keys = V{ .array = keys } });
            }
            const directory = if (self.pinned) |p| p.rowIndexById(source) else null;
            const items = catalog.items(a, self.snapshot, self.modules, source, collection, query, directory) catch |err| switch (err) {
                // A draft can outlive the selected input.
                error.MissingComposition, error.UnpublishedCollection, error.MissingCollection => return out,
                else => return err,
            };
            for (try j.list(items)) |item| try out.object.put(a, try j.str(item, "$id"), try j.field(item, "name"));
            return out;
        }

        const ref = j.eq(kind, "ref");
        if (!ref and !j.eq(kind, "asset")) return error.InvalidTarget;
        const all = try j.field(self.snapshot, if (ref) "comps" else "assets");
        if (only) |key| {
            if (j.get(all, key)) |item| try out.object.put(a, key, try j.field(item, "title"));
            return out;
        }
        const excluded: Blocked = if (ref) try blocked(a, all, self.modules, self.id) else .empty;
        for (all.object.keys(), all.object.values()) |key, item| {
            if (ref) {
                if (excluded.contains(try j.id(try j.field(item, "id")))) continue;
                const pkg = self.modules.manifest(try j.str(item, "plugin")) orelse return error.MissingPackage;
                if (!j.has(formats, try j.str(pkg, "projection"))) continue;
            }
            try out.object.put(a, key, try j.field(item, "title"));
        }
        return out;
    }
};

const Blocked = std.AutoHashMapUnmanaged(i64, void);

/// Starting at the edited composition, follow its consumers. Using any of
/// these compositions as a new input would create a cycle.
fn blocked(a: A, comps: V, modules: anytype, start: i64) !Blocked {
    var consumers: std.AutoHashMapUnmanaged(i64, std.ArrayList(i64)) = .empty;
    for (comps.object.values()) |comp| {
        const id = try j.id(try j.field(comp, "id"));
        const pkg = modules.manifest(try j.str(comp, "plugin")) orelse return error.MissingPackage;
        const refs = try schema.references(a, try j.field(pkg, "schema"), try j.field(comp, "values"));
        for (refs) |ref| {
            const edge = try consumers.getOrPut(a, ref.id);
            if (!edge.found_existing) edge.value_ptr.* = .empty;
            try edge.value_ptr.append(a, id);
        }
    }
    var visited: Blocked = .empty;
    var pending: std.ArrayList(i64) = .empty;
    try pending.append(a, start);
    while (pending.pop()) |id| {
        if ((try visited.getOrPut(a, id)).found_existing) continue;
        if (consumers.get(id)) |next| try pending.appendSlice(a, next.items);
    }
    return visited;
}

// A path is relative to the selected form. Only a local target is resolved
// in the composition instead, with its selectors supplied by the form.
// Read defaults lazily: an action can still be missing required arguments.
const Form = struct {
    spec: V,
    values: V,
    rows: ?*const @import("../editing/row_index.zig").Directory = null,

    fn child(self: Form, name: S) !Form {
        const fields = j.get(self.spec, "fields") orelse return error.PathNotFound;
        const spec = j.get(fields, name) orelse return error.PathNotFound;
        if (self.values != .object and self.values != .null) return error.ExpectedObject;
        const provided = j.get(self.values, name);
        if (provided != null and provided.? == .null) return error.InvalidValue;
        const value = provided orelse j.get(spec, "default") orelse .null;
        return .{ .spec = spec, .values = value, .rows = self.rows };
    }

    fn at(self: Form, a: A, path: S, selectors: ?Form) !Field {
        if (path.len == 0 or path[0] != '/') return error.InvalidPointer;
        var parts = std.mem.splitScalar(u8, path[1..], '/');
        var current = self;
        var parent = self;
        var name: S = "";
        while (parts.next()) |part| {
            name = part;
            parent = current;
            if (j.get(parent.spec, "items")) |items| {
                if (parent.values == .null) return error.PathNotFound;
                if (parent.values != .array) return error.ExpectedArray;
                var token = part;
                if (selectors) |peers| {
                    if (!std.mem.startsWith(u8, part, "@")) {
                        const peer = try peers.child(try declaration.selector(part));
                        const key = if (peer.values == .null) "" else try j.text(peer.values);
                        if (key.len == 0) return error.PathNotFound;
                        if (!declaration.validKey(key)) return error.InvalidRowKey;
                        token = try a.print("@{s}", .{key});
                    }
                }
                if (std.mem.startsWith(u8, token, "@") and !try declaration.flag(parent.spec, "identity")) return error.InvalidRowKey;
                current = .{
                    .spec = items,
                    .values = try merge.atIndexed(a, parent.values, try a.print("/{s}", .{token}), parent.rows),
                    .rows = parent.rows,
                };
            } else {
                current = try parent.child(part);
            }
        }
        return .{ .form = current, .parent = parent, .name = name };
    }
};

const Field = struct {
    form: Form,
    parent: Form,
    name: S,

    fn localRows(self: Field, a: A, logic: Form) !V {
        const path = try j.str(self.form.spec, "target");
        const target = logic.at(a, path, self.parent) catch |err| switch (err) {
            error.PathNotFound => return j.empty,
            else => return err,
        };
        const spec = target.form.spec;
        const name = if (j.get(spec, "label")) |s| try j.text(s) else "";
        const title = if (j.get(spec, "title")) |s| try j.text(s) else target.name;
        var rows = j.empty;
        for (try j.list(target.form.values), 1..) |row, i| {
            const label = if (j.get(row, name)) |s| try j.text(s) else "";
            const display = if (label.len == 0) try a.print("{s} {d}", .{ title, i }) else label;
            try rows.object.put(a, try j.str(row, "$id"), j.string(display));
        }
        return rows;
    }

    fn entries(self: Field, a: A, kind: S, logic: Form, lookup: *Lookup) !V {
        if (j.eq(kind, "local")) return self.localRows(a, logic);
        const spec = self.form.spec;
        if (j.eq(kind, "member")) {
            const source = try j.str(spec, "source");
            const ref = if (std.mem.startsWith(u8, source, "/")) try logic.child(source[1..]) else try self.parent.child(source);
            const id = if (ref.values == .null) 0 else try j.number(ref.values);
            if (id < 0 or id > 9007199254740991) return error.InvalidReferenceId;
            return Lookup.entries(lookup, a, kind, .null, id, try j.str(spec, "collection"), null);
        }
        return Lookup.entries(lookup, a, kind, j.get(spec, "format") orelse .null, 0, "", null);
    }
};

fn append(a: A, items: *std.json.Array, value: V, label: S) !void {
    try items.append(try j.obj(a, .{ .value = value, .label = j.string(label) }));
}

/// Mirror the inspector's menu labels. A number stays numeric and a key
/// stays a string even when two rows have identical display names.
fn menu(a: A, field: Field, logic: Form, lookup: *Lookup, revision: V) !V {
    const spec = field.form.spec;
    const kind = switch (try declaration.kind(spec)) {
        .ref, .asset, .member, .local, .resource => try j.str(spec, "type"),
        .string => if (j.get(spec, "enum") != null) "enum" else return error.NotAChoice,
        else => return error.NotAChoice,
    };
    var items = std.json.Array.init(a);
    if (j.get(spec, "enum")) |values| {
        for (try j.list(values)) |value| try append(a, &items, value, try j.text(value));
    } else {
        const numeric = j.eq(kind, "ref") or j.eq(kind, "asset");
        if (!try declaration.flag(spec, "required")) try append(a, &items, if (numeric) j.int(0) else j.string(""), "无");
        const rows = try field.entries(a, kind, logic, lookup);
        var names: std.StringHashMapUnmanaged(bool) = .empty;
        for (rows.object.keys(), rows.object.values()) |key, title| {
            const name = if (title.string.len == 0) key else title.string;
            if (numeric) {
                const value = j.int(try std.fmt.parseInt(i64, key, 10));
                try append(a, &items, value, try a.print("#{s} · {s}", .{ key, name }));
            } else {
                const entry = try names.getOrPut(a, name);
                entry.value_ptr.* = entry.found_existing;
            }
        }
        if (!numeric) for (rows.object.keys(), rows.object.values()) |key, title| {
            const name = if (title.string.len == 0) key else title.string;
            const label = if (names.get(name).?) try a.print("{s} · @{s}", .{ name, key }) else name;
            try append(a, &items, j.string(key), label);
            if (j.eq(kind, "resource")) {
                const info = lookup.resource(key).?;
                const row = &items.items[items.items.len - 1];
                for ([_]S{ "format", "description", "avatar", "preview" }) |field_name|
                    if (j.get(info, field_name)) |value| try row.object.put(a, field_name, value);
            }
        };
    }
    return j.obj(a, .{ .revision = revision, .kind = j.string(kind), .items = V{ .array = items } });
}

pub fn response(a: A, pinned: *const @import("../environment/store.zig").Snapshot, modules: *Modules, gestures: *const Gestures, args: V, detail: *?S) !V {
    const snapshot = pinned.value;
    const revision = try j.field(snapshot, "revision");
    if (j.get(args, "revision")) |rev| if (try j.number(rev) != try j.number(revision)) return error.StaleRevision;
    const id = try j.id(try j.field(args, "id"));
    const comp = try j.comp(a, snapshot, id);
    const pkg = modules.manifest(try j.str(comp, "plugin")) orelse return error.MissingPackage;
    const logic = Form{ .spec = try j.field(pkg, "schema"), .values = try j.field(comp, "values"), .rows = pinned.rowIndexById(id) };
    var form = logic;
    if (j.get(args, "action")) |action| {
        if (j.get(args, "editor") != null) return error.AmbiguousForm;
        const entry = j.get(j.get(pkg, "actions") orelse .null, try j.text(action)) orelse return error.UnknownAction;
        form.spec = try j.field(entry, "args");
        form.values = j.get(args, "args") orelse j.get(form.spec, "default") orelse j.empty;
        if (form.values != .object) return error.ExpectedObject;
    } else {
        if (j.get(args, "args") != null) return error.UnexpectedActionArgs;
        if (j.get(args, "editor")) |name| {
            var g = Graph{ .a = a, .snapshot = snapshot, .pinned = pinned, .modules = modules, .detail = detail };
            defer g.deinit();
            const editor = try j.text(name);
            form.spec = try j.field(try g.editor(id, editor), "schema");
            form.values = try gestures.inspectSettings(&g, args, id, editor, form.spec, logic.values);
        }
    }
    var lookup = Lookup{ .id = id, .snapshot = snapshot, .pinned = pinned, .modules = modules };
    return menu(a, try form.at(a, try j.str(args, "path"), null), logic, &lookup, revision);
}

/// One selection policy for creation and for adding rows. Explicit values
/// (including an intentionally empty optional input) always win. A current
/// composition is an explicit hint, never inferred from global focus.
pub fn plan(a: A, lookup: *Lookup, spec: V, supplied: ?V, current: i64, missing: *?S) !V {
    const defaults = j.get(spec, "default") orelse j.empty;
    var start = try j.copy(a, defaults);
    if (supplied) |values| {
        if (values != .object) return error.ExpectedObject;
        for (values.object.keys(), values.object.values()) |key, value| try start.object.put(a, key, value);
    }
    return connect(a, lookup, null, spec, start, supplied, &.{}, current, missing);
}

/// Callback for an inspector displaying an existing draft, including a
/// selected row's peers. Only the caller owns the proposed row.
pub fn newRow(raw: *anyopaque, a: A, root: V, values: V, spec: V, start: V, siblings: []const V, missing: *?S) !V {
    const lookup: *Lookup = @ptrCast(@alignCast(raw));
    return connect(a, lookup, .{ .spec = root, .values = values }, spec, start, null, siblings, 0, missing);
}

fn connect(a: A, lookup: *Lookup, root: ?Form, spec: V, start: V, supplied: ?V, siblings: []const V, current: i64, missing: *?S) !V {
    const fields = j.get(spec, "fields") orelse return start;
    var out = try j.copy(a, start);
    var continued = false;
    // Resolve references before members. A source can be declared after
    // the selection which uses it in the schema.
    for ([_]bool{ true, false }) |links| for (fields.object.keys(), fields.object.values()) |name, child| {
        const t = try j.str(child, "type");
        const link = j.eq(t, "ref") or j.eq(t, "asset");
        if (link != links or (!link and !j.eq(t, "member") and !j.eq(t, "local") and !j.eq(t, "resource"))) continue;
        if (supplied) |given| if (j.get(given, name) != null) continue;
        if (j.get(out, name) orelse j.get(child, "default")) |v| {
            if (!merge.equal(v, j.int(0)) and !merge.equal(v, j.string(""))) continue;
        }
        const required = try declaration.flag(child, "required");
        const follow = current != 0 and !continued and j.eq(t, "ref");
        if (!required and !follow) continue;
        const parent = Form{ .spec = spec, .values = out };
        const f = Field{ .form = try parent.child(name), .parent = parent, .name = name };
        const rows = try f.entries(a, t, root orelse parent, lookup);
        if (follow) {
            if (rows.object.contains(try j.key(a, current))) {
                try out.object.put(a, name, j.int(current));
                continued = true;
                continue;
            }
            if (!required) continue;
        }
        var fallback: ?V = null;
        for (rows.object.keys()) |key| {
            const v = if (link) j.int(try std.fmt.parseInt(i64, key, 10)) else j.string(key);
            if (fallback == null) fallback = v;
            const used = for (siblings) |row| {
                if (merge.equal(j.get(row, name) orelse .null, v)) break true;
            } else false;
            if (!used) {
                fallback = v;
                break;
            }
        }
        try out.object.put(a, name, fallback orelse {
            missing.* = if (j.get(child, "title")) |title| try j.text(title) else name;
            return out;
        });
    };
    return out;
}
