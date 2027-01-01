const std = @import("std");
const S = []const u8;
const A = std.mem.Allocator;
const macos = @import("builtin").os.tag == .macos;
pub fn profile(init: std.process.Init) !S {
    if (init.environ_map.get("CUTRANS_HOME")) |p| return p;
    const home = init.environ_map.get("HOME") orelse return error.SetCutransHome;
    const suffix = if (macos) "/Library/Application Support/Cutrans-49" else "/.local/share/cutrans49";
    return init.arena.allocator().print("{s}{s}", .{ home, suffix });
}

// dyld provides the launch path without requiring filesystem access to
// ancestor directories. Resolve the bundle name once, even after renaming.
pub fn application(a: A) !?S {
    if (!macos) return null;
    var buf: [std.posix.PATH_MAX + 1]u8 = undefined;
    var n: u32 = buf.len;
    if (std.c._NSGetExecutablePath(&buf, &n) != 0) return error.ExecutablePathTooLong;
    const dir = std.fs.path.dirname(std.mem.sliceTo(&buf, 0)) orelse return error.MissingExecutableDir;
    if (!std.mem.endsWith(u8, dir, ".app/Contents/MacOS")) return null;
    return try std.fs.path.resolve(a, &.{ dir, "../.." });
}

/// Directory with the app and optional installation sources. A bare
/// build uses its own directory or the prefix above a bin directory.
pub fn installationDir(io: std.Io, a: A) !S {
    if (try application(a)) |app| return std.fs.path.dirname(app) orelse error.MissingInstallationDir;
    const dir = try std.process.executableDirPathAlloc(io, a);
    if (std.mem.eql(u8, std.fs.path.basename(dir), "bin")) return std.fs.path.dirname(dir) orelse dir;
    return dir;
}

pub fn runtime(init: std.process.Init) !S {
    const a = init.arena.allocator();
    const library = @import("../platform/target.zig").compiler;
    if (try application(a)) |app| return std.fs.path.join(a, &.{ app, "Contents/Resources/Runtime", library });
    // Unbundled tools can select a development runtime explicitly.
    if (init.environ_map.get("CUTRANS_RUNTIME")) |p| return p;
    const directory = try std.process.executableDirPathAlloc(init.io, a);
    for ([_]S{ "Runtime", "../Runtime" }) |rel| {
        const file = try std.fs.path.resolve(a, &.{ directory, rel, library });
        std.Io.Dir.cwd().access(init.io, file, .{}) catch continue;
        return file;
    }
    return error.SetCutransRuntime;
}
