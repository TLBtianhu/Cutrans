//! Resolve public names before filtering. Never hand the calling plugin a row
//! from another composition, even for an unrestricted catalog request.
const std = @import("std");
const merge = @import("../editing/merge.zig");
const Directory = @import("../editing/row_index.zig").Directory;
const j = @import("../values.zig");
const V = j.V;
const A = j.A;
const S = j.S;
const eq = j.eq;

fn key(v: V, optional: bool) !S {
    const s = try j.text(v);
    if ((!optional and s.len == 0) or s.len > 64) return error.InvalidRowKey;
    for (s) |c| if (!std.ascii.isAlphanumeric(c) and c != '-' and c != '_') return error.InvalidRowKey;
    return s;
}

// f128 compares a JSON integer and a fractional bound without losing integer
// precision, including consecutive i64 values that round to the same f64.
fn number(v: V) !f128 {
    if (v == .integer) return @floatFromInt(v.integer);
    if (v == .float and std.math.isFinite(v.float)) return v.float;
    return error.ExpectedNumber;
}

fn identity(spec: V) !void {
    const flag = j.get(spec, "identity") orelse return error.ExpectedIdentityArray;
    if (!eq(try j.str(spec, "type"), "array") or flag != .bool or !flag.bool) return error.ExpectedIdentityArray;
}

const Publication = struct {
    fields: V,
    sources: V,
    label: ?S,
    parent: ?S,

    // The module registry already checked the publish/schema agreement.
    // Enumerate only the format owner's fields, never the producer's keys.
    fn descriptor(self: Publication, a: A, row: V, id: S) !V {
        const name = if (self.label) |label| try j.str(row, label) else id;
        var out = try j.obj(a, .{ .@"$id" = j.string(id), .name = j.string(name) });
        if (self.parent) |parent| try out.object.put(a, "parent", j.string(try j.str(row, parent)));
        for (self.fields.object.keys()) |field| {
            const value = try j.field(row, try j.str(self.sources, field));
            switch (value) {
                .bool, .integer, .float, .string => try out.object.put(a, field, value),
                else => return error.InvalidPublication,
            }
        }
        return out;
    }
};

const Query = struct {
    wanted: std.StringHashMapUnmanaged(void) = .empty,
    parent: ?S = null,
    parent_field: S = "parent",
    field: ?S = null,
    from: f128 = -std.math.inf(f128),
    until: f128 = std.math.inf(f128),

    // A private selector and a public query share ordering and interval
    // semantics, but the public one can name only declared projection fields.
    fn parse(a: A, q: V, fields: V, publication: ?Publication) !Query {
        if (q != .object) return error.ExpectedQuery;
        for (q.object.keys()) |k| {
            if (eq(k, "keys") or eq(k, "parent") or eq(k, "field") or eq(k, "from") or eq(k, "until")) continue;
            if (publication == null and eq(k, "parentField")) continue;
            return error.UnknownQueryField;
        }
        var result = Query{};
        if (j.get(q, "keys")) |keys| {
            for (try j.list(keys)) |entry| try result.wanted.put(a, try key(entry, false), {});
        }
        if (j.get(q, "parent")) |p| {
            result.parent = try key(p, true);
            if (publication) |pub_info| {
                result.parent_field = pub_info.parent orelse return error.MissingHierarchy;
            } else {
                if (j.get(q, "parentField")) |f| result.parent_field = try j.text(f);
                const column = j.get(fields, result.parent_field) orelse return error.InvalidParentField;
                const kind = try j.str(column, "type");
                if (!eq(kind, "local") and !eq(kind, "string") and !eq(kind, "member")) return error.InvalidParentField;
            }
        } else if (j.get(q, "parentField") != null) return error.MissingParent;
        if (j.get(q, "field")) |f| {
            const name = try j.text(f);
            const column = j.get(fields, name) orelse return error.InvalidNumericField;
            const kind = try j.str(column, "type");
            if (!eq(kind, "integer") and !eq(kind, "number")) return error.InvalidNumericField;
            result.field = if (publication) |pub_info| try j.str(pub_info.sources, name) else name;
        } else if (j.get(q, "from") != null or j.get(q, "until") != null) return error.MissingNumericField;
        if (j.get(q, "from")) |v| result.from = try number(v);
        if (j.get(q, "until")) |v| result.until = try number(v);
        if (result.from > result.until) return error.InvalidInterval;
        return result;
    }

    // A few explicit keys can skip the full scan. Results must still follow
    // producer order, so sort the matching positions, never the keys. Switch
    // back to a linear pass when sorting would visit more than the full list.
    fn positions(self: *const Query, a: A, rows: []const V, directory: ?*const Directory) !?[]const usize {
        const n: usize = self.wanted.count();
        if (n == 0 or n > rows.len / (@as(usize, std.math.log2_int(usize, n)) + 1)) return null;
        const index = (directory orelse return null).bind(rows) orelse return null;
        var hits = try std.ArrayList(usize).initCapacity(a, n);
        var keys = self.wanted.keyIterator();
        while (keys.next()) |id| {
            if (index.find(id.*)) |i| hits.appendAssumeCapacity(i);
        }
        std.mem.sort(usize, hits.items, {}, std.sort.asc(usize));
        return hits.items;
    }

    fn select(self: *const Query, a: A, rows: V, publication: ?Publication, directory: ?*const Directory) !V {
        var result = std.json.Array.init(a);
        const list = try j.list(rows);
        const hits = try self.positions(a, list, directory);
        for (0..if (hits) |subset| subset.len else list.len) |i| {
            const row = list[if (hits) |subset| subset[i] else i];
            const id = try j.str(row, "$id");
            if (hits == null and self.wanted.count() != 0 and !self.wanted.contains(id)) continue;
            if (self.parent) |parent| {
                if (!eq(parent, try j.str(row, self.parent_field))) continue;
            }
            if (self.field) |field| {
                const n = try number(try j.field(row, field));
                if (n < self.from or n >= self.until) continue;
            }
            try result.append(if (publication) |p| try p.descriptor(a, row, id) else j.string(id));
        }
        return .{ .array = result };
    }
};

/// A selection tracks the resulting keys in row order. Choosing by stable path
/// is valid for nested identity arrays as well as top-level collections.
pub fn selectKeys(a: A, schema: V, values: V, path: S, query: V, directory: ?*const Directory) !V {
    if (path.len < 2 or path[0] != '/') return error.InvalidPointer;
    const rows = try merge.atIndexed(a, values, path, directory);
    var current = schema;
    var parts = std.mem.splitScalar(u8, path[1..], '/');
    while (parts.next()) |part| {
        current = if (eq(try j.str(current, "type"), "array"))
            try j.field(current, "items")
        else
            try j.field(try j.field(current, "fields"), part);
    }
    try identity(current);
    const fields = try j.field(try j.field(current, "items"), "fields");
    const q = try Query.parse(a, query, fields, null);
    return q.select(a, rows, null, directory);
}

const Projection = struct {
    format: S,
    descriptors: V,
};

fn project(a: A, snapshot: V, modules: anytype, id: i64, collection: S, query: V, directory: ?*const Directory) !Projection {
    const comp = try j.comp(a, snapshot, id);
    const manifest = modules.manifest(try j.str(comp, "plugin")) orelse return error.MissingPackage;
    const name = try j.str(manifest, "projection");
    const format = modules.format(name) orelse return error.MissingFormat;
    const published = j.get(j.get(format, "collections") orelse j.empty, collection) orelse return error.MissingCollection;
    const mapping = j.get(j.get(manifest, "publish") orelse j.empty, collection) orelse return error.UnpublishedCollection;
    const path = try j.str(mapping, "path");
    if (path.len < 2 or path[0] != '/' or std.mem.findScalar(u8, path[1..], '/') != null) return error.InvalidPublication;
    const spec = try j.field(try j.field(try j.field(manifest, "schema"), "fields"), path[1..]);
    try identity(spec);
    const hierarchy = j.get(published, "hierarchy") orelse V{ .bool = false };
    const publication = Publication{
        .fields = j.get(published, "fields") orelse j.empty,
        .sources = j.get(mapping, "fields") orelse j.empty,
        .label = if (j.get(spec, "label")) |label| try j.text(label) else null,
        .parent = if (hierarchy == .bool and hierarchy.bool) try j.str(mapping, "parent") else null,
    };
    if (publication.fields != .object or publication.sources != .object) return error.InvalidPublication;
    const q = try Query.parse(a, query, publication.fields, publication);
    const rows = try j.field(try j.field(comp, "values"), path[1..]);
    return .{ .format = name, .descriptors = try q.select(a, rows, publication, directory) };
}

/// The caller checks the active plugin's declared references before passing
/// the ID. This read needs neither an executable plugin nor a render request.
pub fn items(a: A, snapshot: V, modules: anytype, id: i64, collection: S, query: V, directory: ?*const Directory) !V {
    return (try project(a, snapshot, modules, id, collection, query, directory)).descriptors;
}

pub fn response(a: A, snapshot: V, modules: anytype, args: V, pinned: ?*const @import("../environment/store.zig").Snapshot) !V {
    const revision = try j.field(snapshot, "revision");
    if (j.get(args, "revision")) |rev| if (try j.number(rev) != try j.number(revision)) return error.StaleRevision;
    const id = try j.id(try j.field(args, "id"));
    const collection = try j.str(args, "collection");
    const directory = if (pinned) |s| s.rowIndexById(id) else null;
    const result = try project(a, snapshot, modules, id, collection, j.get(args, "query") orelse j.empty, directory);
    return j.obj(a, .{
        .id = j.int(id),
        .collection = j.string(collection),
        .format = j.string(result.format),
        .revision = revision,
        .items = result.descriptors,
    });
}

const testing = std.testing;

fn parse(a: A, source: S) !V {
    return std.json.parseFromSliceLeaky(V, a, source, .{});
}

const Registry = struct {
    producer: V,
    kind: V,

    fn init(a: A) !Registry {
        return .{
            .producer = try parse(a,
                \\{"projection":"lab.levels",
                \\ "publish":{"stations":{"path":"/rows","parent":"group","fields":{"height":"raw","active":"on"}},"ids":{"path":"/plain"}},
                \\ "schema":{"type":"object","fields":{
                \\  "rows":{"type":"array","identity":true,"label":"title","items":{"type":"object","fields":{
                \\   "title":{"type":"string"},"group":{"type":"local","target":"/rows"},
                \\   "raw":{"type":"number"},"on":{"type":"boolean"},"private":{"type":"integer"}}}},
                \\  "plain":{"type":"array","identity":true,"items":{"type":"object","fields":{}}}}}}
            ),
            .kind = try parse(a,
                \\{"collections":{"stations":{"hierarchy":true,"fields":{"height":{"type":"number"},"active":{"type":"boolean"}}},"ids":{}}}
            ),
        };
    }
    pub fn manifest(self: *const Registry, name: S) ?V {
        return if (eq(name, "producer")) self.producer else null;
    }
    pub fn format(self: *const Registry, name: S) ?V {
        return if (eq(name, "lab.levels")) self.kind else null;
    }
};

const fixture =
    \\{"revision":13,"comps":{"1":{"plugin":"producer","values":{"rows":[
    \\ {"$id":"r","group":"","title":"根","raw":2,"on":true,"private":3},
    \\ {"$id":"b","group":"r","title":"乙","raw":10,"on":false,"private":5},
    \\ {"$id":"a","group":"r","title":"甲","raw":19.5,"on":true,"private":8},
    \\ {"$id":"e","group":"r","title":"末","raw":20,"on":false,"private":13}],
    \\ "plain":[{"$id":"root"}]}}}}
;

test "catalog returns only published scalar descriptors in producer order" {
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const modules = try Registry.init(a);
    const snapshot = try parse(a, fixture);
    const args = try parse(a,
        \\{"id":1,"collection":"stations","revision":13,"query":{
        \\ "keys":["e","a","missing","r","b","b"],"parent":"r","field":"height","from":10,"until":20}}
    );
    const expected = try parse(a,
        \\{"revision":13,"format":"lab.levels","id":1,"collection":"stations","items":[
        \\ {"$id":"b","parent":"r","name":"乙","height":10,"active":false},
        \\ {"$id":"a","parent":"r","name":"甲","height":19.5,"active":true}]}
    );
    try testing.expect(merge.equal(expected, try response(a, snapshot, &modules, args, null)));
    const roots = try items(a, snapshot, &modules, 1, "stations", try parse(a,
        \\{"keys":[],"parent":""}
    ), null);
    try testing.expectEqual(1, (try j.list(roots)).len);
    try testing.expectEqualStrings("r", try j.str(roots.array.items[0], "$id"));
    const plain = try items(a, snapshot, &modules, 1, "ids", j.empty, null);
    try testing.expect(merge.equal(plain, try parse(a,
        \\[{"$id":"root","name":"root"}]
    )));
    try testing.expectError(error.StaleRevision, response(a, snapshot, &modules, try parse(a,
        \\{"id":1,"collection":"stations","revision":12}
    ), null));
    try testing.expectError(error.MissingCollection, items(a, snapshot, &modules, 1, "rows", j.empty, null));
    try testing.expectError(error.MissingHierarchy, items(a, snapshot, &modules, 1, "ids", try parse(a,
        \\{"parent":""}
    ), null));
}

test "catalog rejects private fields and invalid conditions even for empty input" {
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const modules = try Registry.init(a);
    const snapshot = try parse(a,
        \\{"comps":{"1":{"plugin":"producer","values":{"rows":[]}}}}
    );
    for ([_]S{ "private", "raw", "active", "title", "$id" }) |field| {
        const query = try j.obj(a, .{ .field = j.string(field), .from = j.int(1), .keys = try parse(a,
            \\["absent"]
        ) });
        try testing.expectError(error.InvalidNumericField, items(a, snapshot, &modules, 1, "stations", query, null));
    }
    const invalid = [_]struct { S, anyerror }{
        .{ "{\"parentField\":\"group\"}", error.UnknownQueryField },
        .{ "{\"keys\":[\"bad/row\"]}", error.InvalidRowKey },
        .{ "{\"keys\":[\"\"]}", error.InvalidRowKey },
        .{ "{\"from\":2}", error.MissingNumericField },
        .{ "{\"field\":\"height\",\"until\":true}", error.ExpectedNumber },
        .{ "{\"field\":\"height\",\"from\":2,\"until\":1}", error.InvalidInterval },
        .{ "{\"parent\":1}", error.ExpectedString },
        .{ "[]", error.ExpectedQuery },
    };
    for (invalid) |case| try testing.expectError(case[1], items(a, snapshot, &modules, 1, "stations", try parse(a, case[0]), null));
}

test "selectKeys tracks only the selected local keys and handles nested stable paths" {
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const modules = try Registry.init(a);
    const schema = try j.field(modules.producer, "schema");
    const values = try j.field(try j.comp(a, try parse(a, fixture), 1), "values");
    const query = try parse(a,
        \\{"parentField":"group","parent":"r","field":"private","until":13}
    );
    const chosen = try selectKeys(a, schema, values, "/rows", query, null);
    try testing.expect(merge.equal(chosen, try parse(a,
        \\["b","a"]
    )));
    const moved = try merge.patch(a, values, try parse(a,
        \\[{"op":"replace","path":"/rows/@b/title","value":"改名"},
        \\ {"op":"replace","path":"/rows/@e/private","value":40}]
    ));
    try testing.expect(merge.equal(chosen, try selectKeys(a, schema, moved, "/rows", query, null)));
    const nested = try parse(a,
        \\{"type":"object","fields":{"tracks":{"type":"array","identity":true,"items":{"type":"object","fields":{
        \\ "clips":{"type":"array","identity":true,"items":{"type":"object","fields":{"pos":{"type":"integer"}}}},
        \\ "samples":{"type":"array","items":{"type":"integer"}}}}}}}
    );
    const data = try parse(a,
        \\{"tracks":[{"$id":"a","clips":[{"$id":"first","pos":9007199254740992},{"$id":"last","pos":9007199254740993}],"samples":[]}]}
    );
    const window = try parse(a,
        \\{"field":"pos","from":9007199254740993}
    );
    for ([_]S{ "/tracks/@a/clips", "/tracks/0/clips" }) |path| {
        const result = try selectKeys(a, nested, data, path, window, null);
        try testing.expect(merge.equal(result, try parse(a, "[\"last\"]")));
    }
    try testing.expectError(error.ExpectedIdentityArray, selectKeys(a, nested, data, "/tracks/0/samples", j.empty, null));
}

test "sparse keys use producer order, skip misses and cannot bind a reordered draft" {
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const modules = try Registry.init(a);
    const schema = try j.field(modules.producer, "schema");
    var rows = try std.json.Array.initCapacity(a, 32);
    for (0..32) |i| rows.appendAssumeCapacity(try j.obj(a, .{
        .@"$id" = j.string(try a.print("k{d}", .{i})),
        .title = j.string("row"),
        .group = j.string(""),
        .raw = j.int(@intCast(i)),
        .on = V{ .bool = true },
    }));
    const values = try j.obj(a, .{ .rows = V{ .array = rows } });
    const snapshot = try j.obj(a, .{ .comps = try j.obj(a, .{ .@"1" = try j.obj(a, .{ .values = values, .plugin = j.string("producer") }) }) });
    var directory: Directory = .{};
    try directory.capture(a, values);
    const query = try parse(a,
        \\{"keys":["k30","k2","k1","absent","k30"]}
    );
    const q = try Query.parse(a, query, j.empty, null);
    try testing.expectEqualSlices(usize, &.{ 1, 2, 30 }, (try q.positions(a, rows.items, &directory)).?);
    const keys = try selectKeys(a, schema, values, "/rows", query, &directory);
    try testing.expect(merge.equal(keys, try parse(a,
        \\["k1","k2","k30"]
    )));
    var filtered = try j.copy(a, query);
    try filtered.object.put(a, "field", j.string("height"));
    try filtered.object.put(a, "from", j.int(2));
    const public = try items(a, snapshot, &modules, 1, "stations", filtered, &directory);
    try testing.expect(merge.equal(public, try items(a, snapshot, &modules, 1, "stations", filtered, null)));
    try testing.expectEqual(2, public.array.items.len);
    try testing.expectEqualStrings("k2", try j.str(public.array.items[0], "$id"));
    const leaf = try merge.resolve(a, values, "/rows/30/raw", &directory);
    try testing.expectEqualStrings("/rows/@k30/raw", leaf.stable);
    try testing.expectEqual(30, leaf.value.integer);
    try testing.expectError(error.PathNotFound, merge.resolve(a, values, "/rows/@absent", &directory));
    var draft = try j.clone(a, values);
    const reordered = draft.object.getPtr("rows").?.array.items;
    std.mem.swap(V, &reordered[1], &reordered[30]);
    try testing.expect(merge.equal(try selectKeys(a, schema, draft, "/rows", query, &directory), try parse(a,
        \\["k30","k2","k1"]
    )));
    reordered[2] = reordered[1];
    try testing.expectError(error.DuplicateRowKey, merge.resolve(a, draft, "/rows/1", &directory));
    try testing.expectError(error.DuplicateRowKey, merge.resolve(a, draft, "/rows/@k30", &directory));
}
