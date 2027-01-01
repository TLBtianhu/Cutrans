//! Only descriptors cross the JSON boundary. A draft entry borrows a raw byte
//! slice from its request or snapshot. Published entries point into immutable
//! blobs owned by the snapshot, shared by digest across revisions and spaces.
const std = @import("std");
const j = @import("../values.zig");
const containsKind = @import("../editing/schema.zig").containsKind;
const V = j.V;
const S = j.S;
const A = j.A;
const eq = j.eq;
const Dir = std.Io.Dir;
const cwd = std.Io.Dir.cwd;
const IdMap = std.AutoHashMapUnmanaged(i64, i64);

pub fn digest(bytes: S) [64]u8 {
    var sha: [32]u8 = undefined;
    std.crypto.hash.sha2.Sha256.hash(bytes, &sha, .{});
    return std.fmt.bytesToHex(sha, .lower);
}

fn entries(snapshot: V) !V {
    const assets = try j.field(snapshot, "assets");
    if (assets != .object) return error.InvalidAssets;
    return assets;
}

fn lookup(a: A, snapshot: V, id: i64) !V {
    return j.get(try entries(snapshot), try j.key(a, id)) orelse error.MissingAsset;
}

fn validName(sha: S) bool {
    if (sha.len != 64) return false;
    for (sha) |c| if (!std.ascii.isDigit(c) and (c < 'a' or c > 'f')) return false;
    return true;
}

fn verifyEntries(a: A, snapshot: V, disk: bool) !void {
    const items = try entries(snapshot);
    const comps = try j.field(snapshot, "comps");
    const next = try j.id(try j.field(snapshot, "next"));
    for (items.object.keys(), items.object.values()) |name, entry| {
        const fields: usize = if (disk) 4 else if (j.get(entry, "mapping") == null) 5 else 6;
        if (entry != .object or entry.object.count() != fields) return error.InvalidAsset;
        const id = try j.field(entry, "id");
        if (id != .integer or id.integer <= 0 or id.integer >= next or
            j.get(comps, name) != null or !eq(name, try j.key(a, id.integer))) return error.InvalidAssetId;
        _ = try j.str(entry, "title");
        if (!validName(try j.str(entry, "sha"))) return error.InvalidAssetDigest;
        const size = try j.field(entry, "size");
        if (size != .integer or size.integer < 0 or size.integer > 9007199254740991) return error.AssetSizeMismatch;
        if (!disk and (try j.str(entry, "raw")).len != size.integer) return error.AssetSizeMismatch;
    }
}

pub fn copyAligned(a: A, bytes: S) ![]align(16) u8 {
    const copy = try a.alignedAlloc(u8, .@"16", bytes.len);
    @memcpy(copy, bytes);
    return copy;
}

// An mmap is an immutable input while referenced by a live snapshot. A
// process-local generation identifies this particular mapping, never the
// path, address or declared digest (all three can be reused after reopen).
// Only the ticket is copied into an internal snapshot; descriptors and
// persisted files never carry it. Eviction just causes another SHA check.
// This bounded table stores no pointers or media. Neither registry access
// nor resource reclamation must wait for a thread hashing a long file.
const Mapping = struct {
    var next: std.atomic.Value(i64) = .init(1);
    var checked: [8192]std.atomic.Value(i64) = @splat(.init(0));

    fn ticket() !i64 {
        const value = next.fetchAdd(1, .monotonic);
        if (value <= 0) return error.OutOfIds;
        return value;
    }

    fn verify(value: i64, bytes: S, sha: S) !void {
        if (value == 0) return;
        const slot = &checked[@as(usize, @intCast(value)) % checked.len];
        if (slot.load(.acquire) == value) return;
        if (!eq(sha, &digest(bytes))) return error.AssetDigestMismatch;
        slot.store(value, .release);
    }
};

fn verifyEntry(entry: V) !void {
    if (j.get(entry, "mapping")) |ticket|
        try Mapping.verify(try j.id(ticket), try j.str(entry, "raw"), try j.str(entry, "sha"));
}

pub fn verifyUsed(snapshot: V) !void {
    for ((try entries(snapshot)).object.values()) |entry| try verifyEntry(entry);
}

/// The verified snapshot already owns a digest. Looking it up never aligns
/// or copies the payload, even when this is a staged, unaligned draft.
pub fn contentDigest(a: A, snapshot: V, id: i64) !S {
    const entry = try lookup(a, snapshot, id);
    try verifyEntry(entry);
    return j.str(entry, "sha");
}

pub fn read(a: A, snapshot: V, id: i64) !S {
    const entry = try lookup(a, snapshot, id);
    try verifyEntry(entry);
    const data = try j.str(entry, "raw");
    // A preview may have been copied by the generic gesture arena.
    if (@intFromPtr(data.ptr) % 16 != 0) return copyAligned(a, data);
    return data;
}

/// Number first, so names never clash. The ending is for people and other
/// programs, taken from the title when it looks like one.
pub fn filename(a: A, id: i64, title: S) !S {
    var end: S = std.fs.path.extension(title);
    if (end.len < 2 or end.len > 9) end = ".bin";
    for (end[1..]) |ch| if (!std.ascii.isAlphanumeric(ch)) {
        end = ".bin";
        break;
    };
    // Both publication and retirement use a fixed-size allocator. Count
    // the decimal digits separately and allocate exactly the resulting name.
    var buf: [20]u8 = undefined;
    const number = std.fmt.bufPrint(&buf, "{d}", .{id}) catch unreachable;
    const result = try a.alloc(u8, number.len + end.len);
    @memcpy(result[0..number.len], number);
    _ = std.ascii.lowerString(result[number.len..], end);
    return result;
}

test "asset names fit the exact disk budget at all allowed extension lengths" {
    const max_id: i64 = 9_007_199_254_740_991;
    const letters = "ABCDE456";
    for (1..9) |len| {
        var buf: [16 + 9]u8 = undefined;
        var fixed = std.heap.FixedBufferAllocator.init(buf[0 .. 17 + len]);
        const actual = try filename(fixed.allocator(), max_id, ("clip." ++ letters)[0 .. 5 + len]);
        try testing.expectEqualStrings("9007199254740991.abcde456"[0 .. 17 + len], actual);
    }
    var buf: [8]u8 = undefined;
    var fixed = std.heap.FixedBufferAllocator.init(&buf);
    try testing.expectEqualStrings("1.ctdata", try filename(fixed.allocator(), 1, "演示.CTData"));
}

fn nameOf(a: A, entry: V) !S {
    return filename(a, (try j.field(entry, "id")).integer, try j.str(entry, "title"));
}

/// What environment.json says about each asset. The number is the key.
pub fn table(a: A, snapshot: V) !V {
    const items = try entries(snapshot);
    var out = j.empty;
    for (items.object.keys(), items.object.values()) |key, entry| {
        try out.object.put(a, key, try j.obj(a, .{
            .title = try j.field(entry, "title"),
            .size = try j.field(entry, "size"),
            .sha256 = try j.field(entry, "sha"),
            .file = j.string(try a.print("Assets/{s}", .{try nameOf(a, entry)})),
        }));
    }
    return out;
}

pub fn fromTable(a: A, listed: V) !V {
    var out = j.empty;
    for (listed.object.keys(), listed.object.values()) |key, row| {
        if (row != .object or row.object.count() != 4) return error.InvalidAsset;
        const entry = try j.obj(a, .{
            .id = j.int(std.fmt.parseInt(i64, key, 10) catch return error.InvalidAssetId),
            .title = j.string(try j.str(row, "title")),
            .size = try j.field(row, "size"),
            .sha = j.string(try j.str(row, "sha256")),
        });
        // One rule names the file, for the reader and the writer alike.
        if (!eq(try j.str(row, "file"), try a.print("Assets/{s}", .{try nameOf(a, entry)}))) return error.InvalidAssetFile;
        try out.object.put(a, key, entry);
    }
    return out;
}

const Blob = struct {
    a: A,
    refs: std.atomic.Value(usize) = .init(1),
    bytes: []align(16) const u8,
    // A file from the environment is mapped. Its pages come from disk when
    // someone reads them and leave again without being written anywhere.
    mapping: i64 = 0,

    fn retain(self: *Blob) *Blob {
        _ = self.refs.fetchAdd(1, .monotonic);
        return self;
    }

    fn release(self: *Blob) void {
        if (self.refs.fetchSub(1, .acq_rel) != 1) return;
        if (self.mapping != 0) std.posix.munmap(@alignCast(self.bytes)) else self.a.free(self.bytes);
        self.a.destroy(self);
    }

    fn load(a: A, io: std.Io, dir: Dir, name: S, sha: S, size: usize) !*Blob {
        const stat = try dir.statFile(io, name, .{ .follow_symlinks = false });
        if (stat.kind != .file) return error.InvalidAssetFile;
        if (stat.size != size) return error.AssetSizeMismatch;
        const file = try dir.openFile(io, name, .{ .follow_symlinks = false });
        defer file.close(io);
        if ((try file.stat(io)).size != size) return error.AssetSizeMismatch;
        // An empty range cannot be mapped.
        const data: []align(16) const u8 = if (size == 0) try a.alignedAlloc(u8, .@"16", 0) else try std.posix.mmap(null, size, .{ .READ = true }, .{ .TYPE = .PRIVATE }, file.handle, 0);
        errdefer if (size == 0) a.free(data) else std.posix.munmap(@alignCast(data));
        // Do not fault in an entire sound bank just to open the space.
        // An empty asset costs no pages and has no mapping to retain.
        if (size == 0 and !eq(sha, &digest(data))) return error.AssetDigestMismatch;
        const mapping = if (size > 0) try Mapping.ticket() else 0;
        const blob = try a.create(Blob);
        blob.* = .{ .a = a, .bytes = data, .mapping = mapping };
        return blob;
    }

    fn copy(a: A, data: S) !*Blob {
        const blob = try a.create(Blob);
        errdefer a.destroy(blob);
        blob.* = .{ .a = a, .bytes = try copyAligned(a, data) };
        return blob;
    }

    fn persist(self: *Blob, io: std.Io, dir: Dir, name: S) !void {
        // An earlier save may already have installed the immutable file, even
        // if its manifest write failed. Verify it before reusing its name.
        if (dir.statFile(io, name, .{ .follow_symlinks = false })) |stat| {
            if (stat.kind != .file) return error.InvalidAssetFile;
            if (stat.size != self.bytes.len) return error.AssetSizeMismatch;
            const file = try dir.openFile(io, name, .{ .follow_symlinks = false });
            defer file.close(io);
            var buf: [64 * 1024]u8 = undefined;
            var pos: usize = 0;
            while (pos < self.bytes.len) {
                const take = @min(buf.len, self.bytes.len - pos);
                if (try file.readPositionalAll(io, buf[0..take], pos) != take or
                    !eq(buf[0..take], self.bytes[pos..][0..take])) return error.AssetDigestMismatch;
                pos += take;
            }
            return;
        } else |err| if (err != error.FileNotFound) return err;
        var tmp = try dir.createFileAtomic(io, name, .{ .replace = false });
        defer tmp.deinit(io);
        try tmp.file.writePositionalAll(io, self.bytes, 0);
        try tmp.file.sync(io);
        try tmp.link(io);
    }
};

pub const Disk = struct { io: std.Io, dir: Dir };

/// One owning reference per distinct digest. The map and descriptor storage
/// live in the snapshot arena. Binary allocations have independent lifetimes.
pub const Blobs = struct {
    items: std.StringArrayHashMapUnmanaged(*Blob) = .empty,

    pub fn release(self: *Blobs) void {
        for (self.items.values()) |item| item.release();
    }

    pub fn capture(self: *Blobs, arena: A, heap: A, snapshot: V, disk: ?Disk, previous: ?*const Blobs, source: ?*const Blobs) !V {
        try verifyEntries(arena, snapshot, disk != null);
        const items = try entries(snapshot);
        var out = j.empty;
        if (items.object.count() == 0) return out;
        const dir = if (disk) |d| try d.dir.openDir(d.io, "Assets", .{ .follow_symlinks = false }) else null;
        defer if (dir) |fd| fd.close(disk.?.io);
        try self.items.ensureTotalCapacity(arena, items.object.count());
        for (items.object.keys(), items.object.values()) |key, entry| {
            var copy = try j.clone(arena, try descriptor(arena, entry));
            const sha = try j.str(copy, "sha");
            const size: usize = @intCast((try j.field(copy, "size")).integer);
            // Duplicate numbered files share one buffer, but a corrupt or
            // missing duplicate in a received folder must not be hidden.
            if (disk) |d| if (self.items.contains(sha)) {
                const other = try Blob.load(heap, d.io, dir.?, try nameOf(arena, copy), sha, size);
                defer other.release();
                try Mapping.verify(other.mapping, other.bytes, sha);
            };
            const blob = self.items.get(sha) orelse blk: {
                const old = if (previous) |p| p.items.get(sha) else null;
                const imported = if (source) |s| s.items.get(sha) else null;
                const owned = if (old orelse imported) |known|
                    known.retain()
                else if (disk) |d|
                    try Blob.load(heap, d.io, dir.?, try nameOf(arena, copy), sha, size)
                else blk_copy: {
                    try verifyEntry(entry);
                    break :blk_copy try Blob.copy(heap, try j.str(entry, "raw"));
                };
                self.items.putAssumeCapacity(sha, owned);
                break :blk owned;
            };
            if (blob.bytes.len != size) return error.AssetSizeMismatch;
            try copy.object.put(arena, "raw", j.string(blob.bytes));
            if (blob.mapping != 0) try copy.object.put(arena, "mapping", j.int(blob.mapping));
            try out.object.put(arena, try arena.dupe(u8, key), copy);
        }
        return out;
    }

    /// Numbers are never given out twice, so a number that is already on disk
    /// still has the same content.
    pub fn write(self: *const Blobs, dest: Disk, snapshot: V, previous: ?V) !void {
        const items = try entries(snapshot);
        var buf: [64]u8 = undefined;
        var dir: ?Dir = null;
        defer if (dir) |d| d.close(dest.io);
        for (items.object.keys(), items.object.values()) |key, entry| {
            if (previous) |p| if (j.get(try entries(p), key) != null) continue;
            if (dir == null) {
                dest.dir.createDir(dest.io, "Assets", .default_dir) catch |err| if (err != error.PathAlreadyExists) return err;
                dir = try dest.dir.openDir(dest.io, "Assets", .{ .iterate = true, .follow_symlinks = false });
            }
            var fixed = std.heap.FixedBufferAllocator.init(&buf);
            try verifyEntry(entry);
            try self.items.get(try j.str(entry, "sha")).?.persist(dest.io, dir.?, try nameOf(fixed.allocator(), entry));
        }
        if (dir) |d| {
            try syncDirectory(d);
            try syncDirectory(dest.dir);
        }
    }
};

/// Only retire files named by the previous durable table. A live reader or
/// undo target has its own reference. Unknown entries, including files left
/// by an interrupted import, are untouched.
pub fn retire(dest: Disk, previous: V, keep: V) !void {
    const items = try entries(previous);
    const kept = try entries(keep);
    var buf: [64]u8 = undefined;
    var dir: ?Dir = null;
    defer if (dir) |d| d.close(dest.io);
    for (items.object.keys(), items.object.values()) |key, entry| {
        if (j.get(kept, key) != null) continue;
        if (dir == null)
            dir = try dest.dir.openDir(dest.io, "Assets", .{ .iterate = true, .follow_symlinks = false });
        var fixed = std.heap.FixedBufferAllocator.init(&buf);
        try dir.?.deleteFile(dest.io, try nameOf(fixed.allocator(), entry));
    }
    if (dir) |d| try syncDirectory(d);
}

pub fn syncDirectory(dir: Dir) !void {
    while (true) switch (std.c.errno(std.c.fsync(dir.handle))) {
        .SUCCESS, .INVAL => return,
        .INTR => continue,
        else => return error.DirectorySyncFailed,
    };
}

/// Only update the caller's private draft after every allocation succeeds.
/// Copy the root too, since a staging context can start with a borrowed value.
pub fn store(a: A, draft: *V, title: S, bytes: S) !i64 {
    return storeStaged(a, draft, title, try copyAligned(a, bytes), null);
}

/// Borrow an immutable staged output for the lifetime of the draft. A job
/// calculates the digest once, outside the session thread, before publishing.
pub fn storeStaged(a: A, draft: *V, title: S, bytes: S, sha: ?[64]u8) !i64 {
    const id = try j.id(try j.field(draft.*, "next"));
    if (id >= 9007199254740991) return error.OutOfIds;
    if (!std.unicode.utf8ValidateSlice(title)) return error.InvalidAssetTitle;
    const name = try j.key(a, id);
    var assets = try j.copy(a, try entries(draft.*));
    if (j.get(assets, name) != null or j.get(try j.field(draft.*, "comps"), name) != null) return error.InvalidAssetId;
    const entry = try j.obj(a, .{
        .id = j.int(id),
        .title = j.string(try a.dupe(u8, title)),
        .size = j.int(@intCast(bytes.len)),
        .sha = j.string(try a.dupe(u8, &(sha orelse digest(bytes)))),
        .raw = j.string(bytes),
    });
    try assets.object.put(a, name, entry);
    var candidate = try j.copy(a, draft.*);
    try candidate.object.put(a, "assets", assets);
    try candidate.object.put(a, "next", j.int(id + 1));
    draft.* = candidate;
    return id;
}

fn descriptor(a: A, entry: V) !V {
    return j.obj(a, .{
        .id = try j.field(entry, "id"),
        .title = try j.field(entry, "title"),
        .size = try j.field(entry, "size"),
        .sha = try j.field(entry, "sha"),
    });
}

pub fn metadata(a: A, snapshot: V) !V {
    const assets = try entries(snapshot);
    var result = j.empty;
    for (assets.object.keys(), assets.object.values()) |name, entry|
        try result.object.put(a, name, try descriptor(a, entry));
    return result;
}

pub fn list(a: A, snapshot: V) !V {
    const assets = try entries(snapshot);
    var items = try std.json.Array.initCapacity(a, assets.object.count());
    for (assets.object.values()) |entry| items.appendAssumeCapacity(try descriptor(a, entry));
    return j.obj(a, .{ .revision = try j.field(snapshot, "revision"), .items = V{ .array = items } });
}

fn absolutePath(args: V) !S {
    const path = try j.str(args, "path");
    if (!std.fs.path.isAbsolute(path) or std.mem.findScalar(u8, path, 0) != null) return error.ExpectedAbsolutePath;
    return path;
}

/// An import allocates the file once on the snapshot heap. The temporary
/// ownership map uses the request arena; capture retains only the Blob.
pub fn importFile(io: std.Io, a: A, heap: A, incoming: *Blobs, draft: *V, args: V) !V {
    const path = try absolutePath(args);
    const title = if (j.get(args, "title")) |t| try j.text(t) else std.fs.path.basename(path);
    if ((try cwd().statFile(io, path, .{})).kind != .file) return error.ExpectedRegularFile;
    const blob = try heap.create(Blob);
    errdefer heap.destroy(blob);
    const bytes = try cwd().readFileAllocOptions(io, path, heap, .unlimited, .@"16", null);
    errdefer heap.free(bytes);
    blob.* = .{ .a = heap, .bytes = bytes };
    const id = try storeStaged(a, draft, title, bytes, null);
    const result = try descriptor(a, try lookup(a, draft.*, id));
    try incoming.items.putNoClobber(a, try j.str(result, "sha"), blob);
    return result;
}

pub fn exportFile(io: std.Io, a: A, snapshot: V, args: V) !V {
    const id = try j.id(try j.field(args, "id"));
    const path = try absolutePath(args);
    const entry = try lookup(a, snapshot, id);
    const bytes = try read(a, snapshot, id);
    const result = try j.obj(a, .{
        .id = j.int(id),
        .path = j.string(path),
        .bytes = j.int(@intCast(bytes.len)),
        .sha = j.string(try a.dupe(u8, try j.str(entry, "sha"))),
    });
    var file = try cwd().createFileAtomic(io, path, .{ .replace = false });
    defer file.deinit(io);
    try file.file.writeStreamingAll(io, bytes);
    try file.file.sync(io);
    try file.link(io);
    return result;
}

/// Session unlinks folder entries and validates remaining references before
/// committing. Undo retains the original snapshot and its bytes.
pub fn remove(a: A, draft: *V, args: V) !V {
    const id = try j.id(try j.field(args, "id"));
    var assets = try j.copy(a, try entries(draft.*));
    if (!assets.object.orderedRemove(try j.key(a, id))) return error.MissingAsset;
    const result = try j.obj(a, .{ .id = j.int(id) });
    var candidate = try j.copy(a, draft.*);
    try candidate.object.put(a, "assets", assets);
    draft.* = candidate;
    return result;
}

// Discovery and remapping must recognize exactly the same leaves. Remapping
// clones only changed containers and never rewrites an integer or a ref that
// happens to equal a provisional asset ID.
const Visitor = struct {
    a: A,
    ids: ?*const IdMap = null,
    include_refs: bool = false,
    found: std.ArrayList(i64) = .empty,

    fn visit(self: *Visitor, spec: V, value: V) anyerror!?V {
        const kind = try j.str(spec, "type");
        if (eq(kind, "asset") or (self.include_refs and eq(kind, "ref"))) {
            const n = try j.number(value);
            if (n == 0) return null;
            if (self.ids) |ids| {
                if (ids.get(n)) |new| {
                    if (n != new) return j.int(new);
                } else if (self.include_refs) return error.MissingRemappedId;
            } else try self.found.append(self.a, n);
        } else if (eq(kind, "object")) {
            const fields = try j.field(spec, "fields");
            if (fields != .object or value != .object) return error.ExpectedObject;
            var out: ?V = null;
            for (fields.object.keys(), fields.object.values()) |name, child| {
                const old = j.get(value, name) orelse continue;
                const updated = try self.visit(child, old) orelse continue;
                if (out == null) out = try j.copy(self.a, value);
                try out.?.object.put(self.a, name, updated);
            }
            return out;
        } else if (eq(kind, "array")) {
            const child = try j.field(spec, "items");
            // A row being an object is not itself evidence of an edge.
            // Copying environments follows both kinds, staging only assets.
            if (!containsKind(child, .asset) and !(self.include_refs and containsKind(child, .ref))) return null;
            const rows = try j.list(value);
            var out: ?V = null;
            for (rows, 0..) |old, i| {
                const updated = try self.visit(child, old) orelse continue;
                if (out == null) {
                    var copy = try std.json.Array.initCapacity(self.a, rows.len);
                    copy.appendSliceAssumeCapacity(rows);
                    out = .{ .array = copy };
                }
                out.?.array.items[i] = updated;
            }
            return out;
        }
        return null;
    }
};

pub fn references(a: A, schema: V, values: V) ![]const i64 {
    var visitor = Visitor{ .a = a };
    _ = try visitor.visit(schema, values);
    return visitor.found.items;
}

pub fn remap(a: A, spec: V, values: V, ids: *const IdMap) !V {
    if (ids.count() == 0) return values;
    var visitor = Visitor{ .a = a, .ids = ids };
    return try visitor.visit(spec, values) orelse values;
}

/// A cross-environment copy must translate every active composition and
/// asset reference. Unlike a staged job, no original ID may leak through.
pub fn remapBoth(a: A, spec: V, values: V, ids: *const IdMap) !V {
    var visitor = Visitor{ .a = a, .ids = ids, .include_refs = true };
    return try visitor.visit(spec, values) orelse values;
}

const testing = std.testing;
fn parse(a: A, source: S) !V {
    return std.json.parseFromSliceLeaky(V, a, source, .{});
}

const empty =
    \\{"revision":0,"next":1,"comps":{},"assets":{}}
;

test "asset drafts isolate environments and expose descriptors only" {
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const base = try parse(a, empty);
    var first = base;
    var other = base;
    const bytes = "one\x00\xff";
    try testing.expectEqual(1, try store(a, &first, "一", bytes));
    try testing.expectEqual(2, try store(a, &first, "empty", ""));
    try testing.expectEqual(1, try store(a, &other, "two", "unrelated"));
    try verifyEntries(a, first, false);
    try verifyEntries(a, other, false);
    try testing.expectError(error.MissingAsset, read(a, base, 1));
    try testing.expectEqual(1, (try j.field(base, "next")).integer);
    try testing.expectError(error.MissingAsset, contentDigest(a, base, 1));
    try testing.expectEqualStrings(&digest(bytes), try contentDigest(a, first, 1));
    try testing.expectEqualStrings(&digest("unrelated"), try contentDigest(a, other, 1));
    try testing.expectEqualStrings(&digest(""), try contentDigest(a, first, 2));
    const decoded = try read(a, first, 1);
    try testing.expect(@intFromPtr(decoded.ptr) % 16 == 0);
    try testing.expectEqualStrings(bytes, decoded);
    try testing.expectEqualStrings("", try read(a, first, 2));
    try testing.expectEqualStrings("unrelated", try read(a, other, 1));
    const descriptors = try metadata(a, first);
    try testing.expect(j.get(try j.field(descriptors, "1"), "data") == null);
    const listed = try list(a, first);
    const records = try j.list(try j.field(listed, "items"));
    try testing.expectEqual(2, records.len);
    try testing.expectEqualStrings("一", try j.str(records[0], "title"));
    try testing.expectEqual(5, (try j.field(records[0], "size")).integer);
    try testing.expect(j.get(records[0], "data") == null);
    var removed = first;
    const args = try j.obj(a, .{ .id = j.int(1) });
    _ = try remove(a, &removed, args);
    try testing.expectError(error.MissingAsset, remove(a, &removed, args));
    try testing.expectError(error.MissingAsset, read(a, removed, 1));
    try testing.expectEqualStrings(bytes, try read(a, first, 1));
    try testing.expectEqual(3, try store(a, &removed, "three", "fresh"));
}

test "environment verification rejects corrupt data, sizes and IDs" {
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var snapshot = try parse(a, empty);
    _ = try store(a, &snapshot, "payload", "abc");
    const entry = try lookup(a, snapshot, 1);
    const data = entry.object.getPtr("raw").?;
    data.* = j.string("ab");
    try testing.expectError(error.AssetSizeMismatch, verifyEntries(a, snapshot, false));
    data.* = j.string("abc");
    try verifyEntries(a, snapshot, false);
    entry.object.getPtr("id").?.* = j.int(2);
    try testing.expectError(error.InvalidAssetId, verifyEntries(a, snapshot, false));
    entry.object.getPtr("id").?.* = j.int(1);
    var comps = j.empty;
    try comps.object.put(a, "1", j.empty);
    try snapshot.object.put(a, "comps", comps);
    try testing.expectError(error.InvalidAssetId, verifyEntries(a, snapshot, false));
}

test "staging remaps only typed assets while cross-environment copy remaps all links" {
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const spec = try parse(a,
        \\{"type":"object","fields":{
        \\ "peers":{"type":"array","items":{"type":"ref","format":"lab.shape"}},
        \\ "rows":{"type":"array","identity":true,"items":{"type":"object","fields":{
        \\ "n":{"type":"integer"},"media":{"type":"array","items":{"type":"asset"}}}}}}}
    );
    const source =
        \\{"peers":[0,4],"rows":[{"$id":"4","n":4,"media":[0,4,5]}]}
    ;
    const values = try parse(a, source);
    try testing.expectEqualSlices(i64, &.{ 4, 5 }, try references(a, spec, values));
    var ids: IdMap = .empty;
    try ids.put(a, 4, 9);
    const staged = try remap(a, spec, values, &ids);
    const merge = @import("../editing/merge.zig");
    try testing.expect(merge.equal(staged, try parse(a,
        \\{"peers":[0,4],"rows":[{"$id":"4","n":4,"media":[0,9,5]}]}
    )));
    try testing.expectError(error.MissingRemappedId, remapBoth(a, spec, values, &ids));
    try ids.put(a, 5, 10);
    const copied = try remapBoth(a, spec, values, &ids);
    try testing.expect(merge.equal(copied, try parse(a,
        \\{"peers":[0,9],"rows":[{"$id":"4","n":4,"media":[0,9,10]}]}
    )));
    try testing.expect(merge.equal(values, try parse(a, source)));
}

test "nested reference-only lists are skipped for staged assets but never for copy" {
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const spec = try parse(a,
        \\{"type":"object","fields":{
        \\ "timing":{"type":"array","items":{"type":"object","fields":{"start":{"type":"integer"}}}},
        \\ "sources":{"type":"array","items":{"type":"object","fields":{
        \\ "nested":{"type":"array","items":{"type":"ref","format":"test.signal"}}}}},
        \\ "clip":{"type":"asset"}}}
    );
    const source = try parse(a,
        \\{"timing":[{"start":6}],"sources":[{"nested":[4,0,6]}],"clip":4}
    );
    const same = @import("../validator/schema.zig").sameStorage;
    try testing.expectEqualSlices(i64, &.{4}, try references(a, spec, source));
    var ids: IdMap = .empty;
    try ids.put(a, 4, 5);
    const staged = try remap(a, spec, source, &ids);
    try testing.expect(same(try j.field(source, "sources"), try j.field(staged, "sources")));
    try testing.expectError(error.MissingRemappedId, remapBoth(a, spec, source, &ids));
    try ids.put(a, 6, 8);
    const copy = try remapBoth(a, spec, source, &ids);
    try testing.expect(same(try j.field(source, "timing"), try j.field(copy, "timing")));
    try testing.expect(@import("../editing/merge.zig").equal(copy, try parse(a,
        \\{"timing":[{"start":6}],"sources":[{"nested":[5,0,8]}],"clip":5}
    )));
}

test "file boundary imports once and exports original bytes without overwriting" {
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const io = testing.io;
    const scratch = testing.environ.getPosix("CUTRANS_SCRATCH_DIR") orelse return error.SkipZigTest;
    var nonce: u64 = undefined;
    io.random(std.mem.asBytes(&nonce));
    const dir = try a.print("{s}/assets-{x}", .{ scratch, nonce });
    try cwd().createDir(io, dir, .default_dir);
    defer cwd().deleteTree(io, dir) catch unreachable;
    const path = try a.print("{s}/摄影.bin", .{dir});
    const bytes = "fixture\x00\x00\x87\xaa\x1b\xff\xfa\x01\x01\xff";
    try cwd().writeFile(io, .{ .sub_path = path, .data = bytes });
    var draft = try parse(a, empty);
    var incoming = Blobs{};
    defer incoming.release();
    try testing.expectError(error.ExpectedAbsolutePath, importFile(io, a, testing.allocator, &incoming, &draft, try j.obj(a, .{ .path = j.string("relative") })));
    try testing.expectError(error.ExpectedRegularFile, importFile(io, a, testing.allocator, &incoming, &draft, try j.obj(a, .{ .path = j.string(dir) })));
    const args = try j.obj(a, .{ .path = j.string(path), .id = j.int(1) });
    const imported = try importFile(io, a, testing.allocator, &incoming, &draft, args);
    try testing.expectEqualStrings("摄影.bin", try j.str(imported, "title"));
    try testing.expect(j.get(imported, "data") == null);
    try cwd().deleteFile(io, path);
    const serialized = try std.json.Stringify.valueAlloc(a, try metadata(a, draft), .{});
    try testing.expect(std.mem.find(u8, serialized, dir) == null);
    try testing.expect(std.mem.find(u8, serialized, "raw") == null);
    const reopened = draft;
    const exported = try exportFile(io, a, reopened, args);
    try testing.expectEqualStrings(try j.str(imported, "sha"), try j.str(exported, "sha"));
    try testing.expectEqualStrings(bytes, try cwd().readFileAlloc(io, path, a, .unlimited));
    try cwd().writeFile(io, .{ .sub_path = path, .data = "keep me" });
    try testing.expectError(error.PathAlreadyExists, exportFile(io, a, reopened, args));
    try testing.expectEqualStrings("keep me", try cwd().readFileAlloc(io, path, a, .unlimited));
}
