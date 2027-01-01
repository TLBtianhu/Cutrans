//! What lies in Packages: every version of every plugin, each in a folder of
//! its own, with a receipt that was written last. A folder without one was
//! never finished or is already on its way out. Spaces take from here what
//! their environment asks for, see Modules.compose().
const std = @import("std");
const builtin = @import("builtin");
const j = @import("../values.zig");
const modules = @import("../registry/modules.zig");
const Preferences = @import("../registry/availability.zig").Preferences;
const assets = @import("../environment/assets.zig");
const Compiler = modules.Compiler;
const Installed = modules.Installed;
const Modules = modules.Modules;
const A = std.mem.Allocator;
const S = []const u8;
const V = j.V;
const Dir = std.Io.Dir;
const cwd = Dir.cwd;
const eq = j.eq;
const heap = std.heap.c_allocator;
const receipt = "package.json";

/// Marks a big folder, whole or a small one made for a handover.
pub const root_mark = struct {
    pub const name = "root.json";
    pub const format = "cutrans.root/1";
    pub const text = "{\n \"format\": \"" ++ format ++ "\"\n}\n";
};
const limit: std.Io.Limit = .limited(256 * 1024 * 1024);

/// A folder that is there but cannot be used. The others still work.
pub const Broken = struct { path: S, err: anyerror, detail: S };

const Versions = std.ArrayList(*Installed);

fn sha(bytes: S) [64]u8 {
    return assets.digest(bytes);
}

/// The manifest and code speak for themselves. Attached files join in, in
/// the order of their names, so that any change makes another version.
fn wholeDigest(archive: S, attached: []const S) [64]u8 {
    if (attached.len == 0) return archive[0..64].*;
    var h = std.crypto.hash.sha2.Sha256.init(.{});
    h.update(archive);
    for (attached) |one| h.update(one);
    return std.fmt.bytesToHex(h.finalResult(), .lower);
}

fn fileDigest(io: std.Io, dir: Dir, path: S) ![64]u8 {
    const file = try dir.openFile(io, path, .{ .follow_symlinks = false });
    defer file.close(io);
    const size: usize = @intCast((try file.stat(io)).size);
    if (size == 0) return sha("");
    const data = try std.posix.mmap(null, size, .{ .READ = true }, .{ .TYPE = .PRIVATE }, file.handle, 0);
    defer std.posix.munmap(data);
    return sha(data);
}

extern "c" fn clonefile([*:0]const u8, [*:0]const u8, u32) c_int;

/// On one volume a clone takes no room and no time, whatever its size. True
/// for a clone, which cannot differ from what was just read.
pub fn copyFile(io: std.Io, source: S, dest: S) !bool {
    if (builtin.os.tag == .macos) {
        const from = try heap.dupeSentinel(u8, source, 0);
        defer heap.free(from);
        const to = try heap.dupeSentinel(u8, dest, 0);
        defer heap.free(to);
        if (clonefile(from, to, 1) == 0) return true; // CLONE_NOFOLLOW
    }
    try cwd().copyFile(source, cwd(), dest, io, .{});
    return false;
}

fn writeFile(io: std.Io, path: S, data: S) !void {
    const file = try cwd().createFile(io, path, .{ .exclusive = true });
    defer file.close(io);
    try file.writeStreamingAll(io, data);
    try file.sync(io);
}

pub const Library = struct {
    io: std.Io,
    arena: std.heap.ArenaAllocator = .init(heap),
    packages: S,
    incoming: S,
    compiler: *Compiler,
    cache_dir: S,
    versions: std.StringArrayHashMapUnmanaged(Versions) = .empty,
    broken: std.ArrayList(Broken) = .empty,
    preferences: ?*Preferences = null,
    why: modules.Why = .{},
    /// Counts what came and went, for pages that show it.
    changes: u64 = 0,

    pub fn init(io: std.Io, home: S, runtime: S) !Library {
        const compiler = try Compiler.create(runtime);
        errdefer compiler.release();
        var self = Library{ .io = io, .compiler = compiler, .packages = "", .incoming = "", .cache_dir = "" };
        errdefer self.arena.deinit();
        const a = self.arena.allocator();
        self.packages = try a.print("{s}/Packages", .{home});
        self.incoming = try a.print("{s}/Downloads/incoming", .{home});
        self.cache_dir = try a.print("{s}/Cache", .{home});
        errdefer self.forget();
        // Session moves Library when it adopts it. Spaces borrow this stable
        // address, never a pointer into the Session value.
        const settings = try cwd().openDir(io, try a.print("{s}/Settings", .{home}), .{});
        defer settings.close(io);
        const prefs = try a.create(Preferences);
        prefs.* = Preferences.load(io, settings) catch |err| blk: {
            if (err == error.OutOfMemory) return err;
            std.log.warn("Settings/disabled.json is unreadable ({s}). Using default entries", .{@errorName(err)});
            break :blk .{};
        };
        self.preferences = prefs;
        const root = try cwd().openDir(io, self.packages, .{ .iterate = true });
        defer root.close(io);
        var names = root.iterate();
        while (try names.next(io)) |entry| {
            if (entry.kind != .directory or entry.name[0] == '.') continue;
            const dir = try root.openDir(io, entry.name, .{ .iterate = true });
            defer dir.close(io);
            var it = dir.iterate();
            while (try it.next(io)) |version| {
                if (version.kind != .directory) continue;
                const path = try a.print("{s}/{s}/{s}", .{ self.packages, entry.name, version.name });
                const item = self.load(path, false) catch |err| {
                    if (err == error.OutOfMemory) return err;
                    try self.broken.append(heap, .{ .path = path, .err = err, .detail = try a.dupe(u8, self.why.text) });
                    continue;
                };
                errdefer item.release();
                self.keep(try self.reserve(item.pkg.name), item);
            }
        }
        return self;
    }

    fn forget(self: *Library) void {
        for (self.versions.values()) |*list| {
            for (list.items) |item| item.release();
            list.deinit(heap);
        }
        self.versions.deinit(heap);
        if (self.preferences) |prefs| prefs.deinit();
        self.broken.deinit(heap);
    }

    pub fn deinit(self: *Library) void {
        self.forget();
        self.compiler.release();
        self.arena.deinit();
    }

    pub fn newer(_: void, x: *Installed, y: *Installed) bool {
        if (x.release_number != y.release_number) return x.release_number > y.release_number;
        return std.mem.lessThan(u8, y.digest(), x.digest());
    }

    /// Allocate the index slot before publishing a directory. Once the
    /// rename succeeds, adding it to the live inventory cannot fail.
    fn reserve(self: *Library, name: S) !*Versions {
        if (self.versions.getPtr(name)) |list| {
            try list.ensureUnusedCapacity(heap, 1);
            return list;
        }
        const key = try self.arena.allocator().dupe(u8, name);
        var list = try Versions.initCapacity(heap, 1);
        errdefer list.deinit(heap);
        try self.versions.putNoClobber(heap, key, list);
        return self.versions.getPtr(key).?;
    }

    fn keep(self: *Library, list: *Versions, item: *Installed) void {
        list.appendAssumeCapacity(item);
        self.changes += 1;
        std.mem.sort(*Installed, list.items, {}, newer);
    }

    pub fn enabled(self: *const Library, name: S) bool {
        return if (self.preferences) |prefs| prefs.enabled(name) else true;
    }

    pub fn hasEntry(self: *const Library, name: S) bool {
        for (self.all(name)) |item| {
            if (@import("../registry/availability.zig").hasEntry(item.pkg.manifest)) return true;
        }
        return false;
    }

    pub fn all(self: *const Library, name: S) []const *Installed {
        return if (self.versions.get(name)) |list| list.items else &.{};
    }

    pub fn newest(self: *const Library, name: S) ?*Installed {
        const list = self.all(name);
        return if (list.len == 0) null else list[0];
    }

    pub fn find(self: *const Library, name: S, digest: S) ?*Installed {
        for (self.all(name)) |item| if (eq(item.digest(), digest)) return item;
        return null;
    }

    /// The set for one space. Names in pins get that very version, all other
    /// names their newest one. Without pins it is what the home page shows.
    pub fn compose(self: *Library, a: A, pins: V, detail: *?S) !Modules {
        var wanted: std.ArrayList(*Installed) = .empty;
        defer wanted.deinit(heap);
        for (pins.object.keys(), pins.object.values()) |name, pin| {
            const digest = try j.text(pin);
            try wanted.append(heap, self.find(name, digest) orelse {
                detail.* = try a.print("{s}@{s}", .{ name, digest[0..@min(digest.len, 8)] });
                return if (self.newest(name) == null) error.MissingPackage else error.PackageDigestMismatch;
            });
        }
        var others: std.ArrayList(*Installed) = .empty;
        defer others.deinit(heap);
        for (self.versions.values()) |list| if (list.items.len != 0) try others.append(heap, list.items[0]);
        std.mem.sort(*Installed, others.items, {}, byName);
        var diagnostic: S = "";
        var set = Modules.compose(a, self.compiler, self.cache_dir, wanted.items, others.items, &diagnostic) catch |err| {
            detail.* = diagnostic;
            return err;
        };
        set.preferences = self.preferences;
        return set;
    }

    fn byName(_: void, x: *Installed, y: *Installed) bool {
        return std.mem.lessThan(u8, x.pkg.name, y.pkg.name);
    }

    /// Read a version folder and hold it against its receipt. Sizes always
    /// have to match. thorough also reads every attached file.
    pub fn load(self: *Library, path: S, thorough: bool) !*Installed {
        self.why.text = "";
        const io = self.io;
        var temp = std.heap.ArenaAllocator.init(heap);
        defer temp.deinit();
        const t = temp.allocator();
        const dir = try cwd().openDir(io, path, .{});
        defer dir.close(io);
        const text = dir.readFileAlloc(io, receipt, t, limit) catch |err| return if (err == error.FileNotFound) error.MissingReceipt else err;
        const note = std.json.parseFromSliceLeaky(V, t, text, .{}) catch return error.InvalidReceipt;
        // A receipt records the installed bytes and hard package dependencies.
        // Replacement choices and catalogue recommendations never follow a work.
        if (note != .object or note.object.count() != 5) return error.InvalidReceipt;
        const required = j.get(note, "requires") orelse return error.InvalidReceipt;
        const name = try j.str(note, "name");
        const release = try j.number(try j.field(note, "release"));
        const digest = try j.str(note, "digest");
        const listed = try j.list(try j.field(note, "files"));
        if (release < 1 or digest.len != 64 or listed.len == 0) return error.InvalidReceipt;
        self.why.set(name, receipt);
        const archive_name = try t.print("{s}.cti", .{name});
        if (!eq(try j.str(listed[0], "path"), archive_name)) return error.InvalidReceipt;
        const archive = try dir.readFileAlloc(io, archive_name, t, limit);
        if (!eq(try j.str(listed[0], "sha256"), &sha(archive))) return error.DigestMismatch;
        const item = try Installed.read(archive, &self.why);
        errdefer item.release();
        if (!eq(item.pkg.name, name)) return error.ArchiveNameMismatch;
        const actual = j.get(item.pkg.manifest, "requires") orelse V{ .array = std.json.Array.init(t) };
        if (!@import("../editing/merge.zig").equal(required, actual)) return error.MismatchedDependencies;
        const a = item.arena.allocator();
        const files = try a.alloc(S, listed.len - 1);
        const digests = try t.alloc(S, files.len);
        for (listed[1..], files, digests, 0..) |row, *file, *one, i| {
            const full = try j.str(row, "path");
            self.why.set(name, full);
            if (!std.mem.startsWith(u8, full, "files/") or !inside(full[6..])) return error.InvalidReceipt;
            file.* = try a.dupe(u8, full[6..]);
            if (i != 0 and !std.mem.lessThan(u8, files[i - 1], file.*)) return error.InvalidReceipt;
            one.* = try j.str(row, "sha256");
            const stat = try dir.statFile(io, full, .{ .follow_symlinks = false });
            const size = try j.number(try j.field(row, "size"));
            if (stat.kind != .file or size < 0 or stat.size != @as(u64, @intCast(size))) return error.PackageFileChanged;
            if (thorough and !eq(one.*, &try fileDigest(io, dir, full))) return error.PackageFileChanged;
            item.size += stat.size;
        }
        self.why.set(name, receipt);
        item.pkg.sha256 = wholeDigest(item.digest(), digests);
        if (!eq(item.digest(), digest)) return error.DigestMismatch;
        item.release_number = release;
        item.folder = try a.dupe(u8, path);
        item.files = files;
        if (j.get(item.pkg.manifest, "exports")) |offers| {
            for (offers.object.values(), offers.object.keys()) |offer, key| {
                inline for (.{ "path", "avatar", "preview" }) |label| {
                    if (j.get(offer, label)) |v| {
                        if (!try item.hasFile(t, try j.text(v), eq(label, "path"))) {
                            self.why.set(name, try t.print("exports.{s}.{s} {s}", .{ key, label, try j.text(v) }));
                            return error.MissingAttachment;
                        }
                    }
                }
            }
        }
        self.why.text = "";
        return item;
    }

    /// From a single .cti file, or from a folder with a receipt. Nothing is
    /// installed yet. The caller owns the result.
    pub fn open(self: *Library, path: S) !*Installed {
        self.why.text = "";
        if ((try cwd().statFile(self.io, path, .{})).kind == .directory) return self.load(path, true);
        const data = try cwd().readFileAlloc(self.io, path, heap, limit);
        defer heap.free(data);
        const item = try Installed.read(data, &self.why);
        errdefer item.release();
        if (j.get(item.pkg.manifest, "exports")) |offers| if (offers.object.count() != 0) {
            self.why.set(item.pkg.name, "exports require an installed folder");
            return error.MissingAttachment;
        };
        if (self.find(item.pkg.name, item.digest()) == null)
            item.release_number = if (self.newest(item.pkg.name)) |last| last.release_number + 1 else 1;
        return item;
    }

    /// Put a version in place with one rename. Before it nothing is
    /// installed, after it everything is. source is what open() was given.
    pub fn publish(self: *Library, item: *Installed, source: S) !void {
        std.debug.assert(self.find(item.pkg.name, item.digest()) == null);
        const io = self.io;
        var temp = std.heap.ArenaAllocator.init(heap);
        defer temp.deinit();
        const t = temp.allocator();
        const name = item.pkg.name;
        if (item.staged) {
            const downloads = std.fs.path.dirname(self.incoming) orelse return error.InvalidStagingPath;
            const parent = std.fs.path.dirname(source) orelse return error.InvalidStagingPath;
            if (!eq(item.folder, source) or !inside(std.fs.path.basename(source)) or
                !std.mem.startsWith(u8, std.fs.path.basename(parent), ".prepare-") or
                !eq(std.fs.path.dirname(parent) orelse "", downloads)) return error.InvalidStagingPath;
            return self.publishStaged(t, item, source);
        }
        const stage = try t.print("{s}/{s}-{s}", .{ self.incoming, name, item.digest()[0..8] });
        try cwd().deleteTree(io, stage);
        try cwd().createDirPath(io, stage);
        errdefer cwd().deleteTree(io, stage) catch {};
        const archive_name = try t.print("{s}.cti", .{name});
        const folder = item.folder.len != 0;
        const archive = try cwd().readFileAlloc(io, if (folder) try std.fs.path.join(t, &.{ source, archive_name }) else source, t, limit);
        // Whatever happened to the source meanwhile, this is what was read.
        var why: modules.Why = .{};
        const again = try Installed.read(archive, &why);
        defer again.release();
        if (!eq(&again.pkg.source.digest, &item.pkg.source.digest)) return error.PackageFileChanged;
        try writeFile(io, try std.fs.path.join(t, &.{ stage, archive_name }), archive);
        var files = std.json.Array.init(t);
        try files.append(try j.obj(t, .{ .path = j.string(archive_name), .size = j.int(@intCast(archive.len)), .sha256 = j.string(try t.dupe(u8, &sha(archive))) }));
        var copied_bytes = false;
        if (folder) {
            const note = try std.json.parseFromSliceLeaky(V, t, try cwd().readFileAlloc(io, try std.fs.path.join(t, &.{ source, receipt }), t, limit), .{});
            for ((try j.list(try j.field(note, "files")))[1..]) |row| {
                const path = try j.str(row, "path");
                const target = try std.fs.path.join(t, &.{ stage, path });
                try cwd().createDirPath(io, std.fs.path.dirname(target).?);
                if (!try copyFile(io, try std.fs.path.join(t, &.{ source, path }), target)) copied_bytes = true;
                try files.append(row);
            }
        }
        const requires = std.json.Array.init(t);
        const note = try std.json.Stringify.valueAlloc(t, try j.obj(t, .{
            .name = j.string(name),
            .release = j.int(item.release_number),
            .digest = j.string(item.digest()),
            .requires = j.get(item.pkg.manifest, "requires") orelse V{ .array = requires },
            .files = V{ .array = files },
        }), .{ .whitespace = .indent_1 });
        try writeFile(io, try std.fs.path.join(t, &.{ stage, receipt }), note);
        // The copies must be what the receipt says, before anyone sees them.
        const copied = try self.load(stage, copied_bytes);
        defer copied.release();
        if (!eq(copied.digest(), item.digest())) return error.PackageFileChanged;
        try self.publishStaged(t, item, stage);
        cwd().deleteDir(io, self.incoming) catch {};
    }

    fn publishStaged(self: *Library, t: A, item: *Installed, stage: S) !void {
        const name = item.pkg.name;
        const io = self.io;
        const home = try t.print("{s}/{s}", .{ self.packages, name });
        try cwd().createDirPath(io, home);
        const final = try t.print("{s}/{d}-{s}", .{ home, item.release_number, item.digest()[0..8] });
        const place = try item.arena.allocator().dupe(u8, final);
        const dir = try cwd().openDir(io, home, .{ .iterate = true });
        defer dir.close(io);
        const list = try self.reserve(name);
        // Installing a damaged version again is how it gets repaired.
        const tail = try t.print("-{s}", .{item.digest()[0..8]});
        var i: usize = 0;
        while (i < self.broken.items.len) {
            const b = self.broken.items[i];
            if (eq(std.fs.path.dirname(b.path).?, home) and std.mem.endsWith(u8, b.path, tail)) {
                try cwd().deleteTree(io, b.path);
                _ = self.broken.orderedRemove(i);
            } else i += 1;
        }
        try cwd().renamePreserve(stage, cwd(), final, io);
        assets.syncDirectory(dir) catch |err| std.log.warn("package folder sync failed ({s})", .{@errorName(err)});
        item.staged = false;
        item.folder = place;
        self.keep(list, item.retain());
    }

    pub fn remove(self: *Library, item: *Installed) !void {
        try item.reserveRemoval();
        errdefer item.cancelRemoval();
        try self.removeReserved(item);
    }

    /// The owner has atomically closed admission for this version before
    /// we remove the receipt. No late worker can acquire its directory.
    pub fn removeReserved(self: *Library, item: *Installed) !void {
        std.debug.assert(item.file_leases.load(.acquire) == std.math.maxInt(usize));
        const io = self.io;
        const note = try heap.print("{s}/{s}", .{ item.folder, receipt });
        defer heap.free(note);
        try cwd().deleteFile(io, note);
        const list = self.versions.getPtr(item.pkg.name).?;
        for (list.items, 0..) |one, i| if (one == item) {
            _ = list.orderedRemove(i);
            break;
        };
        self.changes += 1;
        defer item.release();
        cwd().deleteTree(io, item.folder) catch |err| std.log.warn("leftovers in {s} ({s})", .{ item.folder, @errorName(err) });
        if (list.items.len == 0) cwd().deleteDir(io, std.fs.path.dirname(item.folder).?) catch {};
    }

    /// Copy versions into another folder of packages, for a handover.
    pub fn emit(self: *Library, item: *Installed, packages: S) !void {
        const io = self.io;
        var temp = std.heap.ArenaAllocator.init(heap);
        defer temp.deinit();
        const t = temp.allocator();
        const target = try std.fs.path.join(t, &.{ packages, item.pkg.name, std.fs.path.basename(item.folder) });
        try cwd().createDirPath(io, target);
        const fixed = [_]S{ try t.print("{s}.cti", .{item.pkg.name}), receipt };
        for (fixed) |name| _ = try copyFile(io, try std.fs.path.join(t, &.{ item.folder, name }), try std.fs.path.join(t, &.{ target, name }));
        for (item.files) |name| {
            const path = try std.fs.path.join(t, &.{ target, "files", name });
            try cwd().createDirPath(io, std.fs.path.dirname(path).?);
            _ = try copyFile(io, try std.fs.path.join(t, &.{ item.folder, "files", name }), path);
        }
        const copied = try self.load(target, true);
        defer copied.release();
        if (!eq(copied.digest(), item.digest())) return error.PackageFileChanged;
    }
};

/// Relative, and never upward.
pub fn inside(path: S) bool {
    if (path.len == 0 or path[0] == '/' or std.mem.findScalar(u8, path, 0) != null or std.mem.findScalar(u8, path, '\\') != null) return false;
    var parts = std.mem.splitScalar(u8, path, '/');
    while (parts.next()) |part| if (part.len == 0 or eq(part, ".") or eq(part, "..")) return false;
    return true;
}

test "attached files stay inside their package" {
    for ([_]S{ "a", "a/b.bin", "模型/一.bin", "..a" }) |ok| try std.testing.expect(inside(ok));
    for ([_]S{ "", "/a", "../a", "a/../b", "a//b", "./a", "a/", "a\\b" }) |bad| try std.testing.expect(!inside(bad));
}
