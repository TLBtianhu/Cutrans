//! A location is about one occurrence of a reference in a committed snapshot.
//! The host resolves the edge. Only its owner translates content positions.
//! No player, renderer, decoder, GUI state or render cache is involved.
const std = @import("std");
const j = @import("../values.zig");
const merge = @import("../editing/merge.zig");
const schema = @import("../validator/schema.zig");
const bridge = @import("../execution/bridge.zig");
const protocol = @import("../protocol.zig");
const Reads = @import("../editing/reads.zig").Reads;
const V = j.V;
const A = j.A;
const S = j.S;

pub fn reference(root: V, path: S, exact_revision: bool) !V {
    if (path.len == 0 or path[0] != '/') return error.InvalidReferencePath;
    var spec = root;
    var parts = std.mem.splitScalar(u8, path[1..], '/');
    while (parts.next()) |part| {
        if (j.get(spec, "items")) |items| {
            // Numeric rows could silently change the selected occurrence on
            // reorder, even with an unchanged target composition ID.
            if (try schema.flag(spec, "identity")) {
                if (part.len < 2 or part[0] != '@' or !schema.validKey(part[1..])) return error.UnstablePath;
            } else if (!exact_revision or part.len == 0 or std.mem.findNone(u8, part, "0123456789") != null) return error.UnstablePath;
            spec = items;
        } else {
            const fields = j.get(spec, "fields") orelse return error.InvalidReferencePath;
            spec = j.get(fields, part) orelse return error.InvalidReferencePath;
        }
    }
    if (try schema.kind(spec) != .ref) return error.NotReference;
    return spec;
}

fn branch(v: V) !S {
    const s = try j.text(v);
    if (s.len == 0 or std.mem.findScalar(u8, s, 0) != null) return error.InvalidLocationBranch;
    return s;
}

fn checkMember(value: V) !void {
    if (!knownFields(value, &protocol.member_fields) or
        !schema.fieldName(j.str(value, "collection") catch "") or
        !schema.validKey(j.str(value, "key") catch "")) return error.InvalidLocationMember;
}

/// A locator never receives a private path. The host derives it from the
/// declared collection, for membership evidence and editor focus only.
pub fn memberPath(a: A, manifest: V, member: V) !S {
    const bindings = j.get(manifest, "publish") orelse return error.MissingLocationMember;
    const binding = j.get(bindings, try j.str(member, "collection")) orelse return error.MissingLocationMember;
    return a.print("{s}/@{s}", .{ try j.str(binding, "path"), try j.str(member, "key") });
}

const Endpoint = struct {
    id: i64,
    manifest: V,
    values: V,

    fn verify(self: Endpoint, a: A, pos: V, reads: ?*Reads) !void {
        const member = j.get(pos, "member") orelse return;
        const path = try memberPath(a, self.manifest, member);
        _ = merge.at(a, self.values, path) catch |err| switch (err) {
            error.PathNotFound => return error.MissingLocationMember,
            else => return err,
        };
        if (reads) |evidence| try evidence.observe(self.id, try a.print("{s}/$id", .{path}), .field);
    }
};

fn knownFields(object: V, fields: []const S) bool {
    if (object != .object) return false;
    keys: for (object.object.keys()) |key| {
        for (fields) |field| if (j.eq(key, field)) continue :keys;
        return false;
    }
    return true;
}

fn request(a: A, path: S, raw: V) !V {
    if (!knownFields(raw, &protocol.location_request_fields))
        return error.InvalidLocationRequest;
    var q = try j.copy(a, raw);
    try q.object.put(a, "path", j.string(path));
    const position = j.get(raw, "position") orelse j.empty;
    if (position != .object) return error.InvalidLocationRequest;
    try q.object.put(a, "position", position);
    try q.object.put(a, "reverse", .{ .bool = if (j.get(raw, "reverse") == null) protocol.location_reverse else try schema.flag(raw, "reverse") });
    if (j.get(raw, "anchor")) |v| if (v != .object) return error.InvalidLocationRequest;
    if (j.get(raw, "branch")) |v| _ = try branch(v);
    if (j.get(raw, "member")) |v| try checkMember(v);
    return q;
}

pub fn checkPositions(result: V, q: V) !void {
    for (try j.list(result)) |p| {
        if (!knownFields(p, &protocol.location_position_fields)) return error.InvalidLocationResult;
        if ((j.get(p, "position") orelse return error.InvalidLocationResult) != .object) return error.InvalidLocationResult;
        _ = try schema.flag(p, "confirm");
        if (j.get(p, "member")) |member| try checkMember(member);
        if (j.get(p, "label")) |label| {
            const title = j.text(label) catch return error.InvalidLocationLabel;
            if (std.mem.trim(u8, title, &std.ascii.whitespace).len == 0 or std.mem.findScalar(u8, title, 0) != null)
                return error.InvalidLocationLabel;
        }
        const requested = j.get(q, "branch");
        if (j.get(p, "branch")) |b| {
            const key = try branch(b);
            if (requested) |r| if (!j.eq(key, r.string)) return error.InvalidLocationBranch;
        } else if (requested != null) return error.InvalidLocationBranch;
    }
}

fn noRead(_: *anyopaque, _: i64, _: V) anyerror!V {
    return error.InvalidLocationCallback;
}

pub fn call(session: anytype, a: A, args: V, detail: *?S) !V {
    return resolve(session, a, args, detail, true);
}

/// An explicit open-only navigation still checks the path, owner, revision
/// and query. It does not depend on a mapping function to enter the source.
pub fn resolve(session: anytype, a: A, args: V, detail: *?S, positions_requested: bool) !V {
    const space = session.spaces.get(try j.str(args, "space")) orelse return error.MissingSpace;
    const base = space.store.head;
    const revision = try j.field(base.value, "revision");
    if (j.get(args, "revision")) |rev| if (try j.number(rev) != revision.integer) return error.StaleRevision;
    const id = try j.id(try j.field(args, "id"));
    var local = Reads{ .a = a, .base = base.value, .pinned = base, .id = id, .modules = &space.modules };
    const reads = session.navigation.beginReads(a, base, id, &space.modules) orelse &local;
    return resolveAt(reads, try j.str(args, "path"), null, j.get(args, "request") orelse j.empty, detail, positions_requested);
}

/// The same occurrence checks apply to a standalone lookup and to every
/// step of a read-only traversal on one pinned snapshot.
pub fn resolveAt(reads: *Reads, path: S, expected: ?i64, input: V, detail: *?S, positions_requested: bool) !V {
    const a = reads.a;
    const snap = reads.base;
    const id = reads.id;
    const modules = reads.modules;
    const rows = reads.pinned.?.rowIndexById(id);
    const owner = try j.comp(a, snap, id);
    const name = try j.str(owner, "plugin");
    const manifest = modules.manifest(name) orelse return error.MissingPackage;
    const logic = try j.field(owner, "values");
    const spec = try reference(try j.field(manifest, "schema"), path, false);
    const source = try j.number(try merge.atIndexed(a, logic, path, rows));
    if (expected) |original| if (original != source) return error.StaleReference;
    if (source == 0) return error.MissingComposition;
    const target = try j.comp(a, snap, source);
    const producer = modules.manifest(try j.str(target, "plugin")) orelse return error.MissingPackage;
    if (!j.has(try j.field(spec, "format"), try j.str(producer, "projection"))) return error.ProjectionMismatch;

    const mode = try j.text(j.get(spec, "locate") orelse j.string("unknown"));
    const q = try request(a, path, input);
    const parent = Endpoint{ .id = id, .manifest = manifest, .values = logic };
    const child = Endpoint{ .id = source, .manifest = producer, .values = try j.field(target, "values") };
    const reverse = try schema.flag(q, "reverse");
    const custom = positions_requested and j.eq(mode, "custom");
    try reads.owner(id);
    try reads.observe(id, path, .field);
    try reads.owner(source);
    try (if (reverse) child else parent).verify(a, q, reads);
    var positions: V = .{ .array = std.json.Array.init(a) };
    // Identity has a single, unnamed occurrence. A named branch cannot
    // silently fall back to this occurrence.
    if (positions_requested and j.eq(mode, "identity") and j.get(q, "branch") == null) {
        try positions.array.append(try j.obj(a, .{ .position = try j.field(q, "position") }));
    } else if (custom) {
        const fnptr = try modules.symbol(name, "ct_locate");
        errdefer detail.* = a.print("{s} ct_locate {s} {s}", .{ name, path, detail.* orelse "" }) catch null;
        positions = try bridge.invoke(a, .{
            .user = reads,
            .read = noRead,
            .instances = modules.instanceScope(name),
            .trace = Reads.capture,
            .rows = rows,
            .message = detail,
        }, fnptr, "ct_locate", logic, q, null, j.empty);
        try checkPositions(positions, q);
        for (positions.array.items) |pos| try (if (reverse) parent else child).verify(a, pos, reads);
    }
    return j.obj(a, .{
        .revision = try j.field(snap, "revision"),
        .id = j.int(id),
        .source = j.int(source),
        .path = j.string(path),
        .mode = j.string(mode),
        .positions = positions,
    });
}

test "location checks only the envelope and branch identity" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const q = try request(a, "/source", try j.obj(a, .{ .branch = j.string("loop") }));
    try std.testing.expectEqual(@as(usize, 0), (try j.field(q, "position")).object.count());
    try std.testing.expectError(error.InvalidLocationRequest, request(a, "/source", try j.obj(a, .{ .t = j.int(1) })));
    try std.testing.expectError(error.InvalidLocationRequest, request(a, "/source", try j.obj(a, .{ .anchor = j.int(1) })));
    var result: V = .{ .array = std.json.Array.init(a) };
    try checkPositions(result, q);
    const survey = try j.obj(a, .{ .metres = j.int(2), .layer = j.string("north") });
    try result.array.append(try j.obj(a, .{ .position = survey }));
    try std.testing.expectError(error.InvalidLocationBranch, checkPositions(result, q));
    const p = &result.array.items[0].object;
    try p.put(a, "branch", j.string("loop"));
    try checkPositions(result, q);
    try p.put(a, "position", j.int(2));
    try std.testing.expectError(error.InvalidLocationResult, checkPositions(result, q));
}
