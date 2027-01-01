//! Single-session installation. The worker reads a copy of the local inventory,
//! downloads and checks bytes in a private staging directory and never touches
//! a live registry. Only the owner can publish a fully verified package.
const std = @import("std");
const j = @import("../values.zig");
const modules = @import("../registry/modules.zig");
const services = @import("../registry/services.zig");
const equal = @import("../editing/merge.zig").equal;
const packages = @import("packages.zig");
const transport = @import("download_parts.zig");
const validName = @import("../validator/manifest.zig").validName;
const A = j.A;
const V = j.V;
const S = j.S;
const eq = j.eq;
const heap = std.heap.c_allocator;
const Arena = std.heap.ArenaAllocator;
const Atomic = std.atomic.Value;
const cwd = std.Io.Dir.cwd;
const Part = transport.Part;
const Stage = enum(u8) { catalog, plan, fetch, verify };
const Status = enum { idle, running, failed, cancelled, ready };
const Receipt = "package.json";
const owner_name = ".cutrans-install";
const owner_bytes = "cutrans.install/1\n";

/// A stage has no author data. The marker distinguishes it from an unrelated
/// directory and its advisory lock survives for exactly the worker's lifetime.
/// Keep all downloaded parts, including when the previous process was killed.
fn recoverStages(io: std.Io, path: S) !void {
    const root = try cwd().openDir(io, path, .{ .iterate = true, .follow_symlinks = false });
    defer root.close(io);
    var it = root.iterate();
    while (try it.next(io)) |f| {
        const prefix = ".prepare-";
        if (f.kind != .directory or f.name.len != prefix.len + 32 or !std.mem.startsWith(u8, f.name, prefix)) continue;
        _ = std.fmt.parseInt(u128, f.name[prefix.len..], 16) catch continue;
        const dir = root.openDir(io, f.name, .{ .follow_symlinks = false }) catch continue;
        defer dir.close(io);
        if ((dir.statFile(io, owner_name, .{ .follow_symlinks = false }) catch continue).kind != .file) continue;
        const marker = dir.openFile(io, owner_name, .{ .follow_symlinks = false, .lock = .exclusive, .lock_nonblocking = true }) catch continue;
        defer marker.close(io);
        var buf: [owner_bytes.len + 1]u8 = undefined;
        const n = marker.readPositionalAll(io, &buf, 0) catch continue;
        if (eq(buf[0..n], owner_bytes)) root.deleteTree(io, f.name) catch {};
    }
}

fn readJson(io: std.Io, a: A, path: S) !V {
    const bytes = try cwd().readFileAlloc(io, path, a, .limited(transport.metadata_limit));
    return std.json.parseFromSliceLeaky(V, a, bytes, .{});
}

fn writeNew(io: std.Io, path: S, bytes: S) !void {
    const file = try cwd().createFile(io, path, .{ .exclusive = true });
    defer file.close(io);
    try file.writeStreamingAll(io, bytes);
    try file.sync(io);
}

const declarations = [_]S{ "requires", "services", "uses" };

fn checkLinks(row: V) !void {
    for (declarations) |key| {
        var names: std.StringHashMapUnmanaged(void) = .empty;
        defer names.deinit(heap);
        for (try j.list(try j.field(row, key))) |value| {
            const name = try j.text(value);
            try validName(name);
            if ((try names.getOrPut(heap, name)).found_existing) return error.DuplicateName;
        }
    }
    const preset = try j.field(row, "installWith");
    if (preset != .object) return error.InvalidRepository;
    for (preset.object.keys(), preset.object.values()) |key, name| {
        if (!j.has(try j.field(row, "uses"), key)) return error.InvalidRepository;
        try validName(try j.text(name));
    }
}

fn checkIndex(index: V) !void {
    if (!eq(try j.str(index, "format"), "cutrans.repository/2")) return error.InvalidRepository;
    _ = try transport.sizeOf(index, "serial");
    var seen: std.StringHashMapUnmanaged(void) = .empty;
    defer seen.deinit(heap);
    for (try j.list(try j.field(index, "packages"))) |row| {
        const name = try j.str(row, "name");
        try validName(name);
        if ((try seen.getOrPut(heap, name)).found_existing) return error.DuplicatePackage;
        _ = try j.str(row, "title");
        _ = try j.str(row, "platform");
        _ = try transport.sha(try j.str(row, "digest"));
        _ = try transport.sha(try j.str(row, "details"));
        _ = try transport.sizeOf(row, "release");
        _ = try transport.sizeOf(row, "size");
        _ = try transport.sizeOf(row, "bytes");
        try checkLinks(row);
    }
}

const Catalog = struct {
    arena: Arena = .init(heap),
    index: V = .null,

    fn clear(c: *Catalog) void {
        c.arena.deinit();
        c.* = .{};
    }
    fn load(c: *Catalog, src: *transport.Source) !void {
        var highest: usize = 0;
        var last: anyerror = error.MissingRepositorySource;
        for (src.sources) |url| {
            try src.check();
            var arena = Arena.init(heap);
            defer arena.deinit();
            const index = src.json(arena.allocator(), url, "index.json", null) catch |err| {
                last = err;
                continue;
            };
            checkIndex(index) catch |err| {
                last = err;
                continue;
            };
            const serial = try transport.sizeOf(index, "serial");
            if (c.index != .null and serial <= highest) continue;
            c.clear();
            std.mem.swap(Arena, &arena, &c.arena);
            c.index = index;
            highest = serial;
        }
        if (c.index == .null) return last;
    }
};

const Local = struct { name: S, digest: S, folder: S, release: i64, required: bool = false };
const Prepared = struct { item: *modules.Installed, origin: S };
const Job = struct {
    arena: Arena = .init(heap),
    source: transport.Source,
    compiler: *modules.Compiler,
    home: S,
    location: S,
    folder_created: bool = false,
    owner: ?std.Io.File = null,
    inventory: []Local,
    // Only direct catalogue installs choose providers. Local paths and
    // environment pins describe an exact set, never a request for a preset.
    snapshot: ?modules.Modules = null,
    snapshot_arena: Arena = .init(heap),
    reused_services: std.StringArrayHashMapUnmanaged(void) = .empty,
    refresh: bool,
    args: V,
    done: Atomic(bool) = .init(false),
    stage: Atomic(Stage) = .init(.catalog),
    thread: ?std.Thread = null,
    failure: ?anyerror = null,
    affected: S = "",
    catalog: Catalog = .{},
    items: std.ArrayList(Prepared) = .empty,
    chunks: std.StringArrayHashMapUnmanaged(Part) = .empty,
    reused: usize = 0,

    fn create(host: anytype, source: S, refresh: bool, args: V) !*Job {
        const self = try heap.create(Job);
        errdefer heap.destroy(self);
        var arena = Arena.init(heap);
        errdefer arena.deinit();
        const a = arena.allocator();
        const home = try a.dupe(u8, host.home);
        var nonce: u128 = undefined;
        host.io.random(std.mem.asBytes(&nonce));
        const downloads = try a.print("{s}/Downloads", .{home});
        const location = try a.print("{s}/.prepare-{x:0>32}", .{ downloads, nonce });
        var sources: std.ArrayList(S) = .empty;
        const uses_source = j.get(args, "paths") == null and (refresh or j.get(args, "path") == null);
        var lines = std.mem.tokenizeAny(u8, if (uses_source) try a.dupe(u8, source) else "", "\r\n");
        while (lines.next()) |line| try sources.append(a, try transport.resolve(a, line));
        var inventory: std.ArrayList(Local) = .empty;
        for (host.library.versions.values()) |versions| for (versions.items) |item| {
            try inventory.append(a, .{ .name = try a.dupe(u8, item.pkg.name), .digest = try a.dupe(u8, item.digest()), .folder = try a.dupe(u8, item.folder), .release = item.release_number });
        };
        const input = try j.clone(a, args);
        self.* = .{
            .source = .{ .io = host.io, .sources = sources.items, .downloads = downloads },
            .location = location,
            .home = home,
            .inventory = inventory.items,
            .refresh = refresh,
            .compiler = host.library.compiler,
            .args = input,
            .arena = arena,
        };
        errdefer self.dropSnapshot();
        if (j.get(input, "plugin") != null)
            self.snapshot = try host.modules.fork(self.snapshot_arena.allocator());
        self.thread = try std.Thread.spawn(.{ .stack_size = 8 * 1024 * 1024 }, run, .{self});
        return self;
    }
    fn dropSnapshot(self: *Job) void {
        if (self.snapshot) |*snapshot| snapshot.deinit();
        self.snapshot = null;
        self.snapshot_arena.deinit();
        self.snapshot_arena = .init(heap);
    }
    fn release(self: *Job, success: bool) void {
        if (self.thread) |thread| {
            self.source.cancelled.store(true, .release);
            thread.join();
        }
        const io = self.source.io;
        self.dropSnapshot();
        for (self.items.items) |prepared| prepared.item.release();
        if (self.folder_created) cwd().deleteTree(io, self.location) catch {};
        if (self.owner) |owner| owner.close(io);
        if (success) for (self.chunks.values()) |p| {
            const path = p.disk(heap, self.source.downloads) catch continue;
            defer heap.free(path);
            cwd().deleteFile(io, path) catch {};
        };
        self.catalog.clear();
        self.arena.deinit();
        heap.destroy(self);
    }
    fn run(self: *Job) void {
        defer self.done.store(true, .release);
        self.work() catch |err| {
            self.failure = err;
        };
    }
    fn work(self: *Job) !void {
        const a = self.arena.allocator();
        const io = self.source.io;
        if (self.refresh) return self.catalog.load(&self.source);
        try recoverStages(io, self.source.downloads);
        if (j.get(self.args, "path") != null or j.get(self.args, "paths") != null) {
            self.stage.store(.verify, .monotonic);
            const selected = if (j.get(self.args, "paths")) |items| try j.list(items) else &[_]V{try j.field(self.args, "path")};
            var files: std.ArrayList(S) = .empty;
            for (selected) |v| {
                try self.source.check();
                const path = try j.text(v);
                const first = files.items.len;
                self.collect(a, path, 2, true, &files) catch |err| {
                    if (self.failure == null) {
                        self.affected = path;
                        self.failure = err;
                    }
                };
                if (first == files.items.len and self.failure == null) {
                    self.affected = path;
                    self.failure = error.NoPluginFiles;
                }
                std.mem.sort(S, files.items[first..], {}, pathOrder);
            }
            self.source.total.store(files.items.len, .monotonic);
            for (files.items, 0..) |path, i| {
                try self.source.check();
                self.local(a, path, i) catch |err| if (self.failure == null) {
                    self.affected = path;
                    self.failure = err;
                };
                _ = self.source.bytes.fetchAdd(1, .monotonic);
            }
            return;
        }
        const env = j.get(self.args, "environment");
        var pins = j.empty;
        if (env) |v| {
            const name = try j.text(v);
            try @import("../environment/environments.zig").validName(name);
            const table = try readJson(io, a, try a.print("{s}/Environments/{s}/environment.json", .{ self.home, name }));
            if (!eq(try j.str(table, "format"), "cutrans.environment/1")) return error.InvalidEnvironment;
            pins = try j.field(table, "plugins");
            if (pins != .object) return error.InvalidEnvironment;
            var missing = false;
            for (pins.object.keys(), pins.object.values()) |plugin, pin| {
                try validName(plugin);
                if (!self.has(plugin, try transport.sha(try j.text(pin)))) missing = true;
            }
            if (!missing) return;
        }
        try self.catalog.load(&self.source);
        self.stage.store(.plan, .monotonic);
        var plan = Plan{ .a = a, .job = self, .pins = pins };
        for (try j.list(try j.field(self.catalog.index, "packages"))) |row|
            try plan.index.put(a, try j.str(row, "name"), row);
        if (env != null) {
            for (pins.object.keys()) |name| try plan.add(name, "", 0);
        } else {
            const key = try j.str(self.args, "plugin");
            const pin = if (j.get(self.args, "digest")) |v| try j.text(v) else "";
            try plan.add(key, pin, 0);
        }
        self.dropSnapshot();
        try plan.collect();
        self.stage.store(.fetch, .monotonic);
        try self.source.get(self.chunks.values());
        self.stage.store(.verify, .monotonic);
        for (plan.order.items, 0..) |pkg, i| {
            try self.source.check();
            self.affected = pkg.name;
            try self.assemble(a, pkg, i);
        }
        self.affected = "";
    }
    fn pathOrder(_: void, left: S, right: S) bool {
        return std.mem.lessThan(u8, left, right);
    }
    /// A receipt owns its complete folder. Descending into it could turn the
    /// archive into a second installation without the attached files.
    fn collect(self: *Job, a: A, path: S, depth: u8, selected: bool, files: *std.ArrayList(S)) anyerror!void {
        if (!std.fs.path.isAbsolute(path) or std.mem.findScalar(u8, path, 0) != null) return error.ExpectedAbsolutePath;
        const io = self.source.io;
        const stat = try cwd().statFile(io, path, .{ .follow_symlinks = false });
        if (stat.kind == .file) {
            if (!std.ascii.eqlIgnoreCase(std.fs.path.extension(path), ".cti")) return error.ExpectedCti;
            return files.append(a, path);
        }
        if (stat.kind != .directory) return error.ExpectedRegularFile;
        const dir = try cwd().openDir(io, path, .{ .iterate = true, .follow_symlinks = false });
        defer dir.close(io);
        if (dir.access(io, Receipt, .{})) |_| return files.append(a, path) else |err| if (err != error.FileNotFound) return err;
        if (selected) {
            if (dir.access(io, "root.json", .{})) |_| {
                return self.collect(a, try std.fs.path.join(a, &.{ path, "Packages" }), 2, false, files);
            } else |err| if (err != error.FileNotFound) return err;
        }
        var it = dir.iterate();
        while (try it.next(io)) |item| {
            try self.source.check();
            if (item.name[0] == '.') continue;
            if (item.kind == .file and std.ascii.eqlIgnoreCase(std.fs.path.extension(item.name), ".cti"))
                try files.append(a, try std.fs.path.join(a, &.{ path, item.name }));
            if (item.kind == .directory and depth > 0)
                try self.collect(a, try std.fs.path.join(a, &.{ path, item.name }), depth - 1, false, files);
        }
    }
    fn has(self: *Job, name: S, sum: S) bool {
        for (self.inventory) |*entry| if (eq(name, entry.name) and eq(sum, entry.digest)) {
            entry.required = true;
            return true;
        };
        return false;
    }
    /// Local and downloaded packages use the same verification on a private
    /// copy. A user may edit or remove the original at any time afterwards.
    fn stageDir(self: *Job, a: A, i: usize) !S {
        if (!self.folder_created) {
            const io = self.source.io;
            try cwd().createDir(io, self.location, .default_dir);
            errdefer cwd().deleteTree(io, self.location) catch {};
            const owner = try cwd().createFile(io, try a.print("{s}/" ++ owner_name, .{self.location}), .{
                .exclusive = true,
                .lock = .exclusive,
                .lock_nonblocking = true,
            });
            errdefer owner.close(io);
            try owner.writeStreamingAll(io, owner_bytes);
            self.owner = owner;
            self.folder_created = true;
        }
        const path = try a.print("{s}/{d}", .{ self.location, i });
        try cwd().createDir(self.source.io, path, .default_dir);
        return path;
    }
    /// Hash private copies just once. Reading a large model in blocks lets
    /// cancellation interrupt verification without waiting for every byte.
    fn checkCopy(self: *Job, path: S, size: usize, sum: S) !void {
        const io = self.source.io;
        const file = try cwd().openFile(io, path, .{ .follow_symlinks = false });
        defer file.close(io);
        const stat = try file.stat(io);
        if (stat.kind != .file or stat.size != size) return error.PackageFileChanged;
        var hash = std.crypto.hash.sha2.Sha256.init(.{});
        var buf: [256 * 1024]u8 = undefined;
        var offset: usize = 0;
        while (offset < size) {
            try self.source.check();
            const n = @min(buf.len, size - offset);
            if (try file.readPositionalAll(io, buf[0..n], offset) != n) return error.PackageFileChanged;
            hash.update(buf[0..n]);
            offset += n;
        }
        if (!eq(&std.fmt.bytesToHex(hash.finalResult(), .lower), sum)) return error.PackageFileChanged;
    }
    fn verify(self: *Job, a: A, stage: S, origin: S, release_info: ?V) !void {
        const io = self.source.io;
        var loader = packages.Library{ .io = io, .compiler = self.compiler, .packages = "", .cache_dir = "", .incoming = "" };
        // Attached files were just hashed, either in checkCopy() or while
        // assembling the verified chunks. load still verifies the CTI itself.
        const item = try loader.load(stage, false);
        errdefer item.release();
        if (release_info) |metadata| for ([_]S{ "services", "uses" }) |key| {
            const actual = j.get(item.pkg.manifest, key) orelse V{ .array = std.json.Array.init(a) };
            if (!equal(actual, try j.field(metadata, key))) return error.MismatchedDependencies;
        };
        item.staged = true;
        var m = try modules.Modules.empty(a, self.compiler, self.source.downloads);
        defer m.deinit();
        try m.examine(item);
        try self.items.append(a, .{ .item = item, .origin = origin });
    }
    fn local(self: *Job, a: A, path: S, i: usize) !void {
        if (!std.fs.path.isAbsolute(path) or std.mem.findScalar(u8, path, 0) != null) return error.ExpectedAbsolutePath;
        const io = self.source.io;
        const stage = try self.stageDir(a, i);
        const note = try a.print("{s}/" ++ Receipt, .{stage});
        const entry = try cwd().statFile(io, path, .{ .follow_symlinks = false });
        if (entry.kind == .directory) {
            const receipt = try a.print("{s}/" ++ Receipt, .{path});
            if ((try cwd().statFile(io, receipt, .{ .follow_symlinks = false })).kind != .file) return error.ExpectedRegularFile;
            const text = try cwd().readFileAlloc(io, receipt, a, .limited(transport.metadata_limit));
            const info = try std.json.parseFromSliceLeaky(V, a, text, .{});
            const name = try j.str(info, "name");
            try validName(name);
            for (try j.list(try j.field(info, "files")), 0..) |f, n| {
                try self.source.check();
                const key = try filePath(a, name, f, n);
                const src = try a.print("{s}/{s}", .{ path, key });
                const out = try a.print("{s}/{s}", .{ stage, key });
                var parent = std.fs.path.dirname(src).?;
                while (parent.len > path.len) : (parent = std.fs.path.dirname(parent).?) {
                    if ((try cwd().statFile(io, parent, .{ .follow_symlinks = false })).kind != .directory) return error.InvalidPackagePath;
                }
                const size = try transport.sizeOf(f, "size");
                const stat = try cwd().statFile(io, src, .{ .follow_symlinks = false });
                if (stat.kind != .file or stat.size != size) return error.PackageFileChanged;
                try cwd().createDirPath(io, std.fs.path.dirname(out).?);
                _ = try packages.copyFile(io, src, out);
                if (n != 0) try self.checkCopy(out, size, try j.str(f, "sha256"));
            }
            try writeNew(io, note, text);
            try self.verify(a, stage, path, null);
        } else if (entry.kind == .file) {
            const bytes = try cwd().readFileAlloc(io, path, heap, .limited(256 * 1024 * 1024));
            defer heap.free(bytes);
            var why: modules.Why = .{};
            const item = try modules.Installed.read(bytes, &why);
            defer item.release();
            const name = item.pkg.name;
            var local_number: i64 = 1;
            for (self.inventory) |known| if (eq(known.name, name)) {
                local_number = @max(local_number, known.release +| 1);
            };
            for (self.items.items) |known| if (eq(known.item.pkg.name, name)) {
                local_number = @max(local_number, known.item.release_number +| 1);
            };
            const key = try a.print("{s}.cti", .{name});
            const row = try j.obj(a, .{ .path = j.string(key), .size = j.int(@intCast(bytes.len)), .sha256 = j.string(try a.dupe(u8, &@import("../environment/assets.zig").digest(bytes))) });
            var files = std.json.Array.init(a);
            try files.append(row);
            const value = try j.obj(a, .{ .name = j.string(name), .release = j.int(local_number), .digest = j.string(item.digest()), .requires = j.get(item.pkg.manifest, "requires") orelse V{ .array = std.json.Array.init(a) }, .files = V{ .array = files } });
            try writeNew(io, try a.print("{s}/{s}", .{ stage, key }), bytes);
            try writeNew(io, note, try std.json.Stringify.valueAlloc(a, value, .{}));
            try self.verify(a, stage, path, null);
        } else return error.ExpectedRegularFile;
    }
    fn assemble(self: *Job, a: A, entry: Release, i: usize) !void {
        const stage = try self.stageDir(a, i);
        const io = self.source.io;
        var list = std.json.Array.init(a);
        for (entry.files.items) |f| {
            try self.source.check();
            const path = try a.print("{s}/{s}", .{ stage, f.path });
            try cwd().createDirPath(io, std.fs.path.dirname(path).?);
            if (f.local) |source| {
                _ = try packages.copyFile(io, source, path);
                try self.checkCopy(path, f.size, f.sum);
                self.reused += f.size;
            } else {
                const file = try cwd().createFile(io, path, .{ .exclusive = true });
                defer file.close(io);
                var h = std.crypto.hash.sha2.Sha256.init(.{});
                for (f.parts) |p| {
                    try self.source.check();
                    try p.append(io, self.source.downloads, file, &h);
                }
                const actual = std.fmt.bytesToHex(h.finalResult(), .lower);
                if (!eq(&actual, f.sum)) return error.FileDigestMismatch;
                try file.sync(io);
            }
            try list.append(try j.obj(a, .{ .path = j.string(f.path), .size = j.int(@intCast(f.size)), .sha256 = j.string(f.sum) }));
        }
        const info = try j.obj(a, .{ .name = j.string(entry.name), .release = j.int(entry.version), .digest = j.string(entry.digest), .requires = try j.field(entry.metadata, "requires"), .files = V{ .array = list } });
        try writeNew(io, try a.print("{s}/" ++ Receipt, .{stage}), try std.json.Stringify.valueAlloc(a, info, .{ .whitespace = .indent_1 }));
        try self.verify(a, stage, entry.name, entry.metadata);
    }
};

fn filePath(a: A, name: S, f: V, i: usize) !S {
    const path = try j.str(f, "path");
    if (!packages.inside(path)) return error.InvalidPackagePath;
    if (i == 0) {
        if (!eq(path, try a.print("{s}.cti", .{name}))) return error.InvalidPackagePath;
    } else if (!std.mem.startsWith(u8, path, "files/")) return error.InvalidPackagePath;
    return path;
}

const Data = struct { path: S, sum: S, size: usize, local: ?S = null, parts: []Part };
const Release = struct { name: S, digest: S, version: i64, metadata: V, files: std.ArrayList(Data) = .empty };
const Plan = struct {
    a: A,
    job: *Job,
    pins: V,
    index: std.StringHashMapUnmanaged(V) = .empty,
    visiting: std.StringHashMapUnmanaged(bool) = .empty,
    planned_services: std.StringHashMapUnmanaged(void) = .empty,
    order: std.ArrayList(Release) = .empty,

    fn fulfill(self: *Plan, name: S, service: S, preset: V, depth: usize) !void {
        if (self.planned_services.contains(service) or self.job.reused_services.contains(service)) return;
        const snapshot = &self.job.snapshot.?;
        if (services.provider(snapshot, self.a, service, null)) |_| {
            try self.job.reused_services.put(self.a, service, {});
            return;
        } else |err| if (err == error.OutOfMemory) return err;
        self.job.affected = try self.a.print("{s} → {s}", .{ name, service });
        const target = (try services.chosen(self.a, service, null)) orelse
            (j.str(preset, service) catch return error.MissingService);
        self.job.affected = try self.a.print("{s} → {s}", .{ self.job.affected, target });
        if (!snapshot.enabled(target)) return error.PluginDisabled;
        const candidate = self.index.get(target) orelse return error.MissingService;
        if (!j.has(try j.field(candidate, "services"), service)) return error.MissingService;
        try self.add(target, "", depth + 1);
        if (!self.planned_services.contains(service)) return error.MissingService;
    }

    fn add(self: *Plan, name: S, wanted: S, depth: usize) anyerror!void {
        try self.job.source.check();
        if (depth > 256) return error.DependencyDepth;
        try validName(name);
        self.job.affected = name;
        const pin = if (j.get(self.pins, name)) |d| try j.text(d) else wanted;
        // An environment pins its whole dependency closure. A direct request
        // for an installed version can still need missing dependencies.
        if (self.pins.object.count() != 0 and pin.len == 64 and self.job.has(name, pin)) return;
        if (self.visiting.get(name)) |done| return if (done) {} else error.DependencyCycle;
        try self.visiting.put(self.a, name, false);
        const row = self.index.get(name) orelse return error.PackageNotInRepository;
        const prefix = if (pin.len > 0) pin else try j.str(row, "digest");
        const path = try self.a.print("packages/{s}.json", .{name});
        const expected = try j.str(row, "details");
        const details = for (self.job.source.sources) |base| {
            const info = self.job.source.json(self.a, base, path, expected) catch continue;
            break info;
        } else return error.RepositoryDetailsUnavailable;
        if (!eq(try j.str(details, "name"), name)) return error.ArchiveNameMismatch;
        var found: ?V = null;
        for (try j.list(try j.field(details, "releases"))) |entry| {
            const d = try transport.sha(try j.str(entry, "digest"));
            if (!std.mem.startsWith(u8, d, prefix)) continue;
            if (found != null) return error.AmbiguousDigest;
            found = entry;
        }
        const selected = found orelse return error.MissingPackageVersion;
        try checkLinks(selected);
        const version = try j.id(try j.field(selected, "release"));
        const digest = try j.str(selected, "digest");
        if (eq(digest, try j.str(row, "digest"))) {
            for (declarations ++ [_]S{ "installWith", "platform" }) |key| {
                if (!equal(try j.field(selected, key), try j.field(row, key))) return error.MismatchedDependencies;
            }
        }
        const platform = try j.str(selected, "platform");
        if (!@import("../platform/target.zig").supports(platform)) return error.UnsupportedPlatform;
        const requires = try j.field(selected, "requires");
        for (try j.list(requires)) |dep| try self.add(try j.text(dep), "", depth + 1);
        if (self.job.snapshot) |*snapshot| {
            const preset = try j.field(selected, "installWith");
            for (try j.list(try j.field(selected, "uses"))) |key|
                try self.fulfill(name, key.string, preset, depth);
            if (snapshot.enabled(name)) for (try j.list(try j.field(selected, "services"))) |key| {
                if (try services.chosen(self.a, key.string, null)) |explicit| if (!eq(explicit, name)) continue;
                try self.planned_services.put(self.a, key.string, {});
            };
        }
        self.visiting.getPtr(name).?.* = true;
        self.job.affected = name;
        if (self.job.has(name, digest)) return;
        var pkg = Release{ .name = name, .version = version, .digest = digest, .metadata = selected };
        var old: std.StringHashMapUnmanaged(S) = .empty;
        for (self.job.inventory) |known| {
            if (!eq(known.name, name)) continue;
            const note = readJson(self.job.source.io, self.a, try self.a.print("{s}/" ++ Receipt, .{known.folder})) catch continue;
            const files = try j.list(try j.field(note, "files"));
            for (files, 0..) |f, i| {
                const key = try filePath(self.a, name, f, i);
                try old.put(self.a, try j.str(f, "sha256"), try self.a.print("{s}/{s}", .{ known.folder, key }));
            }
        }
        const rows = try j.list(try j.field(selected, "files"));
        if (rows.len == 0) return error.InvalidReceipt;
        for (rows, 0..) |f, i| {
            const key = try filePath(self.a, name, f, i);
            const sum = try transport.sha(try j.str(f, "sha256"));
            const size = try transport.sizeOf(f, "size");
            const chunks = try j.list(try j.field(f, "parts"));
            const parts = try self.a.alloc(Part, chunks.len);
            var total: usize = 0;
            for (chunks, parts) |piece, *p| {
                p.* = try Part.parse(piece);
                total +|= p.size;
            }
            if (size != total or chunks.len == 0) return error.InvalidPartSize;
            try pkg.files.append(self.a, .{ .path = key, .sum = sum, .size = size, .parts = parts, .local = old.get(sum) });
        }
        try self.order.append(self.a, pkg);
    }

    fn collect(self: *Plan) !void {
        var bytes: usize = 0;
        var size: usize = 0;
        for (self.order.items) |pkg| for (pkg.files.items) |file| {
            if (file.local != null) continue;
            size +|= file.size;
            for (file.parts) |p| {
                const slot = try self.job.chunks.getOrPut(self.a, p.object);
                if (slot.found_existing) {
                    if (slot.value_ptr.bytes != p.bytes or slot.value_ptr.size != p.size or slot.value_ptr.codec != p.codec) return error.InconsistentPart;
                } else {
                    slot.value_ptr.* = p;
                    bytes +|= p.bytes;
                }
            }
        };
        try transport.checkSpace(self.job.home, bytes +| size);
        self.job.source.total.store(bytes, .release);
    }
};

fn configured(host: anytype, a: A) !S {
    const path = try a.print("{s}/Settings/sources.json", .{host.home});
    if (readJson(host.io, a, path)) |v| {
        if (v == .string) return v.string;
    } else |_| {}
    return defaultSource(host, a);
}

fn defaultSource(host: anytype, a: A) !S {
    if (std.c.getenv("CUTRANS_SOURCE")) |p| return std.mem.span(p);
    const dir = try @import("../frontends/paths.zig").installationDir(host.io, a);
    const file = try std.fs.path.resolve(a, &.{ dir, "插件仓库", "index.json" });
    cwd().access(host.io, file, .{}) catch return "";
    return std.fs.path.dirname(file).?;
}
fn saveSource(host: anytype, a: A, source: S) !void {
    const path = try a.print("{s}/Settings/sources.json", .{host.home});
    if (source.len == 0) {
        cwd().deleteFile(host.io, path) catch |err| if (err != error.FileNotFound) return err;
        return;
    }
    var id: u64 = 0;
    host.io.random(std.mem.asBytes(&id));
    const temp = try a.print("{s}.{x}", .{ path, id });
    errdefer cwd().deleteFile(host.io, temp) catch {};
    try writeNew(host.io, temp, try std.json.Stringify.valueAlloc(a, source, .{}));
    try cwd().rename(temp, cwd(), path, host.io);
}
const Result = struct {
    status: Status = .idle,
    bytes: usize = 0,
    total: usize = 0,
    reused: usize = 0,
    installed: usize = 0,
    local: bool = false,
    plugin: [180]u8 = undefined,
    plugin_length: usize = 0,
    message: [4608]u8 = undefined,
    length: usize = 0,
    err: ?anyerror = null,
    fn fail(r: *Result, err: anyerror, path: S) void {
        r.status = .failed;
        if (r.length != 0) return;
        r.err = err;
        const s = std.fmt.bufPrint(&r.message, "{s} {s}", .{ @errorName(err), path }) catch {
            const why = @errorName(err);
            @memcpy(r.message[0..why.len], why);
            r.length = why.len;
            return;
        };
        r.length = s.len;
    }
};

pub const Manager = struct {
    catalog: Catalog = .{},
    source: ?S = null,
    job: ?*Job = null,
    result: Result = .{},

    /// Borrowed rows for a single frame. Source changes or a successful
    /// refresh invalidate them. The public operation copies into its arena.
    pub fn entries(self: *const Manager) []const V {
        return j.list(j.get(self.catalog.index, "packages") orelse return &.{}) catch &.{};
    }

    pub fn failure(self: *const Manager) ?anyerror {
        return self.result.err;
    }

    pub fn deinit(self: *Manager) void {
        if (self.job) |job| job.release(false);
        if (self.source) |s| heap.free(s);
        self.catalog.clear();
        self.* = .{};
    }
    pub fn pump(self: *Manager, host: anytype) void {
        const job = self.job orelse return;
        if (!job.done.load(.acquire)) return;
        job.thread.?.join();
        job.thread = null;
        self.job = null;
        const r = &self.result;
        defer job.release(r.status == .ready);
        r.bytes = job.source.bytes.load(.acquire);
        r.total = job.source.total.load(.acquire);
        r.reused = job.reused;
        if (job.source.cancelled.load(.acquire)) {
            r.status = .cancelled;
            return;
        }
        if (job.catalog.index != .null) std.mem.swap(Catalog, &self.catalog, &job.catalog);
        r.status = .ready;
        if (job.failure) |err| {
            r.fail(err, job.affected);
            if (!r.local) return;
        }
        // The owner may have uninstalled a dependency while we were reading
        // the network. Recheck only the versions this plan actually reused.
        for (job.inventory) |entry| if (entry.required and host.library.find(entry.name, entry.digest) == null) {
            r.fail(error.MissingDependency, entry.name);
            return;
        };
        // A replacement chosen while the worker ran is fine. Only the
        // service must still be available, not that particular package.
        for (job.reused_services.keys()) |key| {
            _ = services.provider(&host.modules, job.arena.allocator(), key, null) catch |err| {
                r.fail(err, key);
                return;
            };
        }
        for (job.items.items) |prepared| {
            const item = prepared.item;
            if (host.library.find(item.pkg.name, item.digest()) != null) continue;
            var tmp = Arena.init(heap);
            defer tmp.deinit();
            _ = host.installPrepared(tmp.allocator(), item.folder, item) catch |err| {
                r.fail(err, prepared.origin);
                if (!r.local) return;
                continue;
            };
            if (r.installed == 0) {
                r.plugin_length = item.pkg.name.len;
                @memcpy(r.plugin[0..r.plugin_length], item.pkg.name);
            }
            r.installed += 1;
        }
    }
    pub fn call(self: *Manager, host: anytype, a: A, op: S, args: V, detail: *?S) !V {
        _ = detail;
        if (self.source == null) self.source = try heap.dupe(u8, try configured(host, a));
        const refresh = eq(op, "repository.refresh");
        const list = eq(op, "repository.list");
        if (refresh or eq(op, "download.start")) {
            if (self.job != null) return error.DownloadInProgress;
            var local = false;
            if (refresh) {
                if (j.get(args, "path")) |v| {
                    const value = try j.text(v);
                    var lines = std.mem.tokenizeAny(u8, value, "\r\n");
                    var count: usize = 0;
                    while (lines.next()) |line| {
                        _ = try transport.resolve(a, line);
                        count += 1;
                    }
                    if (count == 0 and value.len != 0) return error.InvalidRepositorySource;
                    const new = try heap.dupe(u8, if (value.len == 0) try defaultSource(host, a) else value);
                    errdefer heap.free(new);
                    try saveSource(host, a, value);
                    if (!eq(self.source.?, new)) self.catalog.clear();
                    heap.free(self.source.?);
                    self.source = new;
                }
            } else {
                var targets: usize = 0;
                for ([_]S{ "plugin", "path", "paths", "environment" }) |k| if (j.get(args, k) != null) {
                    targets += 1;
                };
                if (targets != 1 or (j.get(args, "digest") != null and j.get(args, "plugin") == null)) return error.ExpectedOneTarget;
                if (j.get(args, "paths")) |v| {
                    const paths = try j.list(v);
                    if (paths.len == 0) return error.EmptySelection;
                    for (paths) |s| _ = try j.text(s);
                }
                local = j.get(args, "path") != null or j.get(args, "paths") != null;
            }
            self.job = try Job.create(host, self.source.?, refresh, args);
            self.result = .{ .status = .running, .local = local };
        } else if (eq(op, "download.cancel")) {
            if (self.job) |job| job.source.cancelled.store(true, .release);
        } else if (!list and !eq(op, "download.status")) return error.UnknownOperation;
        const r = &self.result;
        const stage: S = if (self.job) |job| if (job.source.cancelled.load(.acquire)) "正在取消" else switch (job.stage.load(.monotonic)) {
            .catalog => "读取目录",
            .plan => "核对依赖",
            .fetch => "下载文件",
            .verify => "核验安装包",
        } else switch (r.status) {
            .idle => "",
            .running => "正在安装",
            .ready => "完成",
            .cancelled => "已取消",
            .failed => "未完成",
        };
        const bytes = if (self.job) |job| job.source.bytes.load(.acquire) else r.bytes;
        const total = if (self.job) |job| job.source.total.load(.acquire) else r.total;
        const selected = if (self.job) |job| j.str(job.args, "plugin") catch "" else r.plugin[0..r.plugin_length];
        var value = try j.obj(a, .{
            .status = j.string(@tagName(r.status)),
            .stage = j.string(stage),
            .message = j.string(try a.dupe(u8, r.message[0..r.length])),
            .@"error" = j.string(if (r.err) |err| @errorName(err) else ""),
            .plugin = j.string(try a.dupe(u8, selected)),
            .source = j.string(try a.dupe(u8, self.source.?)),
            .unit = j.string(if (r.local) "package" else "byte"),
            .bytes = j.int(@intCast(bytes)),
            .total = j.int(@intCast(total)),
            .installed = j.int(@intCast(r.installed)),
            .reused = j.int(@intCast(r.reused)),
        });
        if (list) {
            try value.object.put(a, "packages", if (j.get(self.catalog.index, "packages")) |rows| try j.clone(a, rows) else V{ .array = std.json.Array.init(a) });
            try value.object.put(a, "serial", j.get(self.catalog.index, "serial") orelse j.int(0));
        }
        return value;
    }
};
