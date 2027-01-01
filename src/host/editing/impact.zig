//! Declaration matches, committed reference occurrences and sampled output
//! answer different questions. Neither query needs to run a plugin.
const std = @import("std");
const j = @import("../values.zig");
const A = j.A;
const S = j.S;
const V = j.V;
const Modules = @import("../registry/modules.zig").Modules;
const eval = @import("../evaluation/evaluate.zig");
const declaration = @import("../validator/schema.zig");
const schema = @import("schema.zig");

const Ports = struct {
    a: A,
    format: S,
    collections: V,
    entries: std.json.Array,

    fn visit(self: *Ports, package: V, node: V, path: S) !void {
        const a = self.a;
        if (j.get(node, "fields")) |fields| {
            for (fields.object.keys(), fields.object.values()) |key, child| {
                if (!schema.containsKind(child, .ref)) continue;
                try self.visit(package, child, try a.print("{s}/{s}", .{ path, key }));
            }
            return;
        }
        if (j.get(node, "items")) |items| return self.visit(package, items, try a.print("{s}/*", .{path}));
        if (try declaration.kind(node) != .ref or !j.has(try j.field(node, "format"), self.format)) return;

        const output = try j.str(package, "projection");
        const bindings = j.get(package, "publish") orelse j.empty;
        var forwards = std.json.Array.init(a);
        for (bindings.object.keys(), bindings.object.values()) |key, binding| {
            if (j.eq(try j.optionalString(binding, "source"), path)) try forwards.append(j.string(key));
        }
        const top_level = std.mem.findScalar(u8, path[1..], '/') == null;
        const insertable = top_level and j.eq(output, self.format) and
            forwards.items.len == self.collections.object.count();
        try self.entries.append(try j.obj(a, .{
            .plugin = try j.field(package, "name"),
            .title = try j.field(package, "title"),
            .format = j.string(output),
            .path = j.string(path),
            .required = V{ .bool = try declaration.flag(node, "required") },
            .forwards = V{ .array = forwards },
            .insertable = V{ .bool = insertable },
        }));
    }
};

fn capabilities(a: A, modules: *Modules, comp: V, out: *V) !void {
    const plugin = try j.str(comp, "plugin");
    const source = modules.manifest(plugin) orelse return error.MissingPackage;
    const format = try j.str(source, "projection");
    const spec = modules.format(format) orelse return error.MissingFormat;
    var ports = Ports{
        .a = a,
        .format = format,
        .collections = j.get(spec, "collections") orelse j.empty,
        .entries = std.json.Array.init(a),
    };
    var players = std.json.Array.init(a);
    // Keep failed availability probes local to this request.
    var probe = modules.*;
    probe.a = a;
    for (try j.list(try modules.list(a))) |package| {
        const name = try j.str(package, "name");
        const logic = j.get(package, "schema");
        const player = if (j.get(package, "player")) |p| j.eq(try j.str(p, "for"), format) else false;
        if (!player and (logic == null or !schema.containsKind(logic.?, .ref))) continue;
        probe.require(name) catch |err| {
            if (err == error.OutOfMemory) return err;
            continue;
        };
        try probe.authoring(name);
        if (player) try players.append(j.string(name));
        if (logic) |root| try ports.visit(package, root, "");
    }
    try out.object.put(a, "format", j.string(format));
    try out.object.put(a, "consumers", .{ .array = ports.entries });
    try out.object.put(a, "players", .{ .array = players });
    try out.object.put(a, "editors", try modules.editorsFor(a, plugin));
}

fn describe(a: A, comp: V, depth: i64) !V {
    return j.obj(a, .{
        .id = try j.field(comp, "id"),
        .plugin = try j.field(comp, "plugin"),
        .title = try j.field(comp, "title"),
        .depth = j.int(depth),
    });
}

fn downstream(a: A, modules: *Modules, snap: V, comp: V, out: *V) !void {
    // Build the reverse index once. Queue nodes by shortest distance but
    // emit every edge, including duplicate references and diamond joins.
    var reverse: std.AutoHashMapUnmanaged(i64, std.ArrayList(V)) = .empty;
    for (try j.list(try schema.occurrencesOf(a, modules, snap, null))) |edge| {
        const group = try reverse.getOrPut(a, try j.id(try j.field(edge, "from")));
        if (!group.found_existing) group.value_ptr.* = .empty;
        try group.value_ptr.append(a, edge);
    }
    var visited: std.AutoHashMapUnmanaged(i64, void) = .empty;
    var nodes = std.json.Array.init(a);
    var references = std.json.Array.init(a);
    try visited.put(a, try j.id(try j.field(comp, "id")), {});
    try nodes.append(try describe(a, comp, 0));
    var i: usize = 0;
    while (i < nodes.items.len) : (i += 1) {
        const node = nodes.items[i];
        const edges = reverse.get(try j.id(try j.field(node, "id"))) orelse continue;
        const depth = try j.number(try j.field(node, "depth")) + 1;
        for (edges.items) |edge| {
            try references.append(edge);
            const owner = try j.id(try j.field(edge, "id"));
            if ((try visited.getOrPut(a, owner)).found_existing) continue;
            try nodes.append(try describe(a, try j.comp(a, snap, owner), depth));
        }
    }
    try out.object.put(a, "nodes", .{ .array = nodes });
    try out.object.put(a, "references", .{ .array = references });
}

pub fn query(a: A, modules: *Modules, snap: V, op: S, args: V) !V {
    const id = try j.id(try j.field(args, "id"));
    const comp = try j.comp(a, snap, id);
    var out = try j.obj(a, .{ .id = j.int(id), .revision = try j.field(snap, "revision") });
    if (j.eq(op, "capabilities")) {
        try capabilities(a, modules, comp, &out);
        return out;
    }
    if (j.get(args, "path")) |field| {
        const path = try j.text(field);
        const m = modules.manifest(try j.str(comp, "plugin")) orelse return error.MissingPackage;
        _ = try @import("../navigation/locate.zig").reference(try j.field(m, "schema"), path, j.get(args, "revision") != null);
        _ = try j.id(try @import("merge.zig").at(a, try j.field(comp, "values"), path));
        var affected = std.json.Array.init(a);
        for (try @import("origins.zig").affected(a, modules, snap, id, path)) |member| {
            try affected.append(try j.obj(a, .{
                .id = j.int(member.id),
                .path = j.string(member.path),
                .value = j.string(member.value),
                .collection = j.string(member.collection),
                .source = j.int(member.source),
            }));
        }
        try out.object.put(a, "affected", .{ .array = affected });
    }
    try downstream(a, modules, snap, comp, &out);
    return out;
}

/// Called only after validating the same draft that patch would publish.
/// The baseline and trial have different graphs and never share memoized
/// outputs, checkpoints or mutable decoding state.
pub fn preview(tx: anytype, graph: *eval.Graph, args: V, snap: V) !V {
    const a = graph.a;
    const id = try j.id(j.get(args, "target") orelse try j.field(args, "id"));
    const request = j.get(args, "request") orelse j.empty;
    const compare = try declaration.flag(args, "compare");
    const include_before = try declaration.flag(args, "includeBefore");
    if (include_before and !compare) return error.ComparisonRequired;
    graph.raw = tx.raw_out;
    graph.cancel = tx.render_cancel;
    graph.checkpoints_disabled = true;
    graph.sharing = .off;
    try graph.measure(args);
    if (tx.tracking) |r| {
        r.base = graph.snapshot;
        graph.scope = eval.Scope.tracking(r);
    }
    var before: S = undefined;
    var after: S = undefined;
    var comparison = j.empty;
    // Dropping the first graph must not drop pixels or samples still being
    // compared. Keep one independent output until both evaluations succeed.
    const original = if (include_before and tx.raw_out != null) try a.create(eval.media.Raw) else null;
    if (original) |out| out.* = .{};
    errdefer if (original) |out| out.deinit();
    if (compare) {
        var raw = eval.media.Raw{};
        var base = eval.Graph{
            .a = a,
            .modules = graph.modules,
            .snapshot = snap,
            .pinned = graph.pinned,
            .detail = graph.detail,
            .cancel = tx.render_cancel,
            .raw = if (include_before) original else &raw,
            .borrow_raw = !include_before,
            .checkpoints_disabled = true,
            .sharing = .off,
        };
        defer base.deinit();
        try base.measure(args);
        const sample = try base.observationWithDigest(id, request, &before);
        if (include_before) try comparison.object.put(a, "original", sample);
        if (j.get(sample, "stats")) |stats| try comparison.object.put(a, "beforeStats", stats);
    }
    var trial = try graph.observationWithDigest(id, request, if (compare) &after else null);
    try trial.object.put(a, "preview", .{ .bool = true });
    if (compare) {
        try comparison.object.put(a, "before", j.string(before));
        try comparison.object.put(a, "after", j.string(after));
        try comparison.object.put(a, "changed", .{ .bool = !j.eq(before, after) });
        try trial.object.put(a, "comparison", comparison);
    }
    if (tx.raw_out) |out| out.original = original;
    return trial;
}
