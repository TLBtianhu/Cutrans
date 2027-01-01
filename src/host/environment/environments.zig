//! Whole environments travel as a checked snapshot and optional CTI files.
//! Copying roots between spaces follows schema references, never folder entries.
const std = @import("std");
const j = @import("../values.zig");
const assets = @import("assets.zig");
const schema = @import("../editing/schema.zig");
const origins = @import("../editing/origins.zig");
const Graph = @import("../evaluation/evaluate.zig").Graph;
const Modules = @import("../registry/modules.zig").Modules;
const root_mark = @import("../repository/packages.zig").root_mark;
const Installed = @import("../registry/modules.zig").Installed;
const Store = @import("store.zig").Store;
const documents = @import("../documents.zig");
const archive = @import("files.zig");
const equal = @import("../editing/merge.zig").equal;
const A = j.A;
const V = j.V;
const S = j.S;
const Dir = std.Io.Dir;
const eq = j.eq;
const field = j.field;
const str = j.str;

pub fn validName(name: S) !void {
    if (name.len == 0 or name.len > 180 or eq(name, ".") or eq(name, "..") or
        std.mem.findAny(u8, name, "/\\\x00") != null) return error.InvalidEnvironmentName;
}

fn before(_: void, x: V, y: V) bool {
    return std.mem.lessThan(u8, x.string, y.string);
}

fn list(session: anytype, a: A) !V {
    const io = session.io;
    const root = try Dir.cwd().openDir(io, try a.print("{s}/Environments", .{session.home}), .{ .iterate = true });
    defer root.close(io);
    var names = std.json.Array.init(a);
    var entries = root.iterate();
    while (try entries.next(io)) |entry| {
        if (entry.kind != .directory or !std.unicode.utf8ValidateSlice(entry.name)) continue;
        validName(entry.name) catch continue;
        const path = try a.print("{s}/{s}", .{ entry.name, archive.table_name });
        const info = root.statFile(io, path, .{ .follow_symlinks = false }) catch |err| switch (err) {
            error.FileNotFound => continue,
            else => return err,
        };
        if (info.kind == .file) try names.append(j.string(try a.dupe(u8, entry.name)));
    }
    std.mem.sort(V, names.items, {}, before);
    var spaces = std.json.Array.init(a);
    var active = session.spaces.iterator();
    while (active.next()) |entry| {
        try spaces.append(try j.obj(a, .{ .space = j.string(entry.key_ptr.*), .environment = j.string(entry.value_ptr.*.environment) }));
    }
    return j.obj(a, .{ .environments = V{ .array = names }, .spaces = V{ .array = spaces } });
}

/// Another folder with this identity is a copy made outside Cutrans.
pub fn twin(session: anytype, a: A, name: S, id: documents.Id) !bool {
    const root = try Dir.cwd().openDir(session.io, try a.print("{s}/Environments", .{session.home}), .{ .iterate = true });
    defer root.close(session.io);
    var it = root.iterate();
    while (try it.next(session.io)) |entry| {
        if (entry.kind != .directory or eq(entry.name, name)) continue;
        const dir = root.openDir(session.io, entry.name, .{}) catch continue;
        defer dir.close(session.io);
        const other = archive.identity(a, session.io, dir) catch continue;
        if (eq(&other, &id)) return true;
    }
    return false;
}

/// Environments that name this very version, open or not. Folders that do not
/// read as one are skipped, since nothing could open them either.
pub fn users(session: anytype, a: A, name: S, digest: S) ![]const S {
    const root = try Dir.cwd().openDir(session.io, try a.print("{s}/Environments", .{session.home}), .{ .iterate = true });
    defer root.close(session.io);
    var found: std.ArrayList(S) = .empty;
    var it = root.iterate();
    while (try it.next(session.io)) |entry| {
        if (entry.kind != .directory) continue;
        const data = root.readFileAlloc(session.io, try a.print("{s}/{s}", .{ entry.name, archive.table_name }), a, .unlimited) catch continue;
        const table = std.json.parseFromSliceLeaky(V, a, data, .{}) catch continue;
        const pin = j.get(j.get(table, "plugins") orelse continue, name) orelse continue;
        if (pin == .string and eq(pin.string, digest)) try found.append(a, try a.dupe(u8, entry.name));
    }
    return found.items;
}

/// Candidate packages remain private until the whole incoming environment
/// passes. A concurrent connection must never see a package subject to rollback.
fn registry(session: anytype, a: A, pins: V, staged: []const *Installed, detail: *?S) !Modules {
    const library = &session.library;
    if (staged.len == 0) return library.compose(a, pins, detail);
    // The index is borrowed only while composing the set under the gate.
    // Modules.compose retains the actual archives independently of the index.
    var overlay = @import("../repository/packages.zig").Library{
        .io = library.io,
        .compiler = library.compiler,
        .cache_dir = library.cache_dir,
        .packages = library.packages,
        .incoming = library.incoming,
        .versions = try library.versions.clone(a),
    };
    for (staged) |item| {
        var versions: std.ArrayList(*Installed) = .empty;
        try versions.append(a, item);
        try overlay.versions.put(a, item.pkg.name, versions);
    }
    return overlay.compose(a, pins, detail);
}

/// Outside the application there is no prior in-memory graph. An unchanged
/// path and key must still lead to the same source. Changing the key creates
/// a new selection and is checked by the ordinary graph validator.
fn checkedOrigins(a: A, modules: *const Modules, head: *const @import("store.zig").Snapshot, edited: bool, subset: ?*const std.AutoHashMapUnmanaged(i64, i64), detail: *?S) !V {
    const old = head.memberOrigins();
    const current = try origins.memberIndex(a, modules, head.value, subset);
    for (current.object.keys(), current.object.values()) |id, slots| {
        const previous = j.get(old, id) orelse j.empty;
        for (slots.object.keys(), slots.object.values()) |slot, digest| {
            const prior = j.get(previous, slot) orelse continue;
            if (equal(prior, digest)) continue;
            const path = slot[0..std.mem.findScalar(u8, slot, '#').?];
            const selected = try origins.describeAt(a, modules, head.value, try std.fmt.parseInt(i64, id, 10), path);
            detail.* = try a.print(archive.folder ++ "/{s}.cut {s} · {s} 的来源已变。请改选成员，或恢复原引用后在同一笔编辑中确认重选。", .{ id, path, selected });
            return error.RebindRequired;
        }
    }
    if (edited) return current;
    // With unmodified texts the derived records must match in both directions.
    for (old.object.keys(), old.object.values()) |id, entries| {
        if (subset) |wanted| if (!wanted.contains(try std.fmt.parseInt(i64, id, 10))) continue;
        if (!equal(entries, j.valueOrNull(current, id))) return error.InvalidEnvironment;
    }
    for (current.object.keys()) |id| if (j.get(old, id) == null) return error.InvalidEnvironment;
    return current;
}

/// This store is private and holds the directory's exclusive writer lock.
/// No pending environment, edited CUT or newly bundled package has been
/// published when the validator runs. No live plugin table is consulted.
pub fn verifyClosed(session: anytype, a: A, store: *Store, path: S, staged: []const *Installed, detail: *?S, validation: ?*Modules.Validation) !V {
    const snap = store.current();
    try validateFolders(a, snap);
    const pins = try field(snap, "packages");
    var modules = try registry(session, a, pins, staged, detail);
    defer modules.deinit();
    if (validation) |memo| modules.validation = memo.retain();
    modules.preferences = null;
    const io = session.io;
    const dir = store.dir.?;
    const table = try dir.statFile(io, archive.table_name, .{ .follow_symlinks = false });
    const required = try verify(session, a, &modules, snap, detail, null);
    const index = try checkedOrigins(a, &modules, store.head, store.edited, null, detail);
    if (store.edited) try store.head.setOrigins(index);
    // An advisory lock follows an inode. If someone moved the directory
    // outside Cutrans, do not publish this handle under the replacement name.
    const actual = try Dir.cwd().statFile(io, path, .{});
    const current = try dir.statFile(io, archive.table_name, .{ .follow_symlinks = false });
    if (actual.kind != .directory or actual.inode != (try dir.stat(io)).inode or table.inode != current.inode or
        table.size != current.size or !std.meta.eql(table.mtime, current.mtime)) return error.StaleRevision;
    for (required.object.keys(), required.object.values()) |name, digest| {
        const item = modules.installed(name) orelse return error.MissingPackage;
        if (session.library.find(name, try j.text(digest)) == null and
            std.mem.findScalar(*Installed, staged, item) == null) return error.MissingPackage;
    }
    if (!store.edited) {
        if (!equal(required, pins)) return error.PackageDigestMismatch;
        return required;
    }
    for (required.object.keys(), required.object.values()) |name, digest| if (j.get(pins, name)) |pin| {
        if (!eq(try j.text(pin), try j.text(digest))) return error.PackageDigestMismatch;
    };
    return required;
}

fn folderName(name: S) !void {
    if (std.mem.trim(u8, name, &std.ascii.whitespace).len == 0 or std.mem.findScalar(u8, name, 0) != null) return error.InvalidFolderName;
}

pub fn validateFolders(a: A, snap: V) !void {
    const groups = try field(snap, "folders");
    if (groups != .object) return error.InvalidFolders;
    const comps = try field(snap, "comps");
    const media = try field(snap, "assets");
    for (groups.object.keys(), groups.object.values()) |name, members| {
        try folderName(name);
        const ids = try j.list(members);
        if (ids.len == 0) return error.EmptyFolder;
        var seen: std.AutoHashMapUnmanaged(i64, void) = .empty;
        for (ids) |member| {
            const id = try j.id(member);
            if ((try seen.getOrPut(a, id)).found_existing) return error.DuplicateFolderMember;
            const key = try j.key(a, id);
            if (j.get(comps, key) == null and j.get(media, key) == null) return error.MissingFolderMember;
        }
    }
}

/// Deleting a composition or asset unlinks all of its occurrences in the same
/// transaction. Other groups may keep referring to any surviving object.
pub fn unlink(a: A, draft: *V, id: i64) !void {
    const groups = try field(draft.*, "folders");
    if (groups != .object) return error.InvalidFolders;
    var out = j.empty;
    for (groups.object.keys(), groups.object.values()) |name, members| {
        const ids = try j.list(members);
        var keep = try std.json.Array.initCapacity(a, ids.len);
        for (ids) |item| if (try j.id(item) != id) {
            keep.appendAssumeCapacity(item);
        };
        if (keep.items.len != 0) try out.object.put(a, name, .{ .array = keep });
    }
    try draft.object.put(a, "folders", out);
}

fn checkRevision(snap: V, args: V, key: S) !void {
    if (j.get(args, key)) |r| {
        if (try j.number(r) != (try field(snap, "revision")).integer) return error.StaleRevision;
    }
}

fn setFolder(a: A, store: *Store, args: V) !V {
    const name = try str(args, "name");
    try folderName(name);
    const ids = try j.list(try field(args, "ids"));
    var draft = try j.copy(a, store.current());
    var groups = try j.copy(a, try field(draft, "folders"));
    if (ids.len == 0) {
        _ = groups.object.orderedRemove(name);
    } else {
        var members = try std.json.Array.initCapacity(a, ids.len);
        for (ids) |val| members.appendAssumeCapacity(j.int(try j.id(val)));
        try groups.object.put(a, name, .{ .array = members });
    }
    try draft.object.put(a, "folders", groups);
    try validateFolders(a, draft);
    var result = try j.obj(a, .{ .revision = j.int(0) });
    try store.commit(draft);
    result.object.getPtr("revision").?.* = store.current().object.get("revision").?;
    return result;
}

const Copier = struct {
    a: A,
    modules: *Modules,
    source: V,
    next: i64,
    comps: V,
    media: V,
    map: std.AutoHashMapUnmanaged(i64, i64) = .empty,
    pending: std.ArrayList(i64) = .empty,

    // Give each source object one destination ID before visiting its inputs.
    // Repeated references and shared dependencies therefore stay shared.
    fn reserve(self: *Copier, id: i64, asset: bool) !V {
        const key = try j.key(self.a, id);
        const items = try field(self.source, if (asset) "assets" else "comps");
        const old = j.get(items, key) orelse return if (asset) error.MissingAsset else error.MissingComposition;
        if (self.map.get(id)) |known| return j.int(known);
        if (self.next >= 9007199254740991) return error.OutOfIds;
        const assigned = j.int(self.next);
        self.next += 1;
        try self.map.put(self.a, id, assigned.integer);
        if (asset) {
            var copy = try j.copy(self.a, old);
            try copy.object.put(self.a, "id", assigned);
            try self.media.object.put(self.a, try j.key(self.a, assigned.integer), copy);
        } else try self.pending.append(self.a, id);
        return assigned;
    }

    fn expand(self: *Copier) !void {
        var i: usize = 0;
        while (i < self.pending.items.len) : (i += 1) {
            const id = self.pending.items[i];
            const assigned = j.int(self.map.get(id).?);
            const old = try j.comp(self.a, self.source, id);
            const manifest = self.modules.manifest(try str(old, "plugin")) orelse return error.MissingPackage;
            var copy = try j.copy(self.a, old);
            try copy.object.put(self.a, "id", assigned);
            const spec = try field(manifest, "schema");
            const values = try field(old, "values");
            for (try schema.references(self.a, spec, values)) |ref| _ = try self.reserve(ref.id, false);
            for (try assets.references(self.a, spec, values)) |asset| _ = try self.reserve(asset, true);
            try copy.object.put(self.a, "values", try assets.remapBoth(self.a, spec, values, &self.map));
            try self.comps.object.put(self.a, try j.key(self.a, assigned.integer), copy);
        }
    }
};

fn verify(session: anytype, a: A, modules: *Modules, snapshot: V, detail: *?S, copy: ?*const Copier) !V {
    const gate = session.gate;
    const io = session.io;
    if (gate) |lock| lock.unlock(io);
    defer if (gate) |lock| lock.lockUncancelable(io);
    var invalid_id: i64 = 0;
    var graph = Graph{ .a = a, .modules = modules, .snapshot = snapshot, .detail = detail, .invalid_document = &invalid_id };
    defer graph.deinit();
    const required = graph.verify() catch |err| {
        const why = detail.* orelse modules.diagnostic;
        detail.* = if (invalid_id == 0)
            try a.dupe(u8, why)
        else if (copy) |draft| blk: {
            // The draft's numbers are local to the destination and have no
            // corresponding CUT files. Look up the original only on failure.
            for (draft.pending.items) |prior| {
                if (draft.map.get(prior) == invalid_id)
                    break :blk try a.print("原合成 #{d} 的复制草稿 #{d} {s}", .{ prior, invalid_id, why });
            }
            break :blk try a.print("复制草稿 #{d} {s}", .{ invalid_id, why });
        } else try a.print(archive.folder ++ "/{d}.cut {s}", .{ invalid_id, why });
        return err;
    };
    return j.clone(a, required);
}

const Cancel = ?*const std.atomic.Value(bool);

fn checkCancel(cancelled: Cancel) !void {
    if (cancelled) |flag| if (flag.load(.acquire)) return error.Cancelled;
}

/// A revision alone cannot distinguish a recreated directory, or CUT files
/// edited offline since the organizer read its list. Blanks have session IDs.
fn stamp(a: A, key: S, store: *const Store) !S {
    const id = store.id orelse return a.dupe(u8, key);
    return archive.sourceStamp(a, id, store.edited, store.ledger.values());
}

/// The chooser needs only titles. It never loads or runs an editor or a
/// validator, and no pointer into a borrowed or temporary store escapes.
fn organizeFrom(session: anytype, a: A, op: S, args: V, detail: *?S, cancelled: Cancel, key: S, store: *Store, live: ?*Modules) !V {
    try checkCancel(cancelled);
    const target = session.spaces.get(try str(args, "space")) orelse return error.MissingSpace;
    if (&target.store == store) return error.SameEnvironment;
    const source = store.current();
    const mark = try stamp(a, key, store);
    if (eq(op, "organize.source")) {
        const rows = try field(source, "comps");
        var comps = j.empty;
        for (rows.object.keys(), rows.object.values()) |name, row| {
            try comps.object.put(a, try a.dupe(u8, name), try j.obj(a, .{
                .id = try field(row, "id"),
                .title = j.string(try a.dupe(u8, try str(row, "title"))),
            }));
        }
        return j.obj(a, .{ .sourceStamp = j.string(mark), .revision = try field(source, "revision"), .comps = comps });
    }
    if (!eq(try str(args, "sourceStamp"), mark)) return error.StaleRevision;
    _ = try field(args, "sourceRevision");
    _ = try field(args, "revision");
    try checkRevision(source, args, "sourceRevision");
    try checkRevision(target.store.current(), args, "revision");
    if (live) |modules| return copyRoots(session, a, args, detail, key, store, modules, cancelled);
    var modules = try registry(session, a, try field(source, "packages"), &.{}, detail);
    defer modules.deinit();
    return copyRoots(session, a, args, detail, key, store, &modules, cancelled);
}

pub fn organize(session: anytype, a: A, op: S, args: V, detail: *?S, cancelled: Cancel) !V {
    if (!eq(op, "organize.source") and !eq(op, "organize.copy")) return error.UnknownOperation;
    try checkCancel(cancelled);
    const name = try str(args, "environment");
    var key = try str(args, "from");
    if (key.len == 0) {
        try validName(name);
        key = session.openedSpace(name) orelse "";
    }
    if (key.len != 0) {
        const from = session.spaces.get(key) orelse return error.MissingSpace;
        if (!eq(name, from.environment)) return error.StaleRevision;
        return organizeFrom(session, a, op, args, detail, cancelled, key, &from.store, &from.modules);
    }

    // Freeze the source at selection time. Release both the directory lock
    // and the name before validation. A simultaneous open gets its own
    // space; nothing in this job may write to or close that space.
    try checkCancel(cancelled);
    const gate = session.gate.?;
    const io = session.io;
    const path = try a.print("{s}/Environments/{s}", .{ session.home, name });
    if (!session.spaces.contains(try str(args, "space"))) return error.MissingSpace;
    var store = block: {
        try session.reserveName(name);
        defer session.releaseName(name);
        gate.unlock(io);
        defer gate.lockUncancelable(io);
        if (eq(op, "organize.source"))
            return Store.readTitles(io, a, path, .{ .a = a, .detail = detail }, cancelled);
        break :block try Store.readSource(io, std.heap.page_allocator, path, .{ .a = a, .detail = detail });
    };
    defer store.deinit();
    return organizeFrom(session, a, op, args, detail, cancelled, key, &store, null);
}

/// The remapped closure cannot refer to anything already at the destination.
/// Verify it independently, then append it to the latest head. Changes to
/// unrelated rows need not invalidate a copy or repeat its validation.
fn copyRoots(session: anytype, a: A, input: V, detail: *?S, from_key: S, from: *Store, source_modules: *Modules, cancelled: Cancel) !V {
    const args = try j.clone(a, input);
    const key = try str(args, "space");
    const space = session.spaces.get(key) orelse return error.MissingSpace;
    if (&space.store == from) return error.SameEnvironment;
    const original = from.head.retain();
    defer original.release();
    const source = original.value;
    try checkRevision(source, args, "sourceRevision");
    const roots = try j.list(try field(args, "roots"));
    if (roots.len == 0) return error.EmptyRoots;
    const first = (try field(space.store.current(), "next")).integer;
    var modules = try source_modules.fork(a);
    defer modules.deinit();
    var copier = Copier{
        .a = a,
        .modules = &modules,
        .source = source,
        .next = first,
        .comps = j.empty,
        .media = j.empty,
    };
    var ids = try std.json.Array.initCapacity(a, roots.len);
    for (roots) |root| ids.appendAssumeCapacity(try copier.reserve(try j.id(root), false));
    try copier.expand();
    const subset = try j.obj(a, .{ .comps = copier.comps, .assets = copier.media });
    // Verify only the incoming closure; do not page unrelated media into
    // RAM. The pinned original and private registry outlive both checks.
    {
        if (session.gate) |lock| lock.unlock(session.io);
        defer if (session.gate) |lock| lock.lockUncancelable(session.io);
        try assets.verifyUsed(subset);
    }
    const required = try verify(session, a, &modules, subset, detail, &copier);
    if (from_key.len == 0) {
        _ = try checkedOrigins(a, &modules, original, from.edited, &copier.map, detail);
    }

    try checkCancel(cancelled);
    if (session.spaces.get(key) != space) return error.MissingSpace;
    if (from_key.len != 0) {
        const live = session.spaces.get(from_key) orelse return error.MissingSpace;
        if (&live.store != from) return error.MissingSpace;
    } else for (required.object.keys(), required.object.values()) |name, digest| {
        if (session.library.find(name, try j.text(digest)) != modules.installed(name)) return error.StaleInput;
    }
    const latest = from.current();
    if (from.head != original) {
        try checkRevision(latest, args, "sourceRevision");
        var used = copier.map.keyIterator();
        while (used.next()) |id| {
            const old_key = try j.key(a, id.*);
            const kind: S = if (j.get(try field(source, "comps"), old_key) != null) "comps" else "assets";
            const old = try field(try field(source, kind), old_key);
            const now = j.get(try field(latest, kind), old_key) orelse return error.StaleInput;
            if (!equal(old, now)) return error.StaleInput;
        }
    }
    if (!modules.validFor(source_modules)) return error.StaleInput;
    const store = &space.store;
    const current = store.current();
    try checkRevision(current, args, "revision");
    if ((try field(current, "next")).integer != first) return error.StaleRevision;

    var draft = try j.copy(a, current);
    inline for (.{ "comps", "assets" }, .{ copier.comps, copier.media }) |name, extra| {
        var combined = try j.copy(a, try field(current, name));
        for (extra.object.keys(), extra.object.values()) |k, v| try combined.object.putNoClobber(a, k, v);
        try draft.object.put(a, name, combined);
    }
    try draft.object.put(a, "next", j.int(copier.next));
    var pins = try j.copy(a, try field(current, "packages"));
    for (required.object.keys(), required.object.values()) |name, digest| {
        if (space.modules.digest(name)) |have| {
            if (!eq(have, try j.text(digest)) and space.holds(name)) {
                detail.* = try a.dupe(u8, name);
                return error.PackageVersionDiffers;
            }
        }
        try pins.object.put(a, name, digest);
    }
    try draft.object.put(a, "packages", pins);
    var mapping = j.empty;
    var it = copier.map.iterator();
    while (it.next()) |entry| try mapping.object.put(a, try j.key(a, entry.key_ptr.*), j.int(entry.value_ptr.*));
    var result = try j.obj(a, .{ .ids = V{ .array = ids }, .map = mapping, .revision = j.int(0) });
    for (required.object.keys()) |name| {
        const item = modules.installed(name) orelse return error.MissingPackage;
        if (space.modules.installed(name) != item) try session.use(key, item);
    }
    try store.commitVerified(draft, &original.blobs, &space.modules);
    result.object.getPtr("revision").?.* = store.current().object.get("revision").?;
    return result;
}

pub fn call(session: anytype, a: A, op: S, args: V, detail: *?S) !V {
    if (eq(op, "env.list")) return list(session, a);
    if (eq(op, "env.import") or eq(op, "env.export")) return transfer(session, a, args, detail, if (eq(op, "env.import")) .import else .@"export");
    if (eq(op, "env.save")) {
        const name = try str(args, "environment");
        try validName(name);
        const path = try a.print("{s}/Environments/{s}", .{ session.home, name });
        const request = try j.obj(a, .{ .space = try field(args, "space"), .path = j.string(path) });
        var saved = try transfer(session, a, request, detail, .save);
        saved.object.getPtr("environment").?.* = j.string(name);
        return saved;
    }
    const space = session.spaces.get(try str(args, "space")) orelse return error.MissingSpace;
    try checkRevision(space.store.current(), args, "revision");
    if (eq(op, "env.flush") or eq(op, "env.status")) {
        if (eq(op, "env.flush")) try space.store.flush();
        return space.store.persistence(a);
    }
    if (eq(op, "folder.set")) return setFolder(a, &space.store, args);
    if (eq(op, "env.copy")) {
        const key = try str(args, "from");
        const from = session.spaces.get(key) orelse return error.MissingSpace;
        return copyRoots(session, a, args, detail, key, &from.store, &from.modules, null);
    }
    return error.UnknownOperation;
}

/// A handover with plugins is a big folder too, only a small one. It holds
/// one environment and exactly the versions that environment asks for.
fn insideRoot(io: std.Io, a: A, path: S) !?S {
    Dir.cwd().access(io, try a.print("{s}/{s}", .{ path, root_mark.name }), .{}) catch |err| return if (err == error.FileNotFound) null else err;
    const folder = try a.print("{s}/Environments", .{path});
    const dir = try Dir.cwd().openDir(io, folder, .{ .iterate = true });
    defer dir.close(io);
    var found: ?S = null;
    var it = dir.iterate();
    while (try it.next(io)) |entry| {
        if (entry.kind != .directory) continue;
        if (found != null) return error.AmbiguousEnvironment;
        found = try a.print("{s}/{s}", .{ folder, entry.name });
    }
    return found orelse error.FileNotFound;
}

/// Versions that came along and are not here yet.
fn stageEmbedded(session: anytype, a: A, root: S, pins: V, staged: *std.ArrayList(*Installed), detail: *?S) !void {
    const io = session.io;
    for (pins.object.keys(), pins.object.values()) |name, pin| {
        const digest = try j.text(pin);
        if (session.library.find(name, digest) != null) continue;
        const folder = try a.print("{s}/Packages/{s}", .{ root, name });
        const dir = Dir.cwd().openDir(io, folder, .{ .iterate = true }) catch |err| if (err == error.FileNotFound) continue else return err;
        defer dir.close(io);
        var it = dir.iterate();
        while (try it.next(io)) |entry| {
            if (entry.kind != .directory or digest.len < 8 or !std.mem.endsWith(u8, entry.name, digest[0..8])) continue;
            detail.* = try a.print("{s}/{s}", .{ name, entry.name });
            try staged.ensureUnusedCapacity(a, 1);
            const item = try session.library.load(try a.print("{s}/{s}", .{ folder, entry.name }), true);
            staged.appendAssumeCapacity(item);
            if (!eq(item.pkg.name, name) or !eq(item.digest(), digest)) return error.PackageDigestMismatch;
            detail.* = null;
            break;
        }
    }
}

fn transfer(session: anytype, a: A, input: V, detail: *?S, way: enum { import, @"export", save }) !V {
    const args = try j.clone(a, input);
    const importing = way == .import;
    const io = session.io;
    const path = try str(args, "path");
    if (!std.fs.path.isAbsolute(path) or std.mem.findScalar(u8, path, 0) != null) return error.ExpectedAbsolutePath;
    var include = false;
    if (j.get(args, "includePackages")) |v| {
        if (importing or v != .bool) return error.InvalidPackageOption;
        include = v.bool;
    }

    // A live store already holds the directory lock. A closed environment is
    // opened just for this operation, without initializing absent input files.
    var name: S = undefined;
    var live: ?*Store = null;
    if (j.get(args, "space")) |key| {
        if (importing or j.get(args, "environment") != null) return error.InvalidEnvironmentSource;
        const space = session.spaces.get(try j.text(key)) orelse return error.MissingSpace;
        name = space.environment;
        live = &space.store;
    } else {
        name = try str(args, "environment");
        try validName(name);
        if (!importing) {
            var it = session.spaces.valueIterator();
            while (it.next()) |space| {
                if (!eq(space.*.environment, name)) continue;
                live = &space.*.store;
                break;
            }
        }
    }
    const library = try a.print("{s}/Environments/{s}", .{ session.home, name });
    const root = if (importing) try insideRoot(io, a, path) else null;
    const src = root orelse if (importing) path else library;
    const dst = if (importing) library else path;
    const parent = try Dir.cwd().openDir(io, std.fs.path.dirname(dst) orelse return error.InvalidDestination, .{ .iterate = true });
    defer parent.close(io);
    const leaf = std.fs.path.basename(dst);
    if (parent.statFile(io, leaf, .{ .follow_symlinks = false })) |_| {
        return error.PathAlreadyExists;
    } else |err| if (err != error.FileNotFound) return err;

    var opened: ?Store = null;
    defer if (opened) |*store| store.deinit();
    if (live == null) {
        opened = try Store.open(io, std.heap.page_allocator, src, .{ .a = a, .detail = detail });
        live = &opened.?;
    }
    // An incoming folder must be complete before publishing packages or
    // handing values to a plugin, even if nobody has sampled its assets.
    if (importing) {
        if (session.gate) |lock| lock.unlock(io);
        defer if (session.gate) |lock| lock.lockUncancelable(io);
        try assets.verifyUsed(live.?.current());
    }
    const pins = try field(live.?.current(), "packages");
    var staged: std.ArrayList(*Installed) = .empty;
    defer for (staged.items) |item| item.release();
    if (root != null) try stageEmbedded(session, a, path, pins, &staged, detail);
    // A live head is already verified. Re-running plugin callbacks on export
    // would be redundant and could invalidate the borrowed store.
    const required = if (opened) |*private| blk: {
        const checked = try verifyClosed(session, a, private, src, staged.items, detail, null);
        if (private.edited) try private.adopt(checked, !importing);
        break :blk checked;
    } else pins;
    var added: std.ArrayList(*Installed) = .empty;
    defer for (added.items) |item| item.release();
    errdefer {
        const diagnostic = session.modules.diagnostic;
        for (added.items) |item| session.discard(item) catch |err|
            std.log.warn("cannot roll back package {s} ({s})", .{ item.pkg.name, @errorName(err) });
        session.modules.diagnostic = diagnostic;
    }
    // Serialize the actual publication and rollback, never plugin execution.
    for (staged.items) |item| {
        if (session.library.find(item.pkg.name, item.digest()) != null) continue;
        try added.ensureUnusedCapacity(a, 1);
        _ = try session.installPrepared(a, item.folder, item);
        added.appendAssumeCapacity(item.retain());
    }
    const snap = live.?.current();
    const reply = try j.obj(a, .{
        .environment = j.string(name),
        .path = j.string(path),
        .revision = try field(snap, "revision"),
        .packages = try j.clone(a, required),
    });

    // Publish a complete sibling directory in one no-replace rename. The
    // library retains installed packages separately from environment content.
    var nonce: u128 = undefined;
    io.random(std.mem.asBytes(&nonce));
    const temp = try a.print(".cutrans-transfer-{x}", .{nonce});
    try parent.createDir(io, temp, .default_dir);
    errdefer parent.deleteTree(io, temp) catch {};
    const place = if (!include) temp else blk: {
        const label = if (name.len == 0) leaf else name;
        const inner = try a.print("{s}/Environments/{s}", .{ temp, label });
        try parent.createDirPath(io, inner);
        try parent.writeFile(io, .{ .sub_path = try a.print("{s}/{s}", .{ temp, root_mark.name }), .data = root_mark.text });
        const packages = try a.print("{s}/{s}/Packages", .{ std.fs.path.dirname(dst).?, temp });
        for (required.object.keys(), required.object.values()) |plugin, pin| {
            detail.* = plugin;
            try session.library.emit(session.library.find(plugin, try j.text(pin)) orelse return error.MissingPackage, packages);
            detail.* = null;
        }
        break :blk inner;
    };
    const target = try parent.openDir(io, place, .{ .iterate = true });
    defer target.close(io);
    // Use the same pinned revision for both descriptors and bytes even if
    // the source writer is still persisting a prior revision.
    // Moving keeps the identity. A second copy in the same place gets its own.
    var id = live.?.id orelse documents.newId(io);
    if (way == .save or (importing and try twin(session, a, name, id))) id = documents.newId(io);
    try archive.exportTo(live.?.head, io, target, &id);
    try parent.renamePreserve(temp, parent, leaf, io);
    // The destination is now visible. A later sync warning must not trigger
    // rollback of the installed packages needed by this environment.
    assets.syncDirectory(parent) catch |err|
        std.log.warn("environment transfer parent sync failed ({s})", .{@errorName(err)});
    return reply;
}
