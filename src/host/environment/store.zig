//! One session writer publishes immutable revisions. Each bound environment
//! has one ordered disk writer. Saving never mutates an in-flight revision.

const std = @import("std");
const j = @import("../values.zig");
const A = j.A;
const V = j.V;
const get = j.valueOrNull;
const assets = @import("assets.zig");
const equal = @import("../editing/merge.zig").equal;
const documents = @import("../documents.zig");
const Id = documents.Id;
const files = @import("files.zig");
const Report = files.Report;
const Ledger = files.Ledger;
const Writer = @import("writer.zig").Writer;
const snapshots = @import("snapshot.zig");
const Modules = @import("../registry/modules.zig").Modules;
const origins = @import("../editing/origins.zig");
pub const Snapshot = snapshots.Snapshot;
pub const limit = 64;

const History = struct {
    items: [limit]*Snapshot = undefined,
    len: usize = 0,

    fn push(h: *History, item: *Snapshot) void {
        if (h.len == limit) {
            h.items[0].release();
            std.mem.copyForwards(*Snapshot, h.items[0 .. limit - 1], h.items[1..]);
            h.len -= 1;
        }
        h.items[h.len] = item;
        h.len += 1;
    }

    fn drop(h: *History) void {
        h.len -= 1;
        h.items[h.len].release();
    }

    fn clear(h: *History) void {
        while (h.len != 0) h.drop();
    }
};

pub const Store = struct {
    a: A,
    dir: ?std.Io.Dir,
    io: ?std.Io = null,
    writer: ?*Writer = null,
    id: ?Id = null,
    // Texts were changed by hand. See adopt().
    edited: bool = false,
    // Handed to the writer with the first change.
    ledger: Ledger = .empty,
    head: *Snapshot,
    recent: History = .{},
    past: History = .{},
    future: History = .{},

    /// An unbound editor keeps the same snapshots, history and ID allocator.
    /// It owns no directory, including while exporting a copy elsewhere.
    pub fn blank(a: A) !Store {
        return .{ .a = a, .dir = null, .head = try Snapshot.blank(a) };
    }

    /// Turn an empty directory into an environment with a new identity.
    pub fn create(io: std.Io, a: A, path: []const u8) !Store {
        const dir = try files.lock(io, path);
        errdefer dir.close(io);
        const head = try Snapshot.blank(a);
        errdefer head.release();
        const id = documents.newId(io);
        try files.exportTo(head, io, dir, &id);
        return .{ .a = a, .io = io, .dir = dir, .head = head, .id = id };
    }

    /// Import and normal open never write an empty environment to a missing
    /// source, even if its table disappears during the open.
    pub fn open(io: std.Io, a: A, path: []const u8, report: Report) !Store {
        const dir = try files.lock(io, path);
        errdefer dir.close(io);
        const found = try files.load(a, .{ .io = io, .dir = dir }, report);
        return .{ .a = a, .io = io, .dir = dir, .head = found.head, .id = found.id, .edited = found.edited, .ledger = found.ledger };
    }

    pub const readTitles = files.readTitles;

    /// As in open, including recovery of an interrupted save. With no
    /// directory attached, this source cannot publish anything back to disk.
    pub fn readSource(io: std.Io, a: A, path: []const u8, report: Report) !Store {
        var store = try open(io, a, path, report);
        store.dir.?.close(io);
        store.dir = null;
        store.io = null;
        return store;
    }

    /// Take over what someone wrote into the texts by hand, as one revision.
    /// There is nothing older to return to. An import source is only read.
    pub fn adopt(self: *Store, packages: V, save_here: bool) !void {
        std.debug.assert(self.edited and self.past.len == 0);
        const dir = self.dir;
        defer self.dir = dir;
        if (!save_here) self.dir = null;
        var root = try self.current().object.clone(self.a);
        defer root.deinit(self.a);
        root.getPtr("packages").?.* = packages;
        try self.publish(.{ .object = root }, .edit, self.head, null, null);
        self.past.clear();
        self.edited = false;
    }

    /// Two folders with one identity would hand out the same numbers for
    /// different things. The one being opened becomes its own environment.
    pub fn renew(self: *Store) !void {
        std.debug.assert(self.writer == null);
        const id = documents.newId(self.io.?);
        try files.persist(self.head, .{ .io = self.io.?, .dir = self.dir.? }, &id, self.head, &self.ledger);
        self.id = id;
    }

    pub fn flush(self: *Store) !void {
        if (self.writer) |w| try w.flush(self.head);
    }

    pub fn persistence(self: *const Store, a: A) !V {
        var saved = if (self.dir != null) j.int(self.head.revision()) else V.null;
        var failure: V = .null;
        if (self.writer) |w| {
            const status = w.status();
            saved = j.int(status.revision);
            if (status.failure) |err| failure = j.string(@errorName(err));
        }
        return j.obj(a, .{
            .revision = j.int(self.head.revision()),
            .savedRevision = saved,
            .pending = V{ .bool = saved != .null and saved.integer < self.head.revision() },
            .@"error" = failure,
            .id = if (self.id) |*id| j.string(try a.dupe(u8, id)) else .null,
        });
    }

    pub fn deinit(self: *Store) void {
        if (self.writer) |w| {
            self.flush() catch |err| std.log.err("revision {d} not saved ({s})", .{ self.head.revision(), @errorName(err) });
            w.destroy(self.a);
        }
        self.head.release();
        self.recent.clear();
        self.past.clear();
        self.future.clear();
        self.ledger.deinit(files.heap);
        if (self.dir) |dir| dir.close(self.io.?);
        self.* = undefined;
    }

    /// Both current and base return borrowed, read-only values. Copy into a
    /// transaction arena before editing or retaining them across transactions.
    pub fn current(self: *const Store) V {
        return self.head.value;
    }

    pub fn base(self: *const Store, revision: i64) !V {
        return (try self.snapshotAt(revision)).value;
    }

    /// The worker borrows immutable revisions, never the writer, undo state or ID ledger.
    pub fn branch(self: *const Store) Store {
        var view = Store{ .a = self.a, .dir = null, .head = self.head.retain() };
        for (self.recent.items[0..self.recent.len]) |s| view.recent.push(s.retain());
        return view;
    }

    pub fn snapshotAt(self: *const Store, revision: i64) !*Snapshot {
        if (self.head.revision() == revision) return self.head;
        for (self.recent.items[0..self.recent.len]) |s| {
            if (s.revision() == revision) return s;
        }
        return error.StaleRevision;
    }

    pub fn commit(self: *Store, candidate: V) !void {
        return self.commitFrom(candidate, null);
    }

    pub fn commitFrom(self: *Store, candidate: V, source: ?*Snapshot) !void {
        return self.commitBlobs(candidate, if (source) |s| &s.blobs else null);
    }

    pub fn commitBlobs(self: *Store, candidate: V, source: ?*const assets.Blobs) !void {
        return self.commitVerified(candidate, source, null);
    }

    /// Supply the validating registry whenever composition logic can change.
    /// Folder-only edits and exact historical snapshots retain the old index.
    pub fn commitVerified(self: *Store, candidate: V, source: ?*const assets.Blobs, modules: ?*const Modules) !void {
        try snapshots.validate(candidate);
        try documents.checkChanges(candidate, 0, self.current());
        if (get(candidate, "next").integer > get(self.current(), "next").integer) return self.publish(candidate, .edit, self.head, source, modules);
        inline for (snapshots.fields) |field| {
            const old = get(self.current(), field);
            const new = get(candidate, field);
            const shared = old.object.count() == new.object.count() and (old.object.count() == 0 or old.object.values().ptr == new.object.values().ptr);
            if (!shared and !equal(old, new)) return self.publish(candidate, .edit, self.head, source, modules);
        }
    }

    pub fn undo(self: *Store) !void {
        if (self.past.len == 0) return error.NoUndo;
        const target = self.past.items[self.past.len - 1];
        try self.publish(target.value, .undo, target, null, null);
    }

    pub fn redo(self: *Store) !void {
        if (self.future.len == 0) return error.NoRedo;
        const target = self.future.items[self.future.len - 1];
        try self.publish(target.value, .redo, target, null, null);
    }

    const Mode = enum { edit, undo, redo };

    /// The private branch has already validated and captured a whole
    /// revision. Move only a reference through the publication boundary.
    pub fn publishPrepared(self: *Store, origin: *Snapshot, proposed: *Snapshot) !void {
        if (self.head != origin) return error.StaleRevision;
        if (origin == proposed) return;
        if (proposed.revision() != origin.revision() + 1 or
            get(proposed.value, "next").integer < get(origin.value, "next").integer)
            return error.InvalidRevision;
        try self.accept(proposed.retain(), .edit);
    }

    fn publish(self: *Store, candidate: V, mode: Mode, origin: *Snapshot, source: ?*const assets.Blobs, modules: ?*const Modules) !void {
        const rev = get(self.current(), "revision").integer;
        if (rev == snapshots.max_id) return error.RevisionExhausted;
        var root = try candidate.object.clone(self.a);
        defer root.deinit(self.a);
        root.getPtr("revision").?.* = .{ .integer = rev + 1 };
        root.getPtr("next").?.* = .{ .integer = @max(get(self.current(), "next").integer, get(candidate, "next").integer) };

        const head = try Snapshot.capture(self.a, .{ .object = root }, origin, source, null);
        {
            errdefer head.release();
            if (modules == null or try origins.reuseIndex(modules.?, origin.value, candidate)) {
                head.inheritOrigins(origin);
            } else {
                var scratch = std.heap.ArenaAllocator.init(self.a);
                defer scratch.deinit();
                try head.setOrigins(try origins.memberIndex(scratch.allocator(), modules.?, head.value, null));
            }
        }
        try self.accept(head, mode);
    }

    fn accept(self: *Store, head: *Snapshot, mode: Mode) !void {
        errdefer head.release();
        if (self.dir) |dir| {
            if (self.writer == null) {
                self.writer = try Writer.create(self.a, .{ .io = self.io.?, .dir = dir }, self.id.?, self.ledger, self.head);
                self.ledger = .empty;
            }
            // All fallible preparation is complete. Reserve the whole range
            // once, before returning IDs or making the new head observable.
            const next = get(head.value, "next").integer;
            if (next > get(self.current(), "next").integer)
                try files.reserve(self.writer.?.dest, next, false);
            self.writer.?.enqueue(head);
        }

        self.recent.push(self.head.retain());
        switch (mode) {
            .edit => {
                self.past.push(self.head);
                self.future.clear();
            },
            .undo => {
                self.future.push(self.head);
                self.past.drop();
            },
            .redo => {
                self.past.push(self.head);
                self.future.drop();
            },
        }
        self.head = head;
    }
};

test {
    _ = @import("store_test.zig");
}
