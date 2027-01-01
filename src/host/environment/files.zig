//! Disk layout and crash recovery. A committed table in .save completes
//! on the next open. The ID reservation is durable before publication.
const std = @import("std");
const j = @import("../values.zig");
const A = j.A;
const V = j.V;
const get = j.valueOrNull;
const assets = @import("assets.zig");
const Disk = assets.Disk;
const documents = @import("../documents.zig");
const Id = documents.Id;
const validId = documents.validId;
const snapshots = @import("snapshot.zig");
const Snapshot = snapshots.Snapshot;
const max_id = snapshots.max_id;
pub const table_name = "environment.json";
pub const next_name = "next";
pub const folder = "Compositions";
pub const staging = ".save";
const table_format = "cutrans.environment/1";

/// Digests of the texts that lie on disk, by composition number. Belongs to
/// whoever writes the folder. A snapshot does not know where it was saved.
/// Saving runs beside the session and shares no allocator with it.
pub const Ledger = std.array_hash_map.Auto(i64, [64]u8);
pub const heap = std.heap.page_allocator;

/// Bring the folder from one revision to this one. Assets come first and
/// never replace a file, so they may lie there unnoticed. Changed texts
/// wait in .save until the new table joins them, see finish().
pub fn persist(s: *const Snapshot, dest: Disk, id: *const [36]u8, previous: ?*const Snapshot, ledger: *Ledger) !void {
    var temp = std.heap.ArenaAllocator.init(heap);
    defer temp.deinit();
    const a = temp.allocator();
    // A save that got past its commit point may not be thrown away.
    if (previous != null) try recover(dest);
    try s.blobs.write(dest, s.value, if (previous) |p| p.value else null);

    var stage: ?std.Io.Dir = null;
    defer if (stage) |dir| dir.close(dest.io);
    errdefer if (previous != null) discard(dest) catch {};
    var comps = j.empty;
    var written: Ledger = .empty;
    errdefer written.deinit(heap);
    for (s.comps.keys(), s.comps.values()) |key, c| {
        const n = get(c.value, "id").integer;
        const there = ledger.get(n);
        const sha = if (there != null and previous.?.comps.get(key) == c) there.? else sha: {
            const data = try c.text(heap);
            defer heap.free(data);
            const sha = assets.digest(data);
            if (there == null or !std.mem.eql(u8, &there.?, &sha)) {
                if (stage == null) stage = try subfolder(dest, if (previous == null) folder else staging);
                try write(dest.io, stage.?, try fileOf(a, key), data);
            }
            break :sha sha;
        };
        try written.put(heap, n, sha);
        try comps.object.put(a, key, j.string(try a.dupe(u8, &sha)));
    }
    var record = try j.obj(a, .{
        .format = j.string(table_format),
        .id = j.string(id),
        .revision = get(s.value, "revision"),
        .compositions = comps,
        .assets = try assets.table(a, s.value),
        .folders = get(s.value, "folders"),
        .plugins = get(s.value, "packages"),
    });
    if (s.member_origins != null) try record.object.put(a, "memberOrigins", s.memberOrigins());
    const table = try std.json.Stringify.valueAlloc(a, record, .{ .whitespace = .indent_1 });
    if (stage) |dir| try assets.syncDirectory(dir);
    const before = previous orelse {
        // Nobody can see a new folder yet. Its table still goes last.
        try reserve(dest, get(s.value, "next").integer, true);
        try save(dest, table_name, table, true);
        std.mem.swap(Ledger, ledger, &written);
        return written.deinit(heap);
    };
    if (stage) |dir| {
        try save(.{ .io = dest.io, .dir = dir }, table_name, table, false);
        // Committed. If the moves stop here, the next open completes them.
        finish(dest, dir) catch |err|
            std.log.warn("saved revision {d}, still in {s} ({s})", .{ s.revision(), staging, @errorName(err) });
    } else try save(dest, table_name, table, false);
    std.mem.swap(Ledger, ledger, &written);
    written.deinit(heap);
    retire(s, dest, before) catch |err|
        std.log.warn("saved revision {d}, cleanup deferred ({s})", .{ s.revision(), @errorName(err) });
}

/// Files of deleted objects. Only names from the previous table are
/// touched. Whatever else lies in the folder belongs to someone else.
fn retire(s: *const Snapshot, dest: Disk, previous: *const Snapshot) !void {
    try assets.retire(dest, previous.value, s.value);
    var dir: ?std.Io.Dir = null;
    defer if (dir) |d| d.close(dest.io);
    for (previous.comps.keys()) |key| {
        if (s.comps.contains(key)) continue;
        if (dir == null) dir = try subfolder(dest, folder);
        var buf: [32]u8 = undefined;
        var fixed = std.heap.FixedBufferAllocator.init(&buf);
        dir.?.deleteFile(dest.io, try fileOf(fixed.allocator(), key)) catch |err| if (err != error.FileNotFound) return err;
    }
    if (dir) |d| try assets.syncDirectory(d);
}

pub fn exportTo(s: *const Snapshot, io: std.Io, dir: std.Io.Dir, id: *const [36]u8) !void {
    var ledger: Ledger = .empty;
    defer ledger.deinit(heap);
    try persist(s, .{ .io = io, .dir = dir }, id, null, &ledger);
}

fn fileOf(a: A, key: []const u8) ![]u8 {
    return std.mem.concat(a, u8, &.{ key, ".cut" });
}

test "retiring the largest CUT id fits a single name allocation" {
    var buf: [20]u8 = undefined;
    var fixed = std.heap.FixedBufferAllocator.init(&buf);
    try std.testing.expectEqualStrings("9007199254740991.cut", try fileOf(fixed.allocator(), "9007199254740991"));
}

fn subfolder(dest: Disk, name: []const u8) !std.Io.Dir {
    dest.dir.createDir(dest.io, name, .default_dir) catch |err| if (err != error.PathAlreadyExists) return err;
    return dest.dir.openDir(dest.io, name, .{ .iterate = true, .follow_symlinks = false });
}

fn write(io: std.Io, dir: std.Io.Dir, name: []const u8, data: []const u8) !void {
    const file = try dir.createFile(io, name, .{ .exclusive = true });
    defer file.close(io);
    try file.writePositionalAll(io, data, 0);
    try file.sync(io);
}

/// Move a committed save into place. Every step may be repeated, and the table
/// goes last, so an interruption anywhere leaves it to the next recover().
fn finish(dest: Disk, stage: std.Io.Dir) !void {
    const io = dest.io;
    const target = try subfolder(dest, folder);
    defer target.close(io);
    var names: std.ArrayList([32]u8) = .empty;
    defer names.deinit(heap);
    var it = stage.iterate();
    while (try it.next(io)) |entry| {
        if (!std.mem.endsWith(u8, entry.name, ".cut") or entry.name.len > 32) continue;
        const slot = try names.addOne(heap);
        slot.* = @splat(0);
        @memcpy(slot[0..entry.name.len], entry.name);
    }
    for (names.items) |*slot| {
        const name = std.mem.sliceTo(slot, 0);
        try stage.rename(name, target, name, io);
    }
    try assets.syncDirectory(target);
    try stage.rename(table_name, dest.dir, table_name, io);
    try assets.syncDirectory(dest.dir);
    try dest.dir.deleteTree(io, staging);
}

/// The table goes first. What is left without it means nothing.
fn discard(dest: Disk) !void {
    dest.dir.deleteFile(dest.io, staging ++ "/" ++ table_name) catch |err| if (err != error.FileNotFound) return err;
    try dest.dir.deleteTree(dest.io, staging);
}

/// Without a table inside, .save is a save that never happened.
fn recover(dest: Disk) !void {
    const stage = dest.dir.openDir(dest.io, staging, .{ .iterate = true, .follow_symlinks = false }) catch |err| switch (err) {
        error.FileNotFound => return,
        else => return err,
    };
    defer stage.close(dest.io);
    if (stage.statFile(dest.io, table_name, .{ .follow_symlinks = false })) |_|
        return finish(dest, stage)
    else |err| if (err != error.FileNotFound) return err;
    try dest.dir.deleteTree(dest.io, staging);
}

/// Names the file that stopped an open. Errors alone do not say which.
pub const Report = struct {
    a: A,
    detail: *?[]const u8,

    fn note(r: Report, name: []const u8) void {
        r.detail.* = r.a.dupe(u8, name) catch null;
    }

    fn clear(r: Report) void {
        r.detail.* = null;
    }
};

/// Only the identity, for a look at a neighbor that is not open here.
pub fn identity(a: A, io: std.Io, dir: std.Io.Dir) !Id {
    const data = try dir.readFileAlloc(io, table_name, a, .unlimited);
    const v = std.json.parseFromSliceLeaky(V, a, data, .{}) catch return error.InvalidEnvironment;
    return validId(get(v, "id"));
}

const Loaded = struct { head: *Snapshot, id: Id, edited: bool, ledger: Ledger };

fn checkOrigins(table: V) !void {
    const owners = j.get(table, "memberOrigins") orelse return;
    if (owners != .object or owners.object.count() == 0) return error.InvalidEnvironment;
    for (owners.object.keys(), owners.object.values()) |name, selections| {
        if (j.get(get(table, "compositions"), name) == null or selections != .object or selections.object.count() == 0)
            return error.InvalidEnvironment;
        for (selections.object.keys(), selections.object.values()) |slot, sha| {
            const sep = std.mem.findScalar(u8, slot, '#') orelse return error.InvalidEnvironment;
            if (sep < 2 or slot[0] != '/' or !@import("../validator/schema.zig").validKey(slot[sep + 1 ..]) or
                sha != .string or sha.string.len != 64 or std.mem.findNone(u8, sha.string, "0123456789abcdef") != null)
                return error.InvalidEnvironment;
        }
    }
}

fn readTable(t: A, dest: Disk, report: Report) !V {
    try recover(dest);
    const io = dest.io;
    report.note(table_name);
    const info = try dest.dir.statFile(io, table_name, .{ .follow_symlinks = false });
    if (info.kind != .file) return error.InvalidEnvironment;
    const table = try parse(t, try dest.dir.readFileAlloc(io, table_name, t, .unlimited), error.InvalidEnvironment);
    const format = get(table, "format");
    if (format != .string or !std.mem.eql(u8, format.string, table_format) or
        table.object.count() != 7 + @as(usize, @intFromBool(table.object.contains("memberOrigins")))) return error.InvalidEnvironment;
    inline for (.{ "compositions", "assets", "folders", "plugins" }) |field|
        if (get(table, field) != .object) return error.InvalidEnvironment;
    _ = try validId(get(table, "id"));
    const rev = get(table, "revision");
    if (rev != .integer or rev.integer < 0 or rev.integer > max_id) return error.InvalidEnvironment;
    try checkOrigins(table);
    return table;
}

const Texts = struct { comps: V, highest: i64, edited: bool, ledger: Ledger };

/// Both the lightweight picker and the subsequent copy fingerprint the
/// actual CUT texts. An offline edit must not silently change what is copied.
fn readTexts(t: A, dest: Disk, table: V, report: Report, titles_only: bool, cancelled: ?*const std.atomic.Value(bool)) !Texts {
    const io = dest.io;
    var temp = std.heap.ArenaAllocator.init(heap);
    defer temp.deinit();

    var highest: i64 = 0;
    var comps = j.empty;
    var ledger: Ledger = .empty;
    errdefer ledger.deinit(heap);
    const listed = get(table, "compositions").object;
    const dir = if (listed.count() == 0) null else try dest.dir.openDir(io, folder, .{ .follow_symlinks = false });
    defer if (dir) |d| d.close(io);
    var edited = false;
    for (listed.keys(), listed.values()) |key, sha| {
        if (cancelled) |flag| if (flag.load(.acquire)) return error.Cancelled;
        _ = temp.reset(.retain_capacity);
        const r = if (titles_only) temp.allocator() else t;
        const n = std.fmt.parseInt(i64, key, 10) catch return error.InvalidEnvironment;
        if (sha != .string or sha.string.len != 64) return error.InvalidEnvironment;
        const name = try fileOf(r, key);
        report.note(try r.print("{s}/{s}", .{ folder, name }));
        const stat = try dir.?.statFile(io, name, .{ .follow_symlinks = false });
        if (stat.kind != .file) return error.InvalidComposition;
        if (n < 1 or n > max_id or !j.eq(key, try j.key(r, n))) return error.InvalidEnvironment;
        const data = try dir.?.readFileAlloc(io, name, r, .unlimited);
        const actual = assets.digest(data);
        if (!std.mem.eql(u8, sha.string, &actual)) edited = true;
        try ledger.put(heap, n, actual);
        highest = @max(highest, n);
        if (titles_only) {
            const row = std.json.parseFromSliceLeaky(struct { title: []const u8 }, r, data, .{
                .ignore_unknown_fields = true,
            }) catch |err| if (err == error.OutOfMemory) return err else return error.InvalidComposition;
            try comps.object.put(t, try t.dupe(u8, key), try j.obj(t, .{
                .id = j.int(n),
                .title = j.string(try t.dupe(u8, row.title)),
            }));
            continue;
        }
        const v = try parse(t, data, error.InvalidComposition);
        const plugin = get(v, "plugin");
        if (v != .object or v.object.count() != 3 or plugin != .string or get(v, "title") != .string or
            get(v, "values") != .object) return error.InvalidComposition;
        documents.checkDepth(v, 0) catch return error.InvalidComposition;
        try comps.object.put(t, key, try j.obj(t, .{
            .plugin = plugin,
            .id = j.int(n),
            .title = get(v, "title"),
            .values = get(v, "values"),
        }));
    }
    return .{ .comps = comps, .highest = highest, .edited = edited, .ledger = ledger };
}

pub fn sourceStamp(a: A, id: Id, edited: bool, hashes: []const [64]u8) !j.S {
    if (!edited) return a.dupe(u8, &id);
    return a.print("{s}:{s}", .{ id, assets.digest(std.mem.sliceAsBytes(hashes)) });
}

/// Read the folder back. A text that no longer matches the table was edited
/// by hand while Cutrans was away. It counts, once the plugins accept it.
pub fn load(a: A, dest: Disk, report: Report) !Loaded {
    var temp = std.heap.ArenaAllocator.init(a);
    defer temp.deinit();
    const t = temp.allocator();
    const table = try readTable(t, dest, report);
    const id = try validId(get(table, "id"));
    var texts = try readTexts(t, dest, table, report, false, null);
    errdefer texts.ledger.deinit(heap);
    var highest = texts.highest;
    report.note(table_name);
    const media = try assets.fromTable(t, get(table, "assets"));
    for (media.object.values()) |entry| highest = @max(highest, get(entry, "id").integer);
    const head = try Snapshot.capture(a, try j.obj(t, .{
        .format = j.string(snapshots.format_name),
        .revision = get(table, "revision"),
        .next = j.int(try reservedNext(dest, highest + 1)),
        .comps = texts.comps,
        .assets = media,
        .folders = get(table, "folders"),
        .packages = get(table, "plugins"),
    }), null, null, dest);
    errdefer head.release();
    if (j.get(table, "memberOrigins")) |index| try head.setOrigins(index);
    report.clear();
    return .{ .head = head, .id = id, .edited = texts.edited, .ledger = texts.ledger };
}

fn parse(a: A, data: []const u8, invalid: anyerror) !V {
    return std.json.parseFromSliceLeaky(V, a, data, .{}) catch |err| if (err == error.OutOfMemory) err else invalid;
}

fn save(dest: Disk, name: []const u8, bytes: []const u8, create: bool) !void {
    const io = dest.io;
    var tmp = try dest.dir.createFileAtomic(io, name, .{ .replace = !create });
    defer tmp.deinit(io);
    try tmp.file.writePositionalAll(io, bytes, 0);
    try tmp.file.sync(io);
    if (create) try tmp.link(io) else try tmp.replace(io);
    try assets.syncDirectory(dest.dir);
}

// Only the session owner changes next. No queued or in-flight snapshot
// may roll it back. A crash can leave a gap, never a reusable published ID.
pub fn reserve(dest: Disk, next: i64, create: bool) !void {
    var buf: [20]u8 = undefined;
    const bytes = std.fmt.bufPrint(&buf, "{d}\n", .{next}) catch unreachable;
    try save(dest, next_name, bytes, create);
}

pub fn reservedNext(dest: Disk, minimum: i64) !i64 {
    const stat = try dest.dir.statFile(dest.io, next_name, .{ .follow_symlinks = false });
    var buf: [20]u8 = undefined;
    if (stat.kind != .file or stat.size < 2 or stat.size > buf.len) return error.InvalidNextId;
    const file = try dest.dir.openFile(dest.io, next_name, .{ .follow_symlinks = false });
    defer file.close(dest.io);
    const n = try file.readPositionalAll(dest.io, &buf, 0);
    if (n != stat.size or buf[n - 1] != '\n' or buf[0] == '0') return error.InvalidNextId;
    const digits = buf[0 .. n - 1];
    for (digits) |b| if (!std.ascii.isDigit(b)) return error.InvalidNextId;
    const next = std.fmt.parseInt(i64, digits, 10) catch return error.InvalidNextId;
    if (next < minimum or next > max_id) return error.InvalidNextId;
    return next;
}

pub fn lock(io: std.Io, path: []const u8) !std.Io.Dir {
    // Lock the directory inode, which survives replacement of its files.
    // iterate requests a readable descriptor rather than O_PATH on Linux.
    const dir = try std.Io.Dir.cwd().openDir(io, path, .{ .iterate = true });
    errdefer dir.close(io);
    const file: std.Io.File = .{ .handle = dir.handle, .flags = .{ .nonblocking = false } };
    if (!try file.tryLock(io, .exclusive)) return error.EnvironmentBusy;
    return dir;
}

/// Snapshot identity, revision and titles only. Avoid mapping or
/// validating any media, let alone holding the source store open.
pub fn readTitles(io: std.Io, a: A, path: []const u8, report: Report, cancelled: ?*const std.atomic.Value(bool)) !V {
    const dir = try lock(io, path);
    defer dir.close(io);
    const dest = Disk{ .dir = dir, .io = io };
    var temp = std.heap.ArenaAllocator.init(heap);
    defer temp.deinit();
    const table = try readTable(temp.allocator(), dest, report);
    var texts = try readTexts(a, dest, table, report, true, cancelled);
    defer texts.ledger.deinit(heap);
    const stamp = try sourceStamp(a, try validId(get(table, "id")), texts.edited, texts.ledger.values());
    report.clear();
    return j.obj(a, .{ .sourceStamp = j.string(stamp), .revision = get(table, "revision"), .comps = texts.comps });
}
