//! Evidence gathered by the value bridge for one immutable input version.
//! A choice by position, by identity and by query are different observations.
//! Keys and arguments are copied when evidence crosses an arena boundary.
const std = @import("std");
const j = @import("../values.zig");
const merge = @import("merge.zig");
const Schema = @import("schema.zig");
const Links = @import("link_index.zig");
const Catalog = @import("../registry/catalog.zig");
const Modules = @import("../registry/modules.zig").Modules;
const Observation = @import("../execution/bridge.zig").Observation;
const A = j.A;
const S = j.S;
const V = j.V;

test {
    _ = @import("origins.zig");
}

fn schemaAt(schema: V, path: S) ?V {
    var node = schema;
    var parts = std.mem.tokenizeScalar(u8, path, '/');
    while (parts.next()) |part| {
        if (j.get(node, "items")) |items| {
            node = items;
        } else node = j.get(j.get(node, "fields") orelse return null, part) orelse return null;
    }
    return node;
}

// Resolved paths from the bridge are unambiguous. Do not turn a numeric
// position into a stable identity. A lookup may have *failed* on purpose.
fn lookup(check: *Check, id: S, values: V, path: S) !?V {
    const a = check.a;
    if (std.mem.findScalar(u8, path, '~') != null) return merge.at(a, values, path) catch |err| switch (err) {
        error.PathNotFound, error.InvalidIndex, error.InvalidRowKey => null,
        else => return err,
    };
    if (path.len == 0) return values;
    if (path[0] != '/') return error.InvalidPointer;
    var item = values;
    var parts = std.mem.splitScalar(u8, path[1..], '/');
    while (parts.next()) |part| {
        switch (item) {
            .object => item = item.object.get(part) orelse return null,
            .array => |rows| {
                if (part.len > 0 and part[0] == '@') {
                    if (rows.items.len >= 16 and j.get(rows.items[0], "$id") != null) {
                        if (check.sharedIndex(id, rows.items)) |index| {
                            item = rows.items[index.find(part[1..]) orelse return null];
                            continue;
                        }
                        if (check.rows == null) check.rows = .{ .a = a };
                        item = try check.rows.?.lookup(item, part[1..]) orelse return null;
                        continue;
                    }
                    for (rows.items) |row| {
                        const key = j.get(row, "$id") orelse continue;
                        if (key == .string and j.eq(key.string, part[1..])) {
                            item = row;
                            break;
                        }
                    } else return null;
                } else {
                    const i = std.fmt.parseInt(usize, part, 10) catch return null;
                    if (i >= rows.items.len) return null;
                    item = rows.items[i];
                }
            },
            else => return null,
        }
    }
    return item;
}

pub fn observePath(a: A, values: V, path: S, kind: Observation) !V {
    var check = Check{ .a = a };
    return inspect(&check, "", values, path, kind);
}

fn inspect(check: *Check, id: S, values: V, path: S, kind: Observation) !V {
    const a = check.a;
    const hit = try lookup(check, id, values, path);
    if (kind == .presence) return .{ .bool = hit != null };
    const value = hit orelse return .null;
    switch (kind) {
        .presence => unreachable,
        .field => return value,
        .tag => return j.string(switch (value) {
            .integer, .float => "number",
            else => @tagName(value),
        }),
        .position => return j.get(value, "$id") orelse V{ .bool = true },
        .count => return j.int(@intCast(switch (value) {
            .object => value.object.count(),
            .array => value.array.items.len,
            else => 0,
        })),
        .names => {
            if (value != .object) return .null;
            const names = try a.dupe(S, value.object.keys());
            std.mem.sort(S, names, {}, struct {
                fn less(_: void, x: S, y: S) bool {
                    return std.mem.lessThan(u8, x, y);
                }
            }.less);
            var out = try std.json.Array.initCapacity(a, names.len);
            for (names) |name| out.appendAssumeCapacity(j.string(name));
            return .{ .array = out };
        },
    }
}

// A scan of a table reads the same field at many numeric positions. Store
// only the requested positions, with one bit per row in groups of 64. This
// keeps a sparse scan exact, leaves stable IDs untouched, and coalesces
// repeated reads even if another operation has already visited that column.
const Column = struct {
    table: S,
    name: S,
    first: usize,
    bit: u64,

    fn parse(path: S) ?Column {
        const last = std.mem.findScalarLast(u8, path, '/') orelse return null;
        if (last + 1 >= path.len or path[last + 1] == '@') return null;
        const leaf = std.ascii.isDigit(path[last + 1]);
        const left = if (leaf) last else std.mem.findScalarLast(u8, path[0..last], '/') orelse return null;
        if (!std.ascii.isDigit(path[left + 1])) return null;
        const ordinal = std.fmt.parseInt(usize, path[left + 1 .. if (leaf) path.len else last], 10) catch return null;
        return .{ .table = path[0..left], .name = if (leaf) "" else path[last + 1 ..], .first = ordinal & ~@as(usize, 63), .bit = @as(u64, 1) << @truncate(ordinal) };
    }

    fn inspectRows(c: Column, check: *Check, id: S, values: V, input: Input) !V {
        const table = try lookup(check, id, values, c.table) orelse return .null;
        if (table != .array) return .null;
        const rows = table.array.items;
        var requested = input.mask;
        var presence: u64 = 0;
        var ids: std.ArrayList(u8) = .empty;
        var result = try std.json.Array.initCapacity(check.a, if (input.kind == .field) @popCount(requested) else 0);
        while (requested != 0) : (requested &= requested - 1) {
            const i = c.first + @ctz(requested);
            const value = if (i >= rows.len) null else if (c.name.len == 0) rows[i] else j.get(rows[i], c.name);
            switch (input.kind) {
                .position => {
                    // Row keys cannot contain a slash or either marker.
                    const key = if (value) |row| j.str(row, "$id") catch "*" else "~";
                    try ids.appendSlice(check.a, key);
                    try ids.append(check.a, '/');
                },
                .presence => if (value != null) {
                    presence |= requested & (0 -% requested);
                },
                .field => result.appendAssumeCapacity(value orelse .null),
                else => unreachable,
            }
        }
        return switch (input.kind) {
            .field => .{ .array = result },
            .position => j.string(ids.items),
            .presence => j.int(@bitCast(presence)),
            else => unreachable,
        };
    }
};

pub const Input = struct {
    id: i64,
    path: S,
    kind: enum { field, presence, count, position, names, tag, exists, asset, package, keys, catalog, selection, ref, asset_ref, origin },
    params: V = .null,
    mask: u64 = 0,

    pub fn observe(in: Input, a: A, snapshot: V, modules: *Modules) !V {
        var check = Check{ .a = a };
        return check.observe(in, snapshot, modules);
    }
};

/// Use a checker only while the immutable snapshots in this operation live.
/// One index per actual array avoids a full scan for every visited row.
pub const Check = struct {
    const Edges = std.AutoHashMapUnmanaged([2]usize, struct { refs: Links.Refs = .{}, assets: Links.Assets = .{} });
    a: A,
    pinned: ?*const @import("../environment/store.zig").Snapshot = null,
    rows: ?Schema.RowIndices = null,
    // A constant ID in native code can only be used while a corresponding
    // logical connection exists. Check membership once per immutable root.
    edges: Edges = .empty,

    fn directory(check: *const Check, id: S) ?*const @import("row_index.zig").Directory {
        const snapshot = check.pinned orelse return null;
        return snapshot.rowIndex(id);
    }

    fn sharedIndex(check: *const Check, id: S, rows: []const V) ?@import("row_index.zig").Directory.Index {
        return (check.directory(id) orelse return null).bind(rows);
    }

    pub fn observe(check: *Check, in: Input, snapshot: V, modules: *Modules) !V {
        const a = check.a;
        if (in.kind == .package) {
            try modules.observePackage(in.path);
            return if (modules.digest(in.path)) |digest| j.string(digest) else .null;
        }
        var buf: [32]u8 = undefined;
        const id = try std.fmt.bufPrint(&buf, "{d}", .{in.id});
        if (in.kind == .asset) {
            const asset = j.get(try j.field(snapshot, "assets"), id) orelse return error.MissingAsset;
            return j.field(asset, "sha");
        }
        const comp = j.get(try j.field(snapshot, "comps"), id) orelse return error.MissingComposition;
        const values = try j.field(comp, "values");
        if (in.mask != 0) return Column.parse(in.path).?.inspectRows(check, id, values, in);
        switch (in.kind) {
            .asset, .package => unreachable,
            .exists => return j.field(comp, "plugin"),
            .selection, .ref, .asset_ref => {
                const manifest = modules.manifest(try j.str(comp, "plugin")) orelse return error.MissingPackage;
                const schema = try j.field(manifest, "schema");
                if (in.kind == .selection) {
                    const i = std.mem.findScalar(u8, in.path, '/') orelse return error.InvalidResource;
                    for (try Schema.resources(a, schema, values)) |selected| {
                        if (j.eq(selected.package, in.path[0..i]) and j.eq(selected.key, in.path[i + 1 ..])) return .{ .bool = true };
                    }
                    return .{ .bool = false };
                }
                const slot = try check.edges.getOrPut(a, .{ @intFromPtr(values.object.values().ptr), @intFromPtr(schema.object.values().ptr) });
                if (!slot.found_existing) slot.value_ptr.* = .{};
                const digest = modules.digest(try j.str(comp, "plugin")) orelse return error.MissingPackage;
                const n = try std.fmt.parseInt(i64, in.path, 10);
                return .{ .bool = if (in.kind == .ref)
                    try slot.value_ptr.refs.get(a, check.pinned, comp, schema, digest, n) != null
                else
                    try slot.value_ptr.assets.get(a, check.pinned, comp, schema, digest, n) != null };
            },
            .catalog => return Catalog.itemsAt(a, snapshot, modules, in.id, in.path, in.params, check.pinned),
            .origin => return inspect(check, id, values, in.path, .field),
            .keys => {
                const manifest = modules.manifest(try j.str(comp, "plugin")) orelse return error.MissingPackage;
                return Catalog.selectKeys(a, try j.field(manifest, "schema"), values, in.path, in.params, check.directory(id));
            },
            inline else => |k| return inspect(check, id, values, in.path, @field(Observation, @tagName(k))),
        }
    }
};

pub const Inputs = std.StringArrayHashMapUnmanaged(Input);

pub const Reads = struct {
    a: A,
    base: V,
    pinned: ?*const @import("../environment/store.zig").Snapshot = null,
    id: i64,
    modules: *Modules,
    inputs: Inputs = .empty,
    // Only live during a nested render. A suspended reader owns the
    // caller's earlier reads as well as the projection it is waiting for.
    caller: ?*const Reads = null,

    pub fn remember(r: *Reads, key: S, input: Input) !void {
        if (r.inputs.getPtr(key)) |old| {
            old.mask |= input.mask;
            return;
        }
        var saved = input;
        const name = try r.a.dupe(u8, key);
        saved.path = if (std.mem.endsWith(u8, name, input.path)) name[name.len - input.path.len ..] else try r.a.dupe(u8, input.path);
        if (input.params != .null) saved.params = try j.clone(r.a, input.params);
        try r.inputs.put(r.a, name, saved);
    }

    pub fn absorb(r: *Reads, inputs: Inputs) !void {
        for (inputs.keys(), inputs.values()) |key, input| try r.remember(key, input);
    }

    fn record(r: *Reads, input: Input) !void {
        // The common path never builds a JSON array or allocates heap
        // scratch. In particular, state hits repeat the same keys often.
        if (input.params == .null) {
            var local: [512]u8 = undefined;
            if (input.path.len <= local.len - 9) {
                std.mem.writeInt(i64, local[0..8], input.id, .little);
                local[8] = @backingInt(input.kind);
                if ((input.kind == .position or input.kind == .field or input.kind == .presence) and input.path.len <= local.len - 18) {
                    if (Column.parse(input.path)) |col| {
                        local[8] |= 128;
                        std.mem.writeInt(u64, local[9..17], col.first, .little);
                        @memcpy(local[17..][0..col.table.len], col.table);
                        local[17 + col.table.len] = 0;
                        @memcpy(local[18 + col.table.len ..][0..col.name.len], col.name);
                        var grouped = input;
                        grouped.mask = col.bit;
                        return r.remember(local[0 .. 18 + col.table.len + col.name.len], grouped);
                    }
                }
                @memcpy(local[9..][0..input.path.len], input.path);
                return r.remember(local[0 .. 9 + input.path.len], input);
            }
        }
        const tmp = std.heap.c_allocator;
        const key = try std.json.Stringify.valueAlloc(tmp, .{ input.id, @tagName(input.kind), input.path, input.params }, .{});
        defer tmp.free(key);
        try r.remember(key, input);
    }

    pub fn owner(r: *Reads, id: i64) !void {
        try r.record(.{ .id = id, .path = "", .kind = .exists });
    }

    pub fn asset(r: *Reads, id: i64) !void {
        // New assets staged by a gesture aren't in the committed base.
        if (j.get(r.base, "next")) |next| if (id >= next.integer) return;
        try r.record(.{ .id = id, .path = "", .kind = .asset });
    }

    pub fn package(r: *Reads, name: S) !void {
        const digest = if (r.modules.digest(name)) |sha| j.string(sha) else V.null;
        try r.record(.{ .id = 0, .path = name, .kind = .package, .params = digest });
    }

    pub fn selection(r: *Reads, id: i64, name: S) !void {
        return r.record(.{ .id = id, .kind = .selection, .path = name });
    }

    pub fn connection(r: *Reads, id: i64, target: i64, is_asset: bool) !void {
        var buf: [32]u8 = undefined;
        return r.record(.{ .id = id, .kind = if (is_asset) .asset_ref else .ref, .path = try std.fmt.bufPrint(&buf, "{d}", .{target}) });
    }

    pub fn capture(raw: *anyopaque, path: S, kind: Observation) anyerror!void {
        const r: *Reads = @ptrCast(@alignCast(raw));
        return r.observe(r.id, path, kind);
    }

    /// The descriptor query already has this route. Remember the edges
    /// independently of the returned labels, rows and query predicates.
    pub fn resolvedOrigin(r: *Reads, result: Catalog.Resolved) !void {
        for (result.hops) |hop| {
            try r.owner(hop.id);
            try r.record(.{ .id = hop.id, .kind = .origin, .path = hop.path });
        }
        try r.owner(result.id);
    }

    pub fn origin(r: *Reads, id: i64, collection: S) !void {
        const resolved = Catalog.resolve(r.a, r.base, r.modules, id, collection) catch |err| switch (err) {
            // A union ref may currently point at another format. Its member
            // must then be empty, which is already checked when committing.
            error.MissingCollection => return,
            else => return err,
        };
        try r.resolvedOrigin(resolved);
    }

    pub fn member(r: *Reads, id: i64, source: S, collection: S) !void {
        try r.record(.{ .id = id, .kind = .origin, .path = source });
        var buf: [32]u8 = undefined;
        const key = try std.fmt.bufPrint(&buf, "{d}", .{id});
        const comp = j.get(try j.field(r.base, "comps"), key) orelse return;
        var check = Check{ .a = r.a, .pinned = r.pinned };
        const ref = try lookup(&check, key, try j.field(comp, "values"), source) orelse return;
        const target = try j.number(ref);
        if (target != 0) try r.origin(target, collection);
    }

    /// A gesture can carry a member key in private memory after hit testing.
    /// Discard drawing-only inputs without dropping its source identity.
    pub fn keepOrigins(r: *Reads) void {
        var i: usize = 0;
        while (i < r.inputs.count()) {
            if (r.inputs.values()[i].kind == .origin) i += 1 else r.inputs.swapRemoveAt(i);
        }
    }

    pub fn observe(r: *Reads, id: i64, path: S, kind: Observation) !void {
        const input: Input = .{ .id = id, .path = path, .kind = switch (kind) {
            inline else => |k| @field(@FieldType(Input, "kind"), @tagName(k)),
        } };
        try r.record(input);
        if (kind != .field) return;

        // A member key alone cannot identify its source. A local selection
        // inside a keyed parent has the same requirement for its ancestors.
        var buf: [32]u8 = undefined;
        const comp = j.get(try j.field(r.base, "comps"), try std.fmt.bufPrint(&buf, "{d}", .{id})) orelse return;
        const manifest = r.modules.manifest(try j.str(comp, "plugin")) orelse return error.MissingPackage;
        const node = schemaAt(try j.field(manifest, "schema"), path) orelse return;
        const prefix = path[0..std.mem.findScalarLast(u8, path, '/') orelse 0];
        const t = try j.str(node, "type");
        if (j.eq(t, "member")) {
            const src = try j.str(node, "source");
            const source = if (src[0] == '/') src else try r.a.print("{s}/{s}", .{ prefix, src });
            try r.member(id, source, try j.str(node, "collection"));
        } else if (Schema.containsKind(node, .member)) {
            const root = try j.field(comp, "values");
            var check = Check{ .a = r.a, .pinned = r.pinned };
            const value = try lookup(&check, try std.fmt.bufPrint(&buf, "{d}", .{id}), root, path) orelse return;
            const selected = try @import("origins.zig").selections(r.a, id, node, root, value, path);
            for (selected.values()) |item| try r.member(id, item.source_path, item.collection);
        } else if (j.eq(t, "local")) {
            var parts = std.mem.tokenizeScalar(u8, try j.str(node, "target"), '/');
            while (parts.next()) |part| {
                if (part[0] != '{') continue;
                try r.record(.{ .id = id, .kind = .field, .path = try r.a.print("{s}/{s}", .{ prefix, part[1 .. part.len - 1] }) });
            }
        }
    }

    pub fn query(r: *Reads, id: i64, path: S, params: V, catalog: bool) !void {
        try r.record(.{ .id = id, .path = path, .params = params, .kind = if (catalog) .catalog else .keys });
    }

    pub fn verify(r: *const Reads, a: A, snapshot: V, detail: *?S) !void {
        // A private draft and its base can carry the same revision.
        var check = Check{ .a = a, .pinned = r.pinned };
        const same = snapshot == .object and r.base == .object and snapshot.object.values().ptr == r.base.object.values().ptr;
        for (r.inputs.values()) |input| {
            if (same and input.kind != .package) continue;
            const path = switch (input.kind) {
                .asset => "素材",
                .exists => "合成",
                else => if (input.path.len > 0) input.path else "全部逻辑",
            };
            const before = if (input.kind == .package) input.params else try check.observe(input, r.base, r.modules);
            const after = check.observe(input, snapshot, r.modules) catch |err| {
                if (err == error.OutOfMemory) return err;
                detail.* = try a.print("#{d} {s} 已失效 ({s})", .{ input.id, path, @errorName(err) });
                return error.StaleInput;
            };
            if (!merge.equal(before, after)) {
                detail.* = if (input.kind == .package)
                    try a.print("插件或附件来源 {s} 已改变，请重新计算或恢复原版本", .{path})
                else
                    try a.print("#{d} 的输入已改变（{s}）", .{ input.id, path });
                return error.StaleInput;
            }
        }
    }
};

// A parked projection can be reached through different callers. Freeze
// just its own reads once, separately from each subscriber's call chain.
// No worker allocator, module table or suspended stack escapes here.
pub const Evidence = struct {
    const heap = std.heap.c_allocator;
    refs: std.atomic.Value(usize) = .init(1),
    arena: std.heap.ArenaAllocator = .init(heap),
    inputs: Inputs = .empty,

    pub fn capture(leaf: *const Reads, ancestors: bool) !*Evidence {
        const self = try heap.create(Evidence);
        self.* = .{};
        errdefer self.release();
        var copy = Reads{ .a = self.arena.allocator(), .base = leaf.base, .modules = leaf.modules, .id = leaf.id };
        var cursor: ?*const Reads = leaf;
        while (cursor) |level| : (cursor = level.caller) {
            try copy.absorb(level.inputs);
            if (!ancestors) break;
        }
        self.inputs = copy.inputs;
        return self;
    }

    pub fn retain(e: *Evidence) *Evidence {
        _ = e.refs.fetchAdd(1, .monotonic);
        return e;
    }

    pub fn release(e: *Evidence) void {
        if (e.refs.fetchSub(1, .acq_rel) != 1) return;
        e.arena.deinit();
        heap.destroy(e);
    }
};

// Owned by one desktop request, not by its frame or by the result cache.
// Publish at suspension and completion, without locking on plugin reads.
// Partial evidence is only a scheduling hint. Publication still goes
// through the complete input and view checks in execution.run.
pub const Stamp = struct {
    const Snapshot = @import("../environment/store.zig").Snapshot;
    const Pair = [2]?*Evidence;
    mutex: std.c.pthread_mutex_t = .{},
    base: ?*Snapshot = null,
    evidence: Pair = .{ null, null },

    pub fn bind(s: *Stamp, base: *Snapshot) void {
        _ = std.c.pthread_mutex_lock(&s.mutex);
        defer _ = std.c.pthread_mutex_unlock(&s.mutex);
        std.debug.assert(s.base == null);
        s.base = base.retain();
    }

    fn drop(pair: Pair) void {
        for (pair) |part| if (part) |e| e.release();
    }

    pub fn deinit(s: *Stamp) void {
        drop(s.evidence);
        if (s.base) |base| base.release();
        _ = std.c.pthread_mutex_destroy(&s.mutex);
    }

    fn replace(s: *Stamp, pair: Pair) void {
        _ = std.c.pthread_mutex_lock(&s.mutex);
        const old = s.evidence;
        s.evidence = pair;
        _ = std.c.pthread_mutex_unlock(&s.mutex);
        drop(old);
    }

    pub fn clear(s: *Stamp) void {
        s.replace(.{ null, null });
    }

    pub fn publish(s: *Stamp, snapshot: V, caller: ?*const Reads, projection: ?*Evidence) void {
        const base = s.base orelse return;
        // Never apply a private draft's reads to a committed revision.
        if (snapshot != .object or snapshot.object.values().ptr != base.value.object.values().ptr) return;
        const own = if (caller) |record| Evidence.capture(record, true) catch return else null;
        s.replace(.{ own, if (projection) |e| e.retain() else null });
    }

    pub const Status = enum { unknown, valid, stale };

    pub fn check(s: *Stamp, latest: V, modules: *Modules) Status {
        _ = std.c.pthread_mutex_lock(&s.mutex);
        const base = s.base;
        const pair = s.evidence;
        for (pair) |part| if (part) |e| {
            _ = e.retain();
        };
        _ = std.c.pthread_mutex_unlock(&s.mutex);
        defer drop(pair);
        if (base == null or (pair[0] == null and pair[1] == null)) return .unknown;
        var scratch = std.heap.ArenaAllocator.init(std.heap.c_allocator);
        defer scratch.deinit();
        var detail: ?S = null;
        for (pair) |part| if (part) |e| {
            const record = Reads{ .id = 0, .base = base.?.value, .pinned = base, .modules = modules, .inputs = e.inputs, .a = scratch.allocator() };
            record.verify(record.a, latest, &detail) catch |err| return if (err == error.OutOfMemory) .unknown else .stale;
        };
        return .valid;
    }
};

test "grouped sparse evidence follows positions, changes to unread positions remain independent" {
    const t = std.testing;
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var arr = try std.json.Array.initCapacity(a, 66);
    for (0..66) |i| arr.appendAssumeCapacity(try j.obj(a, .{ .@"$id" = j.string(try a.print("k{d}", .{i})), .x = j.int(4), .y = j.int(3) }));
    const snap = try j.obj(a, .{ .comps = try j.obj(a, .{ .@"1" = try j.obj(a, .{ .values = try j.obj(a, .{ .rows = V{ .array = arr } }) }) }) });
    var modules: Modules = undefined; // paths here need no registry
    var first = Reads{ .a = a, .modules = &modules, .base = snap, .id = 1 };
    var second = first;
    for ([_]usize{ 0, 3, 63, 64 }) |i| {
        const r = if (i % 2 == 0) &first else &second;
        try r.record(.{ .id = 1, .path = try a.print("/rows/{d}", .{i}), .kind = .position });
        try r.record(.{ .id = 1, .path = try a.print("/rows/{d}/x", .{i}), .kind = .field });
        try r.record(.{ .id = 1, .path = try a.print("/rows/{d}/other", .{i}), .kind = .presence });
    }
    try first.absorb(second.inputs);
    try t.expectEqual(6, first.inputs.count());
    var detail: ?S = null;
    var other = try j.clone(a, snap);
    const rows = other.object.getPtr("comps").?.object.getPtr("1").?.object.getPtr("values").?.object.getPtr("rows").?.array.items;
    for ([_]usize{ 1, 2, 15, 31, 62, 65 }) |i| rows[i].object.getPtr("x").?.* = j.int(23);
    for (rows) |*row| row.object.getPtr("y").?.* = j.int(12);
    try first.verify(a, other, &detail);
    for ([_]usize{ 0, 3, 63, 64 }) |i| {
        rows[i].object.getPtr("x").?.* = j.int(20);
        try t.expectError(error.StaleInput, first.verify(a, other, &detail));
        rows[i].object.getPtr("x").?.* = j.int(4);
        try rows[i].object.put(a, "other", j.int(1));
        try t.expectError(error.StaleInput, first.verify(a, other, &detail));
        _ = rows[i].object.swapRemove("other");
    }
    try first.verify(a, other, &detail);
    std.mem.swap(V, &rows[0], &rows[63]);
    try t.expectError(error.StaleInput, first.verify(a, other, &detail));
}

test "identity misses, parent-local keys and positions are different observations" {
    const t = std.testing;
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const input = try std.json.parseFromSliceLeaky(V, a,
        \\{"rows":[{"$id":"a","kids":[{"$id":"x","n":1}]},{"$id":"b","kids":[{"$id":"x","n":2}]}]}
    , .{});
    try t.expectEqual(false, (try observePath(a, input, "/rows/@absent", .presence)).bool);
    try t.expectEqual(1, (try observePath(a, input, "/rows/@a/kids/@x/n", .field)).integer);
    try t.expectEqual(2, (try observePath(a, input, "/rows/@b/kids/@x/n", .field)).integer);
    try t.expectEqualStrings("a", (try observePath(a, input, "/rows/0", .position)).string);
    try t.expectEqual(2, (try observePath(a, input, "/rows", .count)).integer);
    try t.expectEqual(V.null, try observePath(a, input, "/rows/2", .position));
}

test "nested read checks share only exact arrays across advancing snapshots" {
    const t = std.testing;
    const storage = @import("../environment/store.zig");
    const Worker = struct {
        snapshot: *const storage.Snapshot,
        first: S,
        ready: std.atomic.Value(bool) = .init(false),
        stop: std.atomic.Value(bool) = .init(false),
        failed: bool = false,

        fn run(self: *@This()) void {
            self.verify() catch {
                self.failed = true;
            };
            self.ready.store(true, .release);
        }

        fn verify(self: *@This()) !void {
            // No scratch space is needed even for the missing nested key.
            var buffer = std.heap.FixedBufferAllocator.init(&.{});
            var check = Check{ .a = buffer.allocator(), .pinned = self.snapshot };
            const comp = try j.field(try j.field(self.snapshot.value, "comps"), "1");
            const values = try j.field(comp, "values");
            while (true) {
                try t.expectEqualStrings(self.first, (try inspect(&check, "1", values, "/rows/0", .position)).string);
                try t.expectEqual(15, (try inspect(&check, "1", values, "/rows/@r0/items/@x15/n", .field)).integer);
                try t.expectEqual(255, (try inspect(&check, "1", values, "/rows/@r15/items/@x15/n", .field)).integer);
                try t.expect(!(try inspect(&check, "1", values, "/rows/@r0/items/@absent", .presence)).bool);
                if (self.stop.load(.acquire)) break;
                self.ready.store(true, .release);
                std.Thread.yield() catch {};
            }
        }
    };
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var store = try storage.Store.blank(t.allocator);
    defer store.deinit();
    var rows = try std.json.Array.initCapacity(a, 16);
    for (0..16) |i| {
        var children = try std.json.Array.initCapacity(a, 16);
        for (0..16) |k| children.appendAssumeCapacity(try j.obj(a, .{ .@"$id" = j.string(try a.print("x{d}", .{k})), .n = j.int(@intCast(16 * i + k)) }));
        rows.appendAssumeCapacity(try j.obj(a, .{ .@"$id" = j.string(try a.print("r{d}", .{i})), .items = V{ .array = children } }));
    }
    const values = try j.obj(a, .{ .rows = V{ .array = rows } });
    const owner = try j.obj(a, .{ .id = j.int(1), .plugin = j.string("test"), .title = j.string("A"), .values = values });
    var draft = try j.copy(a, store.current());
    try draft.object.put(a, "next", j.int(2));
    try draft.object.put(a, "comps", try j.obj(a, .{ .@"1" = owner }));
    try store.commit(draft);
    const anchor = store.head.retain();
    defer anchor.release();
    var before = Worker{ .snapshot = anchor, .first = "r0" };
    {
        const reader = try std.Thread.spawn(.{}, Worker.run, .{&before});
        defer {
            before.stop.store(true, .release);
            reader.join();
        }
        while (!before.ready.load(.acquire)) std.Thread.yield() catch {};
        std.mem.swap(V, &rows.items[0], &rows.items[15]);
        try store.commit(draft);
        var after = Worker{ .snapshot = store.head, .first = "r15", .stop = .init(true) };
        try after.verify();
        var modules: Modules = undefined;
        var read = Reads{ .a = a, .pinned = anchor, .base = anchor.value, .id = 1, .modules = &modules };
        var detail: ?S = null;
        try read.record(.{ .id = 1, .kind = .field, .path = "/rows/@r0/items/@x15/n" });
        try read.verify(a, store.current(), &detail);
        try read.record(.{ .id = 1, .kind = .position, .path = "/rows/0" });
        try t.expectError(error.StaleInput, read.verify(a, store.current(), &detail));
    }
    try t.expect(!before.failed);
}
