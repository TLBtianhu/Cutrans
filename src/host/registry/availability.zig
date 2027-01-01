//! Manual entry preferences belong to the data root. Only a caller choosing a
//! new entry checks them. Resolving packages for a work, including its history
//! and running workers, never consults this list.
const std = @import("std");
const j = @import("../values.zig");
const A = j.A;
const S = j.S;
const V = j.V;
const Dir = std.Io.Dir;
const file = "disabled.json";

pub const Preferences = struct {
    arena: std.heap.ArenaAllocator = .init(std.heap.page_allocator),
    names: std.StringArrayHashMapUnmanaged(void) = .empty,

    pub fn deinit(self: *Preferences) void {
        self.arena.deinit();
    }

    pub fn enabled(self: *const Preferences, name: S) bool {
        return !self.names.contains(name);
    }

    pub fn load(io: std.Io, dir: Dir) !Preferences {
        var prefs = Preferences{};
        errdefer prefs.deinit();
        const a = prefs.arena.allocator();
        const bytes = dir.readFileAlloc(io, file, a, .limited(4 * 1024 * 1024)) catch |err| {
            if (err == error.FileNotFound) return prefs;
            return err;
        };
        const items = try std.json.parseFromSliceLeaky([]const S, a, bytes, .{});
        for (items) |name| {
            try @import("../validator/manifest.zig").validName(name);
            if ((try prefs.names.getOrPut(a, name)).found_existing) return error.DuplicateDisabledPlugin;
        }
        return prefs;
    }

    // Re-read under the directory lock so two isolated sessions changing
    // different entries don't overwrite one another. Publish only after the
    // new file is complete. The set's address stays stable for every space.
    fn set(self: *Preferences, io: std.Io, home: S, name: S, enable: bool) !void {
        const base = try Dir.cwd().openDir(io, home, .{});
        defer base.close(io);
        const dir = try base.openDir(io, "Settings", .{ .iterate = true });
        defer dir.close(io);
        const lock: std.Io.File = .{ .handle = dir.handle, .flags = .{ .nonblocking = false } };
        if (!try lock.tryLock(io, .exclusive)) return error.SettingsBusy;
        var next = try load(io, dir);
        errdefer next.deinit();
        if (next.enabled(name) != enable) {
            const a = next.arena.allocator();
            if (enable) {
                _ = next.names.orderedRemove(name);
            } else {
                try next.names.put(a, try a.dupe(u8, name), {});
            }
            const bytes = try std.json.Stringify.valueAlloc(a, next.names.keys(), .{ .whitespace = .indent_1 });
            if (bytes.len > 4 * 1024 * 1024) return error.SettingsTooLarge;
            var tmp = try dir.createFileAtomic(io, file, .{ .replace = true });
            defer tmp.deinit(io);
            try tmp.file.writePositionalAll(io, bytes, 0);
            try tmp.file.sync(io);
            try tmp.replace(io);
            @import("../environment/assets.zig").syncDirectory(dir) catch |err|
                std.log.warn("saved {s}, directory sync failed ({s})", .{ file, @errorName(err) });
        }
        self.deinit();
        self.* = next;
    }
};

pub fn hasEntry(manifest: V) bool {
    if (j.get(manifest, "implements")) |entries| if (entries.object.count() != 0) return true;
    if (j.get(manifest, "services") != null) return true;
    if (j.get(manifest, "schema") != null or j.get(manifest, "player") != null) return true;
    if (j.get(manifest, "exports")) |offers| if (offers.object.count() != 0) return true;
    if (j.get(manifest, "editors")) |editors| return editors.object.count() != 0;
    return false;
}

pub fn call(session: anytype, a: A, args: V) !V {
    const name = try j.str(args, "plugin");
    const enable = try j.field(args, "enabled");
    if (enable != .bool) return error.ExpectedBoolean;
    const lib = &session.library;
    if (lib.all(name).len == 0) return error.MissingPackage;
    if (!lib.hasEntry(name)) return error.NoPluginEntry;
    const reply = try j.obj(a, .{ .plugin = j.string(name), .enabled = enable });
    const prefs = lib.preferences.?;
    if (!enable.bool) try session.saved_views.releasePackage(session, null, name, true);
    try prefs.set(lib.io, session.home, name, enable.bool);
    for (prefs.names.keys()) |key| session.gestures.remove(key);
    lib.changes += 1;
    session.service_cache.deinit();
    return reply;
}

test "a failed settings update preserves the previous choices" {
    const t = std.testing;
    var tmp = t.tmpDir(.{});
    defer tmp.cleanup();
    const home = ".zig-cache/tmp/" ++ tmp.sub_path;
    try tmp.dir.createDirPath(t.io, "Settings");
    var prefs = Preferences{};
    defer prefs.deinit();
    try prefs.set(t.io, home, "example.a", false);
    const bad = "[\"example.b\",\"example.b\"]";
    try tmp.dir.writeFile(t.io, .{ .sub_path = "Settings/" ++ file, .data = bad });
    try t.expectError(error.DuplicateDisabledPlugin, prefs.set(t.io, home, "example.a", true));
    try t.expect(!prefs.enabled("example.a") and prefs.enabled("example.b"));
    const saved = try tmp.dir.readFileAlloc(t.io, "Settings/" ++ file, t.allocator, .limited(128));
    defer t.allocator.free(saved);
    try t.expectEqualStrings(bad, saved);
}
