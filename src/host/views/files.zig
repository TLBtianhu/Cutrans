//! Saved views live outside the work. The queue has a stable address even
//! when the session moves. A queued document owns every byte it publishes.
const std = @import("std");
const j = @import("../values.zig");
const assets = @import("../environment/assets.zig");
const queue = @import("queue.zig");
const A = j.A;
const S = j.S;
const V = j.V;
const Hash = [64]u8;
pub const Page = queue.Page;
pub const Snapshot = queue.Snapshot;
pub const Expected = union(enum) { absent, digest: Hash, ticket: u64 };
const Dir = std.Io.Dir;
const heap = if (@import("builtin").is_test) std.testing.allocator else std.heap.c_allocator;
const extension = ".view";

/// Validate public names before dispatch. Only the session itself can use
/// the empty key for its private Settings/resume.json record.
pub fn validateName(name: S) !void {
    if (name.len == 0 or name.len > Dir.max_name_bytes - extension.len or
        j.eq(name, ".") or j.eq(name, "..") or std.mem.findAny(u8, name, "/\\\x00") != null or
        !std.unicode.utf8ValidateSlice(name)) return error.InvalidViewName;
}

fn filename(buf: *[Dir.max_name_bytes]u8, name: S) S {
    if (name.len == 0) return "resume.json";
    return std.fmt.bufPrint(buf, "{s}" ++ extension, .{name}) catch unreachable;
}

fn directory(io: std.Io, home: S, settings: bool, create: bool) !Dir {
    const root = std.mem.trimEnd(u8, home, "/");
    const base = try Dir.cwd().openDir(io, if (root.len != 0) root else home, .{ .iterate = true, .follow_symlinks = false });
    defer base.close(io);
    const folder: S = if (settings) "Settings" else "Views";
    const options = Dir.OpenOptions{ .iterate = true, .follow_symlinks = false };
    return base.openDir(io, folder, options) catch |err| {
        if (!create or err != error.FileNotFound) return err;
        base.createDir(io, folder, .default_dir) catch |e| if (e != error.PathAlreadyExists) return e;
        try assets.syncDirectory(base);
        return base.openDir(io, folder, options);
    };
}

fn regular(stat: std.Io.File.Stat) bool {
    return stat.kind == .file and stat.nlink == 1;
}

fn load(io: std.Io, dir: Dir, path: S, a: A, expected: ?[64]u8) !S {
    const before = try dir.statFile(io, path, .{ .follow_symlinks = false });
    if (!regular(before)) return error.InvalidViewFile;
    const file = try dir.openFile(io, path, .{ .follow_symlinks = false });
    defer file.close(io);
    const opened = try file.stat(io);
    if (!regular(opened) or opened.inode != before.inode) return error.ViewFileChanged;
    const bytes = try a.alloc(u8, std.math.cast(usize, before.size) orelse return error.FileTooBig);
    errdefer a.free(bytes);
    if (try file.readPositionalAll(io, bytes, 0) != bytes.len) return error.ViewFileChanged;
    if (expected) |sha| if (!j.eq(&sha, &assets.digest(bytes))) return error.ViewFileChanged;
    // Detect replacement or an in-place edit during the read and digest.
    const after = try dir.statFile(io, path, .{ .follow_symlinks = false });
    if (!regular(after) or before.inode != after.inode or before.size != after.size or
        before.ctime.nanoseconds != after.ctime.nanoseconds or
        before.mtime.nanoseconds != after.mtime.nanoseconds) return error.ViewFileChanged;
    return bytes;
}

const Document = union(enum) {
    text: struct { bytes: S, digest: Hash },
    view: queue.Queued,

    fn deinit(self: *Document) void {
        switch (self.*) {
            .text => |text| heap.free(text.bytes),
            .view => |*view| view.deinit(),
        }
    }

    fn publish(self: *const Document, io: std.Io, home: S, name: S, expected: ?Hash) !Hash {
        const bytes = switch (self.*) {
            .text => |text| text.bytes,
            .view => |*view| try view.render(),
        };
        defer if (self.* == .view) heap.free(bytes);
        const hash = if (self.* == .text) self.text.digest else assets.digest(bytes);
        const dir = try directory(io, home, name.len == 0, true);
        defer dir.close(io);
        var buf: [Dir.max_name_bytes]u8 = undefined;
        const path = filename(&buf, name);
        var tmp = try dir.createFileAtomic(io, path, .{ .replace = expected != null });
        defer tmp.deinit(io);
        try tmp.file.writePositionalAll(io, bytes, 0);
        try tmp.file.sync(io);

        // Lock the directory, which survives replacing the file. Independent
        // runtimes serialize the comparison and publication, not the write.
        const lock: std.Io.File = .{ .handle = dir.handle, .flags = .{ .nonblocking = false } };
        try lock.lock(io, .exclusive);
        if (expected != null) {
            const previous = load(io, dir, path, heap, expected) catch |err| switch (err) {
                error.FileNotFound, error.InvalidViewFile, error.SymLinkLoop => return error.ViewFileChanged,
                else => return err,
            };
            defer heap.free(previous);
            try tmp.replace(io);
        } else {
            tmp.link(io) catch |err| {
                if (err == error.PathAlreadyExists) return error.ViewFileChanged;
                return err;
            };
        }
        try assets.syncDirectory(dir);
        return hash;
    }
};

const Writer = struct {
    io: std.Io,
    home: S,
    thread: std.Thread = undefined,
    mutex: std.Io.Mutex = .init,
    ready: std.Io.Condition = .init,
    changed: std.Io.Condition = .init,
    serial: u64 = 0,
    states: std.StringArrayHashMapUnmanaged(State) = .empty,
    pending: std.StringArrayHashMapUnmanaged(Job) = .empty,
    writing: ?struct { name: S, first: u64 } = null,
    waiters: std.DoublyLinkedList = .{},
    stop: bool = false,

    // Reserve one result slot per name before handing off the payload.
    // Nothing on the completion path, even error reporting, needs allocation.
    const State = struct {
        base: ?Hash = null, // last successful publication or the opening bytes
        latest: Expected = .absent, // last accepted job, including queued ones
        failure: ?anyerror = null,
    };

    // Replacing a pending snapshot preserves the first serial it covers.
    const Job = struct { first: u64, document: Document };
    const Waiter = struct {
        node: std.DoublyLinkedList.Node = .{},
        name: ?S,
        through: u64,
        failure: ?anyerror = null,
    };

    fn create(io: std.Io, home: S) !*Writer {
        const w = try heap.create(Writer);
        errdefer heap.destroy(w);
        w.* = .{ .io = io, .home = try heap.dupe(u8, home) };
        errdefer heap.free(w.home);
        w.thread = try std.Thread.spawn(.{ .stack_size = 4 * 1024 * 1024 }, run, .{w});
        return w;
    }

    fn put(w: *Writer, name: S, doc: Document, expected: *Expected) !void {
        var obsolete: ?Document = null;
        defer if (obsolete) |*old| old.deinit();
        w.mutex.lockUncancelable(w.io);
        defer w.mutex.unlock(w.io);
        const serial = std.math.add(u64, w.serial, 1) catch return error.OutOfIds;
        const continuing = expected.* == .ticket or w.busy(name, w.serial);
        if (continuing) {
            const prior = w.states.get(name) orelse return error.ViewFileChanged;
            if (!std.meta.eql(prior.latest, expected.*)) return error.ViewFileChanged;
        }

        const pending = w.pending.getPtr(name);
        if (pending == null) try w.pending.ensureUnusedCapacity(heap, 1);
        const index = w.states.getIndex(name) orelse blk: {
            const key = try heap.dupe(u8, name);
            errdefer heap.free(key);
            try w.states.putNoClobber(heap, key, .{});
            break :blk w.states.count() - 1;
        };
        const state = &w.states.values()[index];
        if (!continuing) state.base = if (expected.* == .digest) expected.digest else null;
        w.serial = serial;
        state.latest = switch (doc) {
            .text => |text| .{ .digest = text.digest },
            .view => .{ .ticket = serial },
        };
        expected.* = state.latest;
        if (pending) |old| {
            obsolete = old.document;
            old.document = doc;
        } else {
            w.pending.putAssumeCapacityNoClobber(w.states.keys()[index], .{ .first = serial, .document = doc });
            w.ready.signal(w.io);
        }
    }

    fn forget(w: *Writer, name: S) void {
        if (w.states.fetchSwapRemove(name)) |item| heap.free(item.key);
    }

    fn run(w: *Writer) void {
        w.mutex.lockUncancelable(w.io);
        defer w.mutex.unlock(w.io);
        while (true) {
            if (w.pending.count() == 0) {
                if (w.stop) return;
                w.ready.waitUncancelable(w.io, &w.mutex);
                continue;
            }
            var item = w.pending.fetchOrderedRemove(w.pending.keys()[0]).?;
            w.writing = .{ .name = item.key, .first = item.value.first };
            const base = w.states.get(item.key).?.base;
            w.mutex.unlock(w.io);
            const result = item.value.document.publish(w.io, w.home, item.key, base);
            item.value.document.deinit();
            w.mutex.lockUncancelable(w.io);
            w.writing = null;
            const state = w.states.getPtr(item.key).?;
            if (result) |digest| {
                state.base = digest;
                state.failure = null;
                // Bound views keep the ticket -> digest association until
                // dismiss. One-shot byte writes don't need that association.
                if (state.latest == .digest and !w.pending.contains(item.key)) w.forget(item.key);
            } else |err| {
                state.failure = err;
                // A later write or dismiss may finish before the waiter
                // wakes. Keep this failure for the exact flush it belongs to.
                var cursor = w.waiters.first;
                while (cursor) |node| : (cursor = node.next) {
                    const waiter: *Waiter = @fieldParentPtr("node", node);
                    if (waiter.failure != null or item.value.first > waiter.through) continue;
                    if (waiter.name) |name| if (!j.eq(name, item.key)) continue;
                    if (!w.busy(item.key, waiter.through)) waiter.failure = err;
                }
            }
            w.changed.broadcast(w.io);
        }
    }

    fn busy(w: *Writer, name: ?S, through: u64) bool {
        if (w.writing) |active| {
            if (active.first <= through and (name == null or j.eq(name.?, active.name))) return true;
        }
        if (w.pending.count() == 0) return false;
        const job = if (name) |key| w.pending.getPtr(key) orelse return false else &w.pending.values()[0];
        return job.first <= through;
    }

    const Mode = enum { read, report, dismiss };

    fn waitLocked(w: *Writer, name: ?S, mode: Mode) !void {
        if (mode == .dismiss) {
            while (w.busy(name, w.serial)) w.changed.waitUncancelable(w.io, &w.mutex);
            return w.forget(name.?);
        }
        // Later edits do not extend a read or flush indefinitely. A queued
        // replacement covers the earlier edit and keeps its place in FIFO.
        var waiter = Waiter{ .name = name, .through = w.serial };
        if (mode == .report) {
            if (name) |key| {
                if (!w.busy(key, w.serial)) {
                    if (w.states.get(key)) |state| if (state.failure) |err| return err;
                }
            } else for (w.states.keys(), w.states.values()) |key, state| {
                if (state.failure) |err| {
                    if (!w.busy(key, w.serial)) {
                        waiter.failure = err;
                        break;
                    }
                }
            }
            w.waiters.prepend(&waiter.node);
        }
        defer if (mode == .report) w.waiters.remove(&waiter.node);
        while (w.busy(name, waiter.through)) w.changed.waitUncancelable(w.io, &w.mutex);
        if (waiter.failure) |err| return err;
    }

    fn wait(w: *Writer, name: ?S, mode: Mode) !void {
        w.mutex.lockUncancelable(w.io);
        defer w.mutex.unlock(w.io);
        try w.waitLocked(name, mode);
    }

    fn destroy(w: *Writer) void {
        w.mutex.lockUncancelable(w.io);
        w.stop = true;
        w.ready.signal(w.io);
        w.mutex.unlock(w.io);
        w.thread.join();
        for (w.states.keys(), w.states.values()) |key, state| {
            if (state.failure) |err| std.log.warn("view save failed for {s} ({s})", .{ if (key.len == 0) "Settings/resume.json" else key, @errorName(err) });
            heap.free(key);
        }
        w.states.deinit(heap);
        w.pending.deinit(heap);
        heap.free(w.home);
        heap.destroy(w);
    }
};

/// Reads and writes may run outside the session gate. Deinit and moving a
/// session still require no active callers. The worker has a stable address.
pub const Files = struct {
    writer: std.atomic.Value(?*Writer) = .init(null),

    fn acquire(self: *Files, io: std.Io, home: S) !*Writer {
        const w = self.writer.load(.acquire) orelse blk: {
            const created = try Writer.create(io, home);
            if (self.writer.cmpxchgStrong(null, created, .acq_rel, .acquire)) |other| {
                created.destroy();
                break :blk other.?;
            }
            break :blk created;
        };
        std.debug.assert(j.eq(w.home, home));
        return w;
    }

    pub fn read(self: *Files, io: std.Io, home: S, a: A, name: S) !S {
        if (name.len != 0) try validateName(name);
        if (self.writer.load(.acquire)) |w| try w.wait(name, .read);
        const dir = try directory(io, home, name.len == 0, false);
        defer dir.close(io);
        var buf: [Dir.max_name_bytes]u8 = undefined;
        return load(io, dir, filename(&buf, name), a, null);
    }

    fn less(_: void, left: V, right: V) bool {
        return std.mem.lessThan(u8, left.string, right.string);
    }

    pub fn list(self: *Files, io: std.Io, home: S, a: A) !V {
        if (self.writer.load(.acquire)) |w| try w.wait(null, .read);
        var names = std.json.Array.init(a);
        errdefer {
            for (names.items) |item| a.free(item.string);
            names.deinit();
        }
        const dir = directory(io, home, false, false) catch |err| {
            if (err == error.FileNotFound) return .{ .array = names };
            return err;
        };
        defer dir.close(io);
        var it = dir.iterate();
        while (try it.next(io)) |entry| {
            if (!std.mem.endsWith(u8, entry.name, extension)) continue;
            const name = entry.name[0 .. entry.name.len - extension.len];
            validateName(name) catch continue;
            const stat = dir.statFile(io, entry.name, .{ .follow_symlinks = false }) catch |err| {
                if (err == error.FileNotFound) continue;
                return err;
            };
            if (!regular(stat)) continue;
            const owned = try a.dupe(u8, name);
            errdefer a.free(owned);
            try names.append(j.string(owned));
        }
        std.mem.sort(V, names.items, {}, less);
        return .{ .array = names };
    }

    pub fn enqueue(self: *Files, io: std.Io, home: S, name: S, bytes: S, expected: ?S) !void {
        if (name.len != 0) try validateName(name);
        if (expected) |sha| if (sha.len != 64) return error.ViewFileChanged;
        var base: Expected = if (expected) |sha| .{ .digest = sha[0..64].* } else .absent;
        const w = try self.acquire(io, home);
        var doc = Document{ .text = .{ .bytes = try heap.dupe(u8, bytes), .digest = assets.digest(bytes) } };
        errdefer doc.deinit();
        try w.put(name, doc, &base);
    }

    pub fn enqueueView(self: *Files, io: std.Io, home: S, name: S, snapshot: Snapshot, expected: *Expected) !void {
        try validateName(name);
        const w = try self.acquire(io, home);
        var doc = Document{ .view = try queue.Queued.capture(heap, snapshot) };
        errdefer doc.deinit();
        try w.put(name, doc, expected);
    }

    pub fn flushDigest(self: *Files, name: S, expected: Expected) !Hash {
        if (self.writer.load(.acquire)) |w| {
            w.mutex.lockUncancelable(w.io);
            defer w.mutex.unlock(w.io);
            try w.waitLocked(name, .report);
            if (expected == .ticket) {
                const state = w.states.get(name) orelse return error.ViewFileChanged;
                if (!std.meta.eql(state.latest, expected)) return error.ViewFileChanged;
                return state.base orelse error.ViewFileChanged;
            }
        }
        return if (expected == .digest) expected.digest else error.ViewFileChanged;
    }

    pub fn flush(self: *Files) !void {
        if (self.writer.load(.acquire)) |w| try w.wait(null, .report);
    }

    pub fn flushName(self: *Files, name: S) !void {
        if (self.writer.load(.acquire)) |w| try w.wait(name, .report);
    }

    /// Unbinding releases only this file's ticket and error. Never cancel a pending
    /// publication when the last view goes away.
    pub fn dismiss(self: *Files, name: S) void {
        if (self.writer.load(.acquire)) |w| w.wait(name, .dismiss) catch unreachable;
    }

    pub fn deinit(self: *Files) void {
        if (self.writer.load(.acquire)) |w| w.destroy();
        self.* = .{};
    }
};

test "view files coalesce full documents, own their inputs and drain after a session move" {
    const t = std.testing;
    var tmp = t.tmpDir(.{});
    defer tmp.cleanup();
    const home = ".zig-cache/tmp/" ++ tmp.sub_path;
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var files = Files{};
    defer files.deinit();
    try t.expectEqual(0, (try files.list(t.io, home, a)).array.items.len);
    try t.expectError(error.FileNotFound, files.read(t.io, home, a, "主视图"));
    try t.expect(files.writer.load(.acquire) == null);
    {
        // Keep the first publication in flight or queued. Every subsequent
        // update to the other key must fit in one pending slot.
        const dir = try directory(t.io, home, false, true);
        defer dir.close(t.io);
        const lock: std.Io.File = .{ .handle = dir.handle, .flags = .{ .nonblocking = false } };
        try lock.lock(t.io, .exclusive);
        try files.enqueue(t.io, home, "A", "{}\n", null);
        var name = "主视图".*;
        var text = "{\"n\":0}\n".*;
        try files.enqueue(t.io, home, &name, &text, null);
        for ('1'..'9' + 1) |n| {
            const sha = assets.digest(&text);
            text[5] = @intCast(n);
            try files.enqueue(t.io, home, &name, &text, &sha);
        }
        try t.expectError(error.ViewFileChanged, files.enqueue(t.io, home, &name, "{}\n", null));
        @memset(&name, 'x');
        @memset(&text, 'x');
    }
    var moved = files;
    files = .{};
    defer moved.deinit();
    try moved.enqueue(t.io, home, "", "{\"local\":[]}\n", null);
    const names = (try moved.list(t.io, home, a)).array.items;
    try t.expectEqual(2, names.len);
    try t.expectEqualStrings("A", names[0].string);
    try t.expectEqualStrings("主视图", names[1].string);
    const bytes = try moved.read(t.io, home, a, "主视图");
    try t.expectEqualStrings("{\"n\":9}\n", bytes);
    try t.expectEqualStrings("{\"local\":[]}\n", try moved.read(t.io, home, a, ""));
    try moved.flush();
    try moved.enqueue(t.io, home, "主视图", "{}\n", &assets.digest(bytes));
    moved.deinit();
    try t.expectEqualStrings("{}\n", try tmp.dir.readFileAlloc(t.io, "Views/主视图.view", a, .unlimited));
}

test "view files preserve external bytes and report failures until saved or dismissed" {
    const t = std.testing;
    var tmp = t.tmpDir(.{});
    defer tmp.cleanup();
    const home = ".zig-cache/tmp/" ++ tmp.sub_path;
    var files = Files{};
    defer files.deinit();
    const original = "{}\n";
    const external = "{ }\n";
    const path = "Views/工作.view";
    try files.enqueue(t.io, home, "工作", original, null);
    try files.flush();
    {
        const dir = try directory(t.io, home, false, false);
        defer dir.close(t.io);
        const lock: std.Io.File = .{ .handle = dir.handle, .flags = .{ .nonblocking = false } };
        try lock.lock(t.io, .exclusive);
        try files.enqueue(t.io, home, "工作", "{\"a\":1}\n", &assets.digest(original));
        // The editor saved after enqueue but before publication.
        try tmp.dir.writeFile(t.io, .{ .sub_path = path, .data = external });
    }
    try files.enqueue(t.io, home, "", original, null);
    const text = try files.read(t.io, home, t.allocator, "工作");
    defer t.allocator.free(text);
    try t.expectEqualStrings(external, text);
    try t.expectError(error.ViewFileChanged, files.flush());
    try t.expectError(error.ViewFileChanged, files.flush());
    try files.flushName("");
    try t.expectError(error.ViewFileChanged, files.flushName("工作"));
    try files.enqueue(t.io, home, "另一份", original, null);
    try files.flushName("另一份");
    try t.expectError(error.ViewFileChanged, files.flush());
    try files.enqueue(t.io, home, "工作", original, null);
    try t.expectError(error.ViewFileChanged, files.flush());
    try files.enqueue(t.io, home, "工作", original, &assets.digest(external));
    try files.flush();
    try tmp.dir.deleteFile(t.io, path);
    try files.enqueue(t.io, home, "工作", external, &assets.digest(original));
    try t.expectError(error.ViewFileChanged, files.flush());
    try t.expectError(error.FileNotFound, files.read(t.io, home, t.allocator, "工作"));
    files.dismiss("工作");
    try files.flush();
}

test "view files retain independent failures even when all queued names fail" {
    const t = std.testing;
    var tmp = t.tmpDir(.{});
    defer tmp.cleanup();
    const home = ".zig-cache/tmp/" ++ tmp.sub_path;
    var files = Files{};
    defer files.deinit();
    var buf: [12]u8 = undefined;
    for (0..32) |n| {
        const key = try std.fmt.bufPrint(&buf, "{d}", .{n});
        try files.enqueue(t.io, home, key, "{}", &assets.digest("deleted"));
    }
    try t.expectError(error.ViewFileChanged, files.flush());
    for (0..32) |n| {
        const key = try std.fmt.bufPrint(&buf, "{d}", .{n});
        try t.expectError(error.ViewFileChanged, files.flushName(key));
        files.dismiss(key);
        try files.flushName(key);
    }
    try files.flush();
}

test "view files allow only one publisher from the same base in separate runtimes" {
    const t = std.testing;
    var tmp = t.tmpDir(.{});
    defer tmp.cleanup();
    const home = ".zig-cache/tmp/" ++ tmp.sub_path;
    var left = Files{};
    defer left.deinit();
    var right = Files{};
    defer right.deinit();
    var base: ?[64]u8 = null;
    for (0..4) |i| {
        const a: S = if (i % 2 == 0) "{\"a\":1}\n" else "{\"a\":2}\n";
        const b: S = if (i % 2 == 0) "{\"b\":1}\n" else "{\"b\":2}\n";
        const expected: ?S = if (base) |*v| v else null;
        try left.enqueue(t.io, home, "文件", a, expected);
        try right.enqueue(t.io, home, "文件", b, expected);
        const winner = if (left.flush()) |_| blk: {
            try t.expectError(error.ViewFileChanged, right.flush());
            break :blk a;
        } else |err| blk: {
            try t.expectEqual(error.ViewFileChanged, err);
            try right.flush();
            break :blk b;
        };
        const text = try right.read(t.io, home, t.allocator, "文件");
        defer t.allocator.free(text);
        try t.expectEqualStrings(winner, text);
        base = assets.digest(text);
    }
    left.dismiss("文件");
    right.dismiss("文件");
}

test "view files keep names below Views and reject links to other data" {
    const t = std.testing;
    var tmp = t.tmpDir(.{});
    defer tmp.cleanup();
    const home = ".zig-cache/tmp/" ++ tmp.sub_path;
    var files = Files{};
    defer files.deinit();
    try t.expectError(error.InvalidViewName, validateName(""));
    const long: [Dir.max_name_bytes]u8 = @splat('a');
    for ([_]S{ ".", "..", "a/../b", "..\\b", "/a", "b\x00c", "\xff", &long }) |bad| {
        try t.expectError(error.InvalidViewName, files.enqueue(t.io, home, bad, "{}", null));
        try t.expectError(error.InvalidViewName, files.read(t.io, home, t.allocator, bad));
    }
    try tmp.dir.createDir(t.io, "Views", .default_dir);
    try tmp.dir.writeFile(t.io, .{ .sub_path = "outside", .data = "{}" });
    try tmp.dir.symLink(t.io, "../outside", "Views/sym.view", .{});
    try tmp.dir.hardLink("outside", tmp.dir, "Views/hard.view", t.io, .{});
    try tmp.dir.createDir(t.io, "Views/folder.view", .default_dir);
    for ([_]S{ "sym", "hard", "folder" }) |name| {
        try t.expectError(error.InvalidViewFile, files.read(t.io, home, t.allocator, name));
        try files.enqueue(t.io, home, name, "[]", &assets.digest("{}"));
        try t.expectError(error.ViewFileChanged, files.flush());
        files.dismiss(name);
    }
    var names = try files.list(t.io, home, t.allocator);
    defer names.array.deinit();
    try t.expectEqual(0, names.array.items.len);
    try tmp.dir.symLink(t.io, "Views", "Settings", .{ .is_directory = true });
    try files.enqueue(t.io, home, "", "[]", null);
    if (files.flush()) |_| return error.TestUnexpectedResult else |err| {
        try t.expect(err == error.NotDir or err == error.SymLinkLoop);
    }
    files.dismiss("");
    const bytes = try tmp.dir.readFileAlloc(t.io, "outside", t.allocator, .unlimited);
    defer t.allocator.free(bytes);
    try t.expectEqualStrings("{}", bytes);
}

test "view files coalesce before serialization and reuse 999 parked entries" {
    const t = std.testing;
    var tmp = t.tmpDir(.{});
    defer tmp.cleanup();
    const home = ".zig-cache/tmp/" ++ tmp.sub_path;
    var files: Files = .{};
    defer files.deinit();
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const documents = @import("../documents.zig");
    var base: Expected = .absent;
    var keys: [1000]S = undefined;
    var pages: [1000]*Page = undefined;
    var count: usize = 0;
    defer for (pages[0..count]) |p| p.release();
    var entries = j.empty;
    var bindings = std.json.Array.init(a);
    for (0..pages.len) |i| {
        keys[i] = try a.print("层 \"{d}\"\\", .{i});
        const value = try j.obj(a, .{ .target = j.int(@intCast(i + 1)), .states = j.empty });
        pages[i] = try Page.create(value);
        count += 1;
        try entries.object.put(a, keys[i], value);
        try bindings.append(try j.obj(a, .{ .target = j.int(@intCast(i + 1)), .entry = j.string(keys[i]) }));
    }
    const meta = try j.obj(a, .{ .kind = j.string("view"), .active = j.string(keys[0]) });
    const links = try Page.create(.{ .array = bindings });
    defer links.release();
    const snapshot = Snapshot{ .meta = meta, .keys = &keys, .entries = &pages, .bindings = links };
    var whole = try j.copy(a, meta);
    try whole.object.put(a, "bindings", links.value);
    try whole.object.put(a, "entries", entries);

    const obsolete = pages[0].retain();
    defer obsolete.release();
    var stale: Expected = undefined;
    {
        // Block another name in the same FIFO. None of the 1000 entries
        // can reach the encoder until the directory lock is released.
        const dir = try directory(t.io, home, false, true);
        defer dir.close(t.io);
        const lock: std.Io.File = .{ .handle = dir.handle, .flags = .{ .nonblocking = false } };
        try lock.lock(t.io, .exclusive);
        try files.enqueue(t.io, home, "block", "{}", null);
        try files.enqueueView(t.io, home, "many", snapshot, &base);
        stale = base;
        for (0..48) |i| {
            const value = try j.obj(a, .{ .target = j.int(1), .position = try j.obj(a, .{ .t = j.int(@intCast(i)) }) });
            const page = try Page.create(value);
            pages[0].release();
            pages[0] = page;
            entries.object.getPtr(keys[0]).?.* = value;
            try files.enqueueView(t.io, home, "many", snapshot, &base);
        }
        try t.expectError(error.ViewFileChanged, files.enqueueView(t.io, home, "many", snapshot, &stale));
        try t.expect(obsolete.encoded == null and pages[0].encoded == null and pages[1].encoded == null);
        try t.expectEqual(1, obsolete.refs.load(.acquire));
        try t.expectEqual(2, pages[1].refs.load(.acquire));
        try t.expectEqual(2, links.refs.load(.acquire));
        try t.expect(links.encoded == null);
    }
    const digest = try files.flushDigest("many", base);
    try t.expectError(error.ViewFileChanged, files.flushDigest("many", stale));
    const saved = try files.read(t.io, home, a, "many");
    try t.expectEqualStrings(try documents.documentText(a, whole), saved);
    try t.expectEqual(assets.digest(saved), digest);
    try t.expect(obsolete.encoded == null);

    const original_bindings = links.encoded.?;
    var caches: [999]S = undefined;
    for (pages[1..], &caches) |p, *cache| cache.* = p.encoded.?;
    const final = try Page.create(try j.obj(a, .{ .target = j.int(8), .title = j.string(": 引号\"\n") }));
    pages[0].release();
    pages[0] = final;
    entries.object.getPtr(keys[0]).?.* = final.value;
    try files.enqueueView(t.io, home, "many", snapshot, &base);
    try files.flushName("many");
    try t.expect(links.encoded.?.ptr == original_bindings.ptr);
    try t.expectEqual(1, links.refs.load(.acquire));
    for (pages[1..], &caches) |p, cache| {
        try t.expect(p.encoded.?.ptr == cache.ptr);
        try t.expectEqual(1, p.refs.load(.acquire));
    }
    const actual = try files.read(t.io, home, a, "many");
    try t.expectEqualStrings(try documents.documentText(a, whole), actual);
    try t.expectEqual(assets.digest(actual), try files.flushDigest("many", base));
    files.dismiss("many");
    try t.expectError(error.ViewFileChanged, files.enqueueView(t.io, home, "many", snapshot, &base));
}

test "view files own metadata and keys, isolate encoding errors and protect external edits" {
    const t = std.testing;
    var tmp = t.tmpDir(.{});
    defer tmp.cleanup();
    const home = ".zig-cache/tmp/" ++ tmp.sub_path;
    var files: Files = .{};
    defer files.deinit();
    var base: Expected = .absent;
    var bad: Expected = .absent;
    {
        const dir = try directory(t.io, home, false, true);
        defer dir.close(t.io);
        const lock: std.Io.File = .{ .handle = dir.handle, .flags = .{ .nonblocking = false } };
        try lock.lock(t.io, .exclusive);
        try files.enqueue(t.io, home, "block", "{}", null);
        var arena = std.heap.ArenaAllocator.init(t.allocator);
        defer arena.deinit();
        const a = arena.allocator();
        var key = "original".*;
        const meta = try j.obj(a, .{ .active = j.string(&key) });
        const page = try Page.create(try j.obj(a, .{ .label = j.string(&key) }));
        defer page.release();
        const snapshot = Snapshot{ .meta = meta, .keys = &.{&key}, .entries = &.{page} };
        try files.enqueueView(t.io, home, "saved", snapshot, &base);
        try files.enqueueView(t.io, home, "bad", .{ .meta = meta, .keys = &.{ &key, &key }, .entries = &.{ page, page } }, &bad);
        @memset(&key, 'x');
    }
    try files.flushName("saved");
    try t.expectError(error.InvalidViewFile, files.flush());
    try t.expectError(error.InvalidViewFile, files.flushDigest("bad", bad));
    try t.expectError(error.FileNotFound, files.read(t.io, home, t.allocator, "bad"));
    const saved = try files.read(t.io, home, t.allocator, "saved");
    defer t.allocator.free(saved);
    const parsed = try std.json.parseFromSlice(V, t.allocator, saved, .{});
    defer parsed.deinit();
    try t.expectEqualStrings("original", try j.str(parsed.value, "active"));
    try t.expectEqualStrings("original", try j.str(try j.field(try j.field(parsed.value, "entries"), "original"), "label"));

    const page = try Page.create(j.empty);
    defer page.release();
    const snapshot = Snapshot{ .meta = j.empty, .keys = &.{"a"}, .entries = &.{page} };
    try files.enqueueView(t.io, home, "bad", snapshot, &bad);
    try files.flush();
    try t.expectEqual(1, page.refs.load(.acquire));
    const external = "{ }\n";
    try tmp.dir.writeFile(t.io, .{ .sub_path = "Views/saved.view", .data = external });
    for (0..30) |_| try files.enqueueView(t.io, home, "saved", snapshot, &base);
    try t.expectError(error.ViewFileChanged, files.flushName("saved"));
    try t.expectError(error.ViewFileChanged, files.flush());
    try files.flushName("bad");
    const actual = try files.read(t.io, home, t.allocator, "saved");
    defer t.allocator.free(actual);
    try t.expectEqualStrings(external, actual);
    base = .{ .digest = assets.digest(actual) };
    try files.enqueueView(t.io, home, "saved", snapshot, &base);
    try files.flush();
    try t.expectEqual(1, page.refs.load(.acquire));
}

test "view files flush waits for the submitted work while later writes remain blocked" {
    const t = std.testing;
    const Call = struct {
        files: *Files,
        done: std.Io.Event = .unset,
        failure: ?anyerror = null,

        fn run(self: *@This()) void {
            defer self.done.set(t.io);
            self.files.flush() catch |err| {
                self.failure = err;
            };
        }
    };
    var tmp = t.tmpDir(.{});
    defer tmp.cleanup();
    const home = ".zig-cache/tmp/" ++ tmp.sub_path;
    var files: Files = .{};
    defer files.deinit();
    const page = try Page.create(j.empty);
    defer page.release();
    const snapshot = Snapshot{ .meta = j.empty, .keys = &.{"v"}, .entries = &.{page} };
    for ([_]bool{ false, true }) |conflict| {
        try files.flushName("");
        var call: Call = .{ .files = &files };
        var thread: ?std.Thread = null;
        defer if (thread) |worker| worker.join();
        const settings = try directory(t.io, home, true, true);
        defer settings.close(t.io);
        const second: std.Io.File = .{ .handle = settings.handle, .flags = .{ .nonblocking = false } };
        try second.lock(t.io, .exclusive);
        {
            const views = try directory(t.io, home, false, true);
            defer views.close(t.io);
            const first: std.Io.File = .{ .handle = views.handle, .flags = .{ .nonblocking = false } };
            try first.lock(t.io, .exclusive);
            // The second pass collides with the file created in the first.
            var base: Expected = .absent;
            try files.enqueueView(t.io, home, "before", snapshot, &base);
            thread = try std.Thread.spawn(.{}, Call.run, .{&call});
            const w = files.writer.load(.acquire).?;
            for (0..2000) |_| {
                w.mutex.lockUncancelable(t.io);
                const waiting = w.waiters.first != null;
                w.mutex.unlock(t.io);
                if (waiting) break;
                try std.Io.sleep(t.io, .fromMilliseconds(1), .awake);
            } else return error.Timeout;
            try files.enqueue(t.io, home, "", "{}", if (conflict) &assets.digest("{}") else null);
        }
        // The Settings lock is held until after this assertion.
        try call.done.waitTimeout(t.io, .{ .duration = .{ .clock = .awake, .raw = .fromSeconds(5) } });
        if (conflict) {
            try t.expectEqual(error.ViewFileChanged, call.failure.?);
            try t.expectError(error.ViewFileChanged, files.flushName("before"));
        } else try t.expect(call.failure == null);
        files.dismiss("before");
    }
    try files.flush();
}

test "view files allow concurrent first use, submission, lookup and dismissal" {
    const t = std.testing;
    const Client = struct {
        files: *Files,
        start: *std.Io.Event,
        home: S,
        page: *Page,
        name: S,
        failure: ?anyerror = null,

        fn run(self: *@This()) void {
            self.start.waitUncancelable(t.io);
            self.exercise() catch |err| {
                self.failure = err;
            };
        }

        fn exercise(self: *@This()) !void {
            const snapshot = Snapshot{ .meta = j.empty, .keys = &.{self.name}, .entries = &.{self.page} };
            var base: Expected = .absent;
            for (0..60) |i| {
                try self.files.enqueueView(t.io, self.home, self.name, snapshot, &base);
                if (i % 10 == 0) try self.files.flushName(self.name);
            }
            const digest = try self.files.flushDigest(self.name, base);
            const bytes = try self.files.read(t.io, self.home, t.allocator, self.name);
            defer t.allocator.free(bytes);
            try t.expectEqual(digest, assets.digest(bytes));
            var arena = std.heap.ArenaAllocator.init(t.allocator);
            defer arena.deinit();
            try t.expect(j.has(try self.files.list(t.io, self.home, arena.allocator()), self.name));
            self.files.dismiss(self.name);
        }
    };
    var tmp = t.tmpDir(.{});
    defer tmp.cleanup();
    const home = ".zig-cache/tmp/" ++ tmp.sub_path;
    var left: Files = .{};
    defer left.deinit();
    var right: Files = .{};
    defer right.deinit();
    const shared = try Page.create(j.empty);
    defer shared.release();
    var start: std.Io.Event = .unset;
    var clients: [8]Client = undefined;
    {
        var threads: [clients.len]std.Thread = undefined;
        var count: usize = 0;
        defer {
            start.set(t.io);
            for (threads[0..count]) |thread| thread.join();
        }
        for (&clients, &threads, 0..) |*client, *thread, i| {
            client.* = .{ .files = if (i % 2 == 0) &left else &right, .start = &start, .home = home, .page = shared, .name = "ABCDEFGH"[i .. i + 1] };
            thread.* = try std.Thread.spawn(.{}, Client.run, .{client});
            count += 1;
        }
    }
    for (clients) |client| if (client.failure) |err| return err;
    try t.expectEqual(1, shared.refs.load(.acquire));
    try t.expectEqual(0, left.writer.load(.acquire).?.states.count());
    try t.expectEqual(0, right.writer.load(.acquire).?.states.count());
}
