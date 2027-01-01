//! Logic and action schemas. Check declarations at registration, then normalize
//! complete drafts in the caller's arena before following graph references.
const std = @import("std");
const j = @import("../values.zig");
const V = j.V;
const A = j.A;
const S = j.S;
const eq = j.eq;
const get = j.get;
const need = j.field;
const string = j.text;
const text = j.str;
const declaration = @import("../validator/schema.zig");
const Catalog = @import("../registry/catalog.zig");
const Kind = declaration.Kind;
const flag = declaration.flag;
const kind = declaration.kind;
const validKey = declaration.validKey;
const integer = declaration.integer;
const number = declaration.number;
const selector = declaration.selector;
const sourceField = declaration.sourceField;
pub const check = declaration.check;
pub const checkArgs = declaration.checkArgs;
pub const Ref = struct { id: i64, formats: V };

fn choices(a: A, values: V, labels: ?V, rows: bool) !S {
    if (values != .array or values.array.items.len == 0) return "暂无候选";
    var output: std.ArrayList(u8) = .empty;
    for (values.array.items, 0..) |value, index| {
        if (index == 8 or output.items.len >= 240) {
            try output.print(a, "…（共 {d} 项）", .{values.array.items.len});
            break;
        }
        const key = if (rows) try text(value, "$id") else try string(value);
        const label = if (labels) |map| text(map, key) catch "" else "";
        try output.appendSlice(a, if (index == 0) "可选 " else "、");
        try output.appendSlice(a, if (key.len == 0) "\"\"" else key);
        if (label.len > 0 and !eq(key, label)) try output.print(a, "（{s}）", .{label});
    }
    return output.items;
}

/// Both inline controls and submitted drafts use the same declared limits.
/// Keep integer bounds as integers, including beyond f64's exact range.
pub fn constraint(a: A, node: V) anyerror!S {
    const t = try kind(node);
    if (get(node, "enum")) |options| return choices(a, options, get(node, "labels"), false);
    const array = t == .array;
    if (!array and t != .number and t != .integer) return "";
    const low = get(node, if (array) "minItems" else "min");
    const high = get(node, if (array) "maxItems" else "max");
    if (low == null and high == null) return "";
    const unit = if (array) "项" else text(node, "unit") catch "";
    const suffix = if (unit.len == 0) "" else try a.print(" {s}", .{unit});
    const lo = if (low) |n| try std.json.Stringify.valueAlloc(a, n, .{}) else "";
    const hi = if (high) |n| try std.json.Stringify.valueAlloc(a, n, .{}) else "";
    if (low == null) return a.print("最多 {s}{s}", .{ hi, suffix });
    if (high == null) return a.print("至少 {s}{s}", .{ lo, suffix });
    return a.print("范围 {s} 至 {s}{s}", .{ lo, hi, suffix });
}

const Diagnostic = struct {
    issue: declaration.ValueIssue,
    detail: ?*?S,
    candidates: ?V = null,
    source: i64 = 0,
    member: S = "",
    publisher: i64 = 0,

    fn hint(self: *Diagnostic, err: anyerror) !S {
        const a = self.issue.a;
        const node = self.issue.node;
        if (self.source != 0) {
            if (self.member.len == 0) {
                const label = if (try kind(node) == .asset) "素材" else "来源";
                return a.print("{s} #{d}", .{ label, self.source });
            }
            const selected = try describeMember(a, self.source, self.member, self.publisher);
            const rows = self.candidates orelse return selected;
            return a.print("{s} · {s}", .{ selected, try choices(a, rows, null, true) });
        }
        if (self.candidates) |rows| return choices(a, rows, null, true);
        switch (err) {
            error.DuplicateRowKey => return "同一数组内的 $id 必须唯一",
            error.InvalidRowKey => return "键限 1 至 64 个字母、数字、下划线或连字符",
            error.UnknownField => {
                const fields = try need(node, "fields");
                const keys = fields.object.keys();
                if (keys.len == 0) return "没有可写字段";
                return a.print("可用字段 {s}{s}", .{ try std.mem.join(a, "、", keys[0..@min(8, keys.len)]), if (keys.len > 8) "…" else "" });
            },
            else => {},
        }
        const limits = try constraint(a, node);
        if (limits.len > 0) return limits;
        return switch (try kind(node)) {
            .ref, .resource => a.print("格式 {s}", .{try std.json.Stringify.valueAlloc(a, try need(node, "format"), .{})}),
            .local => a.print("从 {s} 选择对象键", .{try text(node, "target")}),
            .member => a.print("先选 {s}，再从 {s} 选择成员键", .{ try text(node, "source"), try text(node, "collection") }),
            .asset => "请使用本环境中的素材编号",
            .boolean => "可选 true、false",
            else => "",
        };
    }

    fn report(self: *Diagnostic, err: anyerror) void {
        const target = self.detail orelse return;
        if (target.* != null or self.issue.node == .null) return;
        const path = if (self.issue.path.len != 0) self.issue.path else "/";
        const tip = self.hint(err) catch "";
        target.* = if (tip.len == 0) path else self.issue.a.print("{s} · {s}", .{ path, tip }) catch path;
    }
};

pub fn describeMember(a: A, source: i64, member: S, publisher: i64) !S {
    if (publisher == 0 or publisher == source) return a.print("来源 #{d} · 成员 {s}", .{ source, member });
    return a.print("来源 #{d} · 成员 {s} · 目录 #{d}", .{ source, member, publisher });
}

/// Follow the same JSON pointer escaping rules for undeclared request keys
/// as for undeclared fields in a composition.
pub fn fieldPath(a: A, key: S) S {
    var issue = declaration.ValueIssue{ .a = a };
    issue.field(key);
    return issue.path;
}

/// Filling defaults is valid for new drafts. A stored value that still
/// needs those defaults is incomplete. Find that first gap only on failure,
/// using the identity present in the file, never one generated by filling.
pub fn incompletePath(a: A, input: V, normalized: V) S {
    var issue = declaration.ValueIssue{ .a = a };
    return if (missingField(&issue, input, normalized)) issue.path else "/";
}

fn missingField(issue: *declaration.ValueIssue, input: V, normalized: V) bool {
    switch (normalized) {
        .object => for (normalized.object.keys(), normalized.object.values()) |key, child| {
            const original = get(input, key);
            if (original == null or missingField(issue, original.?, child)) {
                issue.field(key);
                return true;
            }
        },
        .array => if (input == .array and input.array.items.len == normalized.array.items.len) {
            for (input.array.items, normalized.array.items, 0..) |item, child, index| {
                if (missingField(issue, item, child)) {
                    issue.item(item, get(item, "$id") != null, index);
                    return true;
                }
            }
        },
        else => {},
    }
    return false;
}

/// A declaration answers this without reading any values, even if there
/// are many arrays of nested objects in the corresponding logic.
pub fn containsKind(spec: V, comptime wanted: Kind) bool {
    if (get(spec, "fields")) |fields| {
        if (fields != .object) return false;
        for (fields.object.values()) |child| if (containsKind(child, wanted)) return true;
        return false;
    }
    if (get(spec, "items")) |items| return containsKind(items, wanted);
    return eq(text(spec, "type") catch return false, @tagName(wanted));
}

pub fn visitConnections(visitor: anytype, schema: V, values: V) !void {
    try walk(visitor, schema, values, .null);
}

// Resolve selections only once every sibling and every generated key exists.
// A single tree walk also serves dependency discovery on already normalized data.
fn walk(visitor: anytype, node: V, value: V, siblings: V) anyerror!void {
    const tracing = @hasField(@TypeOf(visitor.*), "occurrence");
    const problem: ?*declaration.ValueIssue = if (@hasField(@TypeOf(visitor.*), "diagnostic")) &visitor.diagnostic.issue else null;
    errdefer if (problem) |issue| issue.leaf(node);
    switch (try kind(node)) {
        .object => {
            const fields = try need(node, "fields");
            if (fields != .object) return error.ExpectedFields;
            for (fields.object.keys(), fields.object.values()) |key, child| {
                errdefer if (problem) |issue| issue.field(key);
                const old = if (tracing) visitor.occurrence.items.len else 0;
                defer if (tracing) visitor.occurrence.shrinkRetainingCapacity(old);
                if (tracing) {
                    if (!containsKind(child, Kind.ref)) continue;
                    try visitor.occurrence.print(visitor.a, "/{s}", .{key});
                }
                try walk(visitor, child, try need(value, key), value);
            }
        },
        .array => {
            if (value != .array) return error.ExpectedArray;
            const items = try need(node, "items");
            // An export might be next to a very long score. Look only at its
            // declared element type before examining any individual row.
            if (@hasDecl(@TypeOf(visitor.*), "wanted")) {
                if (!containsKind(items, @TypeOf(visitor.*).wanted)) return;
            } else if (!containsKind(items, .local) and !containsKind(items, .member) and
                !containsKind(items, .asset) and !containsKind(items, .ref) and !containsKind(items, .resource)) return;
            switch (try kind(items)) {
                .number, .integer, .boolean, .string => return,
                else => for (value.array.items, 0..) |item, index| {
                    errdefer if (problem) |issue| issue.item(item, flag(node, "identity") catch false, index);
                    const old = if (tracing) visitor.occurrence.items.len else 0;
                    defer if (tracing) visitor.occurrence.shrinkRetainingCapacity(old);
                    const label = if (tracing) visitor.label else "";
                    defer if (tracing) {
                        visitor.label = label;
                    };
                    if (tracing) {
                        if (get(item, "$id")) |key| {
                            try visitor.occurrence.print(visitor.a, "/@{s}", .{try string(key)});
                        } else try visitor.occurrence.print(visitor.a, "/{d}", .{index});
                        if (get(node, "label")) |field| visitor.label = text(item, try string(field)) catch label;
                    }
                    try walk(visitor, items, item, .null);
                },
            }
        },
        .local, .member, .ref, .asset, .resource => |t| try visitor.visit(t, node, value, siblings),
        else => {},
    }
}

// The same key can appear in several parents or projections. Cache an index
// per actual nonempty array, scoped to this immutable draft or snapshot.
pub const RowIndices = struct {
    const Index = std.StringHashMapUnmanaged(usize);
    a: A,
    indices: std.AutoHashMapUnmanaged(usize, Index) = .empty,

    pub fn lookup(self: *RowIndices, rows: V, key: S) !?V {
        if (rows != .array or rows.array.items.len == 0) return null;
        const entry = try self.indices.getOrPut(self.a, @intFromPtr(rows.array.items.ptr));
        if (!entry.found_existing) {
            entry.value_ptr.* = .empty;
            for (rows.array.items, 0..) |row, i| try entry.value_ptr.put(self.a, try text(row, "$id"), i);
        }
        const offset = entry.value_ptr.get(key) orelse return null;
        return rows.array.items[offset];
    }
};

const Selections = struct {
    rows: RowIndices,
    logic: V,
    diagnostic: *Diagnostic,

    fn visit(self: *Selections, t: Kind, node: V, value: V, siblings: V) !void {
        if (t != .local and t != .member) return;
        const key = try string(value);
        if (key.len == 0) return;
        if (t == .member) {
            const source = try sourceField(self.logic, siblings, try text(node, "source"));
            // Actual membership depends on the other composition's public catalog.
            if (try integer(source) == 0) return error.DisconnectedMember;
            return;
        }
        const path = try text(node, "target");
        if (path.len < 2 or path[0] != '/') return error.InvalidTarget;
        var parts = std.mem.splitScalar(u8, path[1..], '/');
        var cursor = self.logic;
        while (parts.next()) |part| {
            if (cursor == .array) {
                const parent = if (std.mem.startsWith(u8, part, "@")) part[1..] else try text(siblings, try selector(part));
                cursor = try self.rows.lookup(cursor, parent) orelse return error.DanglingLocal;
            } else cursor = try need(cursor, part);
        }
        _ = try self.rows.lookup(cursor, key) orelse {
            self.diagnostic.candidates = cursor;
            return error.DanglingLocal;
        };
    }
};

pub fn normalize(a: A, schema: V, input: ?V) anyerror!V {
    return normalizeAt(a, schema, input, null, null);
}

pub fn normalizeArgs(a: A, schema: V, input: ?V, values: V) anyerror!V {
    return normalizeAt(a, schema, input, values, null);
}

pub fn normalizeAt(a: A, schema: V, input: ?V, logic: ?V, detail: ?*?S) anyerror!V {
    return normalizeFrom(a, schema, input, logic, detail, null);
}

/// Only edits of the same composition under a pinned declaration may reuse
/// a normalized field. Selections are always resolved against the new values.
pub fn normalizeEditAt(a: A, schema: V, input: V, previous: V, detail: ?*?S) anyerror!V {
    return normalizeFrom(a, schema, input, null, detail, previous);
}

fn normalizeFrom(a: A, schema: V, input: ?V, logic: ?V, detail: ?*?S, previous: ?V) anyerror!V {
    var diagnostic = Diagnostic{ .issue = .{ .a = a }, .detail = detail };
    const args = declaration.fillEdit(a, schema, input, false, if (detail != null) &diagnostic.issue else null, previous) catch |err| {
        diagnostic.report(err);
        return err;
    };
    var selections = Selections{ .rows = .{ .a = a }, .logic = logic orelse args, .diagnostic = &diagnostic };
    walk(&selections, schema, args, .null) catch |err| {
        diagnostic.report(err);
        return err;
    };
    return args;
}

const References = struct {
    const wanted = Kind.ref;
    a: A,
    refs: std.ArrayList(Ref) = .empty,

    fn visit(self: *References, t: Kind, node: V, value: V, _: V) !void {
        if (t != .ref) return;
        const id = try integer(value);
        if (id != 0) try self.refs.append(self.a, .{ .id = id, .formats = try need(node, "format") });
    }
};

/// One entry per active connection. The format value is borrowed from schema.
pub fn references(a: A, schema: V, values: V) anyerror![]const Ref {
    var found = References{ .a = a };
    try walk(&found, schema, values, .null);
    return found.refs.items;
}

/// Keep the identity of each occurrence, including two references from
/// the same composition. Only this visitor pays for building paths.
const Occurrences = struct {
    const wanted = Kind.ref;
    a: A,
    occurrence: std.ArrayList(u8) = .empty,
    label: S = "",
    owner: i64,
    sources: ?*const std.AutoHashMapUnmanaged(i64, void),
    rows: *std.json.Array,

    fn visit(self: *Occurrences, t: Kind, node: V, value: V, _: V) !void {
        if (t != .ref) return;
        const source = try integer(value);
        if (source == 0) return;
        if (self.sources) |wanted_sources| if (!wanted_sources.contains(source)) return;
        try self.rows.append(try j.obj(self.a, .{
            .id = j.int(self.owner),
            .path = j.string(try self.a.dupe(u8, self.occurrence.items)),
            .from = j.int(source),
            .label = j.string(self.label),
            .field = j.string(text(node, "title") catch ""),
        }));
    }
};

pub fn occurrences(a: A, modules: anytype, snapshot: V, active: i64) !V {
    const comp = try j.comp(a, snapshot, active);
    const m = modules.manifest(try text(comp, "plugin")) orelse return error.MissingPackage;
    var wanted: std.AutoHashMapUnmanaged(i64, void) = .empty;
    try wanted.put(a, active, {});
    for (try references(a, try need(m, "schema"), try need(comp, "values"))) |ref| try wanted.put(a, ref.id, {});
    return occurrencesOf(a, modules, snapshot, &wanted);
}

/// Resolve the closing edge with ordinary reference paths. Successful graph
/// walks need only numbers and never have to build these strings.
pub fn describeReference(a: A, spec: V, values: V, owner: i64, source: i64) !S {
    var wanted: std.AutoHashMapUnmanaged(i64, void) = .empty;
    try wanted.put(a, source, {});
    var rows = std.json.Array.init(a);
    var visitor = Occurrences{ .a = a, .owner = owner, .sources = &wanted, .rows = &rows };
    try walk(&visitor, spec, values, .null);
    if (rows.items.len == 0) return error.MissingComposition;
    return a.print("{s} · 来源 #{d}", .{ try text(rows.items[0], "path"), source });
}

/// All occurrences for a reverse traversal, or just the selected sources.
pub fn occurrencesOf(a: A, modules: anytype, snapshot: V, wanted: ?*const std.AutoHashMapUnmanaged(i64, void)) !V {
    var rows = std.json.Array.init(a);
    var visitor = Occurrences{ .a = a, .owner = 0, .sources = wanted, .rows = &rows };
    for ((try need(snapshot, "comps")).object.values()) |item| {
        const package = modules.manifest(try text(item, "plugin")) orelse return error.MissingPackage;
        visitor.owner = try j.id(try need(item, "id"));
        try walk(&visitor, try need(package, "schema"), try need(item, "values"), .null);
    }
    return .{ .array = rows };
}

/// A selected export is identified by its installed package and the stable
/// key inside it. The values and expected format borrow the normalized tree.
pub const Resource = struct {
    package: S,
    key: S,
    format: S,

    fn selected(node: V, value: V) !?Resource {
        const choice = try string(value);
        if (choice.len == 0) return null;
        const slash = std.mem.findScalar(u8, choice, '/') orelse return error.InvalidResource;
        const name = choice[0..slash];
        const key = choice[slash + 1 ..];
        if (!declaration.formatName(name) or !validKey(key)) return error.InvalidResource;
        return .{ .package = name, .key = key, .format = try text(node, "format") };
    }

    pub fn resolve(self: Resource, registry: anytype) !V {
        const manifest = registry.manifest(self.package) orelse return error.MissingPackage;
        const exports = get(manifest, "exports") orelse return error.MissingResource;
        const entry = get(exports, self.key) orelse return error.MissingResource;
        if (!eq(try text(entry, "format"), self.format)) return error.ResourceFormatMismatch;
        return entry;
    }
};

/// Inspect a checked declaration only. Most compositions have no resource
/// selectors, so edits to them need not walk the rows of the actual work.
pub fn hasResource(schema: V) bool {
    return containsKind(schema, .resource);
}

pub fn resources(a: A, schema: V, values: V) anyerror![]const Resource {
    if (!hasResource(schema)) return &.{};
    const Collector = struct {
        const wanted = Kind.resource;
        arena: A,
        entries: std.ArrayList(Resource) = .empty,

        fn visit(self: *@This(), t: Kind, node: V, value: V, _: V) !void {
            if (t != .resource) return;
            if (try Resource.selected(node, value)) |selection| try self.entries.append(self.arena, selection);
        }
    };
    var found = Collector{ .arena = a };
    try walk(&found, schema, values, .null);
    return found.entries.items;
}

/// Only collections declared as hierarchies must form a forest. Other local
/// links can legitimately point both ways. Walk iteratively for long chains.
pub fn verifyTrees(a: A, manifest: V, values: V, detail: *?S) !void {
    const published = get(manifest, "publish") orelse return;
    const Node = struct { parent: S, mark: enum { new, active, done } = .new };
    for (published.object.values()) |entry| {
        const field = try string(get(entry, "parent") orelse continue);
        const root = try text(entry, "path");
        const rows = try j.list(try need(values, root[1..]));
        var nodes: std.StringHashMapUnmanaged(Node) = .empty;
        for (rows) |row| try nodes.put(a, try text(row, "$id"), .{ .parent = try text(row, field) });
        var path: std.ArrayList(*Node) = .empty;
        for (rows) |row| {
            var key = try text(row, "$id");
            var from = key;
            path.clearRetainingCapacity();
            while (key.len > 0) {
                const node = nodes.getPtr(key) orelse return error.DanglingLocal;
                switch (node.mark) {
                    .done => break,
                    .active => {
                        detail.* = try a.print("{s}/@{s}/{s} · 上级 {s}", .{ root, from, field, key });
                        return error.HierarchyCycle;
                    },
                    .new => node.mark = .active,
                }
                try path.append(a, node);
                from = key;
                key = node.parent;
            }
            for (path.items) |node| node.mark = .done;
        }
    }
}

/// Verify every normalized connection, including action arguments that the
/// plugin may never read. Absolute member sources belong to the composition.
pub fn verifyLinks(a: A, spec: V, input: V, logic: V, snapshot: V, modules: anytype) anyerror!void {
    return verifyLinksAt(a, spec, input, logic, snapshot, modules, null);
}

pub fn verifyLinksAt(a: A, spec: V, input: V, logic: V, snapshot: V, modules: anytype, detail: ?*?S) anyerror!void {
    var diagnostic = Diagnostic{ .issue = .{ .a = a }, .detail = detail };
    const Links = struct {
        rows: RowIndices,
        diagnostic: *Diagnostic,
        registry: @TypeOf(modules),
        root: V,
        state: V,
        catalogs: std.AutoHashMapUnmanaged(i64, std.StringHashMapUnmanaged(Directory)) = .empty,

        const Directory = struct { rows: V, publisher: i64 };

        // A table of consumers may refer to the same upstream catalog
        // thousands of times. Resolve the chain just once per check.
        fn publishedRows(self: *@This(), id: i64, collection: S) !Directory {
            const entry = try self.catalogs.getOrPut(self.rows.a, id);
            if (!entry.found_existing) entry.value_ptr.* = .empty;
            const slot = try entry.value_ptr.getOrPut(self.rows.a, collection);
            if (!slot.found_existing) {
                const result = try Catalog.resolve(self.rows.a, self.state, self.registry, id, collection);
                slot.value_ptr.* = .{ .rows = result.rows, .publisher = result.id };
            }
            return slot.value_ptr.*;
        }

        fn visit(self: *@This(), t: Kind, node: V, value: V, siblings: V) !void {
            if (t == .local) return;
            if (t == .resource) {
                if (try Resource.selected(node, value)) |selection| _ = try selection.resolve(self.registry);
                return;
            }
            const id = if (t == .member) blk: {
                if ((try string(value)).len == 0) return;
                const ref = try sourceField(self.root, siblings, try text(node, "source"));
                break :blk try j.id(ref);
            } else try integer(value);
            if (id == 0) return;
            errdefer {
                self.diagnostic.source = id;
                if (t == .member) self.diagnostic.member = value.string;
            }
            if (t == .asset) {
                const assets = try need(self.state, "assets");
                const asset = get(assets, try j.key(self.rows.a, id)) orelse return error.MissingAsset;
                if (asset == .null) return error.MissingAsset;
                return;
            }
            if (t == .ref) {
                const source = try j.comp(self.rows.a, self.state, id);
                const manifest = self.registry.manifest(try text(source, "plugin")) orelse return error.MissingPackage;
                const projection = try text(manifest, "projection");
                if (!j.has(try need(node, "format"), projection)) return error.ProjectionMismatch;
                return;
            }
            const catalog = try self.publishedRows(id, try text(node, "collection"));
            _ = try self.rows.lookup(catalog.rows, try string(value)) orelse {
                self.diagnostic.publisher = catalog.publisher;
                self.diagnostic.candidates = catalog.rows;
                return error.DanglingMember;
            };
        }
    };
    var links = Links{ .rows = .{ .a = a }, .registry = modules, .root = logic, .state = snapshot, .diagnostic = &diagnostic };
    walk(&links, spec, input, .null) catch |err| {
        diagnostic.report(err);
        return err;
    };
}

fn parse(a: A, json: S) !V {
    return std.json.parseFromSliceLeaky(V, a, json, .{});
}

const expect = std.testing.expect;
const expectError = std.testing.expectError;

test "value diagnostics preserve identity, exact integer bounds and escaped invalid fields" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const spec = try parse(a,
        \\{"type":"object","fields":{"units":{"type":"array","identity":true,"items":{
        \\ "type":"object","fields":{"n":{"type":"integer","max":9007199254740993}}}}}}
    );
    try check(spec);
    var detail: ?S = null;
    const excess = try parse(a,
        \\{"units":[{"$id":"x"},{"$id":"y","n":9007199254740994}]}
    );
    try expectError(error.AboveMaximum, normalizeAt(a, spec, excess, null, &detail));
    try std.testing.expectEqualStrings("/units/@y/n · 最多 9007199254740993", detail.?);
    detail = null;
    const unknown = try parse(a,
        \\{"units":[{"$id":"y","a~/":1}]}
    );
    try expectError(error.UnknownField, normalizeAt(a, spec, unknown, null, &detail));
    try std.testing.expectEqualStrings("/units/@y/a~0~1 · 可用字段 n", detail.?);
    detail = null;
    _ = try normalizeAt(a, spec, null, null, &detail);
    try expect(detail == null);
}

test "numeric metadata remains in the schema, partial objects use field defaults" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const schema = try parse(a,
        \\{"type":"object","fields":{
        \\  "level":{"type":"number","min":-30,"max":30,"default":2.5,"unit":"u","neutral":0,
        \\    "display":{"decimals":2,"plus":true,"sensitivity":0.1,"style":"plain"}},
        \\  "enabled":{"type":"boolean"},
        \\  "panel":{"type":"object","fields":{
        \\    "name":{"type":"string","enum":["north","south"],"default":"north"},
        \\    "count":{"type":"integer","default":3.0}}}}}
    );
    try check(schema);
    const default = try normalize(a, schema, null);
    try expect((try need(default, "level")).float == 2.5 and !try flag(default, "enabled"));
    const input = try parse(a,
        \\{"panel":{"name":"south"},"level":-30}
    );
    const values = try normalize(a, schema, input);
    const panel = try need(values, "panel");
    try expect(values.object.count() == 3 and (try need(values, "level")).integer == -30);
    try expect(eq(try text(panel, "name"), "south") and (try need(panel, "count")).integer == 3);
    try expectError(error.UnknownField, normalize(a, schema, try parse(a, "{\"display\":{}}")));
    try expectError(error.NotInEnum, normalize(a, schema, try parse(a, "{\"panel\":{\"name\":\"east\"}}")));
    try expectError(error.ExpectedBoolean, normalize(a, schema, try parse(a, "{\"enabled\":1}")));
    try expectError(error.ExpectedNumber, normalize(a, schema, try parse(a, "{\"level\":null}")));
    try expectError(error.BelowMinimum, normalize(a, schema, try parse(a, "{\"level\":-31}")));
    try expectError(error.AboveMaximum, normalize(a, schema, try parse(a, "{\"level\":31}")));
}

test "nested references preserve each format declaration, ignoring zero and assets" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const schema = try parse(a,
        \\{"type":"object","fields":{
        \\  "main":{"type":"ref","format":"data.main","required":true},
        \\  "links":{"type":"array","items":{"type":"ref","format":["data.a","data.b"]}},
        \\  "file":{"type":"asset"},"selected":{"type":"member","source":"/main","collection":"rows"}}}
    );
    try check(schema);
    const input = try parse(a,
        \\{"main":7,"links":[0,8,7],"file":9,"selected":"key"}
    );
    const values = try normalize(a, schema, input);
    const refs = try references(a, schema, values);
    try expect(refs.len == 3 and refs[0].id == 7 and refs[1].id == 8 and refs[2].id == 7);
    try expect(eq(refs[0].formats.string, "data.main"));
    try expect(eq(refs[1].formats.array.items[1].string, "data.b"));
    try expectError(error.RequiredReference, normalize(a, schema, null));
    try expectError(error.InvalidReferenceId, normalize(a, schema, try parse(a, "{\"main\":-1}")));
    try expectError(error.InvalidReferenceId, normalize(a, schema, try parse(a, "{\"main\":9007199254740992}")));
}

test "identity is local to the array, generated once and preserved on reorder" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const schema = try parse(a,
        \\{"type":"object","fields":{
        \\  "selected":{"type":"local","target":"/rows"},
        \\  "rows":{"type":"array","identity":true,"label":"name","minItems":1,"maxItems":3,
        \\    "items":{"type":"object","fields":{"name":{"type":"string"}}}},
        \\  "points":{"type":"array","items":{"type":"object","fields":{}}}}}
    );
    try check(schema);
    const input = try parse(a,
        \\{"rows":[{"$id":"rk_0","name":"first"},{},{}],"selected":"rk_0","points":[{}]}
    );
    const values = try normalize(a, schema, input);
    const rows = (try need(values, "rows")).array.items;
    const key = try text(rows[1], "$id");
    try expect(validKey(key) and !eq(key, try text(rows[2], "$id")));
    try expect(get((try need(input, "rows")).array.items[1], "$id") == null);
    try expect(get((try need(values, "points")).array.items[0], "$id") == null);
    std.mem.swap(V, &rows[0], &rows[1]);
    const reordered = (try need(try normalize(a, schema, values), "rows")).array.items;
    try expect(eq(try text(reordered[0], "$id"), key) and eq(try text(reordered[1], "$id"), "rk_0"));
    try expectError(error.DuplicateRowKey, normalize(a, schema, try parse(a,
        \\{"rows":[{"$id":"a"},{"$id":"a"}]}
    )));
    try expectError(error.InvalidRowKey, normalize(a, schema, try parse(a,
        \\{"rows":[{"$id":"x/y"}]}
    )));
    try expectError(error.UnknownField, normalize(a, schema, try parse(a,
        \\{"rows":[{}],"points":[{"$id":"no"}]}
    )));
    try expectError(error.DanglingLocal, normalize(a, schema, try parse(a,
        \\{"rows":[{"$id":"a"}],"selected":"b"}
    )));
    try expectError(error.ArrayLengthOutOfBounds, normalize(a, schema, null));
    try expectError(error.ArrayLengthOutOfBounds, normalize(a, schema, try parse(a,
        \\{"rows":[{},{},{},{}]}
    )));
}

test "action selectors follow the target composition and the chosen parent" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const schema = try parse(a,
        \\{"type":"object","fields":{
        \\ "source":{"type":"ref","format":"data.feed"},
        \\ "rows":{"type":"array","identity":true,"items":{"type":"object","fields":{
        \\   "children":{"type":"array","identity":true,"items":{"type":"object","fields":{}}}
        \\ }}}}}
    );
    const args = try parse(a,
        \\{"type":"object","fields":{
        \\ "child":{"type":"local","target":"/rows/{row}/children","required":true},
        \\ "row":{"type":"local","target":"/rows"},
        \\ "item":{"type":"member","source":"/source","collection":"items"},
        \\ "other":{"type":"ref","format":"data.other"},
        \\ "selection":{"type":"member","source":"other","collection":"items"}}}
    );
    try check(schema);
    try checkArgs(args, schema);
    const values = try normalize(a, schema, try parse(a,
        \\{"rows":[{"$id":"r","children":[{"$id":"x"}]},{"$id":"s","children":[{"$id":"r"}]}],"source":12}
    ));
    _ = try normalizeArgs(a, args, try parse(a,
        \\{"row":"r","child":"x","item":"external","other":15,"selection":"another"}
    ), values);
    try expectError(error.DanglingLocal, normalizeArgs(a, args, try parse(a,
        \\{"row":"s","child":"x"}
    ), values));
    try expectError(error.RequiredSelection, normalizeArgs(a, args, null, values));
    try expectError(error.DisconnectedMember, normalizeArgs(a, args, try parse(a,
        \\{"row":"s","child":"r","selection":"orphan"}
    ), values));
}

test "schema rejects invalid declarations and defaults before installation" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const cases = [_]struct { anyerror, S }{
        .{ error.ExpectedObjectSchema, "{\"type\":\"number\"}" },
        .{ error.InvalidFieldName, "{\"type\":\"object\",\"fields\":{\"$id\":{\"type\":\"string\"}}}" },
        .{ error.DuplicateChoice, "{\"type\":\"object\",\"fields\":{\"k\":{\"type\":\"string\",\"enum\":[\"a\",\"a\"]}}}" },
        .{ error.NotInEnum, "{\"type\":\"object\",\"fields\":{\"k\":{\"type\":\"string\",\"enum\":[\"a\"],\"default\":\"b\"}}}" },
        .{ error.InvalidBounds, "{\"type\":\"object\",\"fields\":{\"k\":{\"type\":\"integer\",\"min\":0.1,\"max\":0.9}}}" },
        .{ error.ExpectedObjectRows, "{\"type\":\"object\",\"fields\":{\"k\":{\"type\":\"array\",\"items\":{\"type\":\"number\"},\"identity\":true}}}" },
        .{ error.DuplicateChoice, "{\"type\":\"object\",\"fields\":{\"k\":{\"type\":\"ref\",\"format\":[\"a\",\"a\"]}}}" },
        .{ error.InvalidMemberSource, "{\"type\":\"object\",\"fields\":{\"k\":{\"type\":\"member\",\"collection\":\"r\",\"source\":\"k\"}}}" },
        .{ error.InvalidTarget, "{\"type\":\"object\",\"fields\":{\"k\":{\"type\":\"local\",\"target\":\"/k\"}}}" },
        .{ error.UnknownSchemaProperty, "{\"type\":\"object\",\"fields\":{\"k\":{\"type\":\"string\",\"unit\":\"u\"}}}" },
        .{ error.ExpectedNumber, "{\"type\":\"object\",\"fields\":{\"k\":{\"type\":\"number\",\"neutral\":\"0\"}}}" },
        .{ error.ExpectedInteger, "{\"type\":\"object\",\"fields\":{\"k\":{\"type\":\"integer\",\"neutral\":1.5}}}" },
        .{ error.AboveMaximum, "{\"type\":\"object\",\"fields\":{\"k\":{\"type\":\"number\",\"max\":1,\"neutral\":2}}}" },
        .{ error.InvalidDecimals, "{\"type\":\"object\",\"fields\":{\"k\":{\"type\":\"number\",\"display\":{\"decimals\":16}}}}" },
        .{ error.InvalidSensitivity, "{\"type\":\"object\",\"fields\":{\"k\":{\"type\":\"number\",\"display\":{\"sensitivity\":0}}}}" },
        .{ error.ExpectedBoolean, "{\"type\":\"object\",\"fields\":{\"k\":{\"type\":\"number\",\"display\":{\"plus\":1}}}}" },
        .{ error.ExpectedString, "{\"type\":\"object\",\"fields\":{\"k\":{\"type\":\"number\",\"display\":{\"style\":1}}}}" },
    };
    for (cases) |case| try expectError(case[0], check(try parse(a, case[1])));
}

test "i64 bounds are exact, overflowing integral floats and non-finite numbers are rejected" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const schema = try parse(a,
        \\{"type":"object","fields":{"n":{"type":"integer","min":9007199254740993}}}
    );
    try check(schema);
    _ = try normalize(a, schema, try parse(a, "{\"n\":9223372036854775807}"));
    try expectError(error.ExpectedInteger, normalize(a, schema, try parse(a, "{\"n\":9223372036854775808.0}")));
    try expectError(error.BelowMinimum, normalize(a, schema, try parse(a, "{\"n\":9007199254740992}")));
    try expectError(error.ExpectedNumber, number(.{ .float = std.math.nan(f64) }));
    try expectError(error.ExpectedNumber, number(.{ .float = std.math.inf(f64) }));
}

test "verify every link against the snapshot and the projection's actual public collection" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const Modules = struct {
        producer: V,
        projection: V,

        pub fn manifest(self: *const @This(), name: S) ?V {
            return if (eq(name, "lab.source")) self.producer else null;
        }
        pub fn format(self: *const @This(), name: S) ?V {
            return if (eq(name, "lab.measure")) self.projection else null;
        }
    };
    var modules = Modules{
        .producer = try parse(a,
            \\{"projection":"lab.measure","publish":{"stations":{"path":"/rows"}},
            \\ "schema":{"type":"object","fields":{"rows":{"type":"array","identity":true,
            \\ "items":{"type":"object","fields":{}}}}}}
        ),
        .projection = try parse(a,
            \\{"collections":{"stations":{"title":"Stations"}}}
        ),
    };
    const snapshot = try parse(a,
        \\{"comps":{"1":{"plugin":"lab.source","values":{"rows":[{"$id":"north"}],
        \\ "stations":[{"$id":"private"}]}}},"assets":{"2":{"id":2}}}
    );
    const schema = try parse(a,
        \\{"type":"object","fields":{"source":{"type":"ref","format":["lab.raw","lab.measure"]},
        \\ "station":{"type":"member","source":"source","collection":"stations"},
        \\ "files":{"type":"array","items":{"type":"asset"}}}}
    );
    try check(schema);
    const values = try normalize(a, schema, try parse(a,
        \\{"source":1,"station":"north","files":[0,2]}
    ));
    try verifyLinks(a, schema, values, values, snapshot, &modules);
    const args = try parse(a,
        \\{"type":"object","fields":{"station":{"type":"member","source":"/source","collection":"stations"},
        \\ "unused":{"type":"ref","format":"lab.other"}}}
    );
    try checkArgs(args, schema);
    const selected = try normalizeArgs(a, args, try parse(a, "{\"station\":\"north\"}"), values);
    try verifyLinks(a, args, selected, values, snapshot, &modules);
    const private = try normalizeArgs(a, args, try parse(a, "{\"station\":\"private\"}"), values);
    try expectError(error.DanglingMember, verifyLinks(a, args, private, values, snapshot, &modules));
    var issue: ?S = null;
    try expectError(error.DanglingMember, verifyLinksAt(a, args, private, values, snapshot, &modules, &issue));
    try std.testing.expectEqualStrings("/station · 来源 #1 · 成员 private · 可选 north", issue.?);
    const mismatch = try normalizeArgs(a, args, try parse(a, "{\"unused\":1}"), values);
    try expectError(error.ProjectionMismatch, verifyLinks(a, args, mismatch, values, snapshot, &modules));
    const missing = try normalizeArgs(a, args, try parse(a, "{\"unused\":8}"), values);
    try expectError(error.MissingComposition, verifyLinks(a, args, missing, values, snapshot, &modules));
    const bad_asset = try normalize(a, schema, try parse(a, "{\"files\":[0,3]}"));
    try expectError(error.MissingAsset, verifyLinks(a, schema, bad_asset, bad_asset, snapshot, &modules));
    const projection = modules.projection;
    modules.projection = j.empty;
    try expectError(error.MissingCollection, verifyLinks(a, schema, values, values, snapshot, &modules));
    modules.projection = projection;
    const publish = try need(modules.producer, "publish");
    var mapping = try need(publish, "stations");
    try mapping.object.put(a, "path", j.string("/rows/0"));
    try expectError(error.InvalidPublication, verifyLinks(a, schema, values, values, snapshot, &modules));
    try modules.producer.object.put(a, "publish", j.empty);
    try expectError(error.UnpublishedCollection, verifyLinks(a, schema, values, values, snapshot, &modules));
}

test "typed resource discovery and validation use package and export key, not the displayed title" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const Registry = struct {
        provider: V,
        pub fn manifest(self: *const @This(), name: S) ?V {
            return if (eq(name, "lab.banks")) self.provider else null;
        }
        pub fn format(_: *const @This(), _: S) ?V {
            return null;
        }
    };
    const registry = Registry{ .provider = try parse(a,
        \\{"exports":{"one":{"format":"lab.bank","title":"Bank"},"other":{"format":"lab.model","title":"Bank"}}}
    ) };
    const schema = try parse(a,
        \\{"type":"object","fields":{"singers":{"type":"array","items":{"type":"object",
        \\ "fields":{"bank":{"type":"resource","format":"lab.bank","required":true}}}},
        \\ "optional":{"type":"resource","format":"lab.bank"},"ordinary":{"type":"string"}}}
    );
    try check(schema);
    try expect(hasResource(try need(try need(schema, "fields"), "singers")));
    const plain = try parse(a,
        \\{"type":"object","fields":{"title":{"type":"string","default":"resource"}}}
    );
    try expect(!hasResource(plain));
    try expect((try resources(a, plain, .null)).len == 0);
    const empty = try normalize(a, schema, null);
    try expect((try resources(a, schema, empty)).len == 0);
    const values = try normalize(a, schema, try parse(a,
        \\{"singers":[{"bank":"lab.banks/one"}],"ordinary":"lab.banks/other"}
    ));
    const chosen = try resources(a, schema, values);
    try expect(chosen.len == 1 and eq(chosen[0].package, "lab.banks") and
        eq(chosen[0].key, "one") and eq(chosen[0].format, "lab.bank"));
    try verifyLinks(a, schema, values, values, .null, &registry);
    try expectError(error.RequiredSelection, normalize(a, schema, try parse(a,
        \\{"singers":[{}]}
    )));
    try expectError(error.InvalidResource, normalize(a, schema, try parse(a,
        \\{"optional":"lab.banks/two/one"}
    )));
    for ([_]struct { S, anyerror }{
        .{ "lab.banks/other", error.ResourceFormatMismatch },
        .{ "lab.banks/Bank", error.MissingResource },
        .{ "other.banks/one", error.MissingPackage },
    }) |case| {
        var input = j.empty;
        try input.object.put(a, "optional", j.string(case[0]));
        const bad = try normalize(a, schema, input);
        try expectError(case[1], verifyLinks(a, schema, bad, bad, .null, &registry));
    }
}
