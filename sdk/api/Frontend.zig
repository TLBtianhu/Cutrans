//! A borrowed frontend connection. Keep exchanges ordered and do not close fd.
//! Join workers before returning from ct_service. See Frontends.md.
const std = @import("std");
const ct = @import("Cutrans.zig");
const Frontend = @This();
const Endpoint = extern struct { fd: c_int };

fd: c_int,

pub fn fromInput(c: ct.Call, input: ct.Value) ?Frontend {
    const value = c.get(input, "endpoint");
    if (c.kind(value) != ct.abi.CT_RESOURCE) return null;
    const endpoint: *const Endpoint = @ptrCast(@alignCast(c.handle(value, "ct.endpoint") orelse return null));
    return .{ .fd = endpoint.fd };
}

fn sendAll(stream: Frontend, bytes: []const u8) !void {
    var offset: usize = 0;
    while (offset < bytes.len) {
        const n = std.c.send(stream.fd, bytes[offset..].ptr, bytes.len - offset, std.c.MSG.NOSIGNAL);
        if (std.c.errno(n) == .INTR) continue;
        if (n <= 0) return error.Disconnected;
        offset += @intCast(n);
    }
}

/// One compact JSON command without a newline. The caller owns the reply
/// (also without a newline). On transport/allocation failure stop using fd.
pub fn exchange(stream: Frontend, allocator: std.mem.Allocator, command: []const u8) ![]u8 {
    if (command.len > 32 * 1024 * 1024 or std.mem.trim(u8, command, " \t").len == 0 or
        std.mem.indexOfAny(u8, command, "\r\n") != null) return error.InvalidCommand;
    try stream.sendAll(command);
    try stream.sendAll("\n");

    var reply: std.ArrayList(u8) = .empty;
    defer reply.deinit(allocator);
    var bytes: [4096]u8 = undefined;
    while (true) {
        const n = std.c.recv(stream.fd, &bytes, bytes.len, 0);
        if (std.c.errno(n) == .INTR) continue;
        if (n <= 0) return error.Disconnected;
        const chunk = bytes[0..@intCast(n)];
        if (std.mem.indexOfScalar(u8, chunk, '\n')) |end| {
            // A subsequent reply is impossible without a second request.
            if (end + 1 != chunk.len) return error.InvalidReply;
            try reply.appendSlice(allocator, chunk[0..end]);
            return reply.toOwnedSlice(allocator);
        }
        try reply.appendSlice(allocator, chunk);
    }
}
