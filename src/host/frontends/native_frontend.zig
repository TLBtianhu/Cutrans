//! An alternate shell never opens an environment. It only loads its own
//! code and borrows one connection to an existing owner for its lifetime.
const std = @import("std");
const j = @import("../values.zig");
const ipc = @import("attach.zig");
const paths = @import("paths.zig");
const Library = @import("../repository/packages.zig").Library;
const Endpoint = extern struct { fd: std.c.fd_t };

pub fn launch(init: std.process.Init, args: []const j.S) !void {
    if (args.len == 0) return error.MissingArgument;
    const home = try paths.profile(init);
    const a = init.arena.allocator();
    var endpoint = Endpoint{ .fd = try ipc.open(home, .run) };
    defer _ = std.c.close(endpoint.fd);
    if (std.c.fcntl(endpoint.fd, std.c.F.SETFL, @as(c_int, 0)) < 0) return error.SocketFailed;
    if (@import("builtin").os.tag == .macos) {
        const one: c_int = 1;
        if (std.c.setsockopt(endpoint.fd, std.c.SOL.SOCKET, std.c.SO.NOSIGPIPE, @ptrCast(&one), @sizeOf(c_int)) < 0) return error.SocketFailed;
    }
    var library = try Library.init(init.io, home, try paths.runtime(init));
    defer library.deinit();
    var detail: ?j.S = null;
    errdefer if (detail) |message| std.log.err("{s}", .{message});
    var modules = try library.compose(a, j.empty, &detail);
    defer modules.deinit();
    var pool: @import("../execution/bridge_pool.zig").Pool = .{};
    defer pool.deinit();
    const resource = try pool.own(a, "ct.endpoint", &endpoint, 0, null, null);
    var argv = std.json.Array.init(a);
    for (args[1..]) |s| try argv.append(j.string(s));
    const input = try j.obj(a, .{ .args = j.V{ .array = argv }, .endpoint = try pool.put(a, .{ .resource = resource }) });
    const result = try @import("../registry/services.zig").invokeWithPool(&modules, a, "frontend", args[0], input, &detail, &pool);
    if (result != .object) return error.InvalidServiceResult;
}
