//! Private binary leaves of a projection. One arena and Pool per operation,
//! shared by nested reads. Neither is shared across concurrent evaluations.
const std = @import("std");
const storage = @import("storage.zig");
const A = std.mem.Allocator;
const V = std.json.Value;
const S = []const u8;

pub const Callback = ?*const fn (?*anyopaque) callconv(.c) void;
pub const Resource = struct {
    name: S,
    native: *anyopaque,
    cost: usize,
    release: Callback,
    wait: Callback,
    previous: ?*Resource = null,

    pub fn handle(self: *Resource, name: S) !*anyopaque {
        if (!std.mem.eql(u8, name, self.name)) return error.InvalidResourceType;
        if (self.wait) |sync| {
            self.wait = null;
            sync(self.native);
        }
        return self.native;
    }
};

pub const Leaf = union(enum) {
    bytes: S,
    resource: *Resource,
};

// One allocation can be borrowed by multiple nodes in an evaluation and
// retained by an independent cache. Pages bypass the arena growth factor.
// Never infer ownership from alignment, length or a plugin-supplied address.
pub const Block = @import("../delivery/pixel_block.zig").Block;

/// Metadata belongs to the operation arena. The caller must deinit the
/// pool before releasing either the arena or the code containing callbacks.
pub const Pool = struct {
    leaves: std.AutoHashMapUnmanaged([*]const u8, Leaf) = .empty,
    states: std.StringHashMapUnmanaged(V) = .empty,
    resources: ?*Resource = null,
    resource_cost: usize = 0,
    blocks: std.AutoHashMapUnmanaged([*]const u8, *Block) = .empty,
    // Small PCM and other binaries live in the operation arena. Large
    // pages have their own lifetime and are charged by Block instead.
    small: storage.Owner = .{ .account = storage.outputs },
    ephemeral: bool = false,

    pub const shared_min = 64 * 1024;

    pub fn buffer(self: *Pool, a: A, len: usize) ![]align(16) u8 {
        if (len < shared_min) {
            const b = try self.small.slice(a, len);
            @memset(b, 0);
            return b;
        }
        const allocation = try Block.create(len);
        errdefer allocation.release();
        try self.blocks.put(a, allocation.memory.ptr, allocation);
        return allocation.memory;
    }

    pub fn backing(self: *const Pool, bytes: S) ?*Block {
        const block = self.blocks.get(bytes.ptr) orelse return null;
        return if (bytes.len == block.memory.len) block else null;
    }

    /// CT.buffer also serves PCM and scratch storage. Only promote a small
    /// leaf once a shareable projection has identified it as image pixels.
    /// Replace the token's backing before the first subscriber can see it.
    pub fn promoteImage(self: *Pool, a: A, value: V) !void {
        if (self.ephemeral) return;
        const bytes = self.data(value) orelse return error.ExpectedRGBA;
        if (bytes.len >= shared_min or self.backing(bytes) != null) return;
        const block = try Block.create(bytes.len);
        errdefer block.release();
        try self.blocks.put(a, block.memory.ptr, block);
        @memcpy(block.memory, bytes);
        block.mark(bytes.len);
        self.leaves.getPtr(value.number_string.ptr).?.* = .{ .bytes = block.memory };
    }

    pub fn share(self: *const Pool, dst: *Pool, a: A, bytes: S) !bool {
        const block = self.backing(bytes) orelse return false;
        const dest = try dst.blocks.getOrPut(a, bytes.ptr);
        if (!dest.found_existing) dest.value_ptr.* = block.retain();
        return true;
    }

    pub fn deinit(self: *Pool) void {
        // Reverse creation order. An outer resource can depend on a nested
        // read, and release must run even for failed or unused results.
        while (self.resources) |r| {
            self.resources = r.previous;
            if (r.release) |release| release(r.native);
        }
        var it = self.blocks.valueIterator();
        while (it.next()) |block| block.*.release();
        self.small.release();
        self.* = .{};
    }

    pub fn own(self: *Pool, a: A, name: S, native: *anyopaque, cost: usize, release: Callback, wait: Callback) !*Resource {
        const r = try a.create(Resource);
        r.* = .{
            .name = try a.dupe(u8, name),
            .native = native,
            .cost = cost,
            .release = release,
            .wait = wait,
            .previous = self.resources,
        };
        self.resources = r;
        self.resource_cost +|= cost;
        return r;
    }

    pub fn saveState(self: *Pool, a: A, key: S, value: V) !void {
        if (self.states.getPtr(key)) |slot| {
            slot.* = value;
        } else try self.states.put(a, try a.dupe(u8, key), value);
    }

    // JSON's number_string variant never contains "null" when parsed from
    // JSON. Use a unique slice's identity, not its contents, to name a leaf.
    // No pointer or index is encoded in the value, even if serialized by
    // mistake. A copied marker or one from another pool is never resolved.
    const marker = "null";
    pub fn put(self: *Pool, a: A, leaf: Leaf) !V {
        const token = try a.dupe(u8, marker);
        try self.leaves.put(a, token.ptr, leaf);
        return .{ .number_string = token };
    }

    /// Borrow bytes valid for the entire operation, e.g. a loaded asset.
    pub fn putBytes(self: *Pool, a: A, bytes: S) !V {
        return self.put(a, .{ .bytes = bytes });
    }

    pub fn lookup(self: *const Pool, value: V) ?Leaf {
        if (value != .number_string or value.number_string.len != marker.len) return null;
        return self.leaves.get(value.number_string.ptr);
    }

    pub fn data(self: *const Pool, value: V) ?S {
        const item = self.lookup(value) orelse return null;
        return if (item == .bytes) item.bytes else null;
    }

    pub fn isResource(self: *const Pool, value: V) bool {
        return (self.lookup(value) orelse return false) == .resource;
    }

    /// At all JSON boundaries reject even a detached or foreign marker.
    pub fn requireJson(self: *const Pool, value: V) !void {
        switch (value) {
            .object => |m| for (m.values()) |child| try self.requireJson(child),
            .array => |list| for (list.items) |child| try self.requireJson(child),
            .number_string => |s| if (std.mem.eql(u8, s, marker)) return error.NonJsonPluginResult,
            else => {},
        }
    }
};

/// Disposable state for one execution lane on a single immutable snapshot.
/// Move only handles reachable from state, never memoized frames or borrowed
/// asset pointers. Release on the same lane, before the registry is unloaded.
pub const Cache = struct {
    arena: std.heap.ArenaAllocator = .init(std.heap.page_allocator),
    pool: Pool = .{},
    const limit = 512 * 1024 * 1024;

    pub fn deinit(self: *Cache) void {
        self.pool.deinit();
        self.arena.deinit();
        self.* = .{};
    }

    pub fn capture(self: *Cache, previous: *Pool) void {
        self.deinit();
        if (previous.states.count() == 0) return;
        transfer(previous, &self.pool, self.arena.allocator()) catch self.deinit();
    }

    pub fn restore(self: *Cache, dest: *Pool, a: A) void {
        std.debug.assert(dest.states.count() == 0 and dest.leaves.count() == 0 and dest.resources == null);
        if (self.pool.states.count() == 0) return;
        transfer(&self.pool, dest, a) catch dest.deinit();
        self.deinit();
    }

    const Move = struct {
        a: A,
        src: *Pool,
        dst: *Pool,
        handles: std.AutoHashMapUnmanaged(*Resource, *Resource) = .empty,
        budget: usize = 1024 * 1024,

        fn debit(m: *Move, n: usize) !void {
            if (n > m.budget) return error.Uncacheable;
            m.budget -= n;
        }
        fn clone(m: *Move, v: V) anyerror!V {
            try m.debit(@sizeOf(V));
            switch (v) {
                .object => |obj| {
                    var out: V = .{ .object = .empty };
                    for (obj.keys(), obj.values()) |key, child| {
                        try m.debit(key.len);
                        try out.object.put(m.a, try m.a.dupe(u8, key), try m.clone(child));
                    }
                    return out;
                },
                .array => |arr| {
                    var out = std.json.Array.init(m.a);
                    for (arr.items) |child| try out.append(try m.clone(child));
                    return .{ .array = out };
                },
                .string => |s| {
                    try m.debit(s.len);
                    return .{ .string = try m.a.dupe(u8, s) };
                },
                .number_string => {
                    const leaf = m.src.lookup(v) orelse return error.Uncacheable;
                    if (leaf != .resource) return error.Uncacheable;
                    const old = leaf.resource;
                    const entry = try m.handles.getOrPut(m.a, old);
                    if (!entry.found_existing) {
                        if (old.cost > limit - m.dst.resource_cost) return error.Uncacheable;
                        try m.debit(old.name.len);
                        // No transfer of ownership until the entire copy succeeds.
                        entry.value_ptr.* = try m.dst.own(m.a, old.name, old.native, old.cost, null, old.wait);
                    }
                    return m.dst.put(m.a, .{ .resource = entry.value_ptr.* });
                },
                else => return v,
            }
        }
    };

    fn transfer(src: *Pool, dst: *Pool, a: A) !void {
        var move = Move{ .a = a, .src = src, .dst = dst };
        var it = src.states.iterator();
        while (it.next()) |entry| {
            try move.debit(entry.key_ptr.*.len);
            try dst.saveState(a, entry.key_ptr.*, try move.clone(entry.value_ptr.*));
        }
        // Keep release order even if the state refers to handles in reverse.
        var cursor = src.resources;
        dst.resources = null;
        var link = &dst.resources;
        while (cursor) |old| : (cursor = old.previous) {
            if (move.handles.get(old)) |replacement| {
                replacement.release = old.release;
                old.release = null;
                link.* = replacement;
                link = &replacement.previous;
            }
        }
        link.* = null;
    }
};

test "a frame cache transfers only owned instance state, preserving aliases and exact lifetime" {
    const t = std.testing;
    const Counter = struct {
        fn done(ctx: ?*anyopaque) callconv(.c) void {
            const count: *u32 = @ptrCast(@alignCast(ctx.?));
            count.* += 1;
        }
    };
    var calls: u32 = 0;
    var saved: Cache = .{};
    defer saved.deinit();
    {
        var arena = std.heap.ArenaAllocator.init(t.allocator);
        defer arena.deinit();
        const a = arena.allocator();
        var src: Pool = .{};
        defer src.deinit();
        const one = try src.own(a, "decoder", &calls, 80, Counter.done, null);
        _ = try src.own(a, "scratch", &calls, 100, Counter.done, null);
        try src.saveState(a, "upstream", try src.put(a, .{ .resource = one }));
        try src.saveState(a, "same", try src.put(a, .{ .resource = one }));
        saved.capture(&src);
    }
    try t.expectEqual(1, calls);
    for (0..3) |_| {
        var arena = std.heap.ArenaAllocator.init(t.allocator);
        defer arena.deinit();
        var dst: Pool = .{};
        defer dst.deinit();
        saved.restore(&dst, arena.allocator());
        const leaf = dst.lookup(dst.states.get("upstream").?).?.resource;
        try t.expect(leaf == dst.lookup(dst.states.get("same").?).?.resource);
        try t.expectEqual(80, dst.resource_cost);
        saved.capture(&dst);
    }
    try t.expectEqual(1, calls);
    saved.deinit();
    try t.expectEqual(2, calls);
}

test "a discarded instance cache cannot retain a borrowed byte slice" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var src: Pool = .{};
    defer src.deinit();
    var saved: Cache = .{};
    defer saved.deinit();
    try src.saveState(a, "borrow", try src.putBytes(a, "old"));
    saved.capture(&src);
    try std.testing.expectEqual(0, saved.pool.states.count());
}

test "shared page survives producer, duplicate transfer, and a foreign source" {
    var a = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer a.deinit();
    var src = Pool{};
    defer src.deinit();
    var dst = Pool{};
    defer dst.deinit();
    const buf = try src.buffer(a.allocator(), 65537);
    try std.testing.expect(std.mem.allEqual(u8, buf, 0));
    buf[65536] = 223;
    try std.testing.expect(!try src.share(&dst, a.allocator(), buf[0..65536]));
    try std.testing.expect(try src.share(&dst, a.allocator(), buf));
    try std.testing.expect(try src.share(&dst, a.allocator(), buf));
    const value = try dst.putBytes(a.allocator(), buf);
    src.deinit();
    try std.testing.expectEqual(223, dst.data(value).?[65536]);
    try std.testing.expectEqual(1, dst.blocks.get(buf.ptr).?.refs.readers());
}
