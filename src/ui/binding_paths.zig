//! Expand schema paths into concrete targets in this frame's selection.
//! Keyed rows, positional arrays and local selectors each have their own path rules.
const std = @import("std");
const Allocator = std.mem.Allocator;
const bindings = @import("bindings.zig");
const Logic = bindings.Logic;
const Field = bindings.Field;
const Str = bindings.Str;
const Value = bindings.Value;

/// The owner lends an immutable lookup for one draw. Mutable action
/// arguments and preview arrays may not belong to this snapshot.
pub const Index = struct {
    ptr: *const anyopaque,
    has: *const fn (*const anyopaque, []const Value) bool,
    find: *const fn (*const anyopaque, []const Value, Str) ?usize,

    pub fn borrow(source: anytype) ?Index {
        const dir = source orelse return null;
        const T = @TypeOf(dir.*);
        return .{ .ptr = dir, .has = T.has, .find = T.find };
    }
};

pub fn forArray(source: ?Index, items: []const Value) ?Index {
    const table = source orelse return null;
    return if (table.has(table.ptr, items)) table else null;
}

pub const Target = struct {
    path: Str,
    value: Value,
    // Selected descendants are scoped to this specific parent and row.
    dependents: []const Str = &.{},
};

pub const LocalIssue = enum { none, unset_parent, mixed_parents, missing_parent, no_source, mixed_sources };

pub fn eq(a: Str, b: Str) bool {
    return std.mem.eql(u8, a, b);
}

pub fn get(v: Value, name: Str) ?Value {
    return if (v == .object) v.object.get(name) else null;
}

pub fn text(v: Value, name: Str, fallback: Str) Str {
    const x = get(v, name) orelse return fallback;
    return if (x == .string) x.string else fallback;
}

pub fn identity(v: Value) bool {
    const flag = get(v, "identity") orelse return false;
    return flag == .bool and flag.bool and eq(text(v, "type", ""), "array");
}

pub fn rowKey(row: Value) !Str {
    const key = text(row, "$id", "");
    try checkKey(key);
    return key;
}

pub fn checkKey(key: Str) !void {
    if (key.len == 0 or key.len > 64) return error.InvalidKey;
    for (key) |c| {
        if (!std.ascii.isAlphanumeric(c) and c != '-' and c != '_') return error.InvalidKey;
    }
}

/// Each expansion carries the concrete paths that belong to the observed
/// values. Neither a draft nor the final patch consults the current selection.
pub const Scope = struct {
    schema: Value,
    targets: []const Target,
    index: ?Index,

    pub fn child(self: Scope, a: Allocator, name: Str) !Scope {
        const fields = get(self.schema, "fields");
        const schema = if (fields) |defs|
            get(defs, name) orelse return error.InvalidPath
        else
            get(self.schema, "items") orelse return error.InvalidPath;
        const index = if (fields == null) blk: {
            if (identity(self.schema) or name.len == 0 or (name.len > 1 and name[0] == '0')) return error.InvalidPath;
            for (name) |c| if (!std.ascii.isDigit(c)) return error.InvalidPath;
            break :blk std.fmt.parseInt(usize, name, 10) catch return error.InvalidPath;
        } else null;
        const children = try a.alloc(Target, self.targets.len);
        for (children, self.targets) |*out, parent| {
            const value = if (index) |i| blk: {
                if (parent.value != .array or i >= parent.value.array.items.len) return error.MissingTarget;
                break :blk parent.value.array.items[i];
            } else get(parent.value, name) orelse return error.MissingField;
            out.* = .{ .path = try std.fmt.allocPrint(a, "{s}/{s}", .{ parent.path, name }), .value = value };
        }
        return .{ .schema = schema, .targets = children, .index = self.index };
    }

    pub fn rows(self: Scope, a: Allocator, keys: []const Str) !Scope {
        if (!identity(self.schema)) return error.InvalidPath;
        const items = get(self.schema, "items") orelse return error.InvalidPath;
        const targets = try a.alloc(Target, self.targets.len * keys.len);
        var i: usize = 0;
        for (self.targets) |parent| {
            const selection = try select(a, parent.value, keys, self.index);
            for (keys, selection) |key, row| {
                targets[i] = .{ .path = try std.fmt.allocPrint(a, "{s}/@{s}", .{ parent.path, key }), .value = row };
                i += 1;
            }
        }
        return .{ .schema = items, .targets = targets, .index = self.index };
    }
};

pub fn resolve(a: Allocator, source: Logic, path: Str, selected_path: Str, keys: []const Str) !?Scope {
    const root = try a.alloc(Target, 1);
    root[0] = .{ .path = "", .value = source.values };
    var scope = Scope{ .schema = source.schema, .targets = root, .index = source.index };
    if (path.len == 0) return scope;
    if (path[0] != '/') return error.InvalidPath;
    var parts = std.mem.splitScalar(u8, path[1..], '/');
    while (parts.next()) |part| {
        if (part.len == 0) return error.InvalidPath;
        if (!identity(scope.schema)) {
            scope = try scope.child(a, part);
        } else if (eq(part, "@")) {
            if (keys.len == 0 or scope.targets.len != 1) return null;
            const list = scope.targets[0].path;
            if (eq(selected_path, list)) {
                scope = try scope.rows(a, keys);
            } else {
                // Choosing /tracks/@piano/clips retains a concrete parent.
                // Never expand it by a child key, list position or label.
                const parent = ancestorKey(selected_path, list) orelse return null;
                scope = try scope.rows(a, &.{parent});
            }
        } else {
            if (part[0] != '@') return error.InvalidPath;
            scope = try scope.rows(a, &.{part[1..]});
        }
    }
    return scope;
}

/// A deeper list selection stores every ancestor in its concrete path.
pub fn ancestorKey(selected_path: Str, list_path: Str) ?Str {
    if (!std.mem.startsWith(u8, selected_path, list_path)) return null;
    const rest = selected_path[list_path.len..];
    if (!std.mem.startsWith(u8, rest, "/@")) return null;
    const end = std.mem.findScalarPos(u8, rest, 2, '/') orelse return null;
    const key = rest[2..end];
    checkKey(key) catch return null;
    return key;
}

/// The number of rows without building labels for them. Null when a parent
/// list still waits for its selection.
pub fn rowCount(a: Allocator, source: Logic, path: Str, selected_path: Str, keys: []const Str) !?usize {
    const scope = try resolve(a, source, path, selected_path, keys) orelse return null;
    if (scope.targets.len != 1 or scope.targets[0].value != .array) return null;
    return scope.targets[0].value.array.items.len;
}

fn select(a: Allocator, list: Value, keys: []const Str, source: ?Index) ![]const Value {
    if (list != .array) return error.InvalidValue;
    var wanted: std.StringHashMapUnmanaged(usize) = .empty;
    defer wanted.deinit(a);
    for (keys, 0..) |key, index| {
        const entry = try wanted.getOrPut(a, key);
        if (entry.found_existing) return error.DuplicateKey;
        entry.value_ptr.* = index;
    }
    const selected = try a.alloc(Value, keys.len);
    if (forArray(source, list.array.items)) |idx| {
        for (selected, keys) |*item, key| {
            const i = idx.find(idx.ptr, list.array.items, key) orelse return error.MissingTarget;
            item.* = list.array.items[i];
        }
        return selected;
    }
    @memset(selected, .null);
    for (list.array.items) |row| {
        const index = wanted.get(try rowKey(row)) orelse continue;
        if (selected[index] != .null) return error.DuplicateKey;
        selected[index] = row;
    }
    for (selected) |row| if (row == .null) return error.MissingTarget;
    return selected;
}

/// An unset prerequisite or two parents pointing to different local lists
/// cannot supply a shared menu. Never resolve against an unrelated parent.
fn localTarget(a: Allocator, path: Str, parents: []const Target, issue: *LocalIssue) !Str {
    if (std.mem.findScalar(u8, path, '{') == null) return path;
    var result: std.ArrayList(u8) = .empty;
    var parts = std.mem.splitScalar(u8, path, '/');
    while (parts.next()) |part| {
        if (part.len == 0) continue;
        try result.append(a, '/');
        if (part[0] == '{' and part[part.len - 1] == '}' and part.len > 2) {
            const selector = part[1 .. part.len - 1];
            const key = text(parents[0].value, selector, "");
            for (parents[1..]) |other| if (!eq(key, text(other.value, selector, ""))) {
                issue.* = .mixed_parents;
                return "";
            };
            if (key.len == 0) {
                issue.* = .unset_parent;
                return "";
            }
            try checkKey(key);
            try result.append(a, '@');
            try result.appendSlice(a, key);
        } else try result.appendSlice(a, part);
    }
    return result.items;
}

pub fn bindParent(a: Allocator, field: *Field, spec: Value, parent: Scope) !void {
    const ref = eq(field.type_name, "ref");
    if (!ref) {
        const target = text(spec, "target", "");
        // A validated local path lists ancestors in order. The last one
        // points back to the preceding selectors through its own target.
        var parts = std.mem.tokenizeScalar(u8, target, '/');
        while (parts.next()) |part| {
            if (part.len > 2 and part[0] == '{' and part[part.len - 1] == '}')
                field.prerequisite = part[1 .. part.len - 1];
        }
        field.target = try localTarget(a, target, parent.targets, &field.local_issue);
    }
    const peers = get(parent.schema, "fields") orelse return;
    if (peers != .object) return error.InvalidSchema;
    const placeholder = try a.print("{{{s}}}", .{field.name});
    var descendants: std.ArrayList(Str) = .empty;
    for (peers.object.keys(), peers.object.values()) |key, peer| {
        if (ref) {
            if (eq(text(peer, "type", ""), "member") and eq(text(peer, "source", ""), field.name))
                try descendants.append(a, key);
            continue;
        }
        if (!eq(text(peer, "type", ""), "local")) continue;
        // The validated target includes every ancestor, even if intermediate
        // fields have the same names or individual keys occur in other rows.
        var parts = std.mem.tokenizeScalar(u8, text(peer, "target", ""), '/');
        while (parts.next()) |part| if (eq(part, placeholder)) {
            try descendants.append(a, key);
            break;
        };
    }
    if (descendants.items.len == 0) return;
    const targets = try a.dupe(Target, field.targets);
    for (targets, parent.targets) |*target, siblings| {
        var selected: std.ArrayList(Str) = .empty;
        for (descendants.items) |dep| {
            if (text(siblings.value, dep, "").len != 0)
                try selected.append(a, try a.print("{s}/{s}", .{ siblings.path, dep }));
        }
        target.dependents = selected.items;
    }
    field.targets = targets;
}

fn usesSource(spec: Value, source: Str) bool {
    if (get(spec, "fields")) |fields| {
        for (fields.object.values()) |child| if (usesSource(child, source)) return true;
    } else if (get(spec, "items")) |item| return usesSource(item, source);
    return eq(text(spec, "type", ""), "member") and eq(text(spec, "source", ""), source);
}

pub fn memberPaths(a: Allocator, spec: Value, value: Value, path: Str, source: Str, paths: *std.ArrayList(Str)) anyerror!void {
    if (get(spec, "fields")) |fields| {
        for (fields.object.keys(), fields.object.values()) |key, child| {
            if (!usesSource(child, source)) continue;
            const item = get(value, key) orelse return error.MissingField;
            try memberPaths(a, child, item, try a.print("{s}/{s}", .{ path, key }), source, paths);
        }
    } else if (get(spec, "items")) |item| {
        for (value.array.items, 0..) |row, index| {
            const next = if (identity(spec)) try a.print("{s}/@{s}", .{ path, try rowKey(row) }) else try a.print("{s}/{d}", .{ path, index });
            try memberPaths(a, item, row, next, source, paths);
        }
    } else if (value == .string and value.string.len != 0) try paths.append(a, path);
}
