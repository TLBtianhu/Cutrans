//! The on-disk view wraps named occurrences and their default routes.
//! All operations use request storage. They never touch a live view, load
//! a provider or guess an id from the contents of another environment.
const std = @import("std");
const j = @import("../values.zig");
const documents = @import("../documents.zig");
const identity = @import("identity.zig");
const manifest = @import("../validator/manifest.zig");
const schema = @import("../validator/schema.zig");
const origins = @import("member_sources.zig");
const A = j.A;
const S = j.S;
const V = j.V;

pub fn key(v: V) !S {
    const name = try j.text(v);
    if (name.len == 0 or std.mem.findScalar(u8, name, 0) != null) return error.InvalidViewName;
    return name;
}

fn fields(obj: V, allowed: []const S) !void {
    if (obj != .object) return error.InvalidViewFile;
    for (obj.object.keys()) |name| if (!manifest.contains(allowed, name)) return error.UnknownField;
}

fn idOrZero(value: V) !i64 {
    return if (try j.number(value) == 0) 0 else j.id(value);
}

fn targetOf(obj: V) !i64 {
    return idOrZero(try j.field(obj, "target"));
}

// The schema and the current contents of a reference are checked later,
// while mounting the entry. A route itself must still be a connected chain.
fn checkRoute(steps: []const V, target: i64) !void {
    if (steps.len == 0) return error.NavigationMismatch;
    var next = target;
    var i = steps.len;
    while (i != 0) {
        i -= 1;
        const step = steps[i];
        if (try j.id(try j.field(step, "source")) != next) return error.NavigationMismatch;
        next = try j.id(try j.field(step, "target"));
        const path = try j.str(step, "path");
        if (path.len < 2 or path[0] != '/') return error.InvalidReferencePath;
        var parts = std.mem.splitScalar(u8, path[1..], '/');
        while (parts.next()) |part| {
            if (std.mem.startsWith(u8, part, "@")) {
                if (!schema.validKey(part[1..])) return error.UnstablePath;
            } else if (!schema.fieldName(part)) return error.InvalidReferencePath;
        }
    }
}

// Bindings use the entire occurrence, including each parent. Editor settings,
// cursor positions, return entries and the locator's hit do not identify it.
const Route = struct {
    target: i64,
    steps: []const V = &.{},

    fn fromRow(row: V) !Route {
        return .{
            .target = try targetOf(row),
            .steps = if (j.get(row, "via")) |v| try j.list(v) else &.{},
        };
    }

    fn matches(self: Route, other: Route) bool {
        if (self.target != other.target or self.steps.len != other.steps.len) return false;
        for (self.steps, other.steps) |left, right| {
            for ([_]S{ "target", "source" }) |field| {
                const x = j.number(j.get(left, field) orelse return false) catch return false;
                const y = j.number(j.get(right, field) orelse return false) catch return false;
                if (x != y) return false;
            }
            if (!j.eq(j.str(left, "path") catch return false, j.str(right, "path") catch return false)) return false;
        }
        return true;
    }

    const Context = struct {
        pub fn hash(_: Context, route: Route) u64 {
            var h: u64 = @intCast(route.target);
            for (route.steps) |step| {
                // On a checked route each source is the next target.
                const parent = targetOf(step) catch unreachable;
                h = std.hash.Wyhash.hash(h ^ @as(u64, @intCast(parent)), j.str(step, "path") catch unreachable);
            }
            return h;
        }

        pub fn eql(_: Context, left: Route, right: Route) bool {
            return left.matches(right);
        }
    };
};

pub fn select(bindings: V, doc: V, via: bool) ?S {
    const target = targetOf(doc) catch return null;
    const trail = if (via) j.list(j.get(doc, "trail") orelse .null) catch &.{} else &.{};
    const wanted = Route{ .target = target, .steps = trail };
    var fallback: ?S = null;
    for (j.list(bindings) catch return null) |row| {
        const route = Route.fromRow(row) catch continue;
        if (route.target != target) continue;
        const entry = j.str(row, "entry") catch continue;
        if (route.steps.len == 0) {
            fallback = entry;
        } else if (wanted.matches(route)) return entry;
    }
    return fallback;
}

pub fn bind(a: A, bindings: V, doc: V, entry: S, via: bool, unbind: bool) !V {
    _ = try key(j.string(entry));
    const rows = try j.list(bindings);
    const target = try targetOf(doc);
    const trail = if (via) try j.list(try j.field(doc, "trail")) else &.{};
    if (via) try checkRoute(trail, target);
    const wanted = Route{ .target = target, .steps = trail };
    var result = try std.json.Array.initCapacity(a, rows.len + 1);
    var found = false;
    for (rows) |row| {
        if (!wanted.matches(try Route.fromRow(row))) {
            result.appendAssumeCapacity(row);
            continue;
        }
        found = true;
        if (unbind) {
            if (!j.eq(entry, try j.str(row, "entry"))) return error.MissingViewBinding;
        } else {
            var replacement = try j.copy(a, row);
            try replacement.object.put(a, "entry", j.string(entry));
            result.appendAssumeCapacity(replacement);
        }
    }
    if (!found) {
        if (unbind) return error.MissingViewBinding;
        var row = try j.obj(a, .{ .target = j.int(target), .entry = j.string(entry) });
        if (via) {
            var steps = try std.json.Array.initCapacity(a, trail.len);
            for (trail) |step| steps.appendAssumeCapacity(try j.obj(a, .{
                .target = try j.field(step, "target"),
                .path = try j.field(step, "path"),
                .source = try j.field(step, "source"),
            }));
            try row.object.put(a, "via", .{ .array = steps });
        }
        result.appendAssumeCapacity(row);
    }
    return .{ .array = result };
}

pub fn filter(a: A, bindings: V, keys: []const S) !V {
    const rows = try j.list(bindings);
    if (rows.len == 0) return bindings;
    var keep: std.StringHashMapUnmanaged(void) = .empty;
    for (keys) |name| try keep.put(a, name, {});
    var result = std.json.Array.init(a);
    for (rows) |row| if (keep.contains(try j.str(row, "entry"))) try result.append(row);
    return .{ .array = result };
}

fn checkBindings(a: A, book: V) !void {
    const entries = try j.field(book, "entries");
    const rows = try j.list(try j.field(book, "bindings"));
    var seen: std.HashMapUnmanaged(Route, void, Route.Context, std.hash_map.default_max_load_percentage) = .empty;
    for (rows) |row| {
        try fields(row, &.{ "target", "entry", "via" });
        const entry = try key(try j.field(row, "entry"));
        const doc = j.get(entries, entry) orelse return error.MissingEntry;
        const route = try Route.fromRow(row);
        if (route.target != try targetOf(doc)) return error.ViewTargetMismatch;
        if (j.get(row, "via") != null) {
            for (route.steps) |step| try fields(step, &.{ "target", "path", "source" });
            try checkRoute(route.steps, route.target);
        }
        if ((try seen.getOrPut(a, route)).found_existing) return error.DuplicateViewBinding;
    }
}

fn checkLayer(layer: V, parent: bool) !void {
    if (parent) {
        try fields(layer, &.{ "target", "position", "focus", "states", "editor", "editors", "sources", "path", "source", "mapped", "request", "hit", "requestSources", "hitSources", "returnEntry" });
        if ((try j.field(layer, "mapped")) != .bool) return error.ExpectedBoolean;
        if ((try j.field(layer, "request")) != .object or (try j.field(layer, "hit")) != .object) return error.ExpectedObject;
        for ([_]S{ "requestSources", "hitSources" }) |name| if (j.get(layer, name)) |ids| try origins.checkChain(ids, false);
        // A subset export may intentionally omit this parent entry.
        if (j.get(layer, "returnEntry")) |name| _ = try key(name);
    } else try fields(layer, &.{ "target", "position", "focus", "states", "editor", "editors", "sources", "trail" });
    // Parked entries can remain unmounted indefinitely. Check their outer
    // structure now, leaving the contents of provider-owned objects opaque.
    const states = try j.field(layer, "states");
    const editors = try j.field(layer, "editors");
    if (states != .object or editors != .object) return error.ExpectedObject;
    for (states.object.keys(), states.object.values()) |instance, state| {
        if (!schema.formatName(instance)) return error.InvalidViewName;
        _ = try manifest.viewTypeName(try j.str(state, "type"));
        if ((try j.field(state, "value")) != .object) return error.ExpectedObject;
        if (state.object.count() != 2) return error.UnknownField;
    }
    for (editors.object.keys(), editors.object.values()) |name, settings| {
        _ = manifest.viewTypeName(name) catch return error.InvalidEditor;
        if (settings != .object) return error.ExpectedObject;
    }
    if (j.get(layer, "position")) |v| if (v != .object) return error.ExpectedObject;
    if (j.get(layer, "focus")) |focus| {
        try fields(focus, &.{ "path", "keys" });
        _ = try j.str(focus, "path");
        for (try j.list(try j.field(focus, "keys"))) |v| _ = try key(v);
    }
    if (j.get(layer, "editor")) |editor| _ = manifest.viewTypeName(try j.text(editor)) catch return error.InvalidEditor;
    if (j.get(layer, "sources")) |sources| {
        if (sources != .object) return error.InvalidViewFile;
        for (sources.object.keys(), sources.object.values()) |name, refs| {
            if (!editors.object.contains(name)) return error.InvalidMemberSource;
            try origins.checkEditor(refs);
        }
    }
}

fn remapId(a: A, mapping: V, value: V) !V {
    const id = try idOrZero(value);
    if (id == 0) return j.int(0);
    return j.int(try j.id(j.get(mapping, try j.key(a, id)) orelse return error.MissingMapping));
}

fn rebindLayer(a: A, layer: V, mapping: V) !void {
    for ([_]S{ "target", "source" }) |name| {
        if (layer.object.getPtr(name)) |v| v.* = try remapId(a, mapping, v.*);
    }
    if (j.get(layer, "sources")) |sources| {
        for (sources.object.values()) |refs| {
            for (refs.object.values()) |chain| {
                for (chain.array.items) |*v| v.* = try remapId(a, mapping, v.*);
            }
        }
    }
    for ([_]S{ "requestSources", "hitSources" }) |name| {
        if (j.get(layer, name)) |ids| {
            for (ids.array.items) |*v| v.* = try remapId(a, mapping, v.*);
        }
    }
}

fn template(a: A, file: V, env: ?documents.Id, args: V) !V {
    try fields(file, &.{ "kind", "uid", "settings" });
    if (j.get(args, "mapping") != null) return error.InvalidMapping;
    const settings = try j.field(file, "settings");
    try fields(settings, &.{ "editor", "editors", "states" });
    var doc = try j.copy(a, settings);
    const target = try j.id(try j.field(args, "id"));
    const name = try a.print("c{d}", .{target});
    try doc.object.put(a, "target", j.int(target));
    try doc.object.put(a, "position", j.empty);
    try doc.object.put(a, "trail", .{ .array = std.json.Array.init(a) });
    try checkLayer(doc, false);
    var entries = j.empty;
    try entries.object.put(a, name, doc);
    var book = try j.obj(a, .{
        .kind = j.string("view"),
        .uid = try j.field(file, "uid"),
        .active = j.string(name),
        .entries = entries,
        .bindings = V{ .array = std.json.Array.init(a) },
    });
    if (env) |id| try book.object.put(a, "environment", j.string(try a.dupe(u8, &id)));
    return book;
}

pub fn load(a: A, file: V, env: ?documents.Id, args: V) !V {
    _ = try identity.uid(file);
    const kind = try j.str(file, "kind");
    if (j.eq(kind, "template")) return template(a, file, env, args);
    if (!j.eq(kind, "view")) return error.InvalidViewFile;
    try fields(file, &.{ "kind", "uid", "environment", "active", "entries", "bindings" });
    if (j.get(args, "id") != null) return error.UseTemplate;
    const mapping = j.get(args, "mapping");
    if (mapping) |map| {
        if (map != .object or env == null) return error.InvalidMapping;
        if (j.get(file, "environment")) |id| _ = try documents.validId(id);
    } else if (env) |id| {
        if (!j.eq(&id, j.str(file, "environment") catch return error.WrongEnvironment)) return error.WrongEnvironment;
    } else if (j.get(file, "environment") != null) return error.WrongEnvironment;

    const entries = try j.field(file, "entries");
    if (entries != .object or entries.object.count() == 0) return error.InvalidViewFile;
    const active = try key(try j.field(file, "active"));
    if (!entries.object.contains(active)) return error.MissingEntry;
    for (entries.object.keys(), entries.object.values()) |name, doc| {
        _ = try key(j.string(name));
        const target = try targetOf(doc);
        try checkLayer(doc, false);
        const trail = try j.list(try j.field(doc, "trail"));
        for (trail) |layer| try checkLayer(layer, true);
        if (trail.len != 0) try checkRoute(trail, target);
    }
    try checkBindings(a, file);
    const map = mapping orelse return file;

    // Validate before remapping so two old ids converging on one new id
    // cannot conceal a broken route. Never change the caller's source file.
    var copy = try j.clone(a, file);
    for ((try j.field(copy, "entries")).object.values()) |doc| {
        try rebindLayer(a, doc, map);
        for (try j.list(try j.field(doc, "trail"))) |layer| try rebindLayer(a, layer, map);
    }
    for (try j.list(try j.field(copy, "bindings"))) |row| {
        try rebindLayer(a, row, map);
        if (j.get(row, "via")) |via| {
            for (try j.list(via)) |step| try rebindLayer(a, step, map);
        }
    }
    try copy.object.put(a, "environment", j.string(try a.dupe(u8, &env.?)));
    try checkBindings(a, copy);
    return copy;
}

test "view book selects a complete route before the target and filters removed entries" {
    const t = std.testing;
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const doc = try identity.parse(a,
        \\{"target":3,"trail":[
        \\ {"target":1,"source":2,"path":"/clips/@L/source","returnEntry":"old"},
        \\ {"target":2,"source":3,"path":"/source","position":{"t":1}}]}
    );
    const other = try j.clone(a, doc);
    var first = (try j.field(other, "trail")).array.items[0];
    try first.object.put(a, "path", j.string("/clips/@R/source"));
    const empty = V{ .array = std.json.Array.init(a) };
    const defaults = try bind(a, empty, doc, "base", false, false);
    const left = try bind(a, defaults, doc, "left", true, false);
    try t.expectEqualStrings("base", select(left, doc, false).?);
    try t.expectEqualStrings("base", select(left, other, true).?);
    try t.expectEqualStrings("left", select(left, doc, true).?);
    for ((try j.field(left.array.items[1], "via")).array.items) |step| try t.expectEqual(3, step.object.count());
    const both = try bind(a, left, other, "left", true, false);
    const split = try bind(a, both, other, "right", true, false);
    try t.expectEqualStrings("left", select(both, other, true).?);
    try t.expectEqualStrings("right", select(split, other, true).?);
    try t.expectEqual(3, split.array.items.len);
    try t.expectError(error.MissingViewBinding, bind(a, split, other, "left", true, true));
    const unbound = try bind(a, split, other, "right", true, true);
    try t.expectEqualStrings("base", select(unbound, other, true).?);
    const subset = try filter(a, split, &.{"left"});
    try t.expectEqualStrings("left", select(subset, doc, true).?);
    try t.expect(select(subset, other, true) == null);
    try t.expectError(error.InvalidViewName, key(j.string("bad\x00name")));
}

test "view book rebinds targets, member sources and routes, preserving opaque data and the original file" {
    const t = std.testing;
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const env = "10000000-1111-2000-3000-400000000000".*;
    const file = try identity.parse(a,
        \\{"kind":"view","uid":"b865213c-dd6d-4254-99b4-ce7990027daf","environment":"febded32-18e9-4651-b672-534abb442157",
        \\ "active":"a","entries":{
        \\ "a":{"target":2,"states":{},"position":{"target":2},"editors":{"m/e":{}},"sources":{"m/e":{"/x#rows":[3],"/y#rows":[0]}},
        \\      "trail":[{"target":1,"states":{},"editors":{"m/e":{}},"sources":{"m/e":{"/x#rows":[2,3]}},
        \\        "source":2,"path":"/x","mapped":true,"request":{"position":{}},
        \\        "hit":{"position":{},"member":{"collection":"rows","key":"a"}},"hitSources":[2,3],"returnEntry":"omitted"}]},
        \\ "b":{"target":3,"states":{},"editors":{},"trail":[]}},
        \\ "bindings":[{"target":2,"entry":"a"},{"target":3,"entry":"b"},
        \\             {"target":2,"entry":"a","via":[{"target":1,"source":2,"path":"/x"}]}]}
    );
    try t.expectError(error.WrongEnvironment, load(a, file, env, j.empty));
    const missing = try identity.parse(a, "{\"mapping\":{\"1\":11,\"2\":12}}");
    try t.expectError(error.MissingMapping, load(a, file, env, missing));
    const collision = try identity.parse(a, "{\"mapping\":{\"1\":11,\"2\":12,\"3\":12}}");
    try t.expectError(error.DuplicateViewBinding, load(a, file, env, collision));
    const mapping = try identity.parse(a, "{\"mapping\":{\"1\":11,\"2\":12,\"3\":13}}");
    const result = try load(a, file, env, mapping);
    _ = try load(a, result, env, j.empty);
    const doc = try j.field(try j.field(result, "entries"), "a");
    try t.expectEqual(12, try targetOf(doc));
    try t.expectEqual(2, try targetOf(try j.field(doc, "position")));
    const sources = try j.field(try j.field(doc, "sources"), "m/e");
    try t.expectEqual(13, (try j.field(sources, "/x#rows")).array.items[0].integer);
    try t.expectEqual(0, (try j.field(sources, "/y#rows")).array.items[0].integer);
    const step = (try j.field(doc, "trail")).array.items[0];
    try t.expectEqual(11, try targetOf(step));
    const path = (try j.field(try j.field(try j.field(step, "sources"), "m/e"), "/x#rows")).array.items;
    try t.expectEqual(12, path[0].integer);
    try t.expectEqual(13, path[1].integer);
    try t.expectEqual(13, (try j.field(step, "hitSources")).array.items[1].integer);
    const via = (try j.field(result, "bindings")).array.items[2];
    try t.expectEqual(11, try targetOf((try j.field(via, "via")).array.items[0]));
    try t.expectEqual(2, try targetOf(try j.field(try j.field(file, "entries"), "a")));
    var duplicate = try j.clone(a, result);
    try duplicate.object.getPtr("bindings").?.array.append(via);
    try t.expectError(error.DuplicateViewBinding, load(a, duplicate, env, j.empty));
    const disconnected = try j.clone(a, result);
    const binding = (try j.field(disconnected, "bindings")).array.items[2];
    var edge = (try j.field(binding, "via")).array.items[0];
    try edge.object.put(a, "source", j.int(13));
    try t.expectError(error.NavigationMismatch, load(a, disconnected, env, j.empty));
    try edge.object.put(a, "source", j.int(12));
    try edge.object.put(a, "path", j.string("/arms/0/source"));
    try t.expectError(error.InvalidReferencePath, load(a, disconnected, env, j.empty));
    var bad = try j.copy(a, file);
    try bad.object.put(a, "active", j.string("absent"));
    try t.expectError(error.MissingEntry, load(a, bad, env, mapping));
    var row = (try j.field(file, "bindings")).array.items[0];
    try row.object.put(a, "entry", j.string("b"));
    try t.expectError(error.ViewTargetMismatch, load(a, file, env, collision));
}

test "view book templates require an explicit target and exclude occurrence data" {
    const t = std.testing;
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const file = try identity.parse(a,
        \\{"kind":"template","uid":"b865213c-dd6d-4254-99b4-ce7990027daf","settings":{"states":{},"editors":{}}}
    );
    const args = try j.obj(a, .{ .id = j.int(9) });
    try t.expectError(error.MissingField, load(a, file, null, j.empty));
    const result = try load(a, file, null, args);
    try t.expectEqual(9, try targetOf(try j.field(try j.field(result, "entries"), try j.str(result, "active"))));
    _ = try load(a, result, null, j.empty);
    try t.expectError(error.UseTemplate, load(a, result, null, args));
    var settings = try j.copy(a, try j.field(file, "settings"));
    try settings.object.put(a, "position", j.empty);
    var invalid = try j.copy(a, file);
    try invalid.object.put(a, "settings", settings);
    try t.expectError(error.UnknownField, load(a, invalid, null, args));
}
