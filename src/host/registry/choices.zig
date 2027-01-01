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
const Hash = std.crypto.hash.sha2.Sha256;

fn feed(h: *Hash, s: S) void {
    h.update(std.mem.asBytes(&s.len));
    h.update(s);
}

// Reserve the empty choice and the suffix syntax. Otherwise a third row
// literally named "A · @first" would collide with the decorated first row.
fn displayName(a: A, key: S, title: S, repeated: bool) !V {
    if (repeated or j.eq(title, "无") or std.mem.indexOf(u8, title, " · @") != null)
        return j.string(try a.print("{s} · @{s}", .{ title, key }));
    return j.string(title);
}

/// Read only the declared name and key. The full menu and a closed control
/// resolve one scope, even when the producer forwards someone else's rows.
const Labels = struct {
    rows: []const V,
    field: ?S,
    titles: V = .null,
    local_title: ?S = null,

    fn name(self: Labels, a: A, i: usize) !S {
        const row = self.rows[i];
        const raw = if (self.field) |f| try j.str(row, f) else "";
        if (j.get(self.titles, raw)) |title| return j.text(title);
        if (raw.len != 0) return raw;
        if (self.local_title) |title| return a.print("{s} {d}", .{ title, i + 1 });
        return j.str(row, "$id");
    }

    fn mask(i: usize) u8 {
        return @as(u8, 1) << @truncate(i);
    }

    pub fn hash(self: Labels, a: A) ![32]u8 {
        var h = Hash.init(.{});
        for (self.rows, 0..) |row, i| {
            feed(&h, try j.str(row, "$id"));
            feed(&h, try self.name(a, i));
        }
        return h.finalResult();
    }

    // One producer may expose a row array under different label columns.
    fn rule(self: Labels, digest: S) [64]u8 {
        var h = Hash.init(.{});
        feed(&h, digest);
        feed(&h, self.field orelse "");
        feed(&h, self.local_title orelse "");
        return std.fmt.bytesToHex(h.finalResult(), .lower);
    }

    fn stamp(self: Labels, a: A, lookup: *const Lookup, owner: i64) ![32]u8 {
        if (lookup.pinned) |snapshot| {
            if (snapshot.rowIndexById(owner)) |directory| if (directory.bind(self.rows)) |index| {
                const comp = try j.comp(a, lookup.snapshot, owner);
                if (lookup.modules.digest(try j.str(comp, "plugin"))) |digest|
                    return index.captionHash(a, &self.rule(digest), self);
            };
        }
        return self.hash(a);
    }

    pub fn fill(self: Labels, a: A, bits: []u8) !void {
        @memset(bits, 0);
        if (self.field == null) return;
        var first: std.StringHashMapUnmanaged(usize) = .empty;
        for (0..self.rows.len) |i| {
            const item = try first.getOrPut(a, try self.name(a, i));
            if (item.found_existing) {
                const other = item.value_ptr.*;
                bits[other / 8] |= mask(other);
                bits[i / 8] |= mask(i);
            } else item.value_ptr.* = i;
        }
    }

    fn entries(self: Labels, a: A, lookup: *const Lookup, owner: i64, only: ?S) !V {
        var out = j.empty;
        if (self.rows.len == 0) return out;
        const directory = if (lookup.pinned) |snapshot| snapshot.rowIndexById(owner) else null;
        const index = if (directory) |d| d.bind(self.rows) else null;
        const start = if (only) |key| blk: {
            if (key.len == 0) return out;
            if (index) |table| break :blk table.find(key) orelse return out;
            for (self.rows, 0..) |row, i| if (j.eq(try j.str(row, "$id"), key)) break :blk i;
            return out;
        } else 0;
        const bits = blk: {
            if (index) |table| {
                const comp = try j.comp(a, lookup.snapshot, owner);
                if (lookup.modules.digest(try j.str(comp, "plugin"))) |digest| {
                    if (try table.repeated(a, &self.rule(digest), self.local_title != null, self)) |shared| break :blk shared;
                }
            }
            const local = try a.alloc(u8, (self.rows.len + 7) / 8);
            try self.fill(a, local);
            break :blk local;
        };
        const end = if (only != null) start + 1 else self.rows.len;
        try out.object.ensureTotalCapacity(a, end - start);
        for (start..end) |i| {
            const key = try j.str(self.rows[i], "$id");
            out.object.putAssumeCapacity(key, try displayName(a, key, try self.name(a, i), bits[i / 8] & mask(i) != 0));
        }
        return out;
    }
};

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
        const wanted = if (only) |key| blk: {
            const item = self.resource(key) orelse return out;
            if (!j.has(formats, try j.str(item, "format"))) return out;
            break :blk try j.str(item, "title");
        } else null;
        var probe = self.modules.*;
        probe.a = a;
        var keys: std.ArrayList(S) = .empty;
        providers: for (self.modules.packages.keys()) |name| {
            const exports = j.get(self.modules.manifest(name).?, "exports") orelse continue;
            if (!self.modules.enabled(name)) continue;
            var checked = false;
            for (exports.object.keys(), exports.object.values()) |key, item| {
                if (!j.has(formats, try j.str(item, "format"))) continue;
                if (wanted) |title| if (!j.eq(try j.str(item, "title"), title)) continue;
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
        var names: std.StringHashMapUnmanaged(bool) = .empty;
        for (keys.items) |key| {
            const entry = try names.getOrPut(a, try j.str(self.resource(key).?, "title"));
            entry.value_ptr.* = entry.found_existing;
        }
        for (keys.items) |key| {
            if (only) |selected| if (!j.eq(selected, key)) continue;
            const title = try j.str(self.resource(key).?, "title");
            try out.object.put(a, key, try displayName(a, key, title, names.get(title).?));
        }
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

    fn localLabels(spec: V, values: V, name: S) !Labels {
        const field = if (j.get(spec, "label")) |label| try j.text(label) else null;
        const fields = try j.field(try j.field(spec, "items"), "fields");
        const column = if (field) |f| try j.field(fields, f) else V.null;
        return .{
            .rows = try j.list(values),
            .field = field,
            .titles = j.get(column, "labels") orelse .null,
            .local_title = if (j.get(spec, "title")) |s| try j.text(s) else name,
        };
    }

    pub fn local(raw: *anyopaque, a: A, spec: V, values: V, name: S, only: ?S) anyerror!V {
        const self: *const Lookup = @ptrCast(@alignCast(raw));
        return (try localLabels(spec, values, name)).entries(a, self, self.id, only);
    }

    pub fn watchLocal(raw: *anyopaque, a: A, spec: V, values: V, name: S) anyerror![32]u8 {
        const self: *const Lookup = @ptrCast(@alignCast(raw));
        return (try localLabels(spec, values, name)).stamp(a, self, self.id);
    }

    // Keep just the facts needed by the open menu. No render dependency,
    // snapshot pointer or private field escapes the lookup.
    pub fn watch(raw: *anyopaque, a: A, kind: S, formats: V, source: i64, collection: S) anyerror![32]u8 {
        const self: *const Lookup = @ptrCast(@alignCast(raw));
        var h = Hash.init(.{});
        if (j.eq(kind, "member")) {
            const result = try self.resolve(a, source, collection) orelse return h.finalResult();
            for (result.hops) |hop| {
                h.update(std.mem.asBytes(&hop.id));
                feed(&h, hop.path);
            }
            h.update(std.mem.asBytes(&result.id));
            feed(&h, result.path);
            const labels = Labels{ .rows = try j.list(result.rows), .field = result.publication.label };
            h.update(&try labels.stamp(a, self, result.id));
        } else if (j.eq(kind, "resource")) {
            var probe = self.modules.*;
            probe.a = a;
            for (self.modules.packages.keys()) |name| {
                const exports = j.get(self.modules.manifest(name).?, "exports") orelse continue;
                if (!self.modules.enabled(name)) continue;
                for (exports.object.values()) |item| {
                    if (j.has(formats, try j.str(item, "format"))) break;
                } else continue;
                probe.require(name) catch |err| {
                    if (err == error.OutOfMemory) return err;
                    continue;
                };
                feed(&h, name);
                feed(&h, self.modules.digest(name).?);
            }
        } else {
            try self.directory(a, kind, formats, null, &h);
        }
        return h.finalResult();
    }

    fn resolve(self: *const Lookup, a: A, source: i64, collection: S) !?catalog.Resolved {
        if (source == 0) return null;
        return catalog.resolve(a, self.snapshot, self.modules, source, collection) catch |err| switch (err) {
            // A draft can outlive the selected input.
            error.MissingComposition, error.UnpublishedCollection, error.MissingCollection => null,
            else => return err,
        };
    }

    /// A forwarded collection may keep its direct input and all its keys
    /// while the actual source changes. The open control needs the route.
    pub fn route(raw: *anyopaque, a: A, source: i64, collection: S) anyerror![]const i64 {
        const self: *const Lookup = @ptrCast(@alignCast(raw));
        const result = try self.resolve(a, source, collection) orelse return &.{};
        return result.chain(a);
    }

    pub fn entries(raw: *anyopaque, a: A, kind: S, formats: V, source: i64, collection: S, only: ?S) anyerror!V {
        const self: *const Lookup = @ptrCast(@alignCast(raw));
        var out = j.empty;
        if (only) |key| if (key.len == 0) return out;
        if (j.eq(kind, "resource")) return self.resources(a, formats, only);
        if (j.eq(kind, "member")) {
            const result = try self.resolve(a, source, collection) orelse return out;
            const labels = Labels{ .rows = try j.list(result.rows), .field = result.publication.label };
            return labels.entries(a, self, result.id, only);
        }

        if (only) |key| {
            const all = try j.field(self.snapshot, if (j.eq(kind, "ref")) "comps" else "assets");
            if (j.get(all, key)) |item| try out.object.put(a, key, try j.field(item, "title"));
            return out;
        }
        try self.directory(a, kind, formats, &out, null);
        return out;
    }

    fn directory(self: *const Lookup, a: A, kind: S, formats: V, out: ?*V, h: ?*Hash) !void {
        const ref = j.eq(kind, "ref");
        if (!ref and !j.eq(kind, "asset")) return error.InvalidTarget;
        const all = try j.field(self.snapshot, if (ref) "comps" else "assets");
        const excluded: Blocked = if (ref) try blocked(a, all, self.modules, self.id) else .empty;
        for (all.object.keys(), all.object.values()) |key, item| {
            if (ref) {
                if (excluded.contains(try j.id(try j.field(item, "id")))) continue;
                const pkg = self.modules.manifest(try j.str(item, "plugin")) orelse return error.MissingPackage;
                if (!j.has(formats, try j.str(pkg, "projection"))) continue;
            }
            const title = try j.field(item, "title");
            if (out) |rows| try rows.object.put(a, key, title);
            if (h) |hash| {
                feed(hash, key);
                feed(hash, try j.text(title));
            }
        }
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
        var resolved: std.ArrayList(u8) = .empty;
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
                if (selectors != null) try resolved.print(a, "/{s}", .{token});
                current = .{
                    .spec = items,
                    .values = try merge.atIndexed(a, parent.values, try a.print("/{s}", .{token}), parent.rows),
                    .rows = parent.rows,
                };
            } else {
                if (selectors != null) try resolved.print(a, "/{s}", .{part});
                current = try parent.child(part);
            }
        }
        return .{ .form = current, .parent = parent, .name = name, .resolved = resolved.items };
    }
};

const Field = struct {
    form: Form,
    parent: Form,
    name: S,

    resolved: S = "",

    fn localRows(self: Field, a: A, logic: Form, lookup: *Lookup, scope: *?S) !V {
        const path = try j.str(self.form.spec, "target");
        const target = logic.at(a, path, self.parent) catch |err| switch (err) {
            error.PathNotFound => return j.empty,
            else => return err,
        };
        scope.* = target.resolved;
        return Lookup.local(lookup, a, target.form.spec, target.form.values, target.name, null);
    }

    fn entries(self: Field, a: A, kind: S, logic: Form, lookup: *Lookup, scope: *?S) !V {
        if (j.eq(kind, "local")) return self.localRows(a, logic, lookup, scope);
        const spec = self.form.spec;
        if (j.eq(kind, "member")) {
            const source = try j.str(spec, "source");
            const ref = if (std.mem.startsWith(u8, source, "/")) try logic.child(source[1..]) else try self.parent.child(source);
            const id = if (ref.values == .null) 0 else try j.number(ref.values);
            if (id < 0 or id > 9007199254740991) return error.InvalidReferenceId;
            const collection = try j.str(spec, "collection");
            if (id != 0) scope.* = try a.print("#{d}/{s}", .{ id, collection });
            return Lookup.entries(lookup, a, kind, .null, id, collection, null);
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
    var scope: ?S = null;
    if (j.get(spec, "enum")) |values| {
        const titles = j.get(spec, "labels") orelse j.empty;
        var names: std.StringHashMapUnmanaged(bool) = .empty;
        for (try j.list(values)) |value| {
            const title = try j.text(j.get(titles, try j.text(value)) orelse value);
            const entry = try names.getOrPut(a, title);
            entry.value_ptr.* = entry.found_existing;
        }
        for (try j.list(values)) |value| {
            const key = try j.text(value);
            const title = try j.text(j.get(titles, key) orelse value);
            try append(a, &items, value, if (names.get(title).? or std.mem.indexOf(u8, title, " · @") != null) try a.print("{s} · @{s}", .{ title, key }) else title);
        }
    } else {
        const numeric = j.eq(kind, "ref") or j.eq(kind, "asset");
        if (!try declaration.flag(spec, "required")) try append(a, &items, if (numeric) j.int(0) else j.string(""), "无");
        const rows = try field.entries(a, kind, logic, lookup, &scope);
        for (rows.object.keys(), rows.object.values()) |key, title| {
            const name = if (title.string.len == 0) key else title.string;
            if (numeric) {
                const value = j.int(try std.fmt.parseInt(i64, key, 10));
                try append(a, &items, value, try a.print("#{s} · {s}", .{ key, name }));
            } else try append(a, &items, j.string(key), name);
            if (j.eq(kind, "resource")) {
                const info = lookup.resource(key).?;
                const row = &items.items[items.items.len - 1];
                for ([_]S{ "format", "description", "avatar", "preview" }) |field_name|
                    if (j.get(info, field_name)) |value| try row.object.put(a, field_name, value);
            }
        }
    }
    var response_value = try j.obj(a, .{ .revision = revision, .kind = j.string(kind), .items = V{ .array = items } });
    if (scope) |path| try response_value.object.put(a, "scope", j.string(path));
    return response_value;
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
        form.spec = try @import("capabilities.zig").expand(a, modules, entry, j.get(args, "args") orelse j.empty);
        if ((try j.str(args, "path")).len == 0)
            return j.obj(a, .{ .revision = revision, .kind = j.string("action"), .schema = form.spec });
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
        var scope: ?S = null;
        const rows = try f.entries(a, t, root orelse parent, lookup, &scope);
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
