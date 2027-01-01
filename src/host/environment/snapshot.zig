//! Immutable revisions own their indices and media. A borrower must keep
//! the revision pinned while reading any of its rows or nested fields.
const j = @import("../values.zig");
const assets = @import("assets.zig");
const std = @import("std");
const equal = @import("../editing/merge.zig").equal;
const Directory = @import("../editing/row_index.zig").Directory;
const Links = @import("../editing/link_index.zig");
const sameStorage = @import("../validator/schema.zig").sameStorage;
const A = std.mem.Allocator;
const V = std.json.Value;
const Disk = assets.Disk;

const get = j.valueOrNull;
const documents = @import("../documents.zig");
pub const format_name = "cutrans/49";
const empty =
    \\{"format":"cutrans/49","revision":0,"next":1,"comps":{},"assets":{},"folders":{},"packages":{}}
;
pub const fields = .{ "comps", "assets", "folders", "packages" };
pub const max_id = 9_007_199_254_740_991;

pub fn validate(v: V) !void {
    const format = get(v, "format");
    const rev = get(v, "revision");
    const next = get(v, "next");
    if (format != .string or !std.mem.eql(u8, format.string, format_name) or v.object.count() != 7 or
        rev != .integer or rev.integer < 0 or rev.integer > max_id or
        next != .integer or next.integer < 1 or next.integer > max_id) return error.InvalidEnvironment;
    inline for (fields) |field| if (get(v, field) != .object) return error.InvalidEnvironment;
    const comps = get(v, "comps").object;
    for (comps.keys(), comps.values()) |key, comp| {
        const id = get(comp, "id");
        const plugin = get(comp, "plugin");
        if (id != .integer or id.integer <= 0 or id.integer >= next.integer or comp.object.count() != 4 or
            plugin != .string or plugin.string.len == 0 or get(comp, "title") != .string or
            get(comp, "values") != .object) return error.InvalidEnvironment;
        var buf: [20]u8 = undefined;
        const canonical = std.fmt.bufPrint(&buf, "{d}", .{id.integer}) catch unreachable;
        if (!std.mem.eql(u8, canonical, key)) return error.InvalidEnvironment;
    }
}

// A large field in a composition owns its payload and lookup tables together.
// Subsequent edits hold a reference to that exact field, never to its parent
// composition or revision. Small fields stay in the composition arena.
const Branch = struct {
    arena: std.heap.ArenaAllocator,
    refs: std.atomic.Value(usize) = .init(1),
    value: V,
    rows: Directory = .{},
    ref_index: Links.Refs.Slot = .{},
    asset_index: Links.Assets.Slot = .{},

    fn large(value: V) bool {
        // Count the whole subtree, not just the width of one level. Bound
        // the size probe itself, even for deep trees of short arrays.
        var remaining: usize = 16;
        return exceeds(value, &remaining);
    }

    fn exceeds(value: V, remaining: *usize) bool {
        const children = switch (value) {
            .array => value.array.items,
            .object => value.object.values(),
            .string => return value.string.len >= 4096,
            else => return false,
        };
        if (children.len >= remaining.*) return true;
        remaining.* -= children.len;
        for (children) |child| if (exceeds(child, remaining)) return true;
        return false;
    }

    fn create(a: A, value: V) !*Branch {
        const b = try a.create(Branch);
        b.* = .{ .arena = .init(a), .value = undefined };
        errdefer b.release();
        b.value = try j.clone(b.arena.allocator(), value);
        try b.rows.capture(b.arena.allocator(), b.value);
        return b;
    }
    fn retain(b: *Branch) *Branch {
        _ = b.refs.fetchAdd(1, .monotonic);
        return b;
    }
    fn release(b: *Branch) void {
        if (b.refs.fetchSub(1, .acq_rel) != 1) return;
        const a = b.arena.child_allocator;
        b.ref_index.deinit();
        b.asset_index.deinit();
        b.arena.deinit();
        a.destroy(b);
    }
};

const Composition = struct {
    arena: std.heap.ArenaAllocator,
    refs: std.atomic.Value(usize) = .init(1),
    value: V,
    rows: Directory = .{},

    branches: std.StringHashMapUnmanaged(*Branch) = .empty,

    /// The number is the file name. Everything else a person may read or edit.
    pub fn text(c: *const Composition, a: A) ![]u8 {
        const v = c.value.object;
        return documents.documentText(a, .{
            .plugin = v.get("plugin").?,
            .title = v.get("title").?,
            .values = v.get("values").?,
        });
    }

    fn cloneValues(c: *Composition, value: V, old: ?*Composition) !V {
        const a = c.arena.allocator();
        var out = j.empty;
        try out.object.ensureTotalCapacity(a, value.object.count());
        for (value.object.keys(), value.object.values()) |k, field| {
            const name = try a.dupe(u8, k);
            const prev = if (old) |prior| prior.branches.get(k) else null;
            const shared = prev != null and sameStorage(prev.?.value, field);
            if (!shared and !Branch.large(field)) {
                const copied = try j.clone(a, field);
                try c.rows.capture(a, copied);
                out.object.putAssumeCapacity(name, copied);
                continue;
            }
            // Complete all fallible insertion work before taking ownership.
            try c.branches.ensureUnusedCapacity(a, 1);
            const branch = if (shared) prev.?.retain() else try Branch.create(c.arena.child_allocator, field);
            c.branches.putAssumeCapacity(name, branch);
            try c.rows.borrow(a, &branch.rows);
            out.object.putAssumeCapacity(name, branch.value);
        }
        return out;
    }

    fn create(a: A, value: V, old: ?*Composition) !*Composition {
        const c = try a.create(Composition);
        c.* = .{ .arena = .init(a), .value = undefined };
        errdefer c.release();
        const arena = c.arena.allocator();
        c.value = j.empty;
        try c.value.object.ensureTotalCapacity(arena, value.object.count());
        for (value.object.keys(), value.object.values()) |name, field| {
            const stored = if (j.eq(name, "values")) try c.cloneValues(field, old) else try j.clone(arena, field);
            c.value.object.putAssumeCapacity(try arena.dupe(u8, name), stored);
        }
        return c;
    }

    fn retain(c: *Composition) *Composition {
        _ = c.refs.fetchAdd(1, .monotonic);
        return c;
    }

    fn release(c: *Composition) void {
        if (c.refs.fetchSub(1, .acq_rel) != 1) return;
        const a = c.arena.child_allocator;
        var it = c.branches.valueIterator();
        while (it.next()) |branch| branch.*.release();
        c.arena.deinit();
        a.destroy(c);
    }
};

pub const Snapshot = struct {
    arena: std.heap.ArenaAllocator,
    refs: std.atomic.Value(usize) = .init(1),
    comps: std.StringArrayHashMapUnmanaged(*Composition) = .empty,
    blobs: assets.Blobs = .{},
    // Derived before publication. Disk writers never consult a live registry.
    // The index is not part of the work's logical values.
    member_origins: ?*Branch = null,
    value: V,

    pub fn memberOrigins(s: *const Snapshot) V {
        return if (s.member_origins) |index| index.value else j.empty;
    }

    /// The index owns only its own bytes, never a pointer to a previous
    /// revision. A long run of edits can thus share it past history eviction.
    pub fn inheritOrigins(s: *Snapshot, source: *const Snapshot) void {
        std.debug.assert(s.member_origins == null);
        if (source.member_origins) |index| s.member_origins = index.retain();
    }

    pub fn setOrigins(s: *Snapshot, index: V) !void {
        const next = if (index.object.count() != 0) try Branch.create(s.arena.child_allocator, index) else null;
        if (s.member_origins) |old| old.release();
        s.member_origins = next;
    }

    pub fn blank(a: A) !*Snapshot {
        const v = try std.json.parseFromSlice(V, a, empty, .{});
        defer v.deinit();
        return capture(a, v.value, null, null, null);
    }

    /// GUI job previews cross an arena boundary. Leave unchanged rows as
    /// null by key until the UI resolves them against the very same revision;
    /// never clone the environment's embedded, possibly still cold media.
    /// This private value is not a CUT document and cannot be persisted.
    pub fn previewDraft(a: A, draft: V, base: V) !V {
        var out = try j.copy(a, draft);
        inline for (.{ "comps", "assets" }) |field| {
            const rows = try j.field(draft, field);
            const before = try j.field(base, field);
            var changed = j.empty;
            for (rows.object.keys(), rows.object.values()) |key, row| {
                const original = j.get(before, key);
                const same = original != null and original.? == .object and row == .object and
                    original.?.object.values().ptr == row.object.values().ptr;
                try changed.object.put(a, key, if (same) .null else row);
            }
            try out.object.put(a, field, changed);
        }
        return out;
    }

    /// Retain a private preview, including freshly staged assets. Caller must
    /// own the base during capture and use a thread-safe, long-lived allocator.
    pub fn fromValue(a: A, draft: V, base: ?*Snapshot) !*Snapshot {
        const source = base orelse return capture(a, draft, base, null, null);
        var temp = std.heap.ArenaAllocator.init(a);
        defer temp.deinit();
        const t = temp.allocator();
        var value = try j.copy(t, draft);
        inline for (.{ "comps", "assets" }) |field| {
            const rows = try j.copy(t, try j.field(draft, field));
            for (rows.object.keys(), rows.object.values()) |key, *row| {
                if (row.* != .null) continue;
                if (!equal(get(draft, "revision"), get(source.value, "revision"))) return error.StaleRevision;
                row.* = j.get(get(source.value, field), key) orelse return error.StaleInput;
            }
            try value.object.put(t, field, rows);
        }
        return capture(a, value, source, null, null);
    }

    pub fn capture(a: A, draft: V, base: ?*Snapshot, source: ?*const assets.Blobs, disk: ?Disk) !*Snapshot {
        try validate(draft);
        try documents.checkChanges(draft, 0, if (base) |b| b.value else .null);
        const s = try a.create(Snapshot);
        s.* = .{ .arena = .init(a), .value = j.empty };
        errdefer s.release();
        const arena = s.arena.allocator();
        const entries = get(draft, "comps").object;
        var comps = j.empty;
        try comps.object.ensureTotalCapacity(arena, entries.count());
        try s.comps.ensureTotalCapacity(arena, entries.count());
        for (entries.keys(), entries.values()) |name, value| {
            const key = try arena.dupe(u8, name);
            const old = if (base) |b| b.comps.get(name) else null;
            const c = if (old != null and old.?.value.object.values().ptr == value.object.values().ptr)
                old.?.retain()
            else
                try Composition.create(a, value, old);
            s.comps.putAssumeCapacity(key, c);
            comps.object.putAssumeCapacity(key, c.value);
        }
        const media = try s.blobs.capture(arena, a, draft, disk, if (base) |b| &b.blobs else null, source);
        s.value = try j.obj(arena, .{
            .format = j.string(format_name),
            .revision = get(draft, "revision"),
            .next = get(draft, "next"),
            .comps = comps,
            .assets = media,
            .folders = try j.clone(arena, get(draft, "folders")),
            .packages = try j.clone(arena, get(draft, "packages")),
        });
        return s;
    }

    /// Borrowed for the lifetime of the pinned snapshot. An untouched
    /// composition shares its index across revisions and observers.
    pub fn rowIndex(s: *const Snapshot, key: []const u8) ?*const Directory {
        const c = s.comps.get(key) orelse return null;
        return &c.rows;
    }

    pub fn rowIndexById(s: *const Snapshot, id: i64) ?*const Directory {
        var buf: [32]u8 = undefined;
        return s.rowIndex(std.fmt.bufPrint(&buf, "{d}", .{id}) catch unreachable);
    }

    /// A draft can borrow an unchanged field, never the index of a replacement
    /// at the same path or the same revision. A package swap changes the schema.
    pub fn linkTable(s: *const Snapshot, comptime kind: @import("../validator/schema.zig").Kind, owner: V, name: []const u8, spec: V, value: V, digest: []const u8) !?*const Links.Lookup(kind).Table {
        var buf: [32]u8 = undefined;
        const id = try j.id(try j.field(owner, "id"));
        const c = s.comps.get(std.fmt.bufPrint(&buf, "{d}", .{id}) catch unreachable) orelse return null;
        const b = c.branches.get(name) orelse return null;
        if (!sameStorage(b.value, value)) return null;
        const plugin = try j.str(owner, "plugin");
        const expected = get(get(s.value, "packages"), plugin);
        if (expected != .string or !j.eq(expected.string, digest) or !j.eq(try j.str(c.value, "plugin"), plugin)) return null;
        const slot = if (kind == .ref) &b.ref_index else &b.asset_index;
        return slot.borrow(b.arena.child_allocator, digest, spec, value);
    }

    pub fn retain(s: *Snapshot) *Snapshot {
        _ = s.refs.fetchAdd(1, .monotonic);
        return s;
    }

    pub fn release(s: *Snapshot) void {
        if (s.refs.fetchSub(1, .acq_rel) != 1) return;
        const a = s.arena.child_allocator;
        for (s.comps.values()) |c| c.release();
        if (s.member_origins) |index| index.release();
        s.blobs.release();
        s.arena.deinit();
        a.destroy(s);
    }

    pub fn revision(s: *const Snapshot) i64 {
        return get(s.value, "revision").integer;
    }
};
