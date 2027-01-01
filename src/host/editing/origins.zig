//! A member stores only a key. Its source is the route through one immutable
//! graph. Compare routes while both graphs are available, never in the CUT.
const std = @import("std");
const j = @import("../values.zig");
const A = j.A;
const V = j.V;
const S = j.S;
const merge = @import("merge.zig");
const schema = @import("schema.zig");
const Catalog = @import("../registry/catalog.zig");
const Modules = @import("../registry/modules.zig").Modules;

pub const Edits = std.array_hash_map.Auto(i64, struct {
    values: V,
    confirmed: merge.Confirmed = .empty,
    copied_from: ?i64 = null,
});

pub const Selection = struct {
    id: i64,
    path: S,
    value: S,
    collection: S,
    source: i64,
    source_path: S,

    fn matches(self: Selection, other: ?Selection) bool {
        const item = other orelse return false;
        return self.source == item.source and j.eq(self.collection, item.collection) and j.eq(self.value, item.value);
    }
};

const Members = std.array_hash_map.String(Selection);
const Collector = struct {
    a: A,
    id: i64,
    root: V,
    entries: Members = .empty,

    fn visit(self: *Collector, node: V, value: V, siblings: V, path: S) anyerror!void {
        if (j.get(node, "fields")) |fields| {
            for (fields.object.keys(), fields.object.values()) |key, child| {
                if (!schema.containsKind(child, .member)) continue;
                try self.visit(child, try j.field(value, key), value, try self.a.print("{s}/{s}", .{ path, key }));
            }
        } else if (j.get(node, "items")) |child| {
            if (!schema.containsKind(child, .member)) return;
            for (try j.list(value), 0..) |row, index| {
                const next = if (j.get(row, "$id")) |key|
                    try self.a.print("{s}/@{s}", .{ path, try j.text(key) })
                else
                    try self.a.print("{s}/{d}", .{ path, index });
                try self.visit(child, row, .null, next);
            }
        } else if (j.eq(try j.str(node, "type"), "member")) {
            const key = try j.text(value);
            if (key.len == 0) return;
            const source = try j.str(node, "source");
            const ref = try @import("../validator/schema.zig").sourceField(self.root, siblings, source);
            const prefix = path[0..std.mem.findScalarLast(u8, path, '/').?];
            try self.entries.put(self.a, path, .{
                .id = self.id,
                .path = path,
                .value = key,
                .collection = try j.str(node, "collection"),
                .source = try j.id(ref),
                .source_path = if (source[0] == '/') source else try self.a.print("{s}/{s}", .{ prefix, source }),
            });
        }
    }
};

/// A forwarded object can contain selections even if the callback did not
/// unpack that object. Use the same path rules as an individual member read.
pub fn selections(a: A, id: i64, spec: V, root: V, value: V, path: S) !Members {
    var collector = Collector{ .a = a, .id = id, .root = root };
    try collector.visit(spec, value, .null, path);
    return collector.entries;
}

// Cache only within this request and snapshot. Thousands of rows can use
// one input and therefore exactly one route.
const Graph = struct {
    const Route = struct { resolved: Catalog.Resolved, digest: ?S = null };
    a: A,
    modules: *const Modules,
    snapshot: V,
    routes: std.StringHashMapUnmanaged(std.AutoHashMapUnmanaged(i64, Route)) = .empty,

    fn route(self: *Graph, item: Selection) !*Route {
        const group = try self.routes.getOrPut(self.a, item.collection);
        if (!group.found_existing) group.value_ptr.* = .empty;
        const entry = try group.value_ptr.getOrPut(self.a, item.source);
        if (!entry.found_existing)
            entry.value_ptr.* = .{ .resolved = try Catalog.resolve(self.a, self.snapshot, self.modules, item.source, item.collection) };
        return entry.value_ptr;
    }

    fn resolve(self: *Graph, item: Selection) !Catalog.Resolved {
        return (try self.route(item)).resolved;
    }

    fn fingerprint(self: *Graph, item: Selection) !S {
        const source = try self.route(item);
        if (source.digest) |known| return known;
        const r = source.resolved;
        const data = try std.json.Stringify.valueAlloc(self.a, .{ r.format, r.collection, r.hops, r.id, r.path }, .{});
        const sha = @import("../environment/assets.zig").digest(data);
        source.digest = try self.a.dupe(u8, &sha);
        return source.digest.?;
    }

    fn members(self: *const Graph, comp: ?V) !Members {
        const c = comp orelse return .empty;
        const m = self.modules.manifest(try j.str(c, "plugin")) orelse return error.MissingPackage;
        const spec = try j.field(m, "schema");
        if (!schema.containsKind(spec, .member)) return .empty;
        const root = try j.field(c, "values");
        return selections(self.a, try j.id(try j.field(c, "id")), spec, root, root, "");
    }
};

/// A saved binding keeps a fingerprint only. Explain a mismatch from the
/// current selection when needed, without persisting an upstream catalog.
pub fn describeAt(a: A, modules: *const Modules, snapshot: V, owner: i64, path: S) !S {
    var graph = Graph{ .a = a, .modules = modules, .snapshot = snapshot };
    const members = try graph.members(try j.comp(a, snapshot, owner));
    const item = members.get(path) orelse return error.InvalidEnvironment;
    return schema.describeMember(a, item.source, item.value, (try graph.resolve(item)).id);
}

/// One small identity check per persistent selection. The optional filter
/// limits a cross-environment copy to its actual source closure.
pub fn memberIndex(a: A, modules: *const Modules, snapshot: V, subset: ?*const std.AutoHashMapUnmanaged(i64, i64)) !V {
    var graph = Graph{ .a = a, .modules = modules, .snapshot = snapshot };
    const comps = try j.field(snapshot, "comps");
    var result = j.empty;
    for (comps.object.keys(), comps.object.values()) |key, comp| {
        if (subset) |wanted| if (!wanted.contains(try j.id(try j.field(comp, "id")))) continue;
        const members = try graph.members(comp);
        if (members.count() == 0) continue;
        var digests = j.empty;
        for (members.values()) |item| {
            const slot = try a.print("{s}#{s}", .{ item.path, item.value });
            try digests.object.put(a, slot, j.string(try graph.fingerprint(item)));
        }
        try result.object.put(a, key, digests);
    }
    return result;
}

/// Find the exact leaves that would keep a key across this ref change.
/// The result is advisory. A later commit checks the graph again.
pub fn affected(a: A, modules: *const Modules, snapshot: V, owner: i64, path: S) ![]const Selection {
    var graph = Graph{ .a = a, .modules = modules, .snapshot = snapshot };
    var result: std.ArrayList(Selection) = .empty;
    const comp = try j.comp(a, snapshot, owner);
    const stable = try merge.stablePath(a, try j.field(comp, "values"), path);
    const comps = try j.field(snapshot, "comps");
    for (comps.object.values()) |c| {
        const members = try graph.members(c);
        for (members.values()) |item| {
            if (item.id == owner and j.eq(item.source_path, stable)) {
                try result.append(a, item);
                continue;
            }
            for ((try graph.resolve(item)).hops) |hop| {
                if (hop.id != owner or !j.eq(hop.path, stable)) continue;
                try result.append(a, item);
                break;
            }
        }
    }
    return result.items;
}

fn sameBinding(left: *Graph, l: ?Selection, right: *Graph, r: ?Selection) !bool {
    const item = l orelse return r == null;
    if (!item.matches(r)) return false;
    return Catalog.sameSource(try left.resolve(item), try right.resolve(r.?));
}

// Direct changes to a ref in the member's own logic are already checked by
// merge.requireRebindWithPath. Only moving a published source can invalidate
// selections in other, entirely untouched compositions.
fn moved(modules: *const Modules, old: ?V, values: V) !bool {
    const c = old orelse return false;
    const manifest = modules.manifest(try j.str(c, "plugin")) orelse return error.MissingPackage;
    const published = j.get(manifest, "publish") orelse return false;
    const before = try j.field(c, "values");
    for (published.object.values()) |mapping| {
        const path = j.get(mapping, "source") orelse continue;
        const key = (try j.text(path))[1..];
        if (!merge.equal(try j.field(before, key), try j.field(values, key))) return true;
    }
    return false;
}

// The parent has already compared each root ref, so an unchanged row can
// skip both its own member fields and absolute references outside the row.
fn unchanged(spec: V, left: V, right: V) bool {
    if (@import("../validator/schema.zig").sameStorage(left, right)) return true;
    if (j.get(spec, "fields")) |fields| {
        for (fields.object.keys(), fields.object.values()) |name, child| {
            if (j.eq(j.str(child, "type") catch return false, "ref")) {
                if (!merge.equal(j.valueOrNull(left, name), j.valueOrNull(right, name))) return false;
            } else if (schema.containsKind(child, .member) and !unchanged(child, j.valueOrNull(left, name), j.valueOrNull(right, name)))
                return false;
        }
        return true;
    }
    if (j.get(spec, "items")) |items| {
        if (left != .array or right != .array or left.array.items.len != right.array.items.len) return false;
        for (left.array.items, right.array.items) |old, new| {
            if (@import("../validator/schema.zig").sameStorage(old, new)) continue;
            if (!merge.equal(j.valueOrNull(old, "$id"), j.valueOrNull(new, "$id")) or !unchanged(items, old, new)) return false;
        }
        return true;
    }
    return merge.equal(left, right);
}

/// Check the merged draft *before* copying it into private storage. Unchanged
/// compositions and rows still share their exact containers at this point.
pub fn reuseIndex(modules: *const Modules, base: V, draft: V) !bool {
    const old = try j.field(base, "comps");
    const next = try j.field(draft, "comps");
    if (old.object.count() != next.object.count()) return false;
    for (next.object.keys(), next.object.values()) |id, comp| {
        const previous = j.get(old, id) orelse return false;
        if (previous.object.values().ptr == comp.object.values().ptr) continue;
        const name = try j.str(comp, "plugin");
        if (!j.eq(name, try j.str(previous, "plugin"))) return false;
        const before = try j.field(previous, "values");
        const values = try j.field(comp, "values");
        if (before.object.values().ptr == values.object.values().ptr) continue;
        if (try moved(modules, previous, values)) return false;
        const manifest = modules.manifest(name) orelse return error.MissingPackage;
        const spec = try j.field(manifest, "schema");
        if (schema.containsKind(spec, .member) and !unchanged(spec, before, values)) return false;
    }
    return true;
}

fn requireConfirmed(a: A, modules: *const Modules, base: V, proposal: V, edits: *const Edits, detail: *?S) !void {
    var original = Graph{ .a = a, .modules = modules, .snapshot = base };
    var next = Graph{ .a = a, .modules = modules, .snapshot = proposal };
    const before = try j.field(base, "comps");
    const after = try j.field(proposal, "comps");
    for (after.object.keys(), after.object.values()) |key, c| {
        const selected = try next.members(c);
        if (selected.count() == 0) continue;
        const id = try j.id(try j.field(c, "id"));
        const intent = edits.getPtr(id);
        const copied = if (intent) |edit| edit.copied_from else null;
        const prior = try original.members(j.get(before, if (copied) |n| try j.key(a, n) else key));
        for (selected.values()) |item| {
            const old = prior.get(item.path);
            if (!item.matches(old) or try sameBinding(&original, old, &next, item)) continue;
            if (intent) |edit| if (j.eq(item.value, edit.confirmed.get(item.path) orelse "")) continue;
            const description = try schema.describeMember(a, item.source, item.value, (try next.resolve(item)).id);
            detail.* = try a.print("#{d} {s} · {s} 的来源链已改变，请在同一笔编辑中重新指定 {s} 的成员或清空选择", .{ id, item.path, description, item.collection });
            return error.RebindRequired;
        }
    }
}

/// After ordinary field merging, a new combination of key and source must
/// not be invented. A re-selection based on old input also conflicts if a
/// simultaneous change happens to spell the key in exactly the same way.
fn compare(a: A, modules: *const Modules, base: V, proposal: V, current: V, merged: V, edits: ?*const Edits, detail: *?S) !void {
    var original = Graph{ .a = a, .modules = modules, .snapshot = base };
    var ours = Graph{ .a = a, .modules = modules, .snapshot = proposal };
    var live = Graph{ .a = a, .modules = modules, .snapshot = current };
    var final = Graph{ .a = a, .modules = modules, .snapshot = merged };
    const b = try j.field(base, "comps");
    const p = try j.field(proposal, "comps");
    const l = try j.field(current, "comps");
    const result = try j.field(merged, "comps");
    for (result.object.keys(), result.object.values()) |key, c| {
        const members = try final.members(c);
        if (members.count() == 0) continue;
        const initial = try original.members(j.get(b, key));
        const requested = try ours.members(j.get(p, key));
        const concurrent = try live.members(j.get(l, key));
        const intent = if (edits) |all| all.getPtr(try j.id(try j.field(c, "id"))) else null;
        for (members.values()) |item| {
            const proposed = requested.get(item.path);
            if (try sameBinding(&ours, proposed, &final, item)) continue;
            const explicit = if (intent) |edit| edit.confirmed.contains(item.path) else false;
            if (!explicit and try sameBinding(&live, concurrent.get(item.path), &final, item) and
                try sameBinding(&original, initial.get(item.path), &ours, proposed)) continue;
            detail.* = try a.print("#{d} {s} 的成员或来源链已改变，请重新读取后选择", .{ item.id, item.path });
            return error.Conflict;
        }
    }
}

/// The original normalized intent is distinct from the merged draft whenever
/// the caller supplied an older revision. A new copy carries the original
/// composition's choices, including ones reached through forwarded catalogs.
pub fn check(a: A, modules: *const Modules, base: V, current: V, draft: V, edits: *const Edits, detail: *?S) !void {
    if (edits.count() == 0) return;
    const stale = base.object.values().ptr != current.object.values().ptr;
    const before = try j.field(base, "comps");
    const after = try j.field(draft, "comps");
    var proposed = if (stale) try j.copy(a, before) else after;
    var changed = false;
    for (edits.keys(), edits.values()) |id, edit| {
        const key = try j.key(a, id);
        changed = changed or try moved(modules, j.get(before, key), edit.values);
        if (stale) {
            var row = try j.copy(a, try j.field(after, key));
            try row.object.put(a, "values", edit.values);
            try proposed.object.put(a, key, row);
        }
    }
    if (!changed and !stale) return;
    const candidate = if (stale) try j.obj(a, .{ .comps = proposed }) else draft;
    if (changed) try requireConfirmed(a, modules, base, candidate, edits, detail);
    if (stale) try compare(a, modules, base, candidate, current, draft, edits, detail);
}

/// A worker validated its own draft before returning to the session. A second
/// writer may have changed the graph in the meantime.
pub fn rebase(a: A, modules: *const Modules, base: V, proposal: V, current: V, draft: V, detail: *?S) !void {
    try compare(a, modules, base, proposal, current, draft, null, detail);
}

const t = std.testing;

fn json(a: A, raw: S) !V {
    return std.json.parseFromSliceLeaky(V, a, raw, .{});
}

// Declarations only. No plugin callback or renderer is needed to inspect
// forwarded catalogs or to verify a transaction's member identities.
fn fixture(a: A, modules: *Modules) !V {
    const specs = try json(a,
        \\{"producer":{"projection":"measure","formats":{"measure":{"collections":{"stations":{}}}},
        \\  "publish":{"stations":{"path":"/rows"}},"schema":{"type":"object","fields":{
        \\  "rows":{"type":"array","identity":true,"items":{"type":"object","fields":{}}}}}},
        \\ "relay":{"projection":"measure","publish":{"stations":{"source":"/input"}},
        \\  "schema":{"type":"object","fields":{"input":{"type":"ref","format":"measure","required":true}}}},
        \\ "consumer":{"schema":{"type":"object","fields":{"title":{"type":"string"},
        \\  "rows":{"type":"array","identity":true,"items":{"type":"object","fields":{
        \\   "source":{"type":"ref","format":"measure"},
        \\   "station":{"type":"member","source":"source","collection":"stations"}}}}}}}}
    );
    modules.* = .{ .a = a, .runtime = undefined, .cache_dir = "" };
    for (specs.object.keys(), specs.object.values()) |name, manifest| {
        const pkg = try a.create(@import("../registry/modules_manifest.zig").Package);
        pkg.name = name;
        pkg.manifest = manifest;
        pkg.formats = (j.get(manifest, "formats") orelse j.empty).object;
        const entry = try a.create(@TypeOf(modules.packages.values()[0].*));
        entry.* = .{ .pkg = pkg, .origin = undefined, .ready = true };
        try modules.packages.put(a, name, entry);
        for (pkg.formats.keys()) |format| try modules.owners.put(a, format, entry);
    }
    return json(a,
        \\{"comps":{
        \\ "1":{"id":1,"plugin":"producer","values":{"rows":[{"$id":"north"},{"$id":"south"}]}},
        \\ "2":{"id":2,"plugin":"producer","values":{"rows":[{"$id":"north"},{"$id":"south"}]}},
        \\ "3":{"id":3,"plugin":"relay","values":{"input":1}},
        \\ "4":{"id":4,"plugin":"relay","values":{"input":3}},
        \\ "5":{"id":5,"plugin":"consumer","values":{"title":"old","rows":[
        \\   {"$id":"a","source":4,"station":"north"},
        \\   {"$id":"b","source":1,"station":"north"}]}}
        \\}}
    );
}

fn replace(a: A, base: V, path: S, value: V) !V {
    var edits = std.json.Array.init(a);
    try edits.append(try j.obj(a, .{ .op = j.string("replace"), .path = j.string(path), .value = value }));
    return merge.patch(a, base, .{ .array = edits });
}

test "forwarded member rebind checks untouched consumers and exact stable paths" {
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var modules: Modules = undefined;
    const base = try fixture(a, &modules);
    const route = try affected(a, &modules, base, 3, "/input");
    try t.expectEqual(1, route.len);
    try t.expectEqual(5, route[0].id);
    try t.expectEqual(4, route[0].source);
    try t.expectEqualStrings("/rows/@a/station", route[0].path);
    const direct = try affected(a, &modules, base, 5, "/rows/1/source");
    try t.expectEqual(1, direct.len);
    try t.expectEqualStrings("/rows/@b/station", direct[0].path);

    const draft = try replace(a, base, "/comps/3/values/input", j.int(2));
    var edits: Edits = .empty;
    var detail: ?S = null;
    try edits.put(a, 3, .{ .values = try merge.at(a, draft, "/comps/3/values") });
    try t.expectError(error.RebindRequired, check(a, &modules, base, base, draft, &edits, &detail));
    try t.expect(std.mem.startsWith(u8, detail.?, "#5 /rows/@a/station"));
    const rows = try merge.at(a, draft, "/comps/5/values");
    const reordered = try merge.patch(a, rows, try json(a,
        \\[{"op":"replace","path":"/rows","value":[{"$id":"b","source":1,"station":"north"},{"$id":"a","source":4,"station":"north"}]}]
    ));
    const moved_rows = try replace(a, draft, "/comps/5/values", reordered);
    try edits.put(a, 5, .{ .values = reordered });
    const exact = &edits.getPtr(5).?.confirmed;
    _ = try merge.patchConfirmed(a, reordered, try json(a,
        \\[{"op":"replace","path":"/rows/0/station","value":"north"}]
    ), exact);
    try t.expectError(error.RebindRequired, check(a, &modules, base, base, moved_rows, &edits, &detail));
    _ = try merge.patchConfirmed(a, reordered, try json(a,
        \\[{"op":"replace","path":"/rows/1/station","value":"north"}]
    ), exact);
    try check(a, &modules, base, base, moved_rows, &edits, &detail);

    // Even a shortcut to the original endpoint changes the route.
    const shortcut = try replace(a, base, "/comps/4/values/input", j.int(1));
    edits.clearRetainingCapacity();
    try edits.put(a, 4, .{ .values = try merge.at(a, shortcut, "/comps/4/values") });
    try t.expectError(error.RebindRequired, check(a, &modules, base, base, shortcut, &edits, &detail));
}

test "forwarded member intent cannot land on a concurrent source with identical keys" {
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var modules: Modules = undefined;
    const base = try fixture(a, &modules);
    const latest = try replace(a, base, "/comps/3/values/input", j.int(2));
    const path = "/comps/5/values/rows/@a/station";
    const proposal = try replace(a, base, path, j.string("south"));
    const merged = try replace(a, latest, path, j.string("south"));
    var detail: ?S = null;
    var edits: Edits = .empty;
    try edits.put(a, 5, .{ .values = try merge.at(a, proposal, "/comps/5/values") });
    try t.expectError(error.Conflict, check(a, &modules, base, latest, merged, &edits, &detail));
    try t.expectError(error.Conflict, rebase(a, &modules, base, proposal, latest, merged, &detail));
    try t.expectError(error.Conflict, rebase(a, &modules, base, latest, proposal, merged, &detail));
    const title = "/comps/5/values/title";
    const unrelated = try replace(a, base, title, j.string("new"));
    const independent = try replace(a, latest, title, j.string("new"));
    try edits.put(a, 5, .{ .values = try merge.at(a, unrelated, "/comps/5/values") });
    try check(a, &modules, base, latest, independent, &edits, &detail);
    try rebase(a, &modules, base, unrelated, latest, independent, &detail);
    try edits.getPtr(5).?.confirmed.put(a, "/rows/@a/station", "north");
    try t.expectError(error.Conflict, check(a, &modules, base, latest, independent, &edits, &detail));
}

test "forwarded member reads, catalog hits and active gestures remember the whole route" {
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var modules: Modules = undefined;
    const base = try fixture(a, &modules);
    const Reads = @import("reads.zig").Reads;
    const switched = try replace(a, base, "/comps/3/values/input", j.int(2));
    const unrelated = try replace(a, base, "/comps/5/values/title", j.string("new"));
    var detail: ?S = null;
    for ([_]S{ "/rows/@a/station", "/rows/@a", "/rows", "" }) |path| {
        var reads = Reads{ .a = a, .modules = &modules, .base = base, .id = 5 };
        try reads.observe(5, path, .field);
        try t.expectError(error.StaleInput, reads.verify(a, switched, &detail));
        reads.keepOrigins();
        try reads.verify(a, unrelated, &detail);
        try t.expectError(error.StaleInput, reads.verify(a, switched, &detail));
    }
    var other = Reads{ .a = a, .modules = &modules, .base = base, .id = 5 };
    try other.observe(5, "/rows/@b/station", .field);
    try other.verify(a, switched, &detail);
    var reads = Reads{ .a = a, .modules = &modules, .base = base, .id = 5 };
    const first = try Catalog.resolve(a, base, &modules, 4, "stations");
    try reads.resolvedOrigin(first);
    try reads.query(4, "stations", j.empty, true);
    const second = try Catalog.resolve(a, switched, &modules, 4, "stations");
    try t.expect(merge.equal(try first.descriptors(a, j.empty, null), try second.descriptors(a, j.empty, null)));
    var restored = Reads{ .a = a, .modules = &modules, .base = base, .id = 5 };
    try restored.absorb(reads.inputs);
    try restored.verify(a, unrelated, &detail);
    try t.expectError(error.StaleInput, restored.verify(a, switched, &detail));
}

test "forwarded member snapshots share only an unchanged origin index" {
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var modules: Modules = undefined;
    const snapshot = try fixture(a, &modules);
    const Store = @import("../environment/store.zig").Store;
    var store = try Store.blank(t.allocator);
    defer store.deinit();
    var draft = try j.copy(a, store.current());
    const comps = try j.field(snapshot, "comps");
    for (comps.object.values()) |*row| try row.object.put(a, "title", j.string("M"));
    try draft.object.put(a, "comps", comps);
    try draft.object.put(a, "next", j.int(6));
    try store.commitVerified(draft, null, &modules);
    const original = store.head.member_origins.?;
    const historical = store.head.retain();
    defer historical.release();
    for (0..70) |i| {
        const name = try a.print("new {d}", .{i});
        const edit = try replace(a, store.current(), "/comps/5/values/title", j.string(name));
        try store.commitVerified(edit, null, &modules);
        try t.expect(store.head.member_origins == original);
    }
    try t.expectEqual(1, historical.refs.load(.acquire));
    const next = try replace(a, store.current(), "/comps/3/values/input", j.int(2));
    try store.commitVerified(next, null, &modules);
    try t.expect(!merge.equal(store.head.memberOrigins(), historical.memberOrigins()));
    try store.undo();
    try t.expect(store.head.member_origins == original);
    const changed = try replace(a, store.current(), "/comps/5/values/rows/@a/station", j.string("south"));
    try store.commitVerified(changed, null, &modules);
    try t.expect(!merge.equal(store.head.memberOrigins(), historical.memberOrigins()));
}

test "forwarded member empty selection permits an absent collection" {
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var modules: Modules = undefined;
    const base = try fixture(a, &modules);
    const Reads = @import("reads.zig").Reads;
    var reads = Reads{ .a = a, .modules = &modules, .base = base, .id = 5 };
    try reads.member(5, "/rows/@a/source", "absent");
    var detail: ?S = null;
    const updated = try replace(a, base, "/comps/5/values/rows/@a/source", j.int(1));
    try t.expectError(error.StaleInput, reads.verify(a, updated, &detail));
}
