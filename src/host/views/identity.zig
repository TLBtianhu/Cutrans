//! A profile holds an ordered list of saved document ids. Names are hints
//! for diagnostics. Only view.remember publishes a new profile. All input
//! and results are request-owned, so I/O here needs no live view or gate.
const std = @import("std");
const j = @import("../values.zig");
const documents = @import("../documents.zig");
const assets = @import("../environment/assets.zig");
const disk = @import("files.zig");
const Id = documents.Id;
const A = j.A;
const S = j.S;
const V = j.V;

fn validUid(value: V) !Id {
    return documents.validId(value) catch error.InvalidViewUid;
}

pub fn uid(doc: V) !Id {
    return validUid(j.get(doc, "uid") orelse .null);
}

pub fn parse(a: A, bytes: S) !V {
    const doc = try std.json.parseFromSliceLeaky(V, a, bytes, .{});
    if (doc != .object) return error.InvalidViewFile;
    try documents.checkDepth(doc, 16);
    return doc;
}

fn profileName(args: V) !S {
    const value = j.get(args, "profile") orelse return "local";
    const name = try j.text(value);
    if (name.len == 0) return error.InvalidProfile;
    return name;
}

fn settings(files: *disk.Files, io: std.Io, home: S, a: A) !?S {
    return files.read(io, home, a, "") catch |err| if (err == error.FileNotFound) null else err;
}

const Hit = struct {
    name: S = "",
    bytes: S = "",
    duplicate: bool = false,
};

const Hint = struct {
    reason: anyerror = error.FileNotFound,
    unreadable: bool = false,
};

/// Scan once per operation, including when the original name still exists.
/// Read only uid into the index. Keep bytes for requested documents only,
/// so restoring one view does not retain the whole directory in memory.
const Search = struct {
    wanted: std.AutoHashMapUnmanaged(Id, Hit) = .empty,
    hints: std.StringHashMapUnmanaged(Hint) = .empty,

    fn request(self: *Search, a: A, name: S, id: Id) !void {
        try disk.validateName(name);
        if (self.wanted.contains(id)) return error.DuplicateView;
        try self.wanted.put(a, id, .{});
        try self.hints.put(a, name, .{});
    }

    fn inspect(self: *Search, a: A, tmp: A, name: S, bytes: S, keep: bool) !void {
        const header = try std.json.parseFromSliceLeaky(struct { uid: V = .null }, tmp, bytes, .{
            .ignore_unknown_fields = true,
        });
        const id = try validUid(header.uid);
        if (self.hints.getPtr(name)) |hint| hint.reason = error.ViewUidMismatch;
        const hit = self.wanted.getPtr(id) orelse return;
        if (hit.name.len != 0) {
            hit.duplicate = true;
            return;
        }
        hit.* = .{ .name = name, .bytes = if (keep) try a.dupe(u8, bytes) else "" };
    }

    fn read(files: *disk.Files, io: std.Io, home: S, tmp: A, name: S) !S {
        return files.read(io, home, tmp, name) catch |err| switch (err) {
            error.ViewFileChanged => files.read(io, home, tmp, name),
            else => err,
        };
    }

    fn scan(self: *Search, files: *disk.Files, io: std.Io, home: S, a: A, keep: bool) !void {
        if (self.wanted.count() == 0) return;
        const names = try files.list(io, home, a);
        var scratch = std.heap.ArenaAllocator.init(std.heap.c_allocator);
        defer scratch.deinit();
        for (try j.list(names)) |entry| {
            _ = scratch.reset(.retain_capacity);
            const name = try j.text(entry);
            const bytes = read(files, io, home, scratch.allocator(), name) catch |err| {
                if (err == error.OutOfMemory) return err;
                // An unreadable original might still have this uid. Do not
                // silently switch to a readable copy in its place.
                if (self.hints.getPtr(name)) |hint| hint.* = .{ .reason = err, .unreadable = err != error.FileNotFound };
                continue;
            };
            self.inspect(a, scratch.allocator(), name, bytes, keep) catch |err| {
                if (err == error.OutOfMemory) return err;
                if (self.hints.getPtr(name)) |hint| hint.reason = err;
            };
        }
    }

    fn find(self: *const Search, name: S, id: Id) !Hit {
        const hit = self.wanted.get(id).?;
        if (hit.duplicate) return error.DuplicateViewUid;
        const hint = self.hints.get(name).?;
        if (hit.name.len == 0 or hint.unreadable) return hint.reason;
        return hit;
    }

    fn verify(self: *const Search, name: S, id: Id) !void {
        const hit = try self.find(name, id);
        if (!j.eq(hit.name, name)) return error.ViewFileChanged;
    }
};

pub fn checkUnique(files: *disk.Files, io: std.Io, home: S, a: A, name: S, expected: Id) !void {
    var search: Search = .{};
    try search.request(a, name, expected);
    try search.scan(files, io, home, a, false);
    try search.verify(name, expected);
}

/// The caller stages the bound views under the gate, copies their keys and
/// ids into items and serializes changes to Settings outside the gate.
pub fn remember(files: *disk.Files, io: std.Io, home: S, a: A, id: Id, args: V, items: V) !V {
    const profile = try profileName(args);
    const entries = try j.list(items);
    var search: Search = .{};
    for (entries) |item| {
        const name = try j.str(item, "name");
        try search.request(a, name, try uid(item));
        try files.flushName(name);
    }
    try search.scan(files, io, home, a, false);
    for (entries) |item| try search.verify(try j.str(item, "name"), try uid(item));

    const old = try settings(files, io, home, a);
    var root = if (old) |bytes| try parse(a, bytes) else j.empty;
    var profiles = try j.copy(a, j.get(root, &id) orelse j.empty);
    if (entries.len == 0) {
        _ = profiles.object.orderedRemove(profile);
    } else try profiles.object.put(a, profile, items);
    try root.object.put(a, &id, profiles);
    try documents.checkDepth(root, 16);
    const reply = try j.obj(a, .{ .items = items });
    try files.enqueue(io, home, "", try documents.documentText(a, root), if (old) |bytes| &assets.digest(bytes) else null);
    files.flushName("") catch |err| {
        files.dismiss("");
        return err;
    };
    return reply;
}

pub const Resolved = struct {
    item: V,
    name: S,
    uid: ?Id = null,
    bytes: S = "",
    digest: [64]u8 = undefined,
    doc: V = .null,
    failure: ?anyerror = null,

    fn request(self: *Resolved, a: A, search: *Search) !void {
        const name = try j.str(self.item, "name");
        const expected = try uid(self.item);
        try search.request(a, name, expected);
        self.uid = expected;
    }

    fn resolve(self: *Resolved, a: A, search: *const Search) !void {
        const hit = try search.find(self.name, self.uid.?);
        self.name = hit.name;
        self.bytes = hit.bytes;
        try self.item.object.put(a, "name", j.string(hit.name));
        self.doc = try parse(a, hit.bytes);
        self.digest = assets.digest(hit.bytes);
    }

    fn failed(self: *Resolved, err: anyerror) !void {
        if (err == error.OutOfMemory) return error.OutOfMemory;
        self.failure = err;
    }
};

/// Keep the stored item even on failure. The caller can attach to an
/// already live view before considering a disk error for that slot.
pub fn resumeProfile(files: *disk.Files, io: std.Io, home: S, a: A, id: Id, args: V) ![]const Resolved {
    const profile = try profileName(args);
    const bytes = try settings(files, io, home, a) orelse return &.{};
    const root = try parse(a, bytes);
    const profiles = j.get(root, &id) orelse return &.{};
    if (profiles != .object) return error.InvalidProfile;
    const items = try j.list(j.get(profiles, profile) orelse return &.{});
    const rows = try a.alloc(Resolved, items.len);
    var search: Search = .{};
    for (rows, items) |*row, item| {
        row.* = .{ .item = item, .name = j.str(item, "name") catch "?" };
        row.request(a, &search) catch |err| try row.failed(err);
    }
    try search.scan(files, io, home, a, true);
    for (rows) |*row| {
        if (row.failure == null) row.resolve(a, &search) catch |err| try row.failed(err);
    }
    return rows;
}
