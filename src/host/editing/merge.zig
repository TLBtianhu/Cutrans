//! JSON operations for a single transaction arena. The caller normalizes
//! proposals before merging and validates the entire merged graph afterwards.
//! Immutable strings and unmodified parts of a merge may share input storage.
const std = @import("std");
const A = std.mem.Allocator;
const V = std.json.Value;
const Str = []const u8;
const Buffer = std.ArrayList(u8);
const Directory = @import("row_index.zig").Directory;
const max_depth = 512;
const sameStorage = @import("../validator/schema.zig").sameStorage;

fn same(x: Str, y: Str) bool {
    return std.mem.eql(u8, x, y);
}

fn get(value: V, key: Str) V {
    return if (value == .object) value.object.get(key) orelse .null else .null;
}

fn str(value: V, key: Str) Str {
    const v = get(value, key);
    return if (v == .string) v.string else "";
}

fn keyed(schema: V) bool {
    const flag = get(schema, "identity");
    return flag == .bool and flag.bool;
}

fn validKey(key: Str) bool {
    if (key.len == 0 or key.len > 64) return false;
    for (key) |ch| if (!std.ascii.isAlphanumeric(ch) and ch != '-' and ch != '_') return false;
    return true;
}

fn intEqualFloat(i: i64, f: f64) bool {
    return f >= -0x1p63 and f < 0x1p63 and @trunc(f) == f and @as(i64, @intFromFloat(f)) == i;
}

/// Object order is immaterial. Booleans are never numbers. Do not round a
/// large integer through f64 just to compare the two JSON number encodings.
pub fn equal(a: V, b: V) bool {
    if (a == .integer and b == .float) return intEqualFloat(a.integer, b.float);
    if (a == .float and b == .integer) return intEqualFloat(b.integer, a.float);
    if (std.meta.activeTag(a) != std.meta.activeTag(b)) return false;
    if (sameStorage(a, b)) return true;
    switch (a) {
        .null => return true,
        .bool => return a.bool == b.bool,
        .integer => return a.integer == b.integer,
        .float => return a.float == b.float,
        .string => return same(a.string, b.string),
        .number_string => return same(a.number_string, b.number_string),
        .object => {
            if (a.object.count() != b.object.count()) return false;
            for (a.object.keys(), a.object.values()) |k, v| {
                if (!equal(v, b.object.get(k) orelse return false)) return false;
            }
        },
        .array => {
            if (a.array.items.len != b.array.items.len) return false;
            for (a.array.items, b.array.items) |l, r| if (!equal(l, r)) return false;
        },
    }
    return true;
}

fn copy(a: A, v: V, depth: usize) anyerror!V {
    if (depth > max_depth) return error.TooDeep;
    switch (v) {
        .object => {
            var out = try v.object.clone(a);
            for (out.values()) |*child| child.* = try copy(a, child.*, depth + 1);
            return .{ .object = out };
        },
        .array => {
            var out = try std.json.Array.initCapacity(a, v.array.items.len);
            for (v.array.items) |child| out.appendAssumeCapacity(try copy(a, child, depth + 1));
            return .{ .array = out };
        },
        .float => if (!std.math.isFinite(v.float)) return error.InvalidNumber,
        else => {},
    }
    return v;
}

// Decode exactly once: "~01" denotes a literal "~1".
fn tokens(a: A, path: Str) ![]const Str {
    if (path.len == 0) return &.{};
    if (path[0] != '/') return error.InvalidPointer;
    var result: std.ArrayList(Str) = .empty;
    var it = std.mem.splitScalar(u8, path[1..], '/');
    while (it.next()) |key| {
        if (result.items.len == max_depth) return error.TooDeep;
        if (std.mem.findScalar(u8, key, '~') == null) {
            try result.append(a, key);
            continue;
        }
        var out: Buffer = .empty;
        var i: usize = 0;
        while (i < key.len) : (i += 1) {
            if (key[i] != '~') {
                try out.append(a, key[i]);
                continue;
            }
            i += 1;
            if (i == key.len) return error.InvalidPointer;
            try out.append(a, switch (key[i]) {
                '0' => '~',
                '1' => '/',
                else => return error.InvalidPointer,
            });
        }
        try result.append(a, out.items);
    }
    return result.items;
}

fn position(items: []const V, key: Str, insert: bool, index: ?Directory.Index) !usize {
    if (key.len == 0) return error.InvalidIndex;
    if (key[0] == '@') {
        if (insert or !validKey(key[1..])) return error.InvalidRowKey;
        if (index) |bound| return bound.find(key[1..]) orelse error.PathNotFound;
        var found: ?usize = null;
        for (items, 0..) |row, i| {
            if (!same(str(row, "$id"), key[1..])) continue;
            if (found != null) return error.DuplicateRowKey;
            found = i;
        }
        return found orelse error.PathNotFound;
    }
    if (insert and same(key, "-")) return items.len;
    if (key.len > 1 and key[0] == '0') return error.InvalidIndex;
    for (key) |ch| if (!std.ascii.isDigit(ch)) return error.InvalidIndex;
    const i = std.fmt.parseInt(usize, key, 10) catch return error.InvalidIndex;
    if (i > items.len or (i == items.len and !insert)) return error.PathNotFound;
    return i;
}

fn appendToken(a: A, out: *Buffer, key: Str) !void {
    try out.append(a, '/');
    for (key) |ch| switch (ch) {
        '/' => try out.appendSlice(a, "~1"),
        '~' => try out.appendSlice(a, "~0"),
        else => try out.append(a, ch),
    };
}

// A batch edits only its own containers. Track the backing storage rather
// than a path or a slot, since rows can move or be replaced between patches.
const Detached = std.AutoHashMapUnmanaged(usize, void);
fn detach(a: A, owned: *Detached, value: *V) !void {
    switch (value.*) {
        .object => |*obj| {
            if (obj.count() != 0 and owned.contains(@intFromPtr(obj.values().ptr))) return;
            obj.* = try obj.clone(a);
            if (obj.count() != 0) try owned.put(a, @intFromPtr(obj.values().ptr), {});
        },
        .array => |*arr| {
            if (arr.items.len != 0 and owned.contains(@intFromPtr(arr.items.ptr))) return;
            var out = try std.json.Array.initCapacity(a, arr.items.len);
            out.appendSliceAssumeCapacity(arr.items);
            arr.* = out;
            if (out.items.len != 0) try owned.put(a, @intFromPtr(out.items.ptr), {});
        },
        else => return error.PathNotFound,
    }
}

fn descend(a: A, root: *V, parts: []const Str, stable: ?*Buffer, editing: ?*Detached, directory: ?*const Directory) !*V {
    var current = root;
    if (editing) |owned| try detach(a, owned, current);
    for (parts) |key| {
        switch (current.*) {
            .object => |*obj| current = obj.getPtr(key) orelse return error.PathNotFound,
            .array => |arr| {
                const bound = if (directory) |d| d.bind(arr.items) else null;
                const index = try position(arr.items, key, false, bound);
                current = &arr.items[index];
                if (stable) |out| {
                    const id = str(current.*, "$id");
                    if (validKey(id)) {
                        // A patch can temporarily duplicate an ID even when
                        // the final rows are valid. Never confirm a selection
                        // through an ambiguous numeric-to-key conversion.
                        if (key[0] != '@' and bound == null) {
                            for (arr.items, 0..) |row, i| {
                                if (i != index and same(str(row, "$id"), id)) return error.DuplicateRowKey;
                            }
                        }
                        try out.appendSlice(a, "/@");
                        try out.appendSlice(a, id);
                        continue;
                    }
                }
            },
            else => return error.PathNotFound,
        }
        if (editing) |owned| try detach(a, owned, current);
        if (stable) |out| try appendToken(a, out, key);
    }
    return current;
}

pub fn at(a: A, values: V, path: Str) !V {
    return atIndexed(a, values, path, null);
}

pub fn atIndexed(a: A, values: V, path: Str, directory: ?*const Directory) !V {
    var root = values;
    return (try descend(a, &root, try tokens(a, path), null, null, directory)).*;
}

pub fn stablePath(a: A, values: V, path: Str) !Str {
    return (try resolve(a, values, path, null)).stable;
}

/// A read returns the stable path and its value from the same traversal.
/// Only an exact immutable array match proves its row keys are unique.
pub fn resolve(a: A, values: V, path: Str, directory: ?*const Directory) !struct { stable: Str, value: V } {
    var root = values;
    var out: Buffer = .empty;
    const leaf = try descend(a, &root, try tokens(a, path), &out, null, directory);
    return .{ .stable = out.items, .value = leaf.* };
}

pub const Confirmed = std.array_hash_map.String(Str);

pub fn patch(a: A, base: V, patches: V) anyerror!V {
    return patchConfirmed(a, base, patches, null);
}

/// Record explicit member and local selections against the evolving document, so
/// later insertions or reorders cannot transfer a selection to another row.
pub fn patchConfirmed(a: A, base: V, patches: V, confirmed: ?*Confirmed) anyerror!V {
    if (patches != .array) return error.InvalidPatch;
    // The caller pins the immutable base until the result is normalized
    // and committed. Every incoming payload still gets a checked deep copy.
    var root = base;
    var owned: Detached = .empty;
    defer owned.deinit(a);
    var selections: Confirmed = .empty;
    for (patches.array.items) |change| {
        const op = str(change, "op");
        const add = same(op, "add");
        const remove = same(op, "remove");
        if (!add and !remove and !same(op, "replace")) return error.InvalidPatch;
        const path = get(change, "path");
        if (path != .string) return error.InvalidPointer;
        const parts = try tokens(a, path.string);
        var value: V = if (remove) .null else try copy(a, change.object.get("value") orelse return error.InvalidPatch, parts.len);
        if (parts.len == 0) {
            if (remove) return error.InvalidPatch;
            root = value;
            continue;
        }
        const key = parts[parts.len - 1];
        const parent = try descend(a, &root, parts[0 .. parts.len - 1], null, &owned, null);
        if (confirmed != null and !add and value == .string) {
            try selections.put(a, try stablePath(a, root, path.string), value.string);
        }
        switch (parent.*) {
            .object => |*obj| {
                if (same(key, "$id")) return error.ImmutableRowKey;
                if (!add and !obj.contains(key)) return error.PathNotFound;
                if (remove) {
                    _ = obj.orderedRemove(key);
                } else {
                    try obj.put(a, key, value);
                    // An insertion may have moved the detached backing.
                    if (add) try owned.put(a, @intFromPtr(obj.values().ptr), {});
                }
            },
            .array => |*arr| {
                const i = try position(arr.items, key, add, null);
                if (remove) {
                    _ = arr.orderedRemove(i);
                } else if (add) {
                    try arr.insert(i, value);
                    try owned.put(a, @intFromPtr(arr.items.ptr), {});
                } else {
                    const old = get(arr.items[i], "$id");
                    if (old != .null) {
                        if (value != .object) return error.ImmutableRowKey;
                        if (value.object.get("$id")) |id| if (!equal(id, old)) return error.ImmutableRowKey;
                        try value.object.put(a, "$id", old);
                    }
                    arr.items[i] = value;
                }
            },
            else => return error.PathNotFound,
        }
    }
    if (confirmed) |out| {
        try out.ensureTotalCapacity(a, out.count() + selections.count());
        for (selections.keys(), selections.values()) |key, value| out.putAssumeCapacity(key, value);
    }
    return root;
}

// Index order is also document order. Keys are scoped to one array.
const Rows = std.array_hash_map.String(V);
const Order = []const Str;

// Restore the path on success only. The failing leaf remains available
// until the transaction arena is released.
const Cursor = struct {
    a: A,
    path: Buffer = .empty,

    fn row(self: *Cursor, key: Str) !void {
        try self.path.appendSlice(self.a, "/@");
        try self.path.appendSlice(self.a, key);
    }

    fn conflict(self: *Cursor, key: Str) anyerror {
        self.row(key) catch |err| return err;
        return error.Conflict;
    }
};

fn indexRows(c: *Cursor, array: V) !Rows {
    if (array != .array) return error.Conflict;
    var rows: Rows = .empty;
    try rows.ensureTotalCapacity(c.a, array.array.items.len);
    for (array.array.items) |row| {
        const key = str(row, "$id");
        if (!validKey(key)) return error.Conflict;
        if (rows.contains(key)) return c.conflict(key);
        rows.putAssumeCapacityNoClobber(key, row);
    }
    return rows;
}

// A deletion conflicts with a concurrent move only if the removed row
// crossed another original row. Pure insertions/deletions do not count.
fn retained(c: *Cursor, base: Rows, side: Rows, other: Rows) !Order {
    var out: std.ArrayList(Str) = .empty;
    var high: usize = 0;
    var deleted_high: usize = 0;
    var kept = false;
    for (side.keys()) |key| {
        const rank = base.getIndex(key) orelse continue;
        kept = true;
        if (rank < deleted_high) return c.conflict(base.keys()[deleted_high]);
        if (other.contains(key)) {
            try out.append(c.a, key);
        } else {
            if (rank < high) return c.conflict(key);
            deleted_high = rank;
        }
        high = @max(high, rank);
    }
    // Lost all original identities in a nonempty rewrite: we cannot tell
    // which rows the writer intended to update or whether to revive a deletion.
    if (!kept and base.count() != 0 and side.count() != 0) return error.Conflict;
    return out.items;
}

// Whenever both permutations cover the same prefix set as the original,
// the current block is independent of every following move.
fn reorder(a: A, surviving: Rows, p: Order, l: Order) !Rows {
    var out: Rows = .empty;
    try out.ensureTotalCapacity(a, surviving.count());
    var start: usize = 0;
    var high: usize = 0;
    var p_changed = false;
    var l_changed = false;
    var agree = true;
    for (surviving.keys(), p, l, 0..) |old, left, right, i| {
        high = @max(high, surviving.getIndex(left).?, surviving.getIndex(right).?);
        p_changed = p_changed or !same(old, left);
        l_changed = l_changed or !same(old, right);
        agree = agree and same(left, right);
        if (high != i) continue;
        if (p_changed and l_changed and !agree) return error.Conflict;
        for ((if (p_changed) p else l)[start .. i + 1]) |key| {
            out.putAssumeCapacityNoClobber(key, surviving.get(key).?);
        }
        start = i + 1;
        p_changed = false;
        l_changed = false;
        agree = true;
    }
    return out;
}

// Runs of inserted rows attach to a gap in the final order. Interior
// anchors must still be adjacent in their original direction.
fn gaps(c: *Cursor, base: Rows, order: Rows, side: Rows) ![]const Order {
    const a = c.a;
    const result = try a.alloc(Order, order.count() + 1);
    @memset(result, &.{});
    var left: ?usize = null;
    var run: std.ArrayList(Str) = .empty;
    for (side.keys()) |key| {
        if (!base.contains(key)) {
            try run.append(a, key);
            continue;
        }
        const right = order.getIndex(key) orelse continue;
        if (run.items.len != 0) {
            if (left != null and left.? + 1 != right) return c.conflict(run.items[0]);
            result[if (left == null) 0 else right] = run.items;
            run = .empty;
        }
        left = right;
    }
    result[order.count()] = run.items;
    return result;
}

// Already committed additions come first. A shared new key must occupy
// the same gap and have identical content and relative order on both sides.
fn appendGap(c: *Cursor, out: *std.json.Array, p: Rows, l: Rows, left: Order, right: Order) !void {
    var i: usize = 0;
    var j: usize = 0;
    while (i < left.len or j < right.len) {
        while (j < right.len and !p.contains(right[j])) : (j += 1) try out.append(l.get(right[j]).?);
        while (i < left.len and !l.contains(left[i])) : (i += 1) try out.append(p.get(left[i]).?);
        if (i == left.len and j == right.len) break;
        if (i == left.len or j == right.len or !same(left[i], right[j])) return c.conflict(if (i < left.len) left[i] else right[j]);
        const row = l.get(right[j]).?;
        if (!equal(row, p.get(left[i]).?)) return c.conflict(left[i]);
        try out.append(row);
        i += 1;
        j += 1;
    }
}

fn mergeRows(c: *Cursor, item: V, b: Rows, p: Rows, l: Rows) !V {
    const a = c.a;
    const left = try retained(c, b, p, l);
    const right = try retained(c, b, l, p);
    var surviving: Rows = .empty;
    try surviving.ensureTotalCapacity(a, left.len);
    for (b.keys(), b.values()) |key, old| {
        const x = p.get(key);
        const y = l.get(key);
        if (x != null and y != null) {
            const len = c.path.items.len;
            try c.row(key);
            surviving.putAssumeCapacityNoClobber(key, try mergeValue(c, item, old, x.?, y.?));
            c.path.items.len = len;
        } else if (x orelse y) |row| {
            if (!equal(row, old)) return c.conflict(key);
        }
    }
    const order = try reorder(a, surviving, left, right);
    const pg = try gaps(c, b, order, p);
    const lg = try gaps(c, b, order, l);
    var out = try std.json.Array.initCapacity(a, @max(p.count(), l.count()));
    for (pg, lg, 0..) |x, y, i| {
        try appendGap(c, &out, p, l, x, y);
        if (i < order.count()) try out.append(order.values()[i]);
    }
    return .{ .array = out };
}

fn mergeValue(c: *Cursor, schema: V, base: V, proposed: V, latest: V) anyerror!V {
    const t = str(schema, "type");
    if (same(t, "array") and keyed(schema)) {
        const b = try indexRows(c, base);
        const p = try indexRows(c, proposed);
        const l = try indexRows(c, latest);
        if (equal(proposed, base) or equal(proposed, latest)) return latest;
        if (equal(latest, base)) return proposed;
        return mergeRows(c, get(schema, "items"), b, p, l);
    }
    if (equal(proposed, base) or equal(proposed, latest)) return latest;
    if (equal(latest, base)) return proposed;
    // Unkeyed arrays are atomic. A change in an index cannot be rebased
    // across even an apparently unrelated change to another index.
    const fields = get(schema, "fields");
    if (!same(t, "object") or fields != .object or base != .object or proposed != .object or latest != .object)
        return error.Conflict;
    var out = try latest.object.clone(c.a);
    for (fields.object.keys(), fields.object.values()) |name, node| {
        const len = c.path.items.len;
        try appendToken(c.a, &c.path, name);
        const b = base.object.get(name) orelse return error.Conflict;
        const p = proposed.object.get(name) orelse return error.Conflict;
        const l = out.getPtr(name) orelse return error.Conflict;
        l.* = try mergeValue(c, node, b, p, l.*);
        c.path.items.len = len;
    }
    return .{ .object = out };
}

const Versions = struct {
    b: V,
    p: V,
    l: V,

    fn field(self: Versions, key: Str) Versions {
        return .{ .b = get(self.b, key), .p = get(self.p, key), .l = get(self.l, key) };
    }
};

fn containsChoice(node: V) bool {
    const t = str(node, "type");
    if (same(t, "member")) return true;
    if (same(t, "local")) return std.mem.findScalar(u8, str(node, "target"), '{') != null;
    if (same(t, "array")) return containsChoice(get(node, "items"));
    const fields = get(node, "fields");
    if (fields == .object) {
        for (fields.object.values()) |f| if (containsChoice(f)) return true;
    }
    return false;
}

fn selection(value: V) Str {
    return if (value == .string) value.string else "";
}

fn compareMember(values: Versions, sources: Versions) !void {
    const b = selection(values.b);
    const p = selection(values.p);
    const l = selection(values.l);
    if (values.b == .null and equal(sources.p, sources.l)) return;
    if (same(p, l) and (p.len == 0 or equal(sources.p, sources.l))) return;
    if (same(b, p) and equal(sources.b, sources.p)) return;
    if (same(b, l) and equal(sources.b, sources.l)) return;
    return error.Conflict;
}

fn compareLocal(target: Str, values: Versions, siblings: Versions, confirmed: ?*const Confirmed, path: Str) !void {
    var bp = equal(values.b, values.p);
    var bl = equal(values.b, values.l);
    var pl = equal(values.p, values.l);
    var it = std.mem.splitScalar(u8, target, '/');
    while (it.next()) |part| {
        if (part.len < 3 or part[0] != '{' or part[part.len - 1] != '}') continue;
        const parent = siblings.field(part[1 .. part.len - 1]);
        bp = bp and equal(parent.b, parent.p);
        bl = bl and equal(parent.b, parent.l);
        pl = pl and equal(parent.p, parent.l);
    }
    if (confirmed) |edits| {
        // The same spelling under a different ancestor names another row.
        // As for member, only an explicit leaf patch records that intent.
        const value = selection(values.p);
        if (!bp and value.len != 0 and equal(values.b, values.p) and !same(value, edits.get(path) orelse ""))
            return error.RebindRequired;
        return;
    }
    if (!bp and !bl and !pl) return error.Conflict;
}

fn arrayItems(v: V) []const V {
    return if (v == .array) v.array.items else &.{};
}

fn element(v: V, i: usize) V {
    const list = arrayItems(v);
    return if (i < list.len) list[i] else .null;
}

// A root ref may change outside a subtree that the ordinary merge could
// accept wholesale. Walk only declarations that depend on another field.
const Choices = struct {
    roots: Versions,
    confirmed: ?*const Confirmed = null,
    view_sources: bool = false,

    fn check(self: Choices, c: *Cursor, node: V, values: Versions, siblings: Versions) anyerror!void {
        if (values.b != .null and (values.p == .null or values.l == .null)) return;
        const t = str(node, "type");
        if (same(t, "member")) {
            const source = str(node, "source");
            const refs = if (self.view_sources)
                self.roots.field(try sourceKey(c.a, source, str(node, "collection")))
            else if (std.mem.startsWith(u8, source, "/"))
                self.roots.field(source[1..])
            else
                siblings.field(source);
            if (self.confirmed) |confirmed| {
                const value = selection(values.p);
                if (value.len == 0 or !equal(values.b, values.p) or equal(refs.b, refs.p)) return;
                if (!same(value, confirmed.get(c.path.items) orelse "")) return error.RebindRequired;
                return;
            }
            return compareMember(values, refs);
        }
        if (same(t, "local")) return compareLocal(str(node, "target"), values, siblings, self.confirmed, c.path.items);
        const len = c.path.items.len;
        if (same(t, "array")) {
            const child = get(node, "items");
            if (keyed(node)) {
                const b: Rows = if (values.b == .null) .empty else try indexRows(c, values.b);
                const p: Rows = if (values.p == .null) .empty else try indexRows(c, values.p);
                const l: Rows = if (self.confirmed != null) b else if (values.l == .null) .empty else try indexRows(c, values.l);
                for (p.keys(), p.values()) |key, row| {
                    try c.row(key);
                    try self.check(c, child, .{ .b = b.get(key) orelse .null, .p = row, .l = l.get(key) orelse .null }, values);
                    c.path.items.len = len;
                }
                for (l.keys(), l.values()) |key, row| {
                    if (p.contains(key) or b.contains(key)) continue;
                    try c.row(key);
                    try self.check(c, child, .{ .b = .null, .p = .null, .l = row }, values);
                    c.path.items.len = len;
                }
            } else {
                for (0..@max(arrayItems(values.p).len, arrayItems(values.l).len)) |i| {
                    try c.path.print(c.a, "/{d}", .{i});
                    try self.check(c, child, .{ .b = element(values.b, i), .p = element(values.p, i), .l = element(values.l, i) }, values);
                    c.path.items.len = len;
                }
            }
            return;
        }
        const fields = get(node, "fields");
        if (fields != .object) return;
        for (fields.object.keys(), fields.object.values()) |name, child| {
            if (!containsChoice(child)) continue;
            try appendToken(c.a, &c.path, name);
            try self.check(c, child, values.field(name), values);
            c.path.items.len = len;
        }
    }
};

// One projection may forward different collections through different refs.
// Neither field names nor collection names allow '#'.
pub fn sourceKey(a: A, source: Str, collection: Str) !Str {
    return a.print("{s}#{s}", .{ source, collection });
}

pub fn requireRebind(a: A, schema: V, before: V, proposed: V, confirmed: *const Confirmed) !void {
    var path: ?Str = null;
    return requireRebindWithPath(a, schema, before, proposed, confirmed, &path);
}

/// After normalization, a source or parent change may retain an existing
/// selection only if this transaction explicitly replaced that same leaf.
pub fn requireRebindWithPath(a: A, schema: V, before: V, proposed: V, confirmed: *const Confirmed, path: *?Str) !void {
    path.* = null;
    if (!containsChoice(schema)) return;
    var c: Cursor = .{ .a = a };
    const choices: Choices = .{ .roots = .{ .b = before, .p = proposed, .l = before }, .confirmed = confirmed };
    errdefer path.* = c.path.items;
    try choices.check(&c, schema, choices.roots, choices.roots);
}

/// View member sources belong to the target logic. A view field with the
/// same name must never be treated as a connection to another composition.
pub fn requireViewBindings(a: A, schema: V, before: V, proposed: V, old_sources: V, sources: V, path: *?Str) !void {
    if (!containsChoice(schema)) return;
    var c: Cursor = .{ .a = a };
    const choices: Choices = .{
        .roots = .{ .b = old_sources, .p = sources, .l = old_sources },
        .view_sources = true,
        .confirmed = &.empty,
    };
    const form = Versions{ .b = before, .p = proposed, .l = before };
    errdefer path.* = c.path.items;
    try choices.check(&c, schema, form, form);
}

pub fn merge(a: A, schema: V, base: V, proposed: V, latest: V) anyerror!V {
    var path: ?Str = null;
    return mergeWithPath(a, schema, base, proposed, latest, &path);
}

pub fn mergeWithPath(a: A, schema: V, base: V, proposed: V, latest: V, path: *?Str) anyerror!V {
    path.* = null;
    var c: Cursor = .{ .a = a };
    errdefer path.* = c.path.items;
    if (!sameStorage(base, latest) and containsChoice(schema)) {
        const choices: Choices = .{ .roots = .{ .b = base, .p = proposed, .l = latest } };
        try choices.check(&c, schema, choices.roots, choices.roots);
    }
    return mergeValue(&c, schema, base, proposed, latest);
}

fn json(a: A, s: Str) !V {
    return std.json.parseFromSliceLeaky(V, a, s, .{});
}

const expect = std.testing.expect;
const expectError = std.testing.expectError;
const expectString = std.testing.expectEqualStrings;

test "strict JSON values and object ordering" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    try expect(equal(try json(a, "{\"a\":1,\"b\":null}"), try json(a, "{\"b\":null,\"a\":1.0}")));
    try expect(!equal(try json(a, "1"), try json(a, "true")));
    try expect(!equal(try json(a, "9007199254740993"), try json(a, "9007199254740992.0")));
    try expect(!equal(try json(a, "[1,2]"), try json(a, "[2,1]")));
}

const row_schema =
    \\{"type":"object","fields":{
    \\ "source":{"type":"ref"},
    \\ "rows":{"type":"array","identity":true,"items":{"type":"object","fields":{
    \\ "level":{"type":"number"},"pan":{"type":"number"},
    \\ "pick":{"type":"member","source":"/source","collection":"keys"}
    \\ }}}}}
;
const row_base =
    \\{"source":1,"rows":[{"$id":"a","level":1,"pan":0,"pick":"x"},{"$id":"b","level":2,"pan":0,"pick":""}]}
;

test "stable paths, immutable patch inputs, reorder and conflict details" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const schema = try json(a, row_schema);
    const base = try json(a, row_base);
    const edits =
        \\[{"op":"replace","path":"/rows/0","value":{"level":3,"pan":0,"pick":"x"}},
        \\ {"op":"replace","path":"/rows/@a/level","value":4}]
    ;
    const patches = try json(a, edits);
    const proposed = try patch(a, base, patches);
    try expect(equal(patches, try json(a, edits)));
    try expect(equal(base, try json(a, row_base)));
    try expectString("/rows/@a/level", try stablePath(a, base, "/rows/0/level"));
    const latest = try json(a,
        \\{"source":1,"rows":[{"$id":"b","level":2,"pan":0,"pick":""},{"$id":"a","level":1,"pan":5,"pick":"x"}]}
    );
    const merged = try merge(a, schema, base, proposed, latest);
    try expect((try at(a, merged, "/rows/1/level")).integer == 4);
    try expect((try at(a, merged, "/rows/@a/pan")).integer == 5);
    const conflicting = try patch(a, latest, try json(a,
        \\[{"op":"replace","path":"/rows/@a/level","value":9}]
    ));
    var path: ?Str = null;
    try expectError(error.Conflict, mergeWithPath(a, schema, base, proposed, conflicting, &path));
    try expectString("/rows/@a/level", path.?);
}

test "explicit same-key rebind is scoped to the original row" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const schema = try json(a, row_schema);
    const base = try json(a, row_base);
    var confirmed: Confirmed = .empty;
    const changed = try patchConfirmed(a, base, try json(a,
        \\[{"op":"replace","path":"/source","value":2}]
    ), &confirmed);
    var path: ?Str = null;
    try expectError(error.RebindRequired, requireRebindWithPath(a, schema, base, changed, &confirmed, &path));
    try expectString("/rows/@a/pick", path.?);
    const picked = try patchConfirmed(a, changed, try json(a,
        \\[{"op":"add","path":"/rows/0","value":{"$id":"c","level":1,"pan":0,"pick":""}},
        \\ {"op":"replace","path":"/rows/1/pick","value":"x"},{"op":"remove","path":"/rows/@c"}]
    ), &confirmed);
    try requireRebind(a, schema, base, picked, &confirmed);
    const other = try patch(a, base, try json(a,
        \\[{"op":"replace","path":"/rows/0/pick","value":"y"}]
    ));
    try expectError(error.Conflict, mergeWithPath(a, schema, base, picked, other, &path));
    try expectString("/rows/@a/pick", path.?);
}

test "pointers decode once, reject invalid operations and never modify the input" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const original =
        \\{"a/b":{"~1":3},"rows":[{"$id":"a"}],"x":[1,2]}
    ;
    const base = try json(a, original);
    try expect((try at(a, base, "/a~1b/~01")).integer == 3);
    try expectString("/a~1b/~01", try stablePath(a, base, "/a~1b/~01"));
    for ([_]Str{ "x", "/bad~", "/~2" }) |bad| try expectError(error.InvalidPointer, at(a, base, bad));
    for ([_]Str{ "/x/", "/x/01", "/x/-", "/x/-1", "/x/+1", "/x/1_0", "/x/18446744073709551616" }) |bad|
        try expectError(error.InvalidIndex, at(a, base, bad));
    try expectError(error.PathNotFound, at(a, base, "/rows/@none"));
    try expectError(error.DuplicateRowKey, at(a, try json(a,
        \\[{"$id":"a"},{"$id":"a"}]
    ), "/@a"));
    try expectError(error.DuplicateRowKey, stablePath(a, try json(a,
        \\[{"$id":"a"},{"$id":"a"}]
    ), "/0"));
    try expectError(error.ImmutableRowKey, patch(a, base, try json(a,
        \\[{"op":"replace","path":"/x/0","value":2},{"op":"remove","path":"/rows/@a/$id"}]
    )));
    try expectError(error.ImmutableRowKey, patch(a, base, try json(a,
        \\[{"op":"replace","path":"/rows/0","value":{"$id":"b"}}]
    )));
    try expectError(error.InvalidRowKey, patch(a, base, try json(a,
        \\[{"op":"add","path":"/rows/@a","value":{}}]
    )));
    try expectError(error.InvalidPatch, patch(a, base, try json(a,
        \\[{"op":"remove","path":""}]
    )));
    try expectError(error.InvalidPatch, patch(a, base, try json(a,
        \\[{"op":"replace","path":"/x"}]
    )));
    try expect(equal(base, try json(a, original)));
    const result = try patch(a, base, try json(a,
        \\[{"op":"add","path":"/x/1","value":null},{"op":"add","path":"/x/-","value":4},
        \\ {"op":"remove","path":"/x/0"},{"op":"remove","path":"/a~1b"}]
    ));
    try expect(equal(result, try json(a,
        \\{"rows":[{"$id":"a"}],"x":[null,2,4]}
    )));
}

test "nested rows can reuse a key, ordinary arrays stay atomic" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const schema = try json(a,
        \\{"type":"array","identity":true,"items":{"type":"object","fields":{
        \\ "clips":{"type":"array","identity":true,"items":{"type":"object","fields":{
        \\ "x":{"type":"number"},"y":{"type":"number"}}}}}}}
    );
    const base = try json(a,
        \\[{"$id":"a","clips":[{"$id":"i","x":1,"y":2},{"$id":"j","x":3,"y":4}]},
        \\ {"$id":"b","clips":[{"$id":"i","x":0,"y":0}]}]
    );
    const changed = try patch(a, base, try json(a,
        \\[{"op":"replace","path":"/0/clips/0/x","value":9}]
    ));
    const latest = try json(a,
        \\[{"$id":"b","clips":[{"$id":"i","x":0,"y":0}]},
        \\ {"$id":"a","clips":[{"$id":"j","x":3,"y":4},{"$id":"i","x":1,"y":8}]}]
    );
    const merged = try merge(a, schema, base, changed, latest);
    try expect((try at(a, merged, "/0/clips/0/x")).integer == 0);
    try expect((try at(a, merged, "/1/clips/1/x")).integer == 9);
    try expect((try at(a, merged, "/1/clips/1/y")).integer == 8);
    const removed = try patch(a, latest, try json(a,
        \\[{"op":"remove","path":"/@a/clips/@i"}]
    ));
    var path: ?Str = null;
    try expectError(error.Conflict, mergeWithPath(a, schema, base, changed, removed, &path));
    try expectString("/@a/clips/@i", path.?);
    const plain = try json(a,
        \\{"type":"array","items":{"type":"number"}}
    );
    try expectError(error.Conflict, merge(a, plain, try json(a, "[1,2]"), try json(a, "[1,3]"), try json(a, "[3,2]")));
}

test "member choices in new rows and positional arrays follow the source, local choices follow their parent" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const schema = try json(a, row_schema);
    const base = try json(a, row_base);
    const switched = try patch(a, base, try json(a,
        \\[{"op":"replace","path":"/source","value":2}]
    ));
    const added = try patch(a, base, try json(a,
        \\[{"op":"add","path":"/rows/-","value":{"$id":"c","level":1,"pan":0,"pick":"x"}}]
    ));
    var path: ?Str = null;
    try expectError(error.Conflict, mergeWithPath(a, schema, base, switched, added, &path));
    try expectString("/rows/@c/pick", path.?);
    try expectError(error.Conflict, merge(a, schema, base, added, switched));
    const empty = try patch(a, added, try json(a,
        \\[{"op":"replace","path":"/rows/@c/pick","value":""}]
    ));
    const merged = try merge(a, schema, base, switched, empty);
    try expect((try at(a, merged, "/source")).integer == 2);
    try expectString("", (try at(a, merged, "/rows/@c/pick")).string);
    const with_choices = try json(a,
        \\{"type":"object","fields":{
        \\ "source":{"type":"ref"},"member":{"type":"member","source":"source"},
        \\ "picks":{"type":"array","items":{"type":"member","source":"/source"}},
        \\ "track":{"type":"local","target":"/rows"},"clip":{"type":"local","target":"/rows/{track}/clips"}}}
    );
    const values = try json(a,
        \\{"source":1,"member":"x","picks":["a"],"track":"piano","clip":"intro"}
    );
    const new_source = try patch(a, values, try json(a,
        \\[{"op":"replace","path":"/source","value":2},{"op":"replace","path":"/track","value":"bass"}]
    ));
    for ([_]Str{ "/member", "/picks/0", "/clip" }) |target| {
        const ops = try json(a, try std.fmt.allocPrint(a,
            \\[{{"op":"replace","path":"{s}","value":"other"}}]
        , .{target}));
        const editing = try patch(a, values, ops);
        try expectError(error.Conflict, mergeWithPath(a, with_choices, values, editing, new_source, &path));
        try expectString(target, path.?);
    }
}

const keyed_rows =
    \\{"type":"array","identity":true,"items":{"type":"object","fields":{}}}
;

fn rowsFrom(a: A, keys: Str) !V {
    var rows = try std.json.Array.initCapacity(a, keys.len);
    for (0..keys.len) |i| {
        var row: V = .{ .object = .empty };
        try row.object.put(a, "$id", .{ .string = keys[i .. i + 1] });
        rows.appendAssumeCapacity(row);
    }
    return .{ .array = rows };
}

test "independent reorder blocks, insertions in a shared gap and ambiguous structural edits" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const schema = try json(a, keyed_rows);
    const cases = [_][4]Str{
        .{ "abcd", "bacd", "abdc", "badc" },
        .{ "ab", "axb", "ayb", "ayxb" },
        .{ "ab", "axcb", "ayxdb", "ayxdcb" },
        .{ "ab", "abx", "xab", "!" },
        .{ "ab", "axb", "ba", "!" },
        .{ "ab", "b", "ba", "!" },
        .{ "abc", "bac", "acb", "!" },
        .{ "ab", "aa", "ab", "!" },
    };
    for (cases) |case| {
        const base = try rowsFrom(a, case[0]);
        const proposed = try rowsFrom(a, case[1]);
        const latest = try rowsFrom(a, case[2]);
        const result = merge(a, schema, base, proposed, latest);
        if (same(case[3], "!")) {
            try expectError(error.Conflict, result);
        } else try expect(equal(try rowsFrom(a, case[3]), try result));
    }
}

fn variants(a: A, keys: Str) ![]const V {
    var out: std.ArrayList(V) = .empty;
    try out.append(a, try rowsFrom(a, ""));
    const rows = try rowsFrom(a, keys);
    for (rows.array.items) |row| {
        for (0..out.items.len) |i| {
            const before = out.items[i].array;
            for (0..before.items.len + 1) |j| {
                var after = try before.clone();
                try after.insert(j, row);
                try out.append(a, .{ .array = after });
            }
        }
    }
    return out.items;
}

fn maybeMerge(a: A, schema: V, base: V, p: V, l: V) !?V {
    return merge(a, schema, base, p, l) catch |err| if (err == error.Conflict) null else return err;
}

test "all 4225 pairs of insertions, deletions and permutations over three original rows" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const schema = try json(a, keyed_rows);
    const base = try rowsFrom(a, "abc");
    const left = try variants(a, "abcx");
    const right = try variants(a, "abcy");
    try expect(left.len * right.len == 4225);
    var scratch = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer scratch.deinit();
    const tmp = scratch.allocator();
    var accepts: usize = 0;
    for (left) |p| {
        for (right) |l| {
            _ = scratch.reset(.retain_capacity);
            const result = try maybeMerge(tmp, schema, base, p, l);
            const reverse = try maybeMerge(tmp, schema, base, l, p);
            try expect((result == null) == (reverse == null));
            const merged = result orelse continue;
            accepts += 1;
            var c: Cursor = .{ .a = tmp };
            const x = try indexRows(&c, p);
            const y = try indexRows(&c, l);
            const forward_rows = try indexRows(&c, merged);
            const reverse_rows = try indexRows(&c, reverse.?);
            var old_index: usize = 0;
            for (forward_rows.keys()) |key| {
                if (same(key, "x") or same(key, "y")) continue;
                while (old_index < reverse_rows.count() and (same(reverse_rows.keys()[old_index], "x") or same(reverse_rows.keys()[old_index], "y"))) old_index += 1;
                try expect(old_index < reverse_rows.count() and same(reverse_rows.keys()[old_index], key));
                old_index += 1;
            }
            for ([_]Rows{ forward_rows, reverse_rows }) |rows| {
                for ([_]Str{ "a", "b", "c" }) |id| try expect(rows.contains(id) == (x.contains(id) and y.contains(id)));
                try expect(rows.contains("x") == x.contains("x"));
                try expect(rows.contains("y") == y.contains("y"));
            }
        }
    }
    try expect(accepts == 1374);
}

test "same-named view fields never stand in for logical member sources" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const form = try json(a,
        \\{"type":"object","fields":{"choice":{"type":"member","source":"/table","collection":"rows"},"table":{"type":"string"}}}
    );
    const before = try json(a,
        \\{"choice":"same","table":"red"}
    );
    const after = try json(a,
        \\{"choice":"same","table":"blue"}
    );
    const old = try json(a,
        \\{"/table#rows":[1,2],"/table#other":[1,5]}
    );
    const next = try json(a,
        \\{"/table#rows":[1,3],"/table#other":[1,5]}
    );
    var path: ?Str = null;
    try requireViewBindings(a, form, before, after, old, old, &path);
    const unrelated = try json(a,
        \\{"/table#rows":[1,2],"/table#other":[1,4]}
    );
    try requireViewBindings(a, form, before, after, old, unrelated, &path);
    try expectError(error.RebindRequired, requireViewBindings(a, form, before, before, old, next, &path));
    try expectString("/choice", path.?);
}
