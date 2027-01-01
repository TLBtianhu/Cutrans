//! The packages one editing space works with, one version of each. Which
//! versions exist on disk is the business of packages.zig. Reading a package
//! never executes it. The first symbol request links the module.
const std = @import("std");
const manifest_data = @import("modules_manifest.zig");
const native = @import("modules_runtime.zig");
const leases = @import("../execution/bridge/leases.zig");
const Package = manifest_data.Package;
const Allocator = std.mem.Allocator;
const Str = []const u8;
const Value = std.json.Value;
const j = @import("../values.zig");
const eq = @import("../values.zig").eq;
const contains = manifest_data.contains;
const validSymbol = manifest_data.validSymbol;
const heap = std.heap.c_allocator;
const Visit = enum { unseen, active, done };

/// LLVM and the linker, shared by every set and every worker.
pub const Compiler = struct {
    refs: std.atomic.Value(usize) = .init(1),
    value: native.Runtime,

    pub fn create(path: Str) !*Compiler {
        if (path.len == 0 or std.mem.findScalar(u8, path, 0) != null) return error.InvalidPath;
        const name = try heap.dupeSentinel(u8, path, 0);
        defer heap.free(name);
        const self = try heap.create(Compiler);
        errdefer heap.destroy(self);
        self.* = .{ .value = try native.Runtime.init(name) };
        return self;
    }

    pub fn retain(self: *Compiler) *Compiler {
        _ = self.refs.fetchAdd(1, .monotonic);
        return self;
    }

    pub fn release(self: *Compiler) void {
        if (self.refs.fetchSub(1, .acq_rel) != 1) return;
        self.value.deinit();
        heap.destroy(self);
    }
};

/// Says which package failed and where, after its own memory is gone.
pub const Why = struct {
    buf: [600]u8 = undefined,
    text: Str = "",

    pub fn set(self: *Why, name: Str, detail: Str) void {
        self.text = std.fmt.bufPrint(&self.buf, "{s}: {s}", .{ name, detail[0..@min(detail.len, 400)] }) catch "CTI";
    }
};

/// One version of one package. Read once, never changed, and shared by every
/// set that uses it. Its bytes outlive an uninstall until the last user ends.
pub const Installed = struct {
    const closing = std.math.maxInt(usize);

    refs: std.atomic.Value(usize) = .init(1),
    arena: std.heap.ArenaAllocator,
    pkg: Package,
    release_number: i64 = 1,
    // A registry retains code and manifests in memory, not the attachment
    // directory. A single atomic word arbitrates first open vs. uninstall.
    file_leases: std.atomic.Value(usize) = .init(0),
    /// Where its files lie. Empty while it only exists in memory.
    folder: Str = "",
    /// The worker made and checked this private copy in Downloads. Only it
    /// can be moved into place without recopying the original input.
    staged: bool = false,
    /// Attached files, relative to folder/files and in order.
    files: []const Str = &.{},
    size: u64 = 0,
    inspected: std.atomic.Value(bool) = .init(false),
    inspection: std.Io.Mutex = .init,

    /// The declaration is checked here, the code only when someone needs it.
    pub fn read(archive: Str, why: *Why) !*Installed {
        const self = try heap.create(Installed);
        self.* = .{ .arena = .init(heap), .pkg = undefined };
        errdefer self.release();
        const a = self.arena.allocator();
        why.text = "CTI";
        const unpacked = try manifest_data.Archive.parse(a, archive);
        var location: Str = "plugin.json";
        self.pkg = Package.init(a, unpacked, &location) catch |err| {
            why.set(unpacked.name, location);
            return err;
        };
        why.text = "";
        self.size = archive.len;
        return self;
    }

    pub fn retain(self: *Installed) *Installed {
        _ = self.refs.fetchAdd(1, .monotonic);
        return self;
    }

    pub fn release(self: *Installed) void {
        if (self.refs.fetchSub(1, .acq_rel) != 1) return;
        self.arena.deinit();
        heap.destroy(self);
    }

    pub fn digest(self: *const Installed) Str {
        return &self.pkg.sha256;
    }

    fn borrowFiles(self: *Installed) !void {
        var readers = self.file_leases.load(.acquire);
        while (true) {
            if (readers == closing) return error.StaleInput;
            if (readers == closing - 1) return error.TooManyReaders;
            readers = self.file_leases.cmpxchgWeak(readers, readers + 1, .acq_rel, .acquire) orelse return;
        }
    }

    fn returnFiles(self: *Installed) void {
        const readers = self.file_leases.fetchSub(1, .acq_rel);
        std.debug.assert(readers != 0 and readers != closing);
    }

    /// Reserve before deleting the receipt. Retired instances stay closed,
    /// even if a new installation later occupies the same directory.
    pub fn reserveRemoval(self: *Installed) !void {
        if (self.file_leases.cmpxchgStrong(0, closing, .acq_rel, .acquire) != null) return error.PackageInUse;
    }

    pub fn cancelRemoval(self: *Installed) void {
        std.debug.assert(self.file_leases.load(.acquire) == closing);
        self.file_leases.store(0, .release);
    }

    /// Lists the entry points. Several sets may ask for them at once.
    fn inspect(self: *Installed, compiler: *Compiler) !void {
        if (self.inspected.load(.acquire)) return;
        // Only this installation's symbol map and arena need protection.
        const io = std.Io.Threaded.global_single_threaded.io();
        self.inspection.lockUncancelable(io);
        defer self.inspection.unlock(io);
        if (self.inspected.load(.monotonic)) return;
        const a = self.arena.allocator();
        const symbols = try compiler.value.inspect(a, self.pkg.source);
        self.pkg.symbols = .empty;
        var it = std.mem.tokenizeScalar(u8, symbols, '\n');
        while (it.next()) |line| {
            const capability = line[0] == '@';
            const sym = if (capability) line[1..] else line;
            if (!validSymbol(sym)) return error.InvalidSymbol;
            const key = try a.dupeSentinel(u8, sym, 0);
            try self.pkg.symbols.put(a, key, .{ .name = key, .capability = capability });
        }
        self.inspected.store(true, .release);
    }

    // The receipt lists names in byte order. Jump to an attachment or to
    // the first child of a directory, even if "voice.bin" sorts between
    // "voice" and "voice/sample". No need to scan every sample per read.
    fn firstAtLeast(self: *const Installed, path: Str) usize {
        var left: usize = 0;
        var right = self.files.len;
        while (left < right) {
            const mid = left + (right - left) / 2;
            if (std.mem.lessThan(u8, self.files[mid], path)) left = mid + 1 else right = mid;
        }
        return left;
    }

    pub fn hasFile(self: *const Installed, a: Allocator, path: Str, directory: bool) !bool {
        if (path.len == 0) return directory and self.files.len != 0;
        const i = self.firstAtLeast(path);
        if (i == self.files.len) return false;
        if (eq(self.files[i], path)) return true;
        if (!directory) return false;
        const prefix = try a.print("{s}/", .{path});
        defer a.free(prefix);
        const k = self.firstAtLeast(prefix);
        return k < self.files.len and std.mem.startsWith(u8, self.files[k], prefix);
    }

    /// An attached file or a folder of them. Only what the receipt lists has
    /// an address, so a plugin cannot walk out of its own package.
    fn file(self: *const Installed, a: Allocator, path: Str) !?[:0]const u8 {
        if (self.folder.len == 0 or !try self.hasFile(a, path, true)) return null;
        return try a.printSentinel("{s}/files{s}{s}", .{ self.folder, if (path.len == 0) "" else "/", path }, 0);
    }
};

/// Owned by an evaluation, not by the lifetime of the playback registry
/// or an uncommitted job. Files are immutable per Installed, so repeated
/// accesses, including directory reads, need just one lease per version.
pub const OpenFiles = struct {
    items: std.ArrayList(*Installed) = .empty,

    pub fn get(self: *OpenFiles, a: Allocator, modules: *Modules, name: Str, path: Str) !?[:0]const u8 {
        try modules.observePackage(name);
        const item = modules.installed(name) orelse return null;
        const file = try item.file(a, path) orelse return null;
        if (std.mem.findScalar(*Installed, self.items.items, item) == null) {
            try self.items.ensureUnusedCapacity(a, 1);
            try item.borrowFiles();
            self.items.appendAssumeCapacity(item);
        }
        return file;
    }

    /// Called after the last plugin cleanup, before releasing the arena and registry.
    pub fn deinit(self: *OpenFiles) void {
        for (self.items.items) |item| item.returnFiles();
        self.* = .{};
    }
};

const Entry = struct {
    origin: *Installed,
    pkg: *const Package,
    image: ?*native.Image = null,
    // Complete only when ready. A worker can choose different versions of
    // the same provider's dependencies, so this belongs to the registry.
    closure: [64]u8 = undefined,
    // Each resolved version occurs once, even in a diamond. The registry
    // still owns each Installed. A retained instance copies only the values.
    versions: std.array_hash_map.Auto(*Installed, [64]u8) = .empty,
    visit: Visit = .unseen,
    ready: bool = false,
    touched: bool = false,
    entry_used: bool = false,

    // A leaf already stores everything we need. Do not allocate another
    // table for it on each evaluation worker.
    fn origins(e: *const Entry) []const *Installed {
        return if (e.pkg.deps.len == 0) @as(*const [1]*Installed, &e.origin) else e.versions.keys();
    }

    fn digests(e: *const Entry) []const [64]u8 {
        return if (e.pkg.deps.len == 0) @as(*const [1][64]u8, &e.pkg.sha256) else e.versions.values();
    }

    fn release(e: *Entry) void {
        if (e.image) |image| image.release();
        e.versions.deinit(heap);
        e.origin.release();
    }
};

pub const Modules = struct {
    pub const Validation = @import("../evaluation/validation_cache.zig").Cache;
    a: Allocator,
    cache_dir: Str,
    runtime: *Compiler,
    readonly: bool = false,
    tracking: bool = false,
    absent: std.StringHashMapUnmanaged(void) = .empty,
    decoration_files: OpenFiles = .{},
    /// One bounded set per editing space. A worker retains it until the last
    /// read, even if the owner closes the space while a callback is running.
    validation: ?*Validation = null,
    results: ?*@import("../evaluation/projection_cache.zig").Cache = null,
    // Shared only by session-owned registries. Running workers take an
    // independent snapshot that can finish even when the entry is hidden.
    preferences: ?*const @import("availability.zig").Preferences = null,
    packages: std.StringArrayHashMapUnmanaged(*Entry) = .empty,
    owners: std.StringHashMapUnmanaged(*Entry) = .empty,
    diagnostic: Str = "",

    /// Stand-alone set with a compiler of its own.
    pub fn init(a: Allocator, runtime_path: Str, cache_dir: Str) !Modules {
        const compiler = try Compiler.create(runtime_path);
        defer compiler.release();
        return empty(a, compiler, cache_dir);
    }

    /// a must live as long as the set. The cache directory must exist.
    pub fn empty(a: Allocator, compiler: *Compiler, cache_dir: Str) !Modules {
        if (cache_dir.len == 0 or std.mem.findScalar(u8, cache_dir, 0) != null) return error.InvalidPath;
        return .{ .a = a, .cache_dir = try a.dupe(u8, cache_dir), .runtime = compiler.retain() };
    }

    pub fn deinit(self: *Modules) void {
        self.decoration_files.deinit();
        if (self.validation) |memo| memo.release();
        if (self.results) |cache| cache.release();
        for (self.packages.values()) |e| e.release();
        self.runtime.release();
        self.* = undefined;
    }

    fn insert(self: *Modules, item: *Installed) !*Entry {
        const e = try self.a.create(Entry);
        errdefer self.a.destroy(e);
        e.* = .{ .origin = item, .pkg = &item.pkg };
        const formats = item.pkg.formats.keys();
        for (formats) |fmt| if (self.owners.get(fmt)) |owner| {
            self.diagnostic = try self.a.print("{s}: {s} already declared by {s}", .{ item.pkg.name, fmt, owner.pkg.name });
            return error.DuplicateFormat;
        };
        try self.owners.ensureUnusedCapacity(self.a, @intCast(formats.len));
        try self.packages.put(self.a, item.pkg.name, e);
        for (formats) |fmt| self.owners.putAssumeCapacity(fmt, e);
        _ = item.retain();
        return e;
    }

    /// Exactly the wanted versions, which have to work together. The others
    /// come along unchecked. One that does not fit says so when it is used.
    pub fn compose(a: Allocator, compiler: *Compiler, cache_dir: Str, wanted: []const *Installed, others: []const *Installed, diagnostic: *Str) !Modules {
        var self = try empty(a, compiler, cache_dir);
        errdefer self.deinit();
        errdefer diagnostic.* = self.diagnostic;
        for (wanted) |item| _ = try self.insert(item);
        for (others) |item| {
            if (self.packages.contains(item.pkg.name)) continue;
            _ = self.insert(item) catch |err| if (err == error.DuplicateFormat) continue else return err;
        }
        for (wanted) |item| try self.visit(self.packages.get(item.pkg.name).?, true);
        self.diagnostic = "";
        return self;
    }

    /// Copy registry entries, never mutable loader state, diagnostics or images.
    /// This operation only retains archives. Resolution happens on the worker.
    pub fn fork(self: *const Modules, a: Allocator) !Modules {
        var copy = try empty(a, self.runtime, self.cache_dir);
        errdefer copy.deinit();
        if (self.validation) |memo| copy.validation = memo.retain();
        if (self.results) |cache| copy.results = cache.retain();
        copy.readonly = true;
        copy.tracking = true;
        for (self.packages.values()) |e| _ = try copy.insert(e.origin);
        if (self.preferences) |p| {
            const pref = try a.create(@import("availability.zig").Preferences);
            pref.* = .{};
            for (p.names.keys()) |name| try pref.names.put(a, try a.dupe(u8, name), {});
            copy.preferences = pref;
        }
        return copy;
    }

    fn stillBound(self: *const Modules, now: *const Modules, name: Str) bool {
        const entry = self.packages.get(name) orelse return now.installed(name) == null;
        // Hiding an entry should not invalidate a running computation that
        // uses its already selected resource. Recheck only explicit launches.
        return now.installed(name) == entry.origin and (!entry.entry_used or self.enabled(name) == now.enabled(name));
    }

    /// Detached computations recheck even failed lookups. Jobs and playback
    /// have their own read evidence, and do not mutate a shared snapshot.
    pub fn observePackage(self: *Modules, name: Str) !void {
        if (!self.tracking) return;
        if (self.packages.get(name)) |entry| {
            entry.touched = true;
        } else if (!self.absent.contains(name)) {
            try self.absent.put(self.a, try self.a.dupe(u8, name), {});
        }
    }

    /// Static dependencies go through visit. Optional data joins the check
    /// only when looked up, including a cache hit whose proof used it.
    pub fn validFor(self: *const Modules, now: *const Modules) bool {
        for (self.packages.values()) |e| if (e.touched) {
            if (!self.stillBound(now, e.pkg.name)) return false;
        };
        var missing = self.absent.keyIterator();
        while (missing.next()) |name| if (now.installed(name.*) != null) return false;
        return true;
    }

    /// Call on the owning thread before handing the result to a worker.
    /// Each worker resolves its own native handles and uses its own visit marks.
    pub fn snapshot(self: *Modules, a: Allocator, packages: Value) !Modules {
        if (packages != .object) return error.ExpectedObject;
        var copy = try empty(a, self.runtime, self.cache_dir);
        errdefer copy.deinit();
        copy.readonly = true;
        for (packages.object.keys(), packages.object.values()) |name, expected| {
            const source = self.packages.get(name) orelse return error.MissingPackage;
            if (expected != .string or !eq(expected.string, &source.pkg.sha256)) return error.PackageDigestMismatch;
            _ = try copy.insert(source.origin);
        }
        // Files to open are no dependency and no part of the environment.
        // The worker still has to find them.
        const count = copy.packages.count();
        for (0..count) |i| for (copy.packages.values()[i].pkg.data) |name| {
            if (copy.packages.contains(name)) continue;
            if (self.packages.get(name)) |source| _ = try copy.insert(source.origin);
        };
        for (0..count) |i| try copy.require(copy.packages.keys()[i]);
        return copy;
    }

    pub fn manifest(self: *const Modules, name: Str) ?Value {
        return (self.packages.get(name) orelse return null).pkg.manifest;
    }

    pub fn digest(self: *const Modules, name: Str) ?Str {
        return &(self.packages.get(name) orelse return null).pkg.sha256;
    }

    pub fn installed(self: *const Modules, name: Str) ?*Installed {
        return (self.packages.get(name) orelse return null).origin;
    }

    /// Detached UI frames borrow decorations until layout ends. In the live
    /// inspector the session gate already excludes removal during drawing.
    pub fn file(self: *Modules, a: Allocator, name: Str, path: Str) !?[:0]const u8 {
        if (self.readonly) return self.decoration_files.get(self.a, self, name, path);
        return (self.packages.get(name) orelse return null).origin.file(a, path);
    }

    pub fn format(self: *const Modules, name: Str) ?Value {
        return (self.owners.get(name) orelse return null).pkg.formats.get(name);
    }

    fn byName(_: void, x: Value, y: Value) bool {
        return std.mem.lessThan(u8, x.object.get("name").?.string, y.object.get("name").?.string);
    }

    pub fn enabled(self: *const Modules, name: Str) bool {
        return if (self.preferences) |prefs| prefs.enabled(name) else true;
    }

    /// Entry availability has no effect on require(), which checks dependencies.
    pub fn authoring(self: *const Modules, name: Str) !void {
        const entry = self.packages.get(name) orelse return;
        if (!self.enabled(name)) return error.PluginDisabled;
        if (self.readonly) {
            entry.entry_used = true;
            entry.touched = true;
        }
    }

    pub fn list(self: *const Modules, a: Allocator) !Value {
        return self.declarations(a, false);
    }

    pub fn all(self: *const Modules, a: Allocator) !Value {
        return self.declarations(a, true);
    }

    /// Like manifest(), the declarations are borrowed until removal. Sorting
    /// the result must never reorder the registry's internal hash table.
    fn declarations(self: *const Modules, a: Allocator, include_disabled: bool) !Value {
        var out = try std.json.Array.initCapacity(a, self.packages.count());
        for (self.packages.values()) |e| {
            if (include_disabled or self.enabled(e.pkg.name)) out.appendAssumeCapacity(e.pkg.manifest);
        }
        std.mem.sort(Value, out.items, {}, byName);
        return .{ .array = out };
    }

    const Editor = struct {
        name: Str,
        primary: bool,

        fn preferred(_: void, x: Editor, y: Editor) bool {
            if (x.primary != y.primary) return x.primary;
            return std.mem.lessThan(u8, x.name, y.name);
        }
    };

    pub const Presentation = union(enum) { all, standalone, slot: Str };

    pub fn editorsFor(self: *Modules, a: Allocator, target: Str) !Value {
        return self.selectEditors(a, target, .all);
    }

    /// A separately installed editor may be waiting for its target or a
    /// library. Don't let that hide the other providers or disable the target.
    pub fn selectEditors(self: *Modules, a: Allocator, target: Str, where: Presentation) !Value {
        // Probe through borrowed indices. Errors for a temporarily missing
        // dependency belong to this query, not the session's permanent arena.
        var probe = self.*;
        probe.a = a;
        var choices: std.ArrayList(Editor) = .empty;
        defer choices.deinit(a);
        providers: for (self.packages.values()) |e| {
            if (!self.enabled(e.pkg.name)) continue;
            var checked = false;
            for (e.pkg.editors.keys(), e.pkg.editors.values()) |key, editor| {
                if (!eq(editor.object.get("target").?.string, target)) continue;
                switch (where) {
                    .all => {},
                    .standalone => if (editor.object.get("embeddedOnly")) |flag| {
                        if (flag.bool) continue;
                    },
                    .slot => |slot| {
                        const at = editor.object.get("slot") orelse continue;
                        if (!eq(at.string, slot)) continue;
                    },
                }
                if (!checked) {
                    probe.require(e.pkg.name) catch |err| {
                        if (err == error.OutOfMemory) return err;
                        continue :providers;
                    };
                    checked = true;
                }
                try choices.append(a, .{
                    .name = try a.print("{s}/{s}", .{ e.pkg.name, key }),
                    .primary = if (editor.object.get("primary")) |flag| flag.bool else false,
                });
            }
        }
        std.mem.sort(Editor, choices.items, {}, Editor.preferred);
        var out = try std.json.Array.initCapacity(a, choices.items.len);
        for (choices.items) |choice| out.appendAssumeCapacity(.{ .string = choice.name });
        return .{ .array = out };
    }

    fn note(self: *Modules, name: Str, detail: Str) void {
        self.diagnostic = self.a.print("{s}: {s}", .{ name, detail }) catch "CTI";
    }

    /// Look at the code as well, so that only a usable package gets in.
    pub fn examine(self: *Modules, item: *Installed) !void {
        self.diagnostic = "";
        item.inspect(self.runtime) catch |err| {
            self.note(item.pkg.name, self.runtime.value.detail(err));
            return err;
        };
        if (item.pkg.missingEntry()) |missing| {
            self.note(item.pkg.name, missing);
            return error.MissingSymbol;
        }
        var location: Str = "implements";
        item.pkg.checkEntries(self.owners, &location) catch |err| {
            self.note(item.pkg.name, location);
            return err;
        };
    }

    /// In memory only. Returns the name.
    pub fn install(self: *Modules, archive: Str) !Str {
        var why: Why = .{};
        const item = Installed.read(archive, &why) catch |err| {
            self.diagnostic = self.a.dupe(u8, why.text) catch "CTI";
            return err;
        };
        defer item.release();
        try self.examine(item);
        if (self.packages.get(item.pkg.name)) |old| {
            if (!eq(&old.pkg.sha256, &item.pkg.sha256)) return error.PackageAlreadyInstalled;
            return old.pkg.name;
        }
        try self.add(item);
        return item.pkg.name;
    }

    /// The new package can close a dependency cycle or resolve a previous
    /// forward reference. It leaves no trace if any of that fails.
    pub fn add(self: *Modules, item: *Installed) !void {
        if (self.readonly) return error.ReadOnlyModules;
        self.diagnostic = "";
        const e = try self.insert(item);
        errdefer self.withdraw(e);
        self.resetVisits();
        for (self.packages.values()) |candidate| try self.visit(candidate, true);
        try self.checkEditors(e.pkg);
    }

    /// Another version under the same name. When two packages change together,
    /// each arrives while the other is still old. Neither may keep the other
    /// out, so what does not fit yet stays visible and explains itself in use.
    pub fn swap(self: *Modules, item: *Installed) !void {
        if (self.readonly) return error.ReadOnlyModules;
        self.diagnostic = "";
        const old = self.packages.get(item.pkg.name) orelse {
            _ = try self.insert(item);
            return self.reconsider(item.pkg.name);
        };
        if (eq(&old.pkg.sha256, &item.pkg.sha256)) return;
        const before = old.origin.retain();
        defer before.release();
        self.drop(item.pkg.name);
        _ = self.insert(item) catch |err| {
            const why = self.diagnostic;
            _ = try self.insert(before);
            self.diagnostic = why;
            return err;
        };
    }

    /// Images linked without this package have to be built again.
    fn reconsider(self: *Modules, name: Str) void {
        self.resetVisits();
        self.invalidate(self.packages.get(name).?);
        self.resetVisits();
    }

    /// The caller checks live users.
    pub fn drop(self: *Modules, name: Str) void {
        std.debug.assert(!self.readonly);
        const e = self.packages.get(name) orelse return;
        self.resetVisits();
        self.invalidate(e);
        self.withdraw(e);
    }

    fn withdraw(self: *Modules, e: *Entry) void {
        for (e.pkg.formats.keys()) |fmt| _ = self.owners.remove(fmt);
        _ = self.packages.swapRemove(e.pkg.name);
        e.release();
        self.a.destroy(e);
    }

    fn invalidate(self: *Modules, entry: *Entry) void {
        if (entry.visit == .done) return;
        entry.visit = .done;
        entry.ready = false;
        entry.versions.clearRetainingCapacity();
        for (self.packages.values()) |dependent| {
            if (contains(dependent.pkg.deps, entry.pkg.name)) self.invalidate(dependent);
        }
        if (entry.image) |image| image.release();
        entry.image = null;
    }

    fn checkEditors(self: *Modules, pkg: *const Package) !void {
        var binding: Str = "editors";
        Package.checkViewBindings(self.a, pkg, self.packages, &binding) catch |err| {
            self.note(pkg.name, binding);
            return err;
        };
        for (pkg.editors.keys(), pkg.editors.values()) |key, editor| {
            const target = editor.object.get("target").?.string;
            const entry = self.packages.get(target) orelse continue;
            if (eq(target, pkg.name)) continue; // checked by Declaration.check
            var location: Str = "schema";
            Package.checkEditor(self.a, editor, entry.pkg.manifest, &location) catch |err| {
                self.diagnostic = try self.a.print("{s}: editors.{s}.{s} → {s}", .{ pkg.name, key, location, target });
                return err;
            };
        }
    }

    fn resetVisits(self: *Modules) void {
        for (self.packages.values()) |e| e.visit = .unseen;
    }

    fn visit(self: *Modules, e: *Entry, partial: bool) anyerror!void {
        e.touched = true;
        if (e.visit == .done or e.ready) return;
        const p = e.pkg;
        errdefer if (self.diagnostic.len == 0) {
            self.diagnostic = self.a.dupe(u8, p.name) catch "CTI";
        };
        if (e.visit == .active) return error.DependencyCycle;
        e.visit = .active;
        var incomplete = false;
        for (p.deps) |dep| {
            const child = self.packages.get(dep) orelse {
                if (!partial) {
                    self.note(p.name, dep);
                    return error.MissingDependency;
                }
                incomplete = true;
                continue;
            };
            if (contains(p.links, dep) and !child.pkg.canLink()) {
                self.note(p.name, dep);
                return error.NotLinkLibrary;
            }
            try self.visit(child, partial);
        }
        var location: Str = "formats";
        manifest_data.checkBindings(p, self.owners, incomplete, &location) catch |err| {
            self.note(p.name, location);
            return err;
        };
        // A new or replaced format may change the required entry even
        // when the installed implementation's bitcode is unchanged.
        if (p.manifest.object.contains("implements")) try self.examine(e.origin);
        if (!partial) {
            try self.checkEditors(p);
            // Use receipt digests, which include attachments as well as the
            // manifest and code. The manifest fixes the order of the children.
            // A short-lived query may have substituted a scratch allocator
            // for self.a, so the entry owns its table independently.
            if (p.deps.len == 0) {
                e.closure = p.sha256;
            } else {
                e.versions.clearRetainingCapacity();
                try e.versions.put(heap, e.origin, p.sha256);
                var h = std.crypto.hash.sha2.Sha256.init(.{});
                h.update(&p.sha256);
                for (p.deps) |dep| {
                    const child = self.packages.get(dep).?;
                    h.update(&child.closure);
                    for (child.origins(), child.digests()) |origin, version|
                        try e.versions.put(heap, origin, version);
                }
                e.closure = std.fmt.bytesToHex(h.finalResult(), .lower);
            }
            e.ready = true;
        }
        e.visit = .done;
    }

    fn resolve(self: *Modules, name: Str) !*Entry {
        self.diagnostic = "";
        const entry = self.packages.get(name) orelse {
            self.note(name, "missing package");
            return error.MissingPackage;
        };
        if (!entry.ready) {
            self.resetVisits();
            try self.visit(entry, false);
        }
        return entry;
    }

    pub fn require(self: *Modules, name: Str) !void {
        _ = try self.resolve(name);
    }

    pub fn callScope(self: *Modules, package: Str) leases.Scope {
        return .{
            .registry = self,
            .caller = package,
            .image = package,
            .lookup = instanceProvider,
            .link = linkedScope,
            .symbol = importedSymbol,
        };
    }

    fn linkedScope(scope: leases.Scope, name: Str) !leases.Scope {
        const self: *const Modules = @ptrCast(@alignCast(scope.registry));
        const owner = self.packages.get(scope.caller) orelse return error.MissingPackage;
        if (!contains(owner.pkg.links, name)) return error.UndeclaredDependency;
        const dep = self.packages.get(name) orelse return error.MissingPackage;
        var child = scope;
        child.selected = null;
        child.caller = dep.pkg.name;
        return child;
    }

    /// Data advertised by a direct library may be consumed alongside its API.
    /// Deeper implementation dependencies belong to the library's own calls.
    pub fn declaresFile(self: *const Modules, caller: Str, name: Str) bool {
        const owner = self.packages.get(caller) orelse return false;
        if (eq(caller, name) or contains(owner.pkg.data, name)) return true;
        for (owner.pkg.deps) |dep| {
            const direct = self.packages.get(dep) orelse continue;
            if (eq(dep, name) or contains(direct.pkg.data, name)) return true;
        }
        return false;
    }

    fn retainCode(raw: *anyopaque) void {
        const image: *native.Image = @ptrCast(@alignCast(raw));
        image.retain();
    }

    fn releaseCode(raw: *anyopaque) void {
        const image: *native.Image = @ptrCast(@alignCast(raw));
        image.release();
    }

    // Checked under the instance lock before granting a lease or starting
    // construction. A worker holding an older snapshot cannot repopulate a
    // removed version, even when identical bytes have since been installed.
    fn available(raw: *const anyopaque) bool {
        const provider: *const Entry = @ptrCast(@alignCast(raw));
        for (provider.origins()) |origin|
            if (origin.file_leases.load(.acquire) == Installed.closing) return false;
        return true;
    }

    // Entry resolution has already checked the entire hard dependency graph.
    // Stay read-only here: a loaded service binding may have concurrent clients.
    fn instanceProvider(scope: leases.Scope, requested: ?Str) ?leases.Provider {
        const self: *const Modules = @ptrCast(@alignCast(scope.registry));
        const owner = self.packages.get(scope.caller) orelse return null;
        const name = requested orelse scope.caller;
        if (!eq(scope.caller, name) and !contains(owner.pkg.deps, name)) return null;
        const provider = self.packages.get(name) orelse return null;
        const code = self.packages.get(scope.image) orelse return null;
        if (!owner.ready or !provider.ready) return null;
        return .{
            .name = provider.pkg.name,
            .digest = provider.closure,
            .packages = provider.digests(),
            .pin = .{
                .context = code.image orelse return null,
                .retain = retainCode,
                .release = releaseCode,
                .source = provider,
                .valid = available,
            },
        };
    }

    /// Include the selected implementation and its static closure. Works for
    /// environment pins, one-off action arguments and temporary player roots.
    /// Entries borrow this registry until the consumer publishes its snapshot.
    pub fn include(self: *Modules, a: Allocator, pins: *Value, name: Str, depth: usize) anyerror!void {
        if (depth > 256) return error.DependencyDepth;
        if (j.get(pins.*, name) != null) return;
        const e = try self.resolve(name);
        try pins.object.put(a, e.pkg.name, j.string(&e.pkg.sha256));
        for (e.pkg.deps) |dep| try self.include(a, pins, dep, depth + 1);
    }

    fn linkOrder(self: *Modules, e: *Entry, order: *std.ArrayList(native.Source)) !void {
        if (e.visit == .done) return;
        for (e.pkg.links) |dep| try self.linkOrder(self.packages.get(dep).?, order);
        try order.append(heap, e.pkg.source);
        e.visit = .done;
    }

    pub fn optional(self: *Modules, name: Str, entry: Str) !?*const anyopaque {
        const e = try self.resolve(name);
        if (!validSymbol(entry)) return error.InvalidSymbol;
        e.origin.inspect(self.runtime) catch |err| {
            self.note(name, self.runtime.value.detail(err));
            return err;
        };
        const key = e.pkg.symbols.get(entry) orelse return null;
        if (e.image == null) {
            self.resetVisits();
            var order: std.ArrayList(native.Source) = .empty;
            defer order.deinit(heap);
            try self.linkOrder(e, &order);
            e.image = self.runtime.value.load(self.cache_dir, order.items) catch |err| {
                self.note(name, self.runtime.value.detail(err));
                return err;
            };
        }
        return e.image.?.symbol(key.name) catch |err| {
            self.note(name, entry);
            return err;
        };
    }

    pub fn symbol(self: *Modules, name: Str, entry: Str) !*const anyopaque {
        return try self.optional(name, entry) orelse {
            self.note(name, entry);
            return error.MissingSymbol;
        };
    }

    /// ct.symbol may supply a native callback to an instance constructor.
    /// Linked code already lives in the caller's image. Retain late-bound
    /// dependencies as well, before giving the pointer to the caller.
    fn importedSymbol(scope: leases.Scope, requested: Str, entry: Str) !leases.Symbol {
        const self: *Modules = @ptrCast(@alignCast(scope.registry));
        const owner = self.packages.get(scope.caller) orelse return error.MissingPackage;
        const selected = requested.len != 0 and requested[0] == '@';
        const name = if (selected) blk: {
            const choice = scope.selected orelse return error.UndeclaredCapability;
            if (!eq(requested[1..], choice.format)) return error.UndeclaredCapability;
            if (!eq(entry, choice.entry)) return error.InvalidCapabilityEntry;
            break :blk choice.package;
        } else requested;
        if (!selected and !eq(scope.caller, name) and !contains(owner.pkg.deps, name)) return error.UndeclaredDependency;
        const code = self.packages.get(scope.image) orelse return error.MissingPackage;
        const caller_image = code.image orelse return error.MissingSymbol;
        const ptr = try self.symbol(name, entry);
        const target = self.packages.get(name).?;
        // A per-action binding is held by this snapshot only. Retaining it
        // from the static caller would pin all past choices, or form cycles.
        if (!selected) try caller_image.bind(target.image.?);
        var child = scope;
        child.selected = null;
        child.caller = target.pkg.name;
        child.image = target.pkg.name;
        return .{ .address = ptr, .scope = child };
    }
};

test {
    _ = @import("modules_test.zig");
}
