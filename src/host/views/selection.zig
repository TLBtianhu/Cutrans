//! Editor settings follow the selected row and the source of each member.
//! A saved key may be repaired only when restoring retained settings.
const std = @import("std");
const j = @import("../values.zig");
const A = j.A;
const S = j.S;
const V = j.V;
const eq = j.eq;
const field = j.field;
const schema = @import("../editing/schema.zig");
const merge = @import("../editing/merge.zig");
const views = @import("views.zig");
const bindings = @import("bindings.zig");
const Graph = @import("../evaluation/evaluate.zig").Graph;
const Slot = @import("slot.zig").Slot;
const Arena = std.heap.ArenaAllocator;
const origins = @import("member_sources.zig");
const Reads = @import("../editing/reads.zig").Reads;

pub fn checked(g: *Graph, spec: V, settings: ?V, values: V) !V {
    const out = try schema.normalizeAt(g.a, spec, settings, values, g.detail);
    try schema.verifyLinksAt(g.a, spec, out, values, g.snapshot, g.modules, g.detail);
    return out;
}

// Explicit settings and plugin replies are whole values. Neither can
// silently carry an old child key to a different parent.
pub fn submitted(g: *Graph, spec: V, before: V, provided: V, values: V, old_sources: V, sources: V) !V {
    const next = try checked(g, spec, provided, values);
    try merge.requireViewBindings(g.a, spec, before, next, old_sources, sources, g.detail);
    return next;
}

// Focus is an opt-in view edit, validated like a hand-edited selection. A
// child key under a different parent names a different object, even if both
// parents have a child with that spelling. Clear only dependent selections.
pub fn focusTarget(entry: V, name: S) !S {
    return j.str(try field(try field(try field(entry, "schema"), "fields"), name), "target");
}

// Only the array declared by this editor can supply a local primary key.
// A selection of several rows is left intact, never reduced to its first row.
pub fn selectionPath(g: *Graph, entry: V, values: V, record: views.Record, strict: bool) !?S {
    const name = try j.text(j.get(entry, "focus") orelse return null);
    const target = try focusTarget(entry, name);
    const keys = record.selection.array.items;
    if (!eq(target, record.selection_path) or keys.len > 1) return null;
    const key = if (keys.len == 1) keys[0].string else "";
    if (key.len != 0 and !@import("../validator/schema.zig").validKey(key)) return if (strict) error.InvalidRowKey else null;
    const path = try g.a.print("{s}/@{s}", .{ target, key });
    if (key.len > 0) {
        const dir = if (g.pinned) |p| p.rowIndexById(record.id) else null;
        _ = merge.atIndexed(g.a, values, path, dir) catch |err| switch (err) {
            error.PathNotFound => return if (strict) err else null,
            else => return err,
        };
    }
    return path;
}

pub fn focusChange(slot: Slot, id: i64, entry: V, before: V, after: V) !?views.Focus {
    if (!slot.shared) return null;
    const name = try j.text(j.get(entry, "focus") orelse return null);
    const key = try j.str(after, name);
    if (eq(key, try j.optionalString(before, name))) return null;
    return .{ .slot = slot, .id = id, .target = try focusTarget(entry, name), .key = key };
}

pub fn focused(g: *Graph, entry: V, path: S, settings: V, values: V, sources: V) !V {
    const name = try j.text(j.get(entry, "focus") orelse return settings);
    const spec = try bindings.expanded(g.a, g.modules, entry);
    const target = try focusTarget(entry, name);
    if (!std.mem.startsWith(u8, path, target) or !std.mem.startsWith(u8, path[target.len..], "/@")) return settings;
    const key = path[target.len + 2 ..];
    if (eq(key, try j.str(settings, name))) return settings;
    var next = try j.copy(g.a, settings);
    try next.object.put(g.a, name, j.string(key));
    try clearDependentSelections(g.a, entry, name, &next);
    return submitted(g, spec, settings, next, values, sources, sources);
}

/// Inactive editors can still point into the previous primary row. Its
/// child selections must not be transferred to a new row by a VIEW export.
pub fn clearDependentSelections(a: A, entry: V, name: S, settings: *V) !void {
    const target = try focusTarget(entry, name);
    const fields = try field(try field(entry, "schema"), "fields");
    const prefix = try a.print("{s}/{{{s}}}/", .{ target, name });
    for (fields.object.keys(), fields.object.values()) |sibling, node| {
        const binding = j.get(node, "target") orelse continue;
        if (!std.mem.startsWith(u8, try j.text(binding), prefix)) continue;
        // A captured VIEW can outlive the module that declared this key.
        // Preserve the owned key on replacement and copy a missing key.
        if (settings.object.getPtr(sibling)) |value| {
            value.* = j.string("");
        } else try settings.object.put(a, try a.dupe(u8, sibling), j.string(""));
    }
}

test "a captured child selection owns its key across schema unload" {
    const t = std.testing;
    var module = Arena.init(t.allocator);
    defer module.deinit();
    var stored = Arena.init(t.allocator);
    defer stored.deinit();
    const entry = try std.json.parseFromSliceLeaky(V, module.allocator(),
        \\{"schema":{"fields":{"parent":{"target":"/rows"},"child":{"target":"/rows/{parent}/parts"}}}}
    , .{ .allocate = .alloc_always });
    var settings = j.empty;
    try clearDependentSelections(stored.allocator(), entry, "parent", &settings);
    const copied = settings.object.getKey("child").?;
    const schema_key = (try field(try field(entry, "schema"), "fields")).object.getKey("child").?;
    try t.expect(copied.ptr != schema_key.ptr);
    try clearDependentSelections(stored.allocator(), entry, "parent", &settings);
    try t.expect(copied.ptr == settings.object.getKey("child").?.ptr);
    _ = module.reset(.free_all);
    try t.expectEqualStrings("", try j.str(settings, "child"));
}

pub fn sourceIds(g: *Graph, spec: V, values: V) !V {
    var out = j.empty;
    try collectSources(g, spec, values, &out);
    return out;
}
fn collectSources(g: *Graph, spec: V, values: V, out: *V) anyerror!void {
    if (j.get(spec, "source")) |source| {
        const path = try j.text(source);
        if (path.len < 2 or path[0] != '/') return error.InvalidMemberSource;
        const collection = try j.str(spec, "collection");
        const name = try merge.sourceKey(g.a, path, collection);
        if (out.object.contains(name)) return;
        const id = try j.number(try field(values, path[1..]));
        try out.object.put(g.a, name, try origins.chain(g.a, g.snapshot, g.modules, id, collection));
    }
    if (j.get(spec, "fields")) |fields| for (fields.object.values()) |child| try collectSources(g, child, values, out);
    if (j.get(spec, "items")) |child| try collectSources(g, child, values, out);
}

/// An editor can act solely on a retained key, without querying the catalog
/// again. Carry that key's binding from the hit through the final release.
pub fn trackSources(reads: *Reads, spec: V, settings: V) anyerror!void {
    if (j.get(spec, "source")) |source| {
        if (settings == .string and settings.string.len != 0)
            try reads.member(reads.id, try j.text(source), try j.str(spec, "collection"));
    } else if (j.get(spec, "fields")) |fields| {
        for (fields.object.keys(), fields.object.values()) |name, child| {
            try trackSources(reads, child, j.get(settings, name) orelse continue);
        }
    } else if (j.get(spec, "items")) |child| {
        for (try j.list(settings)) |item| try trackSources(reads, child, item);
    }
}

// Only repair retained selections. Reject a bad key explicitly supplied by
// the author, and keep unrelated controls such as zoom or tool preferences.
pub fn restored(g: *Graph, spec: V, settings: V, values: V, old: V, sources: V) !V {
    if (merge.equal(old, sources)) {
        if (checked(g, spec, settings, values)) |result| return result else |err| switch (err) {
            error.DanglingLocal, error.DanglingMember, error.DisconnectedMember => {},
            else => return err,
        }
    }
    const repair = Repair{ .g = g, .values = values, .old = old, .sources = sources };
    return checked(g, spec, try repair.visit(spec, settings, .null), values);
}

const Repair = struct {
    g: *Graph,
    values: V,
    old: V,
    sources: V,

    fn visit(self: Repair, spec: V, value: V, siblings: V) anyerror!V {
        const a = self.g.a;
        if (value == .object) {
            var out = try j.copy(a, value);
            const fields = try field(spec, "fields");
            for (out.object.keys(), out.object.values()) |name, *child| {
                child.* = try self.visit(j.get(fields, name) orelse continue, child.*, value);
            }
            return out;
        }
        if (value == .array) {
            const item = try field(spec, "items");
            var out = try std.json.Array.initCapacity(a, value.array.items.len);
            for (value.array.items) |child| out.appendAssumeCapacity(try self.visit(item, child, .null));
            return .{ .array = out };
        }
        if (value != .string or value.string.len == 0) return value;
        const kind = try j.str(spec, "type");
        if (eq(kind, "member")) {
            const path = try merge.sourceKey(a, try j.str(spec, "source"), try j.str(spec, "collection"));
            if (!merge.equal(j.get(self.old, path) orelse .null, try field(self.sources, path))) return j.string("");
            _ = checked(self.g, spec, value, self.values) catch |err| switch (err) {
                error.DanglingMember, error.DisconnectedMember => return j.string(""),
                else => return err,
            };
        } else if (eq(kind, "local")) {
            // Resolve sibling selectors before asking the normal schema
            // validator to check just this one selection.
            const target = try j.str(spec, "target");
            var parts = std.mem.tokenizeScalar(u8, target, '/');
            var path: std.ArrayList(u8) = .empty;
            while (parts.next()) |part| {
                try path.append(a, '/');
                if (part[0] == '{') {
                    const parent = try j.str(siblings, part[1 .. part.len - 1]);
                    if (parent.len == 0) return j.string("");
                    try path.append(a, '@');
                    try path.appendSlice(a, parent);
                } else try path.appendSlice(a, part);
            }
            var test_node = try j.copy(a, spec);
            try test_node.object.put(a, "target", j.string(path.items));
            _ = schema.normalizeArgs(a, test_node, value, self.values) catch |err| switch (err) {
                error.DanglingLocal => return j.string(""),
                else => return err,
            };
        }
        return value;
    }
};
