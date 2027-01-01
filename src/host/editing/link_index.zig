//! A declared connection is not a read dependency. An invocation asks for
//! one ID; only that check is recorded. The index below only answers which
//! IDs are declared, never whether their targets are present or up to date.
const std = @import("std");
const j = @import("../values.zig");
const Schema = @import("schema.zig");
const declaration = @import("../validator/schema.zig");
const Snapshot = @import("../environment/store.zig").Snapshot;
const A = j.A;
const V = j.V;
const S = j.S;

pub const Refs = Lookup(.ref);
pub const Assets = Lookup(.asset);

test "racing observers publish one table independent of the loaded manifest" {
    const t = std.testing;
    const Reader = struct {
        slot: *Refs.Slot,
        gate: *std.Io.Event,
        spec: V,
        values: V,
        result: ?*const Refs.Table = null,

        fn read(r: *@This()) void {
            r.gate.waitUncancelable(t.io);
            r.result = r.slot.borrow(t.allocator, "A", r.spec, r.values) catch null;
        }
    };
    var slot: Refs.Slot = .{};
    defer slot.deinit();
    const published = build: {
        var arena = std.heap.ArenaAllocator.init(t.allocator);
        defer arena.deinit();
        const a = arena.allocator();
        const spec = try std.json.parseFromSliceLeaky(V, a,
            \\{"type":"array","items":{"type":"ref","format":["audio.test","audio.signal"]}}
        , .{ .allocate = .alloc_always });
        var rows = try std.json.Array.initCapacity(a, 2048);
        for (1..2049) |n| rows.appendAssumeCapacity(j.int(@intCast(n)));
        var gate: std.Io.Event = .unset;
        var left = Reader{ .gate = &gate, .slot = &slot, .spec = spec, .values = .{ .array = rows } };
        var right = left;
        const thread = try std.Thread.spawn(.{}, Reader.read, .{&left});
        gate.set(t.io);
        right.read();
        thread.join();
        try t.expect(left.result != null and left.result == right.result);
        try t.expect(try slot.borrow(t.allocator, "B", spec, right.values) == null);
        break :build left.result.?;
    };
    const first = published.ids.get(1).?;
    try t.expect(j.has(first.*, "audio.signal"));
    try t.expectEqual(first, published.ids.get(2048).?);
}

pub fn Lookup(comptime kind: declaration.Kind) type {
    return struct {
        const Self = @This();
        const Result = if (kind == .ref) *const V else void;
        pub const Table = struct {
            pub const wanted = kind;
            a: A,
            ids: std.AutoHashMapUnmanaged(i64, Result) = .empty,
            // Copy one format per declaration, never a manifest pointer or a
            // format for each occurrence. Packages can be unloaded separately.
            formats: std.AutoHashMapUnmanaged(usize, *const V) = .empty,

            pub fn visit(t: *Table, leaf: declaration.Kind, node: V, value: V, _: V) !void {
                if (leaf != kind) return;
                const n = if (kind == .asset) try j.number(value) else try declaration.integer(value);
                if (n == 0) return;
                const entry = try t.ids.getOrPut(t.a, n);
                if (kind == .asset) return;
                if (entry.found_existing) return;
                const f = try t.formats.getOrPut(t.a, @intFromPtr(node.object.values().ptr));
                if (!f.found_existing) {
                    const copy = try t.a.create(V);
                    copy.* = try j.clone(t.a, try j.field(node, "format"));
                    f.value_ptr.* = copy;
                }
                entry.value_ptr.* = f.value_ptr.*;
            }
        };

        const Owned = struct {
            arena: std.heap.ArenaAllocator,
            digest: S,
            table: Table,

            fn destroy(o: *Owned) void {
                const a = o.arena.child_allocator;
                o.arena.deinit();
                a.destroy(o);
            }
        };

        // One publication per immutable field and kind. Concurrent observers
        // may race to build the first table, but do not wait for one another.
        pub const Slot = struct {
            ready: std.atomic.Value(?*Owned) = .init(null),

            pub fn deinit(s: *Slot) void {
                if (s.ready.load(.acquire)) |o| o.destroy();
            }

            pub fn borrow(s: *Slot, a: A, digest: S, spec: V, value: V) !?*const Table {
                if (s.ready.load(.acquire)) |o| return if (j.eq(o.digest, digest)) &o.table else null;
                const o = try a.create(Owned);
                o.* = .{ .arena = .init(a), .digest = undefined, .table = undefined };
                errdefer o.destroy();
                const alloc = o.arena.allocator();
                o.digest = try alloc.dupe(u8, digest);
                o.table = .{ .a = alloc };
                try Schema.visitConnections(&o.table, spec, value);
                if (s.ready.cmpxchgStrong(null, o, .acq_rel, .acquire)) |winner| {
                    o.destroy();
                    return if (j.eq(winner.?.digest, digest)) &winner.?.table else null;
                }
                return &o.table;
            }
        };

        // The short list itself belongs to the invocation. Small fields and
        // unpublished edits are indexed there, in schema order; large unchanged
        // fields borrow tables owned by the snapshot even after a sibling edit.
        tables: std.ArrayList(*const Table) = .empty,
        next: usize = 0,
        local: ?*Table = null,

        pub fn get(self: *Self, a: A, pin: ?*const Snapshot, c: V, schema: V, digest: S, n: i64) !?Result {
            if (schema == .null) return null;
            // A failed allocation may have interrupted getOrPut or left a
            // partial table. A plugin can retry within the same invocation.
            errdefer self.* = .{};
            for (self.tables.items) |table| if (table.ids.get(n)) |found| return found;
            // A declared scalar can satisfy a request before a long list of
            // references. Stop at the first occurrence, resume on a later miss.
            const fields = (try j.field(schema, "fields")).object;
            const values = try j.field(c, "values");
            while (self.next < fields.count()) {
                const i = self.next;
                const spec = fields.values()[i];
                const name = fields.keys()[i];
                if (!Schema.containsKind(spec, kind)) {
                    self.next += 1;
                    continue;
                }
                const value = try j.field(values, name);
                const borrowed = if (pin) |s| try s.linkTable(kind, c, name, spec, value, digest) else null;
                if (borrowed) |shared| {
                    try self.tables.append(a, shared);
                    self.local = null;
                } else {
                    if (self.local == null) {
                        self.local = try a.create(Table);
                        self.local.?.* = .{ .a = a };
                        try self.tables.append(a, self.local.?);
                    }
                    try Schema.visitConnections(self.local.?, spec, value);
                }
                self.next += 1;
                if (self.tables.getLast().ids.get(n)) |found| return found;
            }
            return null;
        }
    };
}
