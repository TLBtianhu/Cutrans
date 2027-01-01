//! Immutable accelerators for object arrays inside one composition. The rows
//! themselves own every key. Each table stores just 32-bit positions plus
//! hash metadata, and lives in the same arena as the rows it indexes.
const std = @import("std");
const V = std.json.Value;
const S = []const u8;
const A = std.mem.Allocator;
const validKey = @import("../validator/schema.zig").validKey;

fn key(row: V) ?S {
    if (row != .object) return null;
    const id = row.object.get("$id") orelse return null;
    return if (id == .string) id.string else null;
}

const Positions = struct {
    rows: []const V,
    pub fn hash(p: Positions, i: u32) u64 {
        return std.hash_map.hashString(key(p.rows[i]).?);
    }
    pub fn eql(p: Positions, i: u32, j: u32) bool {
        return std.mem.eql(u8, key(p.rows[i]).?, key(p.rows[j]).?);
    }
};
const Names = struct {
    rows: []const V,
    pub fn hash(_: Names, name: S) u64 {
        return std.hash_map.hashString(name);
    }
    pub fn eql(n: Names, name: S, i: u32) bool {
        return std.mem.eql(u8, name, key(n.rows[i]).?);
    }
};
const Table = std.HashMapUnmanaged(u32, void, Positions, 80);

// The same immutable row array can be offered by many menus. Keep one bit
// per position and naming rule (local schema or published catalogue).
// A new schema or a reader racing the first fill can always compute locally.
const Cache = struct {
    const Flags = struct {
        state: std.atomic.Value(enum(u8) { empty, writing, ready }) = .init(.empty),
        digest: [64]u8 = undefined,
    };
    const Caption = struct {
        flags: Flags = .{},
        hash: [32]u8 = undefined,
    };
    positions: Table,
    repeated: []u8,
    flags: [2]Flags = .{ .{}, .{} },
    captions: [2]Caption = .{ .{}, .{} },
};

pub const Directory = struct {
    tables: std.AutoHashMapUnmanaged(usize, *Cache) = .empty,

    /// The composition retains each shared branch for at least as long as
    /// its directory. Copy only table descriptors into this outer lookup.
    pub fn borrow(d: *Directory, a: A, branch: *const Directory) !void {
        var it = branch.tables.iterator();
        while (it.next()) |entry| try d.tables.put(a, entry.key_ptr.*, entry.value_ptr.*);
    }

    // "$id" is reserved for schema identity rows. Positional arrays of
    // samples, colours and points never receive keys or an index.
    pub fn capture(d: *Directory, a: A, value: V) anyerror!void {
        switch (value) {
            .object => for (value.object.values()) |child| {
                if (child == .array or child == .object) try d.capture(a, child);
            },
            .array => {
                const rows = value.array.items;
                if (rows.len == 0) return;
                if (rows.len >= 16 and rows.len < (1 << 30) and key(rows[0]) != null) {
                    const ctx = Positions{ .rows = rows };
                    var table: Table = .empty;
                    try table.ensureTotalCapacityContext(a, @intCast(rows.len), ctx);
                    for (rows, 0..) |row, i| {
                        if (!validKey(key(row) orelse return error.InvalidRowKey)) return error.InvalidRowKey;
                        if (table.getOrPutAssumeCapacityContext(@intCast(i), ctx).found_existing)
                            return error.DuplicateRowKey;
                    }
                    const entry = try a.create(Cache);
                    entry.* = .{ .positions = table, .repeated = try a.alloc(u8, 2 * ((rows.len + 7) / 8)) };
                    try d.tables.put(a, @intFromPtr(rows.ptr), entry);
                }
                // Items in a normalized array share their declared type.
                if (rows[0] == .array or rows[0] == .object)
                    for (rows) |child| try d.capture(a, child);
            },
            else => {},
        }
    }

    pub const Index = struct {
        rows: []const V,
        cache: *Cache,

        pub fn find(index: Index, id: S) ?usize {
            return index.cache.positions.getKeyAdapted(id, Names{ .rows = index.rows }) orelse return null;
        }

        // The rows and declaration determine labels and duplicate suffixes.
        // A sibling edit reuses this index, never retaining the old snapshot.
        pub fn captionHash(index: Index, a: A, digest: S, labels: anytype) ![32]u8 {
            const c = &index.cache.captions[@intFromBool(labels.local_title != null)];
            if (digest.len == 64) {
                const flag = &c.flags;
                if (flag.state.load(.acquire) == .ready and std.mem.eql(u8, &flag.digest, digest)) return c.hash;
                if (flag.state.cmpxchgStrong(.empty, .writing, .acquire, .acquire) == null) {
                    errdefer flag.state.store(.empty, .release);
                    c.hash = try labels.hash(a);
                    flag.digest = digest[0..64].*;
                    flag.state.store(.ready, .release);
                    return c.hash;
                }
            }
            return labels.hash(a);
        }

        pub fn repeated(index: Index, a: A, digest: S, local: bool, labels: anytype) !?[]const u8 {
            if (digest.len != 64) return null;
            const c = &index.cache.flags[@intFromBool(local)];
            const bytes = index.cache.repeated;
            const bits = if (local) bytes[0 .. bytes.len / 2] else bytes[bytes.len / 2 ..];
            switch (c.state.load(.acquire)) {
                .ready => return if (std.mem.eql(u8, &c.digest, digest)) bits else null,
                .writing => return null,
                .empty => {},
            }
            if (c.state.cmpxchgStrong(.empty, .writing, .acquire, .acquire) != null) return null;
            errdefer c.state.store(.empty, .release);
            try labels.fill(a, bits);
            c.digest = digest[0..64].*;
            c.state.store(.ready, .release);
            return bits;
        }
    };

    // No index for this array and a missing key in this array are distinct.
    // Only the former needs a second lookup in local data.
    pub fn bind(d: *const Directory, rows: []const V) ?Index {
        if (rows.len == 0) return null;
        const cache = d.tables.get(@intFromPtr(rows.ptr)) orelse return null;
        if (cache.positions.count() != rows.len) return null;
        return .{ .rows = rows, .cache = cache };
    }

    // A preview can share some, all or none of the original arrays. Only
    // lend an index for an exact match while this snapshot is still pinned.
    pub fn has(raw: *const anyopaque, rows: []const V) bool {
        const d: *const Directory = @ptrCast(@alignCast(raw));
        return d.bind(rows) != null;
    }
    pub fn find(raw: *const anyopaque, rows: []const V, id: S) ?usize {
        const d: *const Directory = @ptrCast(@alignCast(raw));
        const index = d.bind(rows) orelse return null;
        return index.find(id);
    }
};
