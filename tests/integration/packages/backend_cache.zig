// Load a complete registry in a fresh process on every cache test. This uses
// the production link closure, native loader and stamp check.
const std = @import("std");
const Modules = @import("registry").Modules;
const Apply = *const fn (f64) callconv(.c) f64;

pub fn main(init: std.process.Init) !void {
    const a = init.arena.allocator();
    const args = try init.minimal.args.toSlice(a);
    var modules = try Modules.init(a, args[1], args[2]);
    defer modules.deinit();
    errdefer std.debug.print("registry {s}\n", .{modules.diagnostic});
    for (args[4..]) |path| {
        const archive = try std.Io.Dir.cwd().readFileAlloc(init.io, path, a, .limited(8 << 20));
        _ = try modules.install(archive);
    }
    const apply: Apply = @ptrCast(@alignCast(try modules.symbol("test.apply", "apply")));
    try std.testing.expectEqual(try std.fmt.parseFloat(f64, args[3]), apply(3));
}
