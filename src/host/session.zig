// All writers, including generated controls, enter through Session.call.
// Snapshots are borrowed from Store. Only request-owned maps are ever changed.
const std = @import("std");
pub const ui_schema = @import("validator/ui_schema.zig");
pub const view_types = @import("views/views.zig");
pub const monotonicNs = @import("evaluation/projection_cache.zig").clock;
pub const services = @import("registry/services.zig");
pub const ReadStamp = @import("editing/reads.zig").Stamp;
pub const demand = @import("playback/demand.zig");
pub const ObservationScheduler = @import("frontends/observation.zig").Scheduler;
pub const attach_ipc = @import("frontends/attach.zig");
pub const j = @import("values.zig");
pub const version = @import("version.zig");
pub const paths = @import("frontends/paths.zig");
pub const transport = @import("frontends/transport.zig");
pub const frame_stream = @import("playback/frame_stream.zig");
pub const playback = @import("playback/playback.zig");
pub const playback_sessions = @import("playback/play_sessions.zig");
pub const media = @import("delivery/media.zig");
pub const frames_api = @import("delivery/frames.zig");
pub const suspension = @import("execution/suspension.zig");
pub const choices = @import("registry/choices.zig");
pub const capabilities = @import("registry/capabilities.zig");
const catalog = @import("registry/catalog.zig");
const assets = @import("environment/assets.zig");
const env = @import("environment/environments.zig");
const jobs_api = @import("execution/jobs.zig");
const instances = @import("execution/instances.zig");
const pressure = @import("execution/pressure.zig");
const Transaction = @import("editing/transaction.zig").Transaction;
const Gestures = @import("editing/gestures.zig").Gestures;
const SavedViews = @import("views/storage.zig").Storage;
test {
    _ = @import("views/files.zig");
    _ = @import("views/book.zig");
}
const Warm = @import("playback/warm.zig").Warm;
pub const Snapshot = @import("environment/store.zig").Snapshot;
const Store = @import("environment/store.zig").Store;
pub const Modules = @import("registry/modules.zig").Modules;
pub const Installed = @import("registry/modules.zig").Installed;
const Library = @import("repository/packages.zig").Library;
pub const schema = @import("editing/schema.zig");
pub const constraint = schema.constraint;
pub const merge = @import("editing/merge.zig");
pub const patchValues = merge.patch;
const exec = @import("execution/execution.zig");
const Scope = @import("evaluation/evaluate.zig").Scope;
const Graph = @import("evaluation/evaluate.zig").Graph;
const V = j.V;
const A = j.A;
const S = j.S;
const eq = j.eq;
const field = j.field;
const str = j.str;
const cwd = std.Io.Dir.cwd;

/// One place where someone works. It has its own set of plugins, so two
/// environments may be open that use different versions of the same one.
pub const Space = struct {
    environment: S,
    store: Store,
    arena: std.heap.ArenaAllocator,
    modules: Modules,

    /// Borrowed only while the session gate is held and no edit is submitted.
    pub fn borrow(space: *const Space) *const Snapshot {
        return space.store.head;
    }

    pub fn history(space: *const Space) HistoryState {
        return .{ .can_undo = space.store.past.len != 0, .can_redo = space.store.future.len != 0 };
    }

    /// Someone could still come back to a revision that needs this plugin.
    pub fn holds(space: *const Space, name: S) bool {
        const st = &space.store;
        const packages = [_]*const @TypeOf(st.past){ &st.past, &st.future, &st.recent };
        if (j.get(j.get(st.current(), "packages").?, name) != null) return true;
        for (packages) |revisions| for (revisions.items[0..revisions.len]) |snapshot| {
            if (j.get(j.get(snapshot.value, "packages").?, name) != null) return true;
        };
        return false;
    }

    fn end(space: *Space) void {
        space.store.deinit();
        space.modules.deinit();
        space.arena.deinit();
    }
};

const layers = [_]S{ "Environments", "Packages", "Settings", "Downloads", "Cache" };
const root_mark = @import("repository/packages.zig").root_mark;

pub const HistoryState = struct { can_undo: bool, can_redo: bool };

pub const Session = struct {
    service_cache: services.Cache = .{},
    gate: ?*std.Io.Mutex = null,
    tracking: ?*@import("editing/reads.zig").Reads = null,
    io: std.Io,
    permanent: A,
    home: S,
    library: Library,
    /// The newest version of everything, for pages outside any space.
    modules: Modules,
    spaces: std.StringHashMapUnmanaged(*Space) = .empty,
    opening: std.StringHashMapUnmanaged(void) = .empty,
    opened: std.Io.Condition = .init,
    serial: usize = 0,
    jobs: jobs_api.Jobs = .{},
    gestures: Gestures = .{},
    views: @import("views/views.zig").Registry = .{},
    saved_views: SavedViews = .{},
    frames: frames_api.Store = .{},
    value_results: media.pages.Store = .{},
    navigation: @import("navigation/navigation.zig").Navigation = .{},
    repository: @import("repository/repository.zig").Manager = .{},
    playback_hub: playback_sessions.Hub = .{},
    raw_out: ?*media.Raw = null,
    render_cancel: ?*const std.atomic.Value(bool) = null,
    warm: Warm = .{},

    pub fn init(io: std.Io, permanent: A, home: S, runtime: S) !Session {
        if (!std.fs.path.isAbsolute(home) or !std.fs.path.isAbsolute(runtime)) return error.ExpectedAbsolutePath;
        for (layers) |layer| try cwd().createDirPath(io, try permanent.print("{s}/{s}", .{ home, layer }));
        const mark = try permanent.print("{s}/{s}", .{ home, root_mark.name });
        if (cwd().readFileAlloc(io, mark, permanent, .limited(4096))) |text| {
            const v = std.json.parseFromSliceLeaky(V, permanent, text, .{}) catch return error.UnknownRootFormat;
            if (!eq(str(v, "format") catch "", root_mark.format)) return error.UnknownRootFormat;
        } else |err| {
            if (err != error.FileNotFound) return err;
            try cwd().writeFile(io, .{ .sub_path = mark, .data = root_mark.text });
        }
        var library = try Library.init(io, home, runtime);
        errdefer library.deinit();
        for (library.broken.items) |b| std.log.warn("skipped {s} ({s}) {s}", .{ b.path, @errorName(b.err), b.detail });
        var detail: ?S = null;
        const modules = try library.compose(permanent, j.empty, &detail);
        instances.open();
        pressure.open();
        return .{ .io = io, .permanent = permanent, .home = home, .library = library, .modules = modules };
    }

    /// What the last failure said about itself, for code that works on a space
    /// without going through call().
    pub fn reason(self: *Session, space: S) S {
        return if (self.modules.diagnostic.len != 0) self.modules.diagnostic else self.modulesOf(space).diagnostic;
    }

    pub fn clearReason(self: *Session, space: S) void {
        self.modules.diagnostic = "";
        self.modulesOf(space).diagnostic = "";
    }

    /// The set that belongs to a space, or the newest one outside of any.
    pub fn modulesOf(self: *Session, space: S) *Modules {
        return if (self.spaces.get(space)) |s| &s.modules else &self.modules;
    }

    /// Read one immutable revision under the session gate. A subsequent call
    /// may publish another revision or close this space. Use pin across calls.
    pub fn borrow(self: *const Session, space: S) ?*const Snapshot {
        return (self.spaces.get(space) orelse return null).borrow();
    }

    /// Retain the exact revision and its indices across calls or threads.
    /// Acquire under the gate, release once when the reader is finished.
    pub fn pin(self: *const Session, space: S) ?*Snapshot {
        return (self.spaces.get(space) orelse return null).store.head.retain();
    }

    pub fn history(self: *const Session, space: S) ?HistoryState {
        return (self.spaces.get(space) orelse return null).history();
    }

    pub fn persistence(self: *const Session, a: A, space: S) !V {
        return (self.spaces.get(space) orelse return error.MissingSpace).store.persistence(a);
    }

    pub fn flushAll(self: *Session) !void {
        var it = self.spaces.valueIterator();
        while (it.next()) |slot| try slot.*.store.flush();
        try self.saved_views.flush(self);
    }
    pub fn viewChanged(self: *Session, slot: @import("views/slot.zig").Slot) void {
        self.saved_views.changedSlot(self, slot);
        // Native view commits can bypass coordinated() entirely. In particular
        // the next desktop frame must not be needed to make a mute audible.
        if (self.playback_hub.streams.count() != 0) self.playback_hub.publish(self);
    }
    pub fn disconnect(self: *Session, client: S) void {
        self.value_results.purge(null, client);
        self.views.disconnect(&self.gestures, client);
        self.gestures.disconnect(client);
        self.navigation.disconnect(client);
    }

    pub fn deinit(self: *Session) void {
        self.saved_views.deinit();
        self.views.deinit();
        self.service_cache.deinit();
        self.frames.deinit();
        self.value_results.deinit();
        self.repository.deinit();
        self.navigation.deinit();
        self.playback_hub.deinit();
        self.jobs.deinit();
        self.gestures.deinit();
        self.warm.deinit();
        var it = self.spaces.valueIterator();
        while (it.next()) |slot| slot.*.end();
        // Playback, jobs and warm states have finished. The final session
        // now releases idle instances while their code is still available.
        pressure.close();
        instances.close();
        self.modules.deinit();
        self.library.deinit();
    }

    /// Versions live side by side. The newest one serves new environments
    /// and open spaces that never used the plugin. The rest stay as they are.
    pub fn install(self: *Session, a: A, path: S) !V {
        if (!std.fs.path.isAbsolute(path)) return error.ExpectedAbsolutePath;
        errdefer if (self.modules.diagnostic.len == 0) {
            self.modules.diagnostic = self.permanent.dupe(u8, self.library.why.text) catch "";
        };
        const item = try self.library.open(path);
        defer item.release();
        return self.installPrepared(a, path, item);
    }

    /// The worker has finished checking the bytes. Update the sets only on
    /// the session owner, while no frame is borrowing package strings.
    pub fn installPrepared(self: *Session, a: A, path: S, item: *Installed) !V {
        const name = item.pkg.name;
        if (self.library.find(name, item.digest()) == null) {
            try self.modules.examine(item);
            const before = self.library.newest(name);
            const leads = if (before) |b| Library.newer({}, item, b) else true;
            // A newcomer has to fit what is here. An update may be the first of
            // several that belong together.
            if (leads) try if (before == null) self.modules.add(item) else self.modules.swap(item);
            errdefer if (leads) {
                if (before) |b| self.modules.swap(b) catch self.modules.drop(name) else self.modules.drop(name);
            };
            try self.library.publish(item, path);
            self.service_cache.deinit();
            if (leads) {
                var it = self.spaces.iterator();
                while (it.next()) |entry| if (!entry.value_ptr.*.holds(name)) self.use(entry.key_ptr.*, item) catch |err|
                    std.log.warn("{s} does not fit into {s} ({s})", .{ name, entry.key_ptr.*, @errorName(err) });
            }
        }
        return j.clone(a, item.pkg.manifest);
    }

    /// Change the version one space works with. The caller knows that nothing
    /// in it depends on the current one.
    pub fn use(self: *Session, key: S, item: *Installed) !void {
        const space = self.spaces.get(key).?;
        const existing = space.modules.installed(item.pkg.name);
        if (existing) |old| {
            if (eq(old.digest(), item.digest())) return;
            self.warm.close(key);
            try self.saved_views.releasePackage(self, key, item.pkg.name, false);
            self.gestures.release(key, item.pkg.name);
        }
        try space.modules.swap(item);
        if (existing != null) self.playback_hub.replaced(key, &space.modules, item.pkg.name);
    }

    /// Take a version off the disk and out of every set.
    pub fn discard(self: *Session, item: *Installed) !void {
        try item.reserveRemoval();
        errdefer item.cancelRemoval();
        // Import rollback is serialized across packages. Drain retired
        // objects after the entire rollback, outside the session gate.
        try self.discardReserved(item);
    }

    fn discardReserved(self: *Session, item: *Installed) !void {
        const name = item.pkg.name;
        const kept = item.retain();
        defer kept.release();
        try self.library.removeReserved(item);
        // Mark this exact version while publication is still serialized.
        // A later reinstall may create new objects with the same digest.
        instances.markRetired(item.pkg.sha256);
        self.service_cache.deinit();
        const next = self.library.newest(name);
        if (self.modules.installed(name) == kept) {
            if (next) |n| self.modules.swap(n) catch self.modules.drop(name) else self.modules.drop(name);
        }
        var it = self.spaces.iterator();
        while (it.next()) |entry| {
            const set = &entry.value_ptr.*.modules;
            if (set.installed(name) != kept) continue;
            if (next) |n| set.swap(n) catch set.drop(name) else set.drop(name);
            self.playback_hub.replaced(entry.key_ptr.*, set, name);
        }
    }

    fn collectRetired(self: *Session) void {
        if (self.gate) |gate| gate.unlock(self.io);
        defer if (self.gate) |gate| gate.lockUncancelable(self.io);
        _ = instances.collectRetired();
    }

    fn occupiedBy(a: A, space: *const Space, key: S, suffix: S) !S {
        if (space.environment.len == 0) return a.print("临时空间 {s}{s}", .{ key, suffix });
        return a.print("环境「{s}」 · 空间 {s}{s}", .{ space.environment, key, suffix });
    }

    /// Like install, called under the session gate. Instance cleanup may
    /// temporarily release the gate after the library update is complete.
    pub fn uninstall(self: *Session, a: A, args: V, detail: *?S) !V {
        const name = try str(args, "plugin");
        const wanted = if (j.get(args, "digest")) |d| try j.text(d) else "";
        const force = j.get(args, "force") orelse V{ .bool = false };
        if (force != .bool) return error.ExpectedBoolean;
        var targets: std.ArrayList(*Installed) = .empty;
        for (self.library.all(name)) |item| if (std.mem.startsWith(u8, item.digest(), wanted)) try targets.append(a, item);
        if (targets.items.len == 0) {
            detail.* = try a.print("{s}: missing package", .{name});
            return error.MissingPackage;
        }
        for (targets.items) |item| {
            if (self.jobs.uses(name, item.digest())) return error.PackageInJob;
            var it = self.spaces.iterator();
            while (it.next()) |entry| {
                const space = entry.value_ptr.*;
                const st = &space.store;
                if (pinned(st.current(), name, item)) {
                    detail.* = try occupiedBy(a, space, entry.key_ptr.*, "");
                    return error.PackageInUse;
                }
                inline for (.{ st.past, st.future }) |revisions| for (revisions.items[0..revisions.len]) |snapshot| {
                    if (pinned(snapshot.value, name, item)) {
                        detail.* = try occupiedBy(a, space, entry.key_ptr.*, " 的撤销或重做记录");
                        return error.PackageInHistory;
                    }
                };
            }
        }
        // Closed environments keep their pin and simply lack the content
        // until it comes back. That should not happen by accident.
        if (!force.bool) {
            var users: std.ArrayList(S) = .empty;
            for (targets.items) |item| for (try env.users(self, a, name, item.digest())) |user| try users.append(a, user);
            if (users.items.len != 0) {
                detail.* = try std.mem.join(a, "、", users.items);
                return error.PackageInEnvironments;
            }
        }
        try self.flushAll();
        // Reserve the complete selection before removing any version. A
        // worker can be opening a file outside the session gate right now.
        var reserved: usize = 0;
        var removed: usize = 0;
        // Also drain the successfully removed prefix if a later deletion fails.
        defer if (removed != 0) self.collectRetired();
        defer for (targets.items[removed..reserved]) |item| item.cancelRemoval();
        for (targets.items) |item| {
            item.reserveRemoval() catch |err| {
                detail.* = try a.print("计算或界面正在读取 {s}@{s} 的附件，请稍后重试", .{ name, item.digest()[0..8] });
                return err;
            };
            reserved += 1;
        }
        self.warm.clear();
        try self.saved_views.releasePackage(self, null, name, false);
        self.gestures.remove(name);
        for (targets.items) |item| {
            try self.discardReserved(item);
            removed += 1;
        }
        return j.empty;
    }

    fn pinned(snapshot: V, name: S, item: *Installed) bool {
        const digest = j.get(j.get(snapshot, "packages") orelse return false, name) orelse return false;
        return digest == .string and eq(digest.string, item.digest());
    }

    /// Every version on disk, who uses it, and what could not be read.
    fn shelf(self: *Session, a: A) !V {
        var items = std.json.Array.init(a);
        for (self.library.versions.values()) |list| for (list.items, 0..) |item, i| {
            var names = std.json.Array.init(a);
            for (try env.users(self, a, item.pkg.name, item.digest())) |user| try names.append(j.string(user));
            try items.append(try j.obj(a, .{
                .name = j.string(try a.dupe(u8, item.pkg.name)),
                .title = j.string(try a.dupe(u8, try str(item.pkg.manifest, "title"))),
                .release = j.int(item.release_number),
                .digest = j.string(try a.dupe(u8, item.digest())),
                .size = j.int(@intCast(item.size)),
                .files = j.int(@intCast(item.files.len)),
                .newest = V{ .bool = i == 0 },
                .enabled = V{ .bool = self.library.enabled(item.pkg.name) },
                .hasEntry = V{ .bool = self.library.hasEntry(item.pkg.name) },
                .environments = V{ .array = names },
            }));
        };
        std.mem.sort(V, items.items, {}, byShelf);
        var broken = std.json.Array.init(a);
        for (self.library.broken.items) |b| try broken.append(try j.obj(a, .{
            .path = j.string(b.path[self.home.len + 1 ..]),
            .err = j.string(@errorName(b.err)),
            .message = j.string(b.detail),
        }));
        return j.obj(a, .{ .packages = V{ .array = items }, .broken = V{ .array = broken } });
    }

    fn byShelf(_: void, x: V, y: V) bool {
        const one = x.object.get("name").?.string;
        const other = y.object.get("name").?.string;
        if (!eq(one, other)) return std.mem.lessThan(u8, one, other);
        return x.object.get("release").?.integer > y.object.get("release").?.integer;
    }

    /// A public open and a private read of a closed environment contend only
    /// on this name. Never wait for one while holding the session gate.
    pub fn openedSpace(self: *Session, name: S) ?S {
        if (self.gate) |gate| while (self.opening.contains(name)) {
            self.opened.waitUncancelable(self.io, gate);
        };
        var it = self.spaces.iterator();
        while (it.next()) |entry| if (eq(entry.value_ptr.*.environment, name)) return entry.key_ptr.*;
        return null;
    }

    pub fn reserveName(self: *Session, name: S) !void {
        if (self.gate != null) try self.opening.putNoClobber(self.permanent, name, {});
    }

    pub fn releaseName(self: *Session, name: S) void {
        if (self.gate != null) {
            _ = self.opening.remove(name);
            self.opened.broadcast(self.io);
        }
    }

    fn open(self: *Session, a: A, op: S, requested: S, detail: *?S) !V {
        try env.validName(requested);
        const name = try a.dupe(u8, requested);
        const dir = try a.print("{s}/Environments/{s}", .{ self.home, name });
        if (eq(op, "env.create")) {
            try cwd().createDir(self.io, dir, .default_dir);
            errdefer cwd().deleteDir(self.io, dir) catch {};
            var store = try Store.create(self.io, std.heap.page_allocator, dir);
            store.deinit();
            return j.empty;
        }
        if (self.openedSpace(name)) |key| return j.obj(a, .{ .space = j.string(key) });
        try self.reserveName(name);
        defer self.releaseName(name);
        // Hold only the environment's name and writer lock during cold I/O.
        const io = self.io;
        var store = block: {
            if (self.gate) |gate| gate.unlock(io);
            defer if (self.gate) |gate| gate.lockUncancelable(io);
            break :block try Store.open(io, std.heap.page_allocator, dir, .{ .a = a, .detail = detail });
        };
        errdefer store.deinit();
        // A fresh open must check every validator. Keep the evidence for
        // the first edit, even though the registry gets rebuilt below.
        const validation = try Modules.Validation.create();
        defer validation.release();
        const required = try env.verifyClosed(self, a, &store, dir, &.{}, detail, validation);
        // Rebuild the editable registry from today's inventory. Another
        // connection might have installed or removed an unrelated package.
        var arena = std.heap.ArenaAllocator.init(std.heap.page_allocator);
        errdefer arena.deinit();
        var modules = try self.setFor(a, &arena, required, detail);
        errdefer modules.deinit();
        modules.validation = validation.retain();
        if (try env.twin(self, a, name, store.id.?)) try store.renew();
        if (store.edited) try store.adopt(required, true);
        return self.attach(a, name, store, arena, modules);
    }

    /// The plugins for one environment. Messages have to outlive the set.
    pub fn setFor(self: *Session, a: A, arena: *std.heap.ArenaAllocator, pins: V, detail: *?S) !Modules {
        var why: ?S = null;
        return self.library.compose(arena.allocator(), pins, &why) catch |err| {
            if (why) |text| detail.* = try a.dupe(u8, text);
            return err;
        };
    }

    pub fn blank(self: *Session, a: A, detail: *?S) !V {
        var temporary = try Store.blank(std.heap.page_allocator);
        errdefer temporary.deinit();
        var arena = std.heap.ArenaAllocator.init(std.heap.page_allocator);
        errdefer arena.deinit();
        var modules = try self.setFor(a, &arena, j.empty, detail);
        errdefer modules.deinit();
        modules.validation = try Modules.Validation.create();
        return self.attach(a, "", temporary, arena, modules);
    }

    fn attach(self: *Session, a: A, name: S, store: Store, arena: std.heap.ArenaAllocator, modules: Modules) !V {
        self.serial += 1;
        const k = try self.permanent.print("s{d}", .{self.serial});
        const p = try self.permanent.create(Space);
        p.* = .{ .environment = try self.permanent.dupe(u8, name), .store = store, .arena = arena, .modules = modules };
        // The set allocates from the arena where it lies now.
        p.modules.a = p.arena.allocator();
        p.modules.results = try @import("evaluation/projection_cache.zig").Cache.create();
        errdefer if (p.modules.results) |cache| cache.release();
        const result = try j.obj(a, .{ .space = j.string(k) });
        try self.spaces.put(self.permanent, k, p);
        return result;
    }

    pub fn raw(self: *Session, a: A, args: V, detail: *?S, out: *media.Raw) !V {
        return self.rawOperation(a, if (j.get(args, "job") != null) "job.observe" else "observe", args, detail, out);
    }

    pub fn rawOperation(self: *Session, a: A, op: S, args: V, detail: *?S, out: *media.Raw) !V {
        if (self.gate != null) return self.coordinated(a, op, args, detail, out, null);
        const previous = self.raw_out;
        self.raw_out = out;
        defer self.raw_out = previous;
        return self.call(a, op, args, detail);
    }

    pub fn dispatch(ctx: *anyopaque, a: A, op: S, args: V, _: ?transport.Connection) anyerror!V {
        const self: *Session = @ptrCast(@alignCast(ctx));
        var detail: ?S = null;
        self.repository.pump(self);
        return self.external(a, op, args, &detail, null) catch |err| {
            const info = detail orelse self.modules.diagnostic;
            return j.obj(a, .{ .err = j.string(@errorName(err)), .message = j.string(try a.print("{s} {s} {s}", .{ op, @errorName(err), info })) });
        };
    }

    /// All external consumers, whether attached to a window or standalone,
    /// see the same detached pixels. No encoder, file write or stream I/O
    /// holds the session gate. In particular a stale calculation cannot
    /// publish a frame or touch a destination file before its read checks.
    fn external(self: *Session, a: A, op: S, args: V, detail: *?S, cancelled: ?*const std.atomic.Value(bool)) anyerror!V {
        const frame_op = std.mem.startsWith(u8, op, "frame.");
        const trial = eq(op, "transaction") and j.get(args, "target") != null;
        if (!frame_op and !eq(op, "observe") and !eq(op, "job.observe") and !eq(op, "preview") and !trial)
            return self.coordinated(a, op, args, detail, null, cancelled);
        if (eq(op, "observe")) _ = try demand.Request.parse(args);
        const timer = @import("evaluation/projection_cache.zig");
        const timed = transport.timing(op);
        const begin = if (timed) timer.clock() else 0;
        const key = try j.str(args, "space");
        if (!self.spaces.contains(key)) return error.MissingSpace;
        if (eq(op, "frame.show")) return error.NoDesktop;
        if (eq(op, "frame.watch")) return self.frames.call(a, self.codecs(detail), op, args);
        const epoch = self.frames.mark(key);
        var pixels: media.Raw = .{};
        defer pixels.deinit();
        var result: V = j.empty;
        if (!frame_op) {
            if (self.gate != null) {
                result = try self.coordinated(a, op, args, detail, &pixels, cancelled);
            } else {
                const previous = self.raw_out;
                self.raw_out = &pixels;
                defer self.raw_out = previous;
                result = try self.coordinated(a, op, args, detail, null, cancelled);
            }
        }
        const mid = if (timed and !frame_op) timer.clock() else begin;
        if (self.gate) |lock| lock.unlock(self.io);
        defer if (self.gate) |lock| lock.lockUncancelable(self.io);
        if (frame_op) {
            result = try self.frames.call(a, self.codecs(detail), op, args);
        } else {
            const sample = if (trial) result.object.getPtr("sample") orelse return error.MissingField else &result;
            if (pixels.original) |original| {
                const comparison = sample.object.getPtr("comparison") orelse return error.MissingField;
                const before = comparison.object.getPtr("original") orelse return error.MissingField;
                try self.deliver(a, args, before, original, epoch, detail);
            }
            try self.deliver(a, args, sample, &pixels, epoch, detail);
        }
        if (timed) {
            const end = timer.clock();
            std.debug.print("CT_SESSION {{\"observe_ns\":{d},\"delivery_ns\":{d},\"total_ns\":{d}}}\n", .{ mid -| begin, end -| mid, end -| begin });
        }
        return result;
    }

    fn codecs(self: *Session, detail: *?S) media.Codecs {
        return .{
            .modules = &self.modules,
            .detail = detail,
            .shared = .{ .gate = self.gate, .io = self.io, .cache = &self.service_cache },
        };
    }

    /// Runs only after validation, outside the shared gate. Borrowed audio
    /// and byte slices are consumed before the owning observation is released.
    pub fn deliver(self: *Session, a: A, args: V, result: *V, pixels: *const media.Raw, epoch: u64, detail: *?S) !void {
        if (pixels.document) |doc| {
            if (self.gate) |lock| lock.lockUncancelable(self.io);
            defer if (self.gate) |lock| lock.unlock(self.io);
            if (!self.spaces.contains(try j.str(args, "space"))) return error.MissingSpace;
            return self.value_results.publish(a, args, result, doc);
        }
        if (pixels.audio) |sound| try result.object.put(a, "audio", try self.codecs(detail).audio(a, sound));
        if (pixels.bytes) |bytes| try result.object.put(a, "bytes", try media.base64(a, bytes));
        if (pixels.image) |img| {
            try self.frames.capture(a, self.codecs(detail), args, result, img, epoch);
        } else if (j.get(args, "delivery") != null) return error.ExpectedImage;
    }

    /// Caller supplies its own arena. No pointer in the response borrows
    /// live settings, mutable tables or a revision after the lock is released.
    pub fn background(self: *Session, a: A, op: S, args: V, detail: *?S, out: ?*media.Raw, cancelled: ?*const std.atomic.Value(bool)) anyerror!V {
        const gate = self.gate orelse return error.NoCoordinator;
        gate.lockUncancelable(self.io);
        defer gate.unlock(self.io);
        self.repository.pump(self);
        const result = (if (out == null) self.external(a, op, args, detail, cancelled) else self.coordinated(a, op, args, detail, out, cancelled)) catch |err| {
            detail.* = try a.dupe(u8, detail.* orelse self.modules.diagnostic);
            return err;
        };
        return if (eq(op, "service.call") or runtimeOperation(op) or exec.handles(op) or std.mem.startsWith(u8, op, "frame.") or (eq(op, "read") and j.get(args, "references") != null)) result else try j.clone(a, result);
    }

    /// Native organizer jobs have no authority to attach or close a space.
    /// Keep them off the public operation table.
    pub fn organize(self: *Session, a: A, op: S, args: V, detail: *?S, cancelled: ?*const std.atomic.Value(bool)) anyerror!V {
        const gate = self.gate orelse return error.NoCoordinator;
        gate.lockUncancelable(self.io);
        defer gate.unlock(self.io);
        detail.* = null;
        const result = env.organize(self, a, op, args, detail, cancelled) catch |err| {
            if (detail.*) |text| detail.* = try a.dupe(u8, text);
            return err;
        };
        if (eq(op, "organize.copy") and self.playback_hub.streams.count() != 0) self.playback_hub.publish(self);
        return result;
    }

    pub fn call(self: *Session, a: A, op: S, args: V, detail: *?S) anyerror!V {
        // Publish only in the owning session, never a worker's temporary branch.
        if (self.raw_out == null and eq(op, "observe") and j.get(args, "valueRange") != null)
            return self.external(a, op, args, detail, null);
        return self.coordinated(a, op, args, detail, null, null);
    }

    fn runtimeOperation(op: S) bool {
        return eq(op, "runtime.resources") or eq(op, "runtime.trim");
    }

    /// Process resources have no target space, view, or revision. Copy the
    /// pool snapshot into the request arena outside the shared session gate.
    fn resources(self: *Session, a: A, args: V, trim: bool) !V {
        const mode = try pressure.parse(args, trim);
        const page = try pressure.page(args, trim);
        const device_trim = trim and mode != .warning and self.playback_hub.trimDevice();
        var result = report: {
            if (self.gate) |gate| gate.unlock(self.io);
            defer if (self.gate) |gate| gate.lockUncancelable(self.io);
            const changes = if (trim) pressure.reclaim(mode) else pressure.Result{};
            var reply = try instances.report(a, page);
            try reply.object.put(a, "pressure", try pressure.report(a));
            // These counters may outlive both the requesting view and the
            // instance that allocated a block. Read them without the gate.
            const cache_usage = @import("evaluation/projection_cache.zig").summary();
            var cache_stats = j.empty;
            inline for (@typeInfo(@TypeOf(cache_usage)).@"struct".field_names) |meter| {
                const n = @min(@field(cache_usage, meter), std.math.maxInt(i64));
                try cache_stats.object.put(a, meter, j.int(@intCast(n)));
            }
            try reply.object.put(a, "cache", cache_stats);
            if (trim) {
                try changes.append(a, &reply);
                try reply.object.put(a, "deviceTrimRequested", .{ .bool = device_trim });
            }
            break :report reply;
        };
        try result.object.put(a, "device", try self.playback_hub.deviceReport(a));
        return result;
    }

    fn coordinated(self: *Session, a: A, op: S, input: V, detail: *?S, out: ?*media.Raw, cancelled: ?*const std.atomic.Value(bool)) anyerror!V {
        detail.* = null;
        if (runtimeOperation(op)) return self.resources(a, input, eq(op, "runtime.trim"));
        if (eq(op, "value.read") or eq(op, "value.release")) return self.value_results.call(a, op, input);
        // A view edit can change a monitored signal without touching the CUT.
        // Publish only after the complete operation, including restore/close.
        if (std.mem.startsWith(u8, op, "view.")) {
            const reply = try self.saved_views.call(self, a, op, input);
            if (self.playback_hub.streams.count() != 0) self.playback_hub.publish(self);
            return reply;
        }
        const args = try self.views.route(self, a, op, input);
        if (eq(op, "service.list")) return services.list(&self.modules, a, args);
        if (eq(op, "service.call")) return services.dispatch(self, a, args, detail);
        const key = if (j.get(args, "space")) |k| (if (k == .string) k.string else "") else "";
        self.clearReason(key);
        const watching = self.views.entries.count() != 0;
        const prior = if (watching) if (self.spaces.get(key)) |s| (try field(s.store.current(), "revision")).integer else null else null;
        const navigation_change = eq(op, "nav.enter") or eq(op, "nav.back");
        if (navigation_change) try self.saved_views.beforeNavigation(self, a, args);
        const reply = (if (self.gate != null and (exec.handles(op) or (eq(op, "read") and j.get(args, "references") != null)))
            exec.run(self, a, op, args, detail, out, cancelled)
        else if (self.gate != null and std.mem.startsWith(u8, op, "playback."))
            self.playback_hub.background(self, a, op, args)
        else
            self.perform(a, op, args, detail)) catch |err| {
            self.modules.diagnostic = self.reason(key);
            return err;
        };
        if (navigation_change) try self.saved_views.navigated(self, a, op, args, reply);
        if (prior) |rev| if (self.spaces.get(key)) |s| {
            const work_changed = rev != (try field(s.store.current(), "revision")).integer;
            if (work_changed or eq(op, "nav.back"))
                self.views.prune(a, key, s.store.current(), s.store.head, self);
            if (self.saved_views.links.items.len != 0) {
                if (work_changed) {
                    self.saved_views.changed(self, key);
                } else if (eq(op, "view") or eq(op, "nav.enter") or eq(op, "nav.clear") or eq(op, "nav.back") or
                    (eq(op, "pointer") and eq(j.str(args, "phase") catch "", "up")))
                {
                    self.saved_views.changedSlot(self, try @import("views/slot.zig").Slot.parseShared(args));
                }
            }
        };
        if (self.playback_hub.streams.count() != 0) self.playback_hub.publish(self);
        return reply;
    }
    fn perform(self: *Session, a: A, op: S, args: V, detail: *?S) anyerror!V {
        detail.* = null;
        if (std.mem.startsWith(u8, op, "repository.") or std.mem.startsWith(u8, op, "download."))
            return self.repository.call(self, a, op, args, detail);
        if (eq(op, "plugin.set")) return @import("registry/availability.zig").call(self, a, args);
        if (std.mem.startsWith(u8, op, "playback.")) return self.playback_hub.call(self, a, op, args);
        if (eq(op, "install")) return self.install(a, try str(args, "path"));
        if (eq(op, "open") or eq(op, "env.create")) return self.open(a, op, try str(args, "environment"), detail);
        if (eq(op, "blank")) return self.blank(a, detail);
        if (std.mem.startsWith(u8, op, "env.") or std.mem.startsWith(u8, op, "folder.")) {
            errdefer if (eq(op, "env.import")) self.collectRetired();
            return env.call(self, a, op, args, detail);
        }
        if (eq(op, "plugins")) return j.obj(a, .{ .plugins = try (if (j.get(args, "space")) |k| self.modulesOf(try j.text(k)) else &self.modules).all(a) });
        if (eq(op, "library")) return self.shelf(a);
        if (eq(op, "uninstall")) return self.uninstall(a, args, detail);
        if (eq(op, "discover")) {
            const set = if (j.get(args, "space")) |k| self.modulesOf(try j.text(k)) else &self.modules;
            const m = set.manifest(try str(args, "plugin")) orelse return error.MissingPackage;
            var plugins = std.json.Array.init(a);
            try plugins.append(m);
            return j.obj(a, .{ .plugins = V{ .array = plugins } });
        }
        const k = try str(args, "space");
        const space = self.spaces.get(k) orelse return error.MissingSpace;
        if (eq(op, "close")) {
            try space.store.flush();
            try self.saved_views.closeSpace(self, k);
            self.playback_hub.close(k);
            self.jobs.close(k);
            self.navigation.close(k);
            self.gestures.close(k);
            self.views.close(k);
            self.frames.close(k);
            self.value_results.purge(k, null);
            self.warm.close(k);
            space.end();
            _ = self.spaces.remove(k);
            return j.empty;
        }
        const store = &space.store;
        const modules = &space.modules;
        const snap = store.current();
        const revision = try field(snap, "revision");
        if (eq(op, "runtime.prepare") or std.mem.startsWith(u8, op, "job.")) return self.jobs.call(self, a, op, args, detail);
        if (std.mem.startsWith(u8, op, "nav.")) return self.navigation.call(self, a, op, args, detail);
        if (eq(op, "locate")) return @import("navigation/locate.zig").call(self, a, args, detail);
        if (eq(op, "candidates")) return choices.response(a, store.head, modules, &self.gestures, args, detail);
        if (eq(op, "catalog")) return catalog.response(a, snap, modules, args, store.head);
        if (eq(op, "assets")) return assets.list(a, snap);
        if (eq(op, "asset.export")) {
            // Export is an irrevocable read of this particular snapshot.
            // Completion never retries the write against a newer revision.
            const source_head = store.head.retain();
            defer source_head.release();
            const params = try j.clone(a, args);
            const io = self.io;
            if (self.gate) |lock| lock.unlock(io);
            defer if (self.gate) |lock| lock.lockUncancelable(io);
            return assets.exportFile(io, a, source_head.value, params);
        }
        if (eq(op, "editors")) {
            const target = try j.comp(a, snap, try j.id(try field(args, "id")));
            const where: Modules.Presentation = if (j.get(args, "slot")) |slot| .{ .slot = try j.text(slot) } else .all;
            return j.obj(a, .{ .editors = try modules.selectEditors(a, try str(target, "plugin"), where) });
        }
        if (eq(op, "view") or eq(op, "pointer")) return self.gestures.call(self, a, op, args, detail);
        if (eq(op, "state")) {
            var state = try j.copy(a, snap);
            try state.object.put(a, "view", try self.gestures.currentView(a, args, modules, store.head, &self.views));
            try state.object.put(a, "assets", try assets.metadata(a, snap));
            try state.object.put(a, "space", j.string(k));
            try state.object.put(a, "environment", j.string(space.environment));
            const available = space.history();
            try state.object.put(a, "canUndo", .{ .bool = available.can_undo });
            try state.object.put(a, "canRedo", .{ .bool = available.can_redo });
            return state;
        }
        const rev = if (j.get(args, "revision")) |r| try j.number(r) else revision.integer;
        const basis = try store.snapshotAt(rev);
        if (eq(op, "impact") or eq(op, "capabilities")) {
            if (rev != revision.integer) return error.StaleRevision;
            return @import("editing/impact.zig").query(a, modules, snap, op, args);
        }
        if (eq(op, "graph.references")) {
            if (rev != revision.integer) return error.StaleRevision;
            return schema.occurrences(a, modules, snap, try j.id(try field(args, "id")));
        }
        if (eq(op, "read") or eq(op, "observe")) {
            if (rev != revision.integer) return error.StaleRevision;
            const id = try j.id(try field(args, "id"));
            if (eq(op, "read")) {
                const target = try j.comp(a, snap, id);
                const values = try field(target, "values");
                const path = if (j.get(args, "path")) |p| try j.text(p) else "";
                const meta = j.get(args, "metadataOnly") orelse V{ .bool = false };
                if (meta != .bool) return error.ExpectedBoolean;
                if (meta.bool and path.len != 0) return error.InvalidPath;
                var answer = if (meta.bool)
                    try j.obj(a, .{ .revision = revision, .id = j.int(id), .title = try field(target, "title"), .plugin = try field(target, "plugin") })
                else blk: {
                    const result = try merge.resolve(a, values, path, store.head.rowIndexById(id));
                    break :blk try j.obj(a, .{ .revision = revision, .id = j.int(id), .path = j.string(path), .stablePath = j.string(result.stable), .value = result.value });
                };
                if (j.get(args, "references")) |flag| {
                    if (flag != .bool) return error.ExpectedBoolean;
                    if (flag.bool) try answer.object.put(a, "references", try schema.occurrences(a, modules, snap, id));
                }
                return answer;
            }
            var g = Graph{ .a = a, .modules = modules, .snapshot = snap, .pinned = store.head, .detail = detail };
            defer g.deinit();
            g.raw = self.raw_out;
            g.cancel = self.render_cancel;
            const ed = if (j.get(args, "editor")) |v| try j.text(v) else "";
            if (j.get(args, "appearance")) |value| {
                const appearance = try j.text(value);
                if (ed.len == 0 or (!eq(appearance, "light") and !eq(appearance, "dark"))) return error.InvalidAppearance;
            }
            const player = if (j.get(args, "player")) |v| try j.text(v) else "";
            const ranged = j.get(args, "valueRange") != null;
            if (ranged) _ = try media.pages.Range.parse(args);
            const temp = j.get(args, "preview") orelse V{ .bool = false };
            if (temp != .bool) return error.ExpectedBoolean;
            if (ed.len > 0 and player.len > 0) return error.AmbiguousPresentation;
            if (ed.len > 0 or temp.bool) return self.gestures.call(self, a, op, args, detail);
            const request = j.get(args, "request") orelse j.empty;
            // People scrub and agents step through the same few pictures.
            // Decoders stay open between them, see warm.zig.
            if (self.tracking) |r| g.scope = Scope.tracking(r);
            try g.measure(args);
            g.warm = self.warm.lane(k);
            errdefer if (g.warm) |lane| lane.clear();
            var seen = try if (player.len > 0) g.play(id, request, player) else g.observation(id, request);
            if (ranged) {
                // Serialize the borrowed value once, before detaching metadata
                // from the evaluation arena. The returned page owns no graph.
                const value = j.get(seen, "value") orelse return error.ExpectedValue;
                const raw_result = self.raw_out orelse return error.NoCoordinator;
                raw_result.document = try media.pages.Document.render(value, self.render_cancel);
                _ = seen.object.orderedRemove("value");
            }
            if (g.warm) |lane| lane.finish(&g.pool, store.head, g.snapshot);
            return seen;
        }
        if (eq(op, "undo") or eq(op, "redo")) {
            if (rev != revision.integer) return error.StaleRevision;
            if (eq(op, "undo")) try store.undo() else try store.redo();
            self.gestures.prune(k, store.current());
            return j.obj(a, .{ .revision = try field(store.current(), "revision") });
        }
        const receipt = try self.transaction(space).apply(a, op, args, basis, detail);
        if (eq(op, "delete")) self.gestures.prune(k, store.current());
        return receipt;
    }

    fn transaction(self: *Session, space: *Space) Transaction {
        return .{
            .io = self.io,
            .store = &space.store,
            .modules = &space.modules,
            .tracking = self.tracking,
            .raw_out = self.raw_out,
            .render_cancel = self.render_cancel,
        };
    }

    pub fn jobResult(self: *Session, a: A, space: S, basis: *const Snapshot, id: i64, values: V, outputs: []const jobs_api.Output, op: S, args: V, detail: *?S) !V {
        const instance = self.spaces.get(space) orelse return error.MissingSpace;
        return self.transaction(instance).jobResult(a, basis, id, values, outputs, op, args, detail);
    }
};

pub fn cli(init: std.process.Init, args: []const S) !bool {
    if (args.len == 2 and eq(args[1], "--version")) {
        try std.Io.File.stdout().writeStreamingAll(init.io, version.banner);
        return true;
    }
    if (args.len >= 2 and eq(args[1], "frontend")) {
        // A standalone frontend invokes a service without creating a Session.
        instances.open();
        defer instances.close();
        pressure.open();
        defer pressure.close();
        try @import("frontends/native_frontend.zig").launch(init, args[2..]);
        return true;
    }
    if (args.len < 2) return false;
    const owner = eq(args[1], "serve");
    const mcp = eq(args[1], "mcp");
    if (!owner and !mcp and !eq(args[1], "run")) return false;
    const isolated = args.len == 3 and eq(args[2], "--isolated");
    const attached = args.len == 3 and eq(args[2], "--attach");
    if (args.len != 2 and (owner or (!isolated and !attached))) return error.InvalidMode;
    const home = try paths.profile(init);
    if (attached or (mcp and !isolated)) {
        if (attach_ipc.connect(home, if (mcp) .mcp else .run)) |_| return true else |e| if (attached or e != error.DesktopUnavailable) return e;
    }
    var session = try Session.init(init.io, init.arena.allocator(), home, try paths.runtime(init));
    defer session.deinit();
    const result = if (owner) @import("frontends/runtime_owner.zig").serve(&session) else transport.serve(mcp, &session, Session.dispatch);
    try session.flushAll();
    try result;
    return true;
}

pub const viewBindings = @import("views/bindings.zig");
