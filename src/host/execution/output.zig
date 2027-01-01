//! One job owns a directory and an ordered list of byte lengths. The caller
//! owns the arena. No output payload is retained by the session or the job.
const std = @import("std");
const Dir = std.Io.Dir;
const j = @import("../values.zig");
const syncDirectory = @import("../environment/assets.zig").syncDirectory;
const S = j.S;

pub const Files = struct {
    io: std.Io,
    a: j.A,
    path: S,
    parent: ?Dir = null,
    stage: ?Dir = null,
    temp: S = "",
    lengths: std.StringArrayHashMapUnmanaged(u64) = .empty,

    // Check before queueing. The no-replace rename below is authoritative
    // even if another writer races this check or a second job wins.
    pub fn init(io: std.Io, a: j.A, path: S) !Files {
        if (!std.fs.path.isAbsolute(path) or std.mem.findScalar(u8, path, 0) != null)
            return error.ExpectedAbsolutePath;
        const leaf = std.fs.path.basename(path);
        if (leaf.len == 0 or j.eq(leaf, ".") or j.eq(leaf, "..")) return error.InvalidDestination;
        const parent = try Dir.cwd().openDir(io, std.fs.path.dirname(path) orelse return error.InvalidDestination, .{ .iterate = true });
        errdefer parent.close(io);
        if (parent.statFile(io, leaf, .{ .follow_symlinks = false })) |_| {
            return error.PathAlreadyExists;
        } else |err| if (err != error.FileNotFound) return err;
        return .{ .io = io, .a = a, .path = try a.dupe(u8, path), .parent = parent };
    }

    pub fn begin(self: *Files) !void {
        var nonce: u128 = undefined;
        self.io.random(std.mem.asBytes(&nonce));
        const temp = try self.a.print(".cutrans-output-{x}", .{nonce});
        const dir = self.parent.?;
        try dir.createDir(self.io, temp, .default_dir);
        self.temp = temp;
        self.stage = try dir.openDir(self.io, temp, .{ .iterate = true, .follow_symlinks = false });
    }

    pub fn close(self: *Files) void {
        const parent = self.parent orelse return;
        if (self.stage) |dir| dir.close(self.io);
        if (self.temp.len != 0) parent.deleteTree(self.io, self.temp) catch |err|
            std.log.warn("cannot clear output stage {s} ({s})", .{ self.temp, @errorName(err) });
        parent.close(self.io);
        self.parent = null;
        self.stage = null;
    }

    fn valid(name: S) bool {
        if (name.len == 0 or name.len > 255 or j.eq(name, ".") or j.eq(name, "..") or !std.unicode.utf8ValidateSlice(name)) return false;
        for (name) |c| switch (c) {
            0...31, 127, '/', '\\', ':' => return false,
            else => {},
        };
        return true;
    }

    pub fn write(self: *Files, name: S, offset: u64, data: S) !void {
        if (!valid(name)) return error.InvalidOutputName;
        const old = self.lengths.get(name);
        if (offset > (old orelse 0) or data.len > std.math.maxInt(i64) - offset)
            return error.InvalidOutputOffset;
        const dir = self.stage.?;
        // Bound the open descriptor count even for a frame sequence or
        // interleaved stems. An alias of a different name fails O_EXCL.
        const file = if (old == null)
            try dir.createFile(self.io, name, .{ .exclusive = true })
        else
            try dir.openFile(self.io, name, .{ .mode = .write_only, .follow_symlinks = false });
        defer file.close(self.io);
        try file.writePositionalAll(self.io, data, offset);
        if (old) |size| {
            self.lengths.getPtr(name).?.* = @max(size, offset + data.len);
        } else try self.lengths.put(self.a, try self.a.dupe(u8, name), data.len);
    }

    // Finish all potentially long writes before serializing publication
    // against a last-minute cancellation.
    pub fn seal(self: *Files) !void {
        if (self.lengths.count() == 0) return error.MissingOutput;
        const dir = self.stage.?;
        for (self.lengths.keys(), self.lengths.values()) |name, size| {
            const file = try dir.openFile(self.io, name, .{ .mode = .write_only, .follow_symlinks = false });
            defer file.close(self.io);
            if ((try file.stat(self.io)).size != size) return error.IncompleteOutput;
            try file.sync(self.io);
        }
        try syncDirectory(dir);
        dir.close(self.io);
        self.stage = null;
    }

    pub fn publish(self: *Files) !void {
        const dir = self.parent.?;
        try dir.renamePreserve(self.temp, dir, std.fs.path.basename(self.path), self.io);
        self.temp = "";
    }

    pub fn describe(self: *const Files, a: j.A) !j.V {
        var list = std.json.Array.init(a);
        for (self.lengths.keys(), self.lengths.values()) |name, size| {
            try list.append(try j.obj(a, .{
                .name = j.string(try a.dupe(u8, name)),
                .bytes = j.int(@intCast(size)),
            }));
        }
        return .{ .array = list };
    }
};
