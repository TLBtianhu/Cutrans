//! One call owns its CTV handles, the paths of observed inputs and any
//! writable drafts. Only snapshots and diagnostics outlive its arena.
const std = @import("std");
const storage = @import("../bridge_pool.zig");
const Directory = @import("../../editing/row_index.zig").Directory;
const context = @import("context.zig");
const Job = @import("completion.zig").Job;
const Observation = context.Observation;
const Context = context.Context;
const Entry = context.Entry;
const CString = context.CString;
const Pool = storage.Pool;
const Allocator = std.mem.Allocator;
const V = std.json.Value;
const S = []const u8;
pub const max_depth = 512;
pub const CTV = ?*Node;

// Each CTV points at an arena node, never at a slot inside a growable
// container. Replacing/deleting a child cannot invalidate an earlier CTV.
pub const Payload = union(enum) {
    none,
    boolean: bool,
    integer: i64,
    float: f64,
    string: [:0]const u8,
    object: std.array_hash_map.String(*Node),
    array: std.ArrayList(*Node),
    bytes: S,
    resource: *storage.Resource,
};

/// Created lazily on the first access. Walking the host input to lend it to
/// a plugin must not turn that walk into a read of every field. A shallow
/// clone keeps this tag and continues to identify the same original input.
const Origin = struct {
    frame: *Frame,
    path: S,
    input: *Node,
    seen: u8 = 0,
    positioned: bool = false,
    by_id: ?std.StringHashMapUnmanaged(usize) = null,

    pub fn rowIndex(src: *Origin, id: S) !?usize {
        const n = src.input.len();
        if (n <= 8) return src.input.find(id);
        if (src.input.sharedIndex(src.frame.ctx.rows)) |index| return index.find(id);
        if (src.by_id == null) {
            var table: std.StringHashMapUnmanaged(usize) = .empty;
            try table.ensureTotalCapacity(src.frame.temp, @intCast(n));
            for (0..n) |i| if (src.input.keyAt(i)) |name| {
                table.putAssumeCapacity(name, i);
            };
            src.by_id = table;
        }
        return src.by_id.?.get(id);
    }

    fn report(src: *Origin, path: S, op: Observation) void {
        const f = src.frame;
        if (f.failure != null) return;
        f.ctx.trace.?(f.ctx.user, path, op) catch |err| {
            _ = f.reject(err);
        };
    }

    fn mark(src: *Origin, op: Observation) void {
        const bit = @as(u8, 1) << @intCast(@backingInt(op));
        if ((src.seen & bit) != 0) return;
        src.seen |= bit;
        src.report(src.path, op);
    }

    // Never let a non-path key stand in for a descendant path. Logical
    // schema names and stable keys cannot contain '/' or '~'. Checking the
    // containing object is safe for non-schema probes.
    pub fn named(src: *Origin, child: CTV, name: S, row: bool) void {
        if (child) |item| if (item.origin) |known| {
            known.mark(.presence);
            return;
        };
        if (name.len == 0 or std.mem.findAny(u8, name, "/~") != null or !std.unicode.utf8ValidateSlice(name)) {
            src.mark(.field);
            return;
        }
        const f = src.frame;
        const path = f.temp.print("{s}/{s}{s}", .{ src.path, if (row) @as(S, "@") else "", name }) catch |err| {
            _ = f.reject(err);
            return;
        };
        if (child) |item| {
            f.attach(item, path) catch |err| {
                _ = f.reject(err);
                return;
            };
            item.observe(.presence);
        } else src.report(path, .presence);
    }

    pub fn indexed(src: *Origin, child: CTV, index: usize) void {
        if (child) |item| if (item.origin) |known| {
            if (known.positioned) return;
        };
        const path = src.frame.temp.print("{s}/{d}", .{ src.path, index }) catch |err| {
            _ = src.frame.reject(err);
            return;
        };
        src.report(path, .position);
        const item = child orelse return;
        if (item.origin == null) {
            // A positional read already verifies the occupant. Keep the
            // numeric path so adjacent observations share a column mask.
            // A previous byKey read instead retains its stable origin.
            src.frame.attach(item, path) catch |err| {
                _ = src.frame.reject(err);
                return;
            };
        }
        item.origin.?.positioned = true;
    }
};

// Immutable trees are pinned for the duration of a call. C handles are
// memoized by (parent, slot), not by payload: aliases at different paths
// must keep independent read origins. Edit replies acquire their own storage
// on export so that they can outlive replacement of the previous gesture.
const Borrowed = struct {
    frame: *Frame,
    depth: usize,
    handles: std.AutoHashMapUnmanaged(usize, *Node) = .empty,
    names: ?[][:0]const u8 = null,

    fn less(_: void, left: [:0]const u8, right: [:0]const u8) bool {
        return std.mem.lessThan(u8, left, right);
    }

    pub fn keyAt(self: *Borrowed, object_keys: []const S, index: usize) !CString {
        if (index >= object_keys.len) return null;
        if (self.names == null) {
            const a = self.frame.temp;
            const names = try a.alloc([:0]const u8, object_keys.len);
            for (object_keys, names) |k, *dest| dest.* = try cString(a, k);
            std.mem.sort([:0]const u8, names, {}, less);
            self.names = names;
        }
        return self.names.?[index].ptr;
    }
};

pub const Node = struct {
    value: Payload,
    writable: bool,
    sorted: bool = false,
    visited: usize = 0,
    origin: ?*Origin = null,
    // Immutable host values need no second copy when forwarded by a plugin.
    // Record their depth so wrapping an existing subtree still checks the limit.
    original: ?*const V = null,
    height: ?usize = 0,
    borrowed: ?*Borrowed = null,

    pub fn len(self: *Node) usize {
        if (self.borrowed != null) return switch (self.original.?.*) {
            .array => |list| list.items.len,
            .object => |map| map.count(),
            else => unreachable,
        };
        return switch (self.value) {
            .array => |list| list.items.len,
            .object => |map| map.count(),
            else => 0,
        };
    }

    pub fn item(self: *Node, index: usize) CTV {
        if (index >= self.len()) return null;
        const b = self.borrowed orelse return switch (self.value) {
            .array => |list| list.items[index],
            .object => |map| map.values()[index],
            else => unreachable,
        };
        if (b.handles.get(index)) |proxy| return proxy;
        const source = switch (self.original.?.*) {
            .array => |list| &list.items[index],
            .object => |map| &map.values()[index],
            else => unreachable,
        };
        const f = b.frame;
        const proxy = f.load(source, b.depth + 1, false) catch |err| return f.reject(err);
        b.handles.put(f.temp, index, proxy) catch |err| return f.reject(err);
        return proxy;
    }

    pub fn field(self: *Node, name: S) CTV {
        if (self.borrowed == null) return self.value.object.get(name);
        return self.item(self.original.?.object.getIndex(name) orelse return null);
    }

    fn keyAt(self: *Node, i: usize) ?S {
        if (self.borrowed != null) {
            const row = self.original.?.array.items[i];
            if (row != .object) return null;
            const id = row.object.get("$id") orelse return null;
            return if (id == .string) id.string else null;
        }
        return self.value.array.items[i].rowKey();
    }

    // Expansion on clone replaces the handle list, not the immutable input.
    // A writable clone can change its order and keys independently.
    pub fn sharedIndex(self: *Node, directory: ?*const Directory) ?Directory.Index {
        const rows = directory orelse return null;
        if (self.writable) return null;
        const value = self.original orelse return null;
        return rows.bind(value.array.items);
    }

    pub fn find(self: *Node, id: S) ?usize {
        for (0..self.len()) |i| {
            if (std.mem.eql(u8, self.keyAt(i) orelse continue, id)) return i;
        }
        return null;
    }

    // A writable shallow clone needs all immediate handles. Reuse any
    // previously returned pointers, including their trace and C strings.
    pub fn expand(self: *Node) !void {
        const b = self.borrowed orelse return;
        const a = b.frame.temp;
        switch (self.original.?.*) {
            .array => |list| {
                var out = try std.ArrayList(*Node).initCapacity(a, list.items.len);
                for (0..list.items.len) |i| out.appendAssumeCapacity(self.item(i) orelse return b.frame.failure.?);
                self.value = .{ .array = out };
            },
            .object => |map| {
                var out: std.array_hash_map.String(*Node) = .empty;
                try out.ensureTotalCapacity(a, map.count());
                for (map.keys(), 0..) |name, i| {
                    out.putAssumeCapacity(try cString(a, name), self.item(i) orelse return b.frame.failure.?);
                }
                self.value = .{ .object = out };
            },
            else => unreachable,
        }
        self.borrowed = null;
    }

    pub fn observe(self: *Node, op: Observation) void {
        if (self.origin) |src| src.mark(op);
    }

    pub fn rowKey(self: *Node) ?S {
        if (self.value != .object) return null;
        const id = self.field("$id") orelse return null;
        return if (id.value == .string) id.value.string else null;
    }

    fn checkChild(self: *Node, dest: *Node, pass: usize, depth: usize) !void {
        if (!self.writable or self.visited == pass) return;
        if (self == dest) return error.CyclicPluginValue;
        if (depth > max_depth) return error.PluginValueTooDeep;
        self.visited = pass;
        const children = switch (self.value) {
            .array => |list| list.items,
            .object => |map| map.values(),
            else => return,
        };
        for (children) |child| try child.checkChild(dest, pass, depth + 1);
    }
};

fn validString(bytes: S) !void {
    if (!std.unicode.utf8ValidateSlice(bytes) or std.mem.findScalar(u8, bytes, 0) != null) return error.InvalidPluginString;
}

pub fn cString(a: Allocator, bytes: []const u8) ![:0]const u8 {
    try validString(bytes);
    return a.dupeSentinel(u8, bytes, 0);
}

pub const Frame = struct {
    temp: Allocator,
    out: Allocator,
    ctx: Context,
    entry: Entry,
    pool: *Pool,
    scratch: @import("../memory.zig").Owner = .{},
    leases: @import("leases.zig").Leases = .{},
    projection: CTV = null,
    failure: ?anyerror = null,
    deferred: ?struct { result: *Node, job: Job } = null,
    pass: usize = 0,

    // The plugin may use scratch from a pending worker until join returns.
    // Its allocator points back into this frame. Keep the frame in place.
    pub fn deinit(f: *Frame) void {
        f.leases.releaseAll();
        f.scratch.deinit();
    }

    // Never unwind through a C plugin. Latch the first error, even when a
    // plugin ignores a failed callback and returns an apparently valid value.
    pub fn reject(f: *Frame, err: anyerror) CTV {
        if (f.failure == null) f.failure = err;
        return null;
    }

    pub fn make(f: *Frame, value: Payload, writable: bool) !*Node {
        const node = try f.temp.create(Node);
        node.* = .{ .value = value, .writable = writable };
        return node;
    }
    pub fn attach(f: *Frame, node: *Node, path: S) !void {
        const source = try f.temp.create(Origin);
        source.* = .{ .frame = f, .path = path, .input = node };
        node.origin = source;
    }

    pub fn forward(f: *Frame, value: *Node, original: CTV) !void {
        if (f.ctx.trace == null) return;
        f.pass += 1;
        try f.forwarded(value, original, 0);
        if (f.failure) |err| return err;
    }

    // Row identity is relative to its containing list. Moving a row within
    // that list preserves the original; re-keying even at the same index
    // transfers the old content to a new destination.
    fn priorChild(previous: CTV, index: usize, child: *Node) !CTV {
        const before = previous orelse return null;
        if (before.value != .array) return null;
        const old = before.item(index);
        if (child == old) return old;
        const id = child.rowKey() orelse {
            if (old) |o| if (o.rowKey() != null) return null;
            return old;
        };
        if (old) |o| if (o.rowKey()) |key_id| {
            if (std.mem.eql(u8, key_id, id)) return old;
        };
        // There can only be a borrowed input row below a list that a
        // plugin has already obtained. Unvisited subtrees have no origin.
        const src = before.origin orelse return null;
        const i = try src.rowIndex(id) orelse return null;
        return before.item(i);
    }

    fn forwarded(f: *Frame, node: *Node, original: CTV, depth: usize) !void {
        if (depth > max_depth) return error.PluginValueTooDeep;
        // Only the unchanged path of an edit may pass through for free.
        // A cloned tree transferred elsewhere still depends on its source.
        if (node == original) return;
        if (node.origin) |src| {
            if (src.input != original) src.mark(.field);
        }
        if (!node.writable) return;
        // Avoid exponential walks of repeated subtrees. An instance that
        // was walked as a draft can still be forwarded to a new location.
        if (node.visited == f.pass) return;
        if (original == null) node.visited = f.pass;
        switch (node.value) {
            .object => |map| {
                const old = if (original != null and original.?.value == .object) original else null;
                for (map.keys(), map.values()) |name, child| {
                    try f.forwarded(child, if (old) |m| m.field(name) else null, depth + 1);
                }
            },
            .array => |list| {
                for (list.items, 0..) |child, i| {
                    try f.forwarded(child, try priorChild(original, i, child), depth + 1);
                }
            },
            else => {},
        }
    }

    pub fn state(f: *Frame) !*Node {
        if (f.ctx.state_key) |name| {
            if (f.pool.states.getPtr(name)) |cached| return f.load(cached, 0, true);
        }
        return f.make(.{ .object = .empty }, true);
    }

    pub fn canRead(f: *Frame) !void {
        if (f.entry == .ct_validate) return error.InvalidValidationCallback;
        if (f.entry == .ct_locate) return error.InvalidLocationCallback;
        if (f.entry == .ct_play) return error.InvalidPlayerCallback;
    }

    fn pin(f: *Frame, value: V) !*const V {
        const root = try f.temp.create(V);
        root.* = value;
        return root;
    }

    pub fn borrow(f: *Frame, value: V) !*Node {
        return f.load(try f.pin(value), 0, false);
    }

    fn load(f: *Frame, source: *const V, depth: usize, mutable: bool) !*Node {
        if (depth > max_depth) return error.PluginValueTooDeep;
        const value = source.*;
        if (f.pool.lookup(value)) |item| {
            const node = try f.make(switch (item) {
                .bytes => |bytes| .{ .bytes = bytes },
                .resource => |r| .{ .resource = r },
            }, false);
            node.original = source;
            return node;
        }
        if (!mutable and (value == .object or value == .array)) {
            const node = try f.make(if (value == .object) .{ .object = .empty } else .{ .array = .empty }, false);
            const b = try f.temp.create(Borrowed);
            b.* = .{ .frame = f, .depth = depth };
            node.original = source;
            node.borrowed = b;
            node.height = null;
            return node;
        }
        var height: usize = 0;
        const payload: Payload = switch (value) {
            .null => .none,
            .bool => |b| .{ .boolean = b },
            .integer => |n| .{ .integer = n },
            .float, .number_string => num_value: {
                const n = if (value == .float) value.float else try std.fmt.parseFloat(f64, value.number_string);
                if (!std.math.isFinite(n)) return error.InvalidPluginNumber;
                break :num_value .{ .float = n };
            },
            .string => |s| .{ .string = try cString(f.temp, s) },
            .object => |map| obj: {
                var copy: std.array_hash_map.String(*Node) = .empty;
                try copy.ensureTotalCapacity(f.temp, map.count());
                var it = map.iterator();
                while (it.next()) |pair| {
                    const name = try cString(f.temp, pair.key_ptr.*);
                    const child = try f.load(pair.value_ptr, depth + 1, mutable);
                    height = @max(height, child.height.? + 1);
                    copy.putAssumeCapacity(name, child);
                }
                break :obj .{ .object = copy };
            },
            .array => |list| arr: {
                var copy = try std.ArrayList(*Node).initCapacity(f.temp, list.items.len);
                for (list.items) |*item| {
                    const child = try f.load(item, depth + 1, mutable);
                    height = @max(height, child.height.? + 1);
                    copy.appendAssumeCapacity(child);
                }
                break :arr .{ .array = copy };
            },
        };
        const node = try f.make(payload, mutable and (value == .object or value == .array));
        // Editors may hand the gesture itself back as a reply. The caller
        // expands action commands by editing that reply before retiring the
        // previous gesture. Keep all edit results independent of the input.
        if (!node.writable and value != .number_string and f.entry != .ct_action and f.entry != .ct_interact) {
            node.original = source;
            node.height = height;
        }
        return node;
    }

    const Memo = std.AutoHashMapUnmanaged(*Node, V);
    pub fn snapshot(f: *Frame, node: *Node) !V {
        var memo: Memo = .empty;
        return f.freeze(node, &memo, 0);
    }

    pub fn query(f: *Frame, value: CTV) !V {
        const node = value orelse return .{ .object = .empty };
        if (node.value != .object) return error.InvalidPluginRequest;
        try f.forward(node, null);
        const result = try f.snapshot(node);
        try f.pool.requireJson(result);
        return result;
    }

    // A forwarded subtree becomes part of the result, even if no leaf
    // was read through C. Check its representation and depth once, without
    // allocating handles or generating observations of all its descendants.
    fn checkBorrowed(f: *Frame, v: V, depth: usize) !usize {
        if (depth > max_depth) return error.PluginValueTooDeep;
        const children = switch (v) {
            .array => |list| list.items,
            .object => |map| blk: {
                for (map.keys()) |name| try validString(name);
                break :blk map.values();
            },
            .float => return if (std.math.isFinite(v.float)) 0 else error.InvalidPluginNumber,
            .number_string => {
                if (f.pool.lookup(v) == null and !std.math.isFinite(try std.fmt.parseFloat(f64, v.number_string))) return error.InvalidPluginNumber;
                return 0;
            },
            .string => {
                try validString(v.string);
                return 0;
            },
            else => return 0,
        };
        var height: usize = 0;
        for (children) |item| height = @max(height, try f.checkBorrowed(item, depth + 1) + 1);
        return height;
    }

    fn freeze(f: *Frame, node: *Node, memo: *Memo, depth: usize) !V {
        if (node.height == null) node.height = try f.checkBorrowed(node.original.?.*, depth);
        if (depth + node.height.? > max_depth) return error.PluginValueTooDeep;
        if (memo.get(node)) |v| return v;
        if (node.original) |source| {
            if ((f.entry != .ct_action and f.entry != .ct_interact) or (source.* != .array and source.* != .object)) return source.*;
            // Detach only exported edit data. A plain JSON subtree needs no
            // intermediate C handles. Binary leaves in action state must
            // retain their pool tokens, which are identified by address.
            if (f.pool.leaves.count() == 0) {
                const copy = try @import("../../values.zig").clone(f.out, source.*);
                try memo.put(f.temp, node, copy);
                return copy;
            }
            try node.expand();
        }
        var result: V = undefined;
        switch (node.value) {
            .none => return .null,
            .boolean => |b| return .{ .bool = b },
            .integer => |n| return .{ .integer = n },
            .float => |n| return .{ .float = n },
            .string => |s| return .{ .string = try f.out.dupe(u8, s) },
            .bytes, .resource => {
                const pool = f.ctx.pool orelse return error.NonJsonPluginResult;
                const token = try pool.put(f.out, switch (node.value) {
                    .bytes => |bytes| .{ .bytes = bytes },
                    .resource => |r| .{ .resource = r },
                    else => unreachable,
                });
                node.original = try f.pin(token);
                return token;
            },
            .object => |map| {
                result = .{ .object = .empty };
                try result.object.ensureTotalCapacity(f.out, map.count());
                var it = map.iterator();
                while (it.next()) |pair| {
                    const name = try f.out.dupe(u8, pair.key_ptr.*);
                    result.object.putAssumeCapacity(name, try f.freeze(pair.value_ptr.*, memo, depth + 1));
                }
            },
            .array => |list| {
                result = .{ .array = try std.json.Array.initCapacity(f.out, list.items.len) };
                for (list.items) |child| result.array.appendAssumeCapacity(try f.freeze(child, memo, depth + 1));
            },
        }
        try memo.put(f.temp, node, result);
        return result;
    }

    const Write = union(enum) { put: CString, append, set: usize };
    pub fn modify(f: *Frame, dest: CTV, child: CTV, write: Write) !void {
        const node = dest orelse return error.InvalidPluginDestination;
        if (!node.writable) return error.ImmutablePluginInput;
        if (child) |v| {
            f.pass += 1;
            try v.checkChild(node, f.pass, 0);
        }
        switch (write) {
            .append, .set => {
                if (node.value != .array or child == null) return error.InvalidPluginArrayWrite;
                const list = &node.value.array;
                if (write == .append) return list.append(f.temp, child.?);
                if (write.set >= list.items.len) return error.InvalidPluginIndex;
                list.items[write.set] = child.?;
            },
            .put => |name| {
                if (node.value != .object or name == null) return error.InvalidPluginObjectWrite;
                const map = &node.value.object;
                const k = std.mem.span(name.?);
                if (!std.unicode.utf8ValidateSlice(k)) return error.InvalidPluginString;
                if (child) |v| {
                    if (map.getPtr(k)) |slot| {
                        slot.* = v;
                        return;
                    }
                    try map.put(f.temp, try f.temp.dupeSentinel(u8, k, 0), v);
                } else {
                    _ = map.swapRemove(k);
                }
                node.sorted = false;
            },
        }
    }
};
