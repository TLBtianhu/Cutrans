//! A named view has one live editor slot and zero or more parked snapshots.
//! Parking a snapshot does not create a second editor, client or composition.
const std = @import("std");
const j = @import("../values.zig");
const documents = @import("../documents.zig");
const Slot = @import("slot.zig").Slot;
const merge = @import("../editing/merge.zig");
const disk = @import("files.zig");
const book = @import("book.zig");
const document = @import("document.zig");
const A = j.A;
const S = j.S;
const V = j.V;
const heap = std.heap.c_allocator;
const Arena = std.heap.ArenaAllocator;
const Page = disk.Page;
const eq = j.eq;

pub fn list(a: A) V {
    return .{ .array = std.json.Array.init(a) };
}

pub fn bare(a: A, value: V) !V {
    var doc = try j.copy(a, value);
    _ = doc.object.orderedRemove("environment");
    return doc;
}

pub fn target(doc: V) !i64 {
    return j.number(try j.field(doc, "target"));
}

pub const Entry = struct {
    page: *Page,
    serial: u64,
    issues: ?*Page = null,

    pub fn warnings(e: Entry, a: A) V {
        return if (e.issues) |p| p.value else list(a);
    }
    pub fn note(e: *Entry, msg: V) !void {
        const next = if ((try j.list(msg)).len > 0) try Page.create(msg) else null;
        if (e.issues) |p| p.release();
        e.issues = next;
    }
    pub fn replace(e: *Entry, p: *Page) void {
        e.page.release();
        e.page = p;
        e.serial = nextSerial();
    }
    fn deinit(e: Entry) void {
        e.page.release();
        if (e.issues) |p| p.release();
    }
};
var counter: std.atomic.Value(u64) = .init(1);
fn nextSerial() u64 {
    return counter.fetchAdd(1, .monotonic);
}

pub const Scenes = struct {
    slot: Slot,
    owned: Arena,
    entries: std.StringArrayHashMapUnmanaged(Entry) = .empty,
    active: S = "",
    bindings: *Page,
    name: S = "",
    saving: S = "",
    touched_during_write: bool = false,
    instance: documents.Id,
    uid: documents.Id,
    expected: disk.Expected = .absent,
    dirty: bool = false,

    pub fn create(slot: Slot, uid: documents.Id) !*Scenes {
        const self = try heap.create(Scenes);
        errdefer heap.destroy(self);
        var owned = Arena.init(heap);
        errdefer owned.deinit();
        const key = try slot.clone(owned.allocator());
        const bindings = try Page.create(list(heap));
        self.* = .{ .slot = key, .owned = owned, .uid = uid, .instance = uid, .bindings = bindings };
        return self;
    }
    pub fn destroy(self: *Scenes) void {
        for (self.entries.keys(), self.entries.values()) |k, e| {
            heap.free(k);
            e.deinit();
        }
        self.entries.deinit(heap);
        self.bindings.release();
        if (self.name.len != 0) heap.free(self.name);
        self.owned.deinit();
        heap.destroy(self);
    }
    pub fn current(self: *Scenes) *Entry {
        return self.entries.getPtr(self.active).?;
    }
    pub fn entry(self: *Scenes, k: S) !*Entry {
        return self.entries.getPtr(k) orelse error.MissingEntry;
    }

    pub fn add(self: *Scenes, label: S, value: V) !S {
        if (self.entries.contains(label)) return error.EntryExists;
        const key = try heap.dupe(u8, label);
        errdefer heap.free(key);
        const p = try Page.create(value);
        errdefer p.release();
        try self.entries.putNoClobber(heap, key, .{ .serial = nextSerial(), .page = p });
        return key;
    }
    pub fn insert(self: *Scenes, a: A, doc: V) !S {
        const id = try target(doc);
        var label = try a.print("c{d}", .{id});
        var n: usize = 1;
        while (self.entries.contains(label)) : (n += 1) label = try a.print("c{d}-{d}", .{ id, n });
        return self.add(label, try bare(a, doc));
    }
    pub fn select(self: *Scenes, doc: V, via: bool) !?S {
        if (book.select(self.bindings.value, doc, via)) |label| return self.entries.getKey(label);
        const id = try target(doc);
        for (self.entries.keys(), self.entries.values()) |k, e| if (try target(e.page.value) == id) return k;
        return null;
    }
    pub fn forget(self: *Scenes, a: A, label: S) !void {
        if (eq(self.active, label)) return error.ActiveEntry;
        const idx = self.entries.getIndex(label) orelse return error.MissingEntry;
        var keys: std.ArrayList(S) = .empty;
        for (self.entries.keys()) |k| if (!eq(k, label)) {
            try keys.append(a, k);
        };
        try self.setBindings(try book.filter(a, self.bindings.value, keys.items));
        const k = self.entries.keys()[idx];
        self.entries.values()[idx].deinit();
        self.entries.orderedRemoveAt(idx);
        heap.free(k);
    }
    pub fn setBindings(self: *Scenes, v: V) !void {
        const p = try Page.create(v);
        self.bindings.release();
        self.bindings = p;
        self.dirty = true;
    }
    pub fn describe(self: *Scenes, a: A) !V {
        var items = list(a);
        for (self.entries.keys(), self.entries.values()) |k, e| {
            try items.array.append(try j.obj(a, .{ .entry = j.string(try a.dupe(u8, k)), .target = try j.field(e.page.value, "target") }));
        }
        return j.obj(a, .{ .active = j.string(try a.dupe(u8, self.active)), .entries = items, .bindings = try j.clone(a, self.bindings.value) });
    }
    pub fn capture(self: *Scenes, session: anytype) !void {
        var own = Arena.init(heap);
        var transferred = false;
        defer if (!transferred) own.deinit();
        const a = own.allocator();
        var live = try document.captureSlot(session, a, self.slot);
        _ = live.object.orderedRemove("environment");
        const e = self.current();
        if (try target(live) != try target(e.page.value)) {
            // Pruning a deleted target must never overwrite the parked document
            // of that composition with the now-empty live view.
            self.active = try self.insert(a, live);
            self.dirty = true;
            return;
        }
        if (e.issues != null) live = try document.preserve(a, e.page.value, live, e.warnings(a));
        if (merge.equal(live, e.page.value)) return;
        e.replace(try Page.init(own, live));
        transferred = true;
        self.dirty = true;
    }
    pub fn snapshot(self: *Scenes, a: A, env: ?documents.Id, uid: documents.Id, subset: ?V) !disk.Snapshot {
        var keys: []const S = self.entries.keys();
        if (subset) |array| {
            const selected = try j.list(array);
            if (selected.len == 0) return error.MissingEntry;
            var unique: std.StringArrayHashMapUnmanaged(void) = .empty;
            for (selected) |item| {
                const key = try book.key(item);
                if ((try unique.getOrPut(a, key)).found_existing) return error.DuplicateView;
            }
            keys = unique.keys();
        }
        var active = keys[0];
        const pages = try a.alloc(*Page, keys.len);
        if (subset == null) {
            active = self.active;
            for (self.entries.values(), pages) |e, *p| p.* = e.page;
        } else for (keys, pages) |key, *p| {
            if (eq(key, self.active)) active = key;
            p.* = (try self.entry(key)).page;
        }
        var meta = try j.obj(a, .{ .kind = j.string("view"), .uid = j.string(try a.dupe(u8, &uid)), .active = j.string(active) });
        if (env) |id| try meta.object.put(a, "environment", j.string(try a.dupe(u8, &id)));
        if (subset != null) try meta.object.put(a, "bindings", try book.filter(a, self.bindings.value, keys));
        return .{ .keys = keys, .entries = pages, .meta = meta, .bindings = if (subset == null) self.bindings else null };
    }
    pub fn stage(self: *Scenes, files: *disk.Files, session: anytype) !void {
        if (self.name.len == 0 and self.saving.len == 0) return;
        try self.capture(session);
        try self.publish(files, session);
    }
    pub fn publish(self: *Scenes, files: *disk.Files, session: anytype) !void {
        if (self.saving.len != 0 and self.dirty) self.touched_during_write = true;
        if (!self.dirty or self.name.len == 0) return;
        var temp = Arena.init(heap);
        defer temp.deinit();
        const space = session.spaces.get(self.slot.space) orelse return error.MissingSpace;
        const snap = try self.snapshot(temp.allocator(), space.store.id, self.uid, null);
        try files.enqueueView(session.io, session.home, self.name, snap, &self.expected);
        self.dirty = false;
    }
};
