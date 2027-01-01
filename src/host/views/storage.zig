//! An optional association between a running view and one private file.
//! The record used to resume a set of views lives outside the work too.
const std = @import("std");
const j = @import("../values.zig");
const documents = @import("../documents.zig");
const assets = @import("../environment/assets.zig");
const merge = @import("../editing/merge.zig");
const Slot = @import("slot.zig").Slot;
const disk = @import("files.zig");
const document = @import("document.zig");
const A = j.A;
const S = j.S;
const V = j.V;
const eq = j.eq;
const heap = std.heap.c_allocator;
const Arena = std.heap.ArenaAllocator;
const identity = @import("identity.zig");
const book = @import("book.zig");
const scenes = @import("scenes.zig");
const Scenes = scenes.Scenes;
const Entry = scenes.Entry;
const Page = disk.Page;

fn boolArg(args: V, key: S, fallback: bool) !bool {
    const v = j.get(args, key) orelse return fallback;
    return if (v == .bool) v.bool else error.ExpectedBoolean;
}

fn nameOf(args: V) !S {
    const name = try j.str(args, "name");
    try disk.validateName(name);
    return name;
}

fn keyArgs(a: A, args: V, item: V) !V {
    const observer = try j.str(item, "observer");
    const id = try j.str(item, "viewId");
    if (observer.len == 0 or id.len == 0) return error.InvalidViewName;
    var key = try j.obj(a, .{
        .space = try j.field(args, "space"),
        .observer = j.string(observer),
        .viewId = j.string(id),
    });
    if (j.get(args, "_client")) |v| try key.object.put(a, "_client", v);
    return key;
}

fn environment(session: anytype, space: S) !?documents.Id {
    const open = session.spaces.get(space) orelse return error.MissingSpace;
    return open.store.id;
}

fn ensureEnvironment(doc: V, expected: ?documents.Id) !void {
    if (expected) |id| {
        if (!eq(&id, j.str(doc, "environment") catch return error.WrongEnvironment)) return error.WrongEnvironment;
    } else if (j.get(doc, "environment") != null) return error.WrongEnvironment;
}

fn unlocked(session: anytype) ?*std.Io.Mutex {
    if (session.gate) |g| g.unlock(session.io);
    return session.gate;
}
fn reacquire(session: anytype, lock: ?*std.Io.Mutex) void {
    if (lock) |g| g.lockUncancelable(session.io);
}

fn entryName(args: V) !S {
    return book.key(try j.field(args, "entry"));
}
fn chosen(s: *Scenes, item: V) !S {
    return if (j.get(item, "entry")) |key| try book.key(key) else s.active;
}
fn token(a: A, s: *Scenes, e: *Entry) !S {
    return a.print("{s}-{d}", .{ &s.instance, e.serial });
}
fn withEnv(a: A, doc: V, id: ?documents.Id) !V {
    var out = try j.clone(a, doc);
    if (id) |value| try out.object.put(a, "environment", j.string(try a.dupe(u8, &value)));
    return out;
}
fn issues(a: A, label: S, warnings: V) !V {
    const out = try j.clone(a, warnings);
    for (out.array.items) |*w| try w.object.put(a, "entry", j.string(try a.dupe(u8, label)));
    return out;
}
fn addName(a: A, s: *Scenes, row: *V) !void {
    if (s.name.len != 0) try row.object.put(a, "name", j.string(try a.dupe(u8, s.name)));
    try row.object.put(a, "entry", j.string(try a.dupe(u8, s.active)));
}

pub const Storage = struct {
    files: disk.Files = .{},
    links: std.ArrayList(*Scenes) = .empty,
    settings: std.Io.Mutex = .init,

    pub fn deinit(self: *Storage) void {
        self.files.deinit();
        for (self.links.items) |s| s.destroy();
        self.links.deinit(heap);
        self.* = .{};
    }
    fn find(self: *Storage, slot: Slot) ?*Scenes {
        for (self.links.items) |s| if (s.slot.matches(slot)) return s;
        return null;
    }
    fn ensureFree(self: *Storage, slot: Slot, name: S, allow_self: bool) !void {
        for (self.links.items) |s| {
            if (std.ascii.eqlIgnoreCase(s.saving, name)) return error.ViewFileInUse;
            if (std.ascii.eqlIgnoreCase(s.name, name) and !(allow_self and s.slot.matches(slot) and eq(s.name, name))) return error.ViewFileInUse;
        }
    }
    fn drop(self: *Storage, s: *Scenes) void {
        for (self.links.items, 0..) |other, i| if (other == s) {
            _ = self.links.swapRemove(i);
            if (s.name.len != 0) self.files.dismiss(s.name);
            s.destroy();
            return;
        };
    }
    fn label(self: *Storage, a: A, row: *V) !void {
        if (self.find(try Slot.parseShared(row.*))) |s| try addName(a, s, row);
    }
    fn ensure(self: *Storage, session: anytype, a: A, slot: Slot) !*Scenes {
        if (self.find(slot)) |s| {
            try s.capture(session);
            return s;
        }
        const s = try Scenes.create(slot, documents.newId(session.io));
        errdefer s.destroy();
        s.active = try s.insert(a, try document.captureSlot(session, a, slot));
        try self.links.append(heap, s);
        return s;
    }
    fn attached(self: *Storage, session: anytype, a: A, args: V) !*Scenes {
        const slot = try Slot.parseShared(args);
        if (session.views.get(slot.space, slot.observer, slot.view_id) == null) return error.MissingView;
        if (!session.views.attached(slot)) return error.ViewNotAttached;
        return self.ensure(session, a, slot);
    }
    pub fn changedSlot(self: *Storage, session: anytype, slot: Slot) void {
        if (self.find(slot)) |s| s.stage(&self.files, session) catch {};
    }
    pub fn changed(self: *Storage, session: anytype, space: S) void {
        for (self.links.items) |s| if (eq(s.slot.space, space)) {
            s.stage(&self.files, session) catch {};
        };
    }
    pub fn flush(self: *Storage, session: anytype) !void {
        for (self.links.items) |s| try s.stage(&self.files, session);
        // Also called during shutdown when no gate is held.
        try self.files.flush();
    }
    pub fn closeSpace(self: *Storage, session: anytype, space: S) !void {
        for (self.links.items) |s| if (eq(s.slot.space, space) and s.saving.len > 0) return error.ViewBusy;
        for (self.links.items) |s| if (eq(s.slot.space, space) and s.name.len != 0) {
            try s.stage(&self.files, session);
            try self.files.flushName(s.name);
        };
        var i = self.links.items.len;
        while (i > 0) {
            i -= 1;
            const s = self.links.items[i];
            if (eq(s.slot.space, space)) self.drop(s);
        }
    }
    pub fn releasePackage(self: *Storage, session: anytype, space: ?S, name: S, disabling: bool) !void {
        var tmp = Arena.init(heap);
        defer tmp.deinit();
        const a = tmp.allocator();
        var it = session.views.entries.valueIterator();
        while (it.next()) |ptr| {
            const key = ptr.*.key;
            if (space) |id| if (!eq(key.space, id)) continue;
            const slot = Slot{ .space = key.space, .observer = key.observer, .view_id = key.view_id, .shared = true };
            const s = try self.ensure(session, a, slot);
            const e = s.current();
            if (!try document.needsPackage(session, a, slot, e.page.value, name)) continue;
            var next = if (disabling) try document.retireDisabled(session, a, slot, e.page.value, name) else try document.retire(session, a, slot, e.page.value, name);
            defer next.deinit();
            try document.commitRetired(session, &next);
            const warnings = try j.field(next.result, "warnings");
            if (document.protected(warnings)) self.unbind(s);
            try e.note(warnings);
            try s.publish(&self.files, session);
        }
    }
    fn remember(self: *Storage, session: anytype, a: A, args: V) !V {
        const id = (try environment(session, try j.str(args, "space"))) orelse return error.UnsavedEnvironment;
        var pending = scenes.list(a);
        var unique: std.StringHashMapUnmanaged(void) = .empty;
        for (try j.list(try j.field(args, "items"))) |item| {
            const slot = try Slot.parseShared(try keyArgs(a, args, item));
            const s = self.find(slot) orelse return error.UnboundView;
            if (s.name.len == 0) return error.UnboundView;
            try s.stage(&self.files, session);
            if ((try unique.getOrPut(a, s.name)).found_existing) return error.DuplicateView;
            try pending.array.append(try j.obj(a, .{
                .observer = j.string(slot.observer),
                .viewId = j.string(slot.view_id),
                .name = j.string(try a.dupe(u8, s.name)),
                .uid = j.string(try a.dupe(u8, &s.uid)),
            }));
        }
        const lock = unlocked(session);
        defer reacquire(session, lock);
        self.settings.lockUncancelable(session.io);
        defer self.settings.unlock(session.io);
        return identity.remember(&self.files, session.io, session.home, a, id, args, pending);
    }

    fn save(self: *Storage, session: anytype, a: A, args: V) !V {
        const name = try nameOf(args);
        const slot = try Slot.parseShared(args);
        const template = try boolArg(args, "template", false);
        const subset = j.get(args, "entries");
        const bind = try boolArg(args, "autosave", !template and subset == null);
        if (template and (bind or subset != null)) return error.InvalidTemplate;
        if (subset != null and bind) return error.CopyRequiresNewName;
        try self.ensureFree(slot, name, bind);
        const s = try self.attached(session, a, args);
        // Reserve only this filename and the lifetime of its source view.
        // Other clients may continue to change it while the disk is busy.
        if (s.saving.len != 0) return error.ViewBusy;
        s.saving = name;
        defer s.saving = "";
        const same = eq(name, s.name);
        const uid = if (same) s.uid else documents.newId(session.io);
        const env = try environment(session, slot.space);
        const fmt = if (template) try document.template(session, a, args) else j.empty;
        var expected: disk.Expected = if (same) s.expected else .absent;
        if (!same) {
            const old = blk: {
                const lock = unlocked(session);
                defer reacquire(session, lock);
                break :blk self.files.read(session.io, session.home, a, name) catch |err| if (err == error.FileNotFound) null else return err;
            };
            try s.capture(session);
            if (old) |bytes| {
                if (!try boolArg(args, "replace", false)) return error.ViewFileExists;
                expected = .{ .digest = assets.digest(bytes) };
            }
        }
        const reply = try j.obj(a, .{ .name = j.string(name), .uid = j.string(try a.dupe(u8, &uid)), .autosave = V{ .bool = bind }, .template = V{ .bool = template } });
        const new = if (bind and !same) try heap.dupe(u8, name) else null;
        errdefer if (new) |buf| heap.free(buf);
        if (template) {
            const doc = try j.obj(a, .{ .kind = j.string("template"), .uid = j.string(&uid), .settings = fmt });
            try self.files.enqueue(session.io, session.home, name, try documents.documentText(a, doc), if (expected == .digest) &expected.digest else null);
        } else try self.files.enqueueView(session.io, session.home, name, try s.snapshot(a, env, uid, subset), &expected);
        s.touched_during_write = false;
        if (same) {
            s.expected = expected;
            s.dirty = false;
        }
        {
            const lock = unlocked(session);
            defer reacquire(session, lock);
            self.files.flushName(name) catch |err| {
                if (!same) self.files.dismiss(name);
                return err;
            };
        }
        if (bind) {
            if (new) |buf| {
                if (s.name.len != 0) {
                    self.files.dismiss(s.name);
                    heap.free(s.name);
                }
                s.name = buf;
                s.expected = expected;
                s.uid = uid;
                s.dirty = s.touched_during_write;
                if (s.dirty) self.changedSlot(session, slot);
            }
        } else self.files.dismiss(name);
        return reply;
    }
    fn unbind(self: *Storage, s: *Scenes) void {
        if (s.name.len == 0) return;
        self.files.dismiss(s.name);
        heap.free(s.name);
        s.name = "";
    }

    fn applyEntry(self: *Storage, session: anytype, a: A, args: V, s: *Scenes, k: S, doc: V, intent: enum { restore, retarget }) !V {
        const e = try s.entry(k);
        var next = if (intent == .retarget) try document.prepareTarget(session, a, args, doc) else try document.prepare(session, a, args, doc, true);
        defer next.deinit();
        const warnings = try j.field(next.result, "warnings");
        const report = try issues(a, k, warnings);
        try document.commit(session, (&next)[0..1]);
        // A broken route cannot be written back over its source. For missing
        // providers, retain opaque data against the *new* incoming path.
        if (document.protected(warnings)) self.unbind(s);
        try e.note(warnings);
        if (e.issues != null and !merge.equal(doc, e.page.value)) e.replace(try Page.create(try scenes.bare(a, doc)));
        s.active = s.entries.getKey(k).?;
        s.dirty = true;
        try s.capture(session);
        return report;
    }
    fn openData(self: *Storage, session: anytype, a: A, args: V, name: S, raw: V, hash: [64]u8) !V {
        const key = try keyArgs(a, args, args);
        const slot = try Slot.parseShared(key);
        const bind = try boolArg(args, "autosave", false);
        if (bind) try self.ensureFree(slot, name, false);
        const env = try environment(session, slot.space);
        const s = blk: {
            // The bytes, key and environment identity belong to this call.
            // Build the immutable pages away from the live session.
            const lock = unlocked(session);
            defer reacquire(session, lock);
            const file = try book.load(a, raw, env, args);
            if (bind and (j.has(try j.field(raw, "kind"), "template") or j.get(args, "mapping") != null)) return error.CopyRequiresNewName;
            const loaded = try Scenes.create(slot, try identity.uid(file));
            errdefer loaded.destroy();
            loaded.instance = documents.newId(session.io);
            const all = try j.field(file, "entries");
            for (all.object.keys(), all.object.values()) |id, doc| _ = try loaded.add(id, doc);
            try loaded.setBindings(try j.field(file, "bindings"));
            loaded.active = loaded.entries.getKey(try j.str(file, "active")) orelse return error.MissingEntry;
            break :blk loaded;
        };
        errdefer s.destroy();
        if (!std.meta.eql(env, try environment(session, slot.space))) return error.WrongEnvironment;
        if (bind) try self.ensureFree(slot, name, false);
        try self.links.ensureUnusedCapacity(heap, 1);
        const k = s.active;
        _ = try session.views.call(session, a, "view.create", key);
        errdefer _ = session.views.call(session, a, "view.close", key) catch {};
        const warnings = try self.applyEntry(session, a, key, s, k, (try s.entry(k)).page.value, .restore);
        if (bind and !document.protected(warnings)) {
            s.name = try heap.dupe(u8, name);
            s.expected = .{ .digest = hash };
        }
        s.dirty = false;
        var row = try session.views.call(session, a, "view.attach", key);
        try row.object.put(a, "warnings", warnings);
        try addName(a, s, &row);
        self.links.appendAssumeCapacity(s);
        return row;
    }
    fn open(self: *Storage, session: anytype, a: A, args: V) !V {
        const name = try nameOf(args);
        const bind = try boolArg(args, "autosave", false);
        const space = try j.str(args, "space");
        const id = try environment(session, space);
        var doc: V = undefined;
        var hash: [64]u8 = undefined;
        {
            const lock = unlocked(session);
            defer reacquire(session, lock);
            const bytes = try self.files.read(session.io, session.home, a, name);
            doc = try identity.parse(a, bytes);
            hash = assets.digest(bytes);
            if (bind) try identity.checkUnique(&self.files, session.io, session.home, a, name, try identity.uid(doc));
        }
        if (!std.meta.eql(id, try environment(session, space))) return error.WrongEnvironment;
        return self.openData(session, a, args, name, doc, hash);
    }
    fn restoreItem(self: *Storage, session: anytype, a: A, args: V, file: identity.Resolved) !V {
        var key = try keyArgs(a, args, file.item);
        const slot = try Slot.parseShared(key);
        if (session.views.get(slot.space, slot.observer, slot.view_id) != null) {
            var row = try session.views.call(session, a, "view.attach", key);
            try self.label(a, &row);
            return row;
        }
        if (file.failure) |err| return err;
        try key.object.put(a, "autosave", .{ .bool = true });
        return self.openData(session, a, key, file.name, file.doc, file.digest);
    }
    fn resumeProfile(self: *Storage, session: anytype, a: A, args: V) !V {
        const space = try j.str(args, "space");
        const id = (try environment(session, space)) orelse return error.UnsavedEnvironment;
        const files = blk: {
            const lock = unlocked(session);
            defer reacquire(session, lock);
            self.settings.lockUncancelable(session.io);
            defer self.settings.unlock(session.io);
            break :blk try identity.resumeProfile(&self.files, session.io, session.home, a, id, args);
        };
        if (!std.meta.eql(@as(?documents.Id, id), try environment(session, space))) return error.WrongEnvironment;
        var records = scenes.list(a);
        var warnings = scenes.list(a);
        for (files) |file| {
            const row = self.restoreItem(session, a, args, file) catch |err| {
                if (err == error.OutOfMemory) return err;
                try warnings.array.append(try j.obj(a, .{ .subject = j.string(file.name), .path = j.string(""), .code = j.string(@errorName(err)), .preserved = V{ .bool = false } }));
                continue;
            };
            if (j.get(row, "warnings")) |messages| for (try j.list(messages)) |msg| try warnings.array.append(msg);
            try records.array.append(row);
        }
        return j.obj(a, .{ .views = records, .warnings = warnings });
    }
    fn read(self: *Storage, session: anytype, a: A, args: V) !V {
        const s = try self.attached(session, a, args);
        const k = try chosen(s, args);
        const e = try s.entry(k);
        const doc = try withEnv(a, e.page.value, try environment(session, s.slot.space));
        const warnings = if (eq(k, s.active)) e.warnings(a) else document.parkedWarnings(session, a, s.slot, e.page.value) catch |err| blk: {
            if (err == error.OutOfMemory) return err;
            var failed = scenes.list(a);
            try failed.array.append(try j.obj(a, .{ .code = j.string(@errorName(err)), .path = j.string(""), .subject = j.string(k), .preserved = V{ .bool = false } }));
            break :blk failed;
        };
        var out = try j.obj(a, .{ .token = j.string(try token(a, s, e)), .warnings = try issues(a, k, warnings) });
        try addName(a, s, &out);
        try out.object.put(a, "entry", j.string(try a.dupe(u8, k)));
        if (j.get(args, "path")) |path| {
            try out.object.put(a, "value", try merge.at(a, doc, try j.text(path)));
        } else try out.object.put(a, "document", doc);
        return out;
    }
    fn edit(self: *Storage, session: anytype, a: A, op: S, args: V) !V {
        const preview = try boolArg(args, "preview", false);
        const batch = eq(op, "view.batch");
        const items = if (batch) try j.list(try j.field(args, "changes")) else (&args)[0..1];
        if (items.len == 0) return error.EmptyBatch;
        const env = try environment(session, try j.str(args, "space"));
        const Plan = struct { s: *Scenes, e: *Entry, key: V, p: ?*Page = null };
        const plans = try a.alloc(Plan, items.len);
        const prepared = try a.alloc(document.Prepared, items.len);
        var n: usize = 0;
        var live: usize = 0;
        defer for (prepared[0..live]) |*p| p.deinit();
        defer for (plans[0..n]) |plan| {
            if (plan.p) |p| p.release();
        };
        var rows = scenes.list(a);
        for (items) |item| {
            var key = try keyArgs(a, args, item);
            const s = try self.attached(session, a, key);
            const label_key = try chosen(s, item);
            const e = try s.entry(label_key);
            for (plans[0..n]) |prior| if (prior.e == e) return error.DuplicateView;
            if (!eq(try token(a, s, e), try j.str(item, "token"))) return error.StaleView;
            const before = try withEnv(a, e.page.value, env);
            const doc = if (eq(op, "view.write")) try j.field(item, "document") else try merge.patch(a, before, try j.field(item, "patches"));
            try documents.checkDepth(doc, 18);
            try ensureEnvironment(doc, env);
            if (try scenes.target(doc) != try scenes.target(before)) return error.ViewTargetMismatch;
            try key.object.put(a, "entry", j.string(label_key));
            plans[n] = .{ .s = s, .e = e, .key = key };
            n += 1;
            const warnings = if (eq(label_key, s.active)) e.warnings(a) else try document.parkedWarnings(session, a, s.slot, e.page.value);
            const allowed = try document.editable(a, before, doc, warnings);
            var check = try document.prepare(session, a, key, allowed, false);
            if (eq(label_key, s.active)) {
                prepared[live] = check;
                live += 1;
            } else {
                defer check.deinit();
                plans[n - 1].p = try Page.create(try scenes.bare(a, doc));
            }
            if (preview) try rows.array.append(try j.obj(a, .{ .document = doc, .preview = V{ .bool = true } }));
        }
        if (!preview) {
            try document.commit(session, prepared[0..live]);
            for (plans) |*plan| if (plan.p) |p| {
                plan.e.replace(p);
                plan.p = null;
                plan.s.dirty = true;
            };
            for (plans) |plan| {
                self.changedSlot(session, plan.s.slot);
                try rows.array.append(try self.read(session, a, plan.key));
            }
        }
        if (!batch) return rows.array.items[0];
        return j.obj(a, .{ .views = rows, .preview = V{ .bool = preview } });
    }

    fn manage(self: *Storage, session: anytype, a: A, op: S, args: V) !V {
        const s = try self.attached(session, a, args);
        if (eq(op, "view.entries")) return s.describe(a);
        const k = try entryName(args);
        if (eq(op, "view.store")) {
            const current = s.current().*;
            if (session.gestures.busy(s.slot).len != 0) return error.GestureInProgress;
            if (s.entries.contains(k)) return error.EntryExists;
            const id = try s.add(k, current.page.value);
            if (current.issues) |msg| (try s.entry(id)).issues = msg.retain();
            s.active = id;
            s.dirty = true;
            session.gestures.cancelSlot(s.slot);
            session.views.switched(s.slot);
        } else if (eq(op, "view.recall")) {
            _ = try self.applyEntry(session, a, args, s, k, (try s.entry(k)).page.value, .restore);
        } else if (eq(op, "view.forget")) {
            try s.forget(a, k);
        } else {
            const doc = s.current().page.value;
            if (try scenes.target(doc) != try scenes.target((try s.entry(k)).page.value)) return error.ViewTargetMismatch;
            try s.setBindings(try book.bind(a, s.bindings.value, doc, k, try boolArg(args, "via", false), try boolArg(args, "unbind", false)));
        }
        try s.publish(&self.files, session);
        var row = try session.views.call(session, a, "view.attach", try keyArgs(a, args, args));
        try addName(a, s, &row);
        try row.object.put(a, "active", j.string(try a.dupe(u8, s.active)));
        try row.object.put(a, "warnings", try issues(a, s.active, s.current().warnings(a)));
        return row;
    }

    // Called before Registry.update by both the window and the protocol.
    // Explicit fields override the recalled target, never the outgoing one.
    pub fn switchTarget(self: *Storage, session: anytype, a: A, args: V) !?u64 {
        const slot = try Slot.parseShared(args);
        const old = session.views.get(slot.space, slot.observer, slot.view_id) orelse return error.MissingView;
        const id = if (j.get(args, "id")) |v| try j.number(v) else old.id;
        if (id == old.id) {
            if (self.find(slot)) |s| if (s.current().issues != null) try document.checkUpdate(a, s.current().page.value, args, s.current().warnings(a));
            return null;
        }
        const space = session.spaces.get(slot.space) orelse return error.MissingSpace;
        var modifications = j.empty;
        _ = try old.edited(a, space.store.current(), &space.modules, args, &modifications);
        try session.gestures.checkAccess(slot, "view.update", args);
        const s = try self.ensure(session, a, slot);
        const query = try j.obj(a, .{ .target = j.int(id) });
        const k = try s.select(query, false);
        var next = if (k) |label_key| try j.clone(a, (try s.entry(label_key)).page.value) else try j.obj(a, .{
            .target = j.int(id),
            .states = j.empty,
            .editors = j.empty,
            .position = j.empty,
            .focus = try j.obj(a, .{ .path = j.string(""), .keys = scenes.list(a) }),
        });
        try next.object.put(a, "trail", scenes.list(a));
        for ([_]S{ "position", "focus" }) |field| if (j.get(args, field)) |v| {
            try next.object.put(a, field, v);
        };
        if (j.get(args, "states")) |states| {
            const map = next.object.getPtr("states") orelse return error.MissingField;
            for (states.object.keys(), states.object.values()) |key, val| try map.object.put(a, key, val);
        }
        const dest = k orelse try s.insert(a, next);
        errdefer if (k == null and !eq(dest, s.active)) {
            s.forget(a, dest) catch {};
        };
        _ = try self.applyEntry(session, a, args, s, dest, next, .retarget);
        return session.views.generation(slot.space, slot.observer, slot.view_id).?;
    }
    pub fn beforeNavigation(self: *Storage, session: anytype, a: A, args: V) !void {
        const slot = try Slot.parse(args);
        if (slot.shared and session.gestures.ticket == null) _ = try self.ensure(session, a, slot);
    }
    // A parent may have been independently edited or forgotten since this
    // visit. The saved occurrence still owns its return position. It may
    // write back only if the named entry still holds the same snapshot.
    fn unchangedParent(parent: V, trail: []const V) !bool {
        const top = trail[trail.len - 1];
        for ([_]S{ "target", "position", "focus", "states", "editor", "editors", "sources" }) |field| {
            if (!merge.equal(j.get(top, field) orelse .null, j.get(parent, field) orelse .null)) return false;
        }
        const prior = try j.list(try j.field(parent, "trail"));
        if (prior.len != trail.len - 1) return false;
        for (prior, trail[0..prior.len]) |x, y| if (!merge.equal(x, y)) return false;
        return true;
    }
    pub fn navigated(self: *Storage, session: anytype, a: A, op: S, args: V, reply: V) !void {
        const slot = try Slot.parse(args);
        if (!slot.shared or session.gestures.ticket != null or j.get(reply, "id") == null or try boolArg(reply, "ambiguous", false)) return;
        const s = self.find(slot) orelse return;
        const entering = eq(op, "nav.enter");
        const prev = s.current().*;
        if (entering) try session.navigation.markReturn(slot, s.active);
        var live = try document.captureSlot(session, a, slot);
        if (prev.issues != null) live = try document.preserve(a, prev.page.value, live, prev.warnings(a));
        const previous = try j.list(try j.field(prev.page.value, "trail"));
        var k: ?S = null;
        if (!entering and previous.len > 0) {
            if (j.get(previous[previous.len - 1], "returnEntry")) |v| if (s.entries.getKey(try j.text(v))) |saved| {
                if (try scenes.target((try s.entry(saved)).page.value) == try scenes.target(live)) k = saved;
            };
        }
        if (entering) {
            k = try s.select(live, true);
        } else if (k) |saved| {
            if (!try unchangedParent((try s.entry(saved)).page.value, previous)) k = null;
        }
        if (!entering) {
            const space = session.spaces.get(slot.space) orelse return error.MissingSpace;
            if (!try session.navigation.linkedTrail(slot, a, space.store.current(), &space.modules)) {
                // Ordinary back already restored the parked layer. Keep
                // its older broken steps available for further back calls.
                self.unbind(s);
                s.active = k orelse try s.insert(a, live);
                try s.capture(session);
                s.dirty = true;
                return;
            }
        }
        if (k) |dest| {
            const e = try s.entry(dest);
            var next = try j.copy(a, e.page.value);
            try next.object.put(a, "trail", try j.field(live, "trail"));
            if (!entering) {
                next = live;
            } else {
                if (try boolArg(reply, "mapped", false)) try next.object.put(a, "position", try j.field(live, "position"));
                if (j.get(reply, "selectionPath") != null) try next.object.put(a, "focus", try j.field(live, "focus"));
            }
            _ = try self.applyEntry(session, a, args, s, dest, next, .restore);
        } else {
            s.active = try s.insert(a, live);
            if (prev.issues != null) _ = try self.applyEntry(session, a, args, s, s.active, live, .restore);
        }
        s.dirty = true;
    }

    pub fn call(self: *Storage, session: anytype, a: A, op: S, args: V) anyerror!V {
        if (eq(op, "view.saved")) {
            const lock = unlocked(session);
            defer reacquire(session, lock);
            if (j.get(args, "name") != null) {
                const name = try nameOf(args);
                return j.obj(a, .{ .name = j.string(name), .document = try identity.parse(a, try self.files.read(session.io, session.home, a, name)) });
            }
            return j.obj(a, .{ .names = try self.files.list(session.io, session.home, a) });
        }
        if (eq(op, "view.flush")) {
            for (self.links.items) |s| try s.stage(&self.files, session);
            const lock = unlocked(session);
            defer reacquire(session, lock);
            try self.files.flush();
            return j.empty;
        }
        if (eq(op, "view.read")) return self.read(session, a, args);
        if (eq(op, "view.write") or eq(op, "view.patch") or eq(op, "view.batch")) return self.edit(session, a, op, args);
        if (eq(op, "view.entries") or eq(op, "view.store") or eq(op, "view.recall") or eq(op, "view.bind") or eq(op, "view.forget")) return self.manage(session, a, op, args);
        if (eq(op, "view.save")) return self.save(session, a, args);
        if (eq(op, "view.open")) return self.open(session, a, args);
        if (eq(op, "view.remember")) return self.remember(session, a, args);
        if (eq(op, "view.resume")) return self.resumeProfile(session, a, args);
        const closing = eq(op, "view.close");
        if (closing) {
            const slot = try Slot.parseShared(args);
            if (self.find(slot)) |s| {
                if (!session.views.attached(slot)) return error.ViewNotAttached;
                if (s.saving.len > 0) return error.ViewBusy;
                if (s.name.len != 0) {
                    try s.stage(&self.files, session);
                    try self.files.flushName(s.name);
                }
                const reply = try session.views.call(session, a, op, args);
                self.drop(s);
                return reply;
            }
        }
        var reply = try session.views.call(session, a, op, args);
        if (eq(op, "view.update")) self.changedSlot(session, try Slot.parseShared(args));
        if (eq(op, "view.list")) {
            for (reply.object.getPtr("views").?.array.items) |*row| try self.label(a, row);
        } else if (!closing) try self.label(a, &reply);
        return reply;
    }
};
