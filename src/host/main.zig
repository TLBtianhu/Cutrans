const std = @import("std");
pub fn main(init: std.process.Init) !void {
    const args = try init.minimal.args.toSlice(init.arena.allocator());
    if (!try @import("session.zig").cli(init, args)) return error.UseMcpOrRun;
}
