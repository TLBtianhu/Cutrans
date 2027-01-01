//! The owner's stdin controls lifetime. Both owner and attached clients use
//! the concurrent session entry; no socket or stdio I/O owns the gate.
const std = @import("std");
const host = @import("../session.zig");
const j = host.j;

const Runtime = struct {
    session: *host.Session,
    observations: host.ObservationScheduler(host).Pool,
};

fn dispatch(ctx: *anyopaque, a: j.A, op: j.S, args: j.V, peer: ?host.transport.Connection) !j.V {
    const runtime: *Runtime = @ptrCast(@alignCast(ctx));
    var detail: ?j.S = null;
    return runtime.observations.dispatch(runtime.session, a, op, args, &detail, peer) catch |err| {
        const message = try a.print("{s} {s} {s}", .{ op, @errorName(err), detail orelse "" });
        return j.obj(a, .{ .err = j.string(@errorName(err)), .message = j.string(message) });
    };
}

fn disconnect(ctx: *anyopaque, client: j.S) void {
    const runtime: *Runtime = @ptrCast(@alignCast(ctx));
    const session = runtime.session;
    const gate = session.gate.?;
    gate.lockUncancelable(session.io);
    defer gate.unlock(session.io);
    session.disconnect(client);
}

pub fn serve(session: *host.Session) !void {
    var gate: std.Io.Mutex = .init;
    session.gate = &gate;
    defer session.gate = null;
    var runtime = Runtime{ .session = session, .observations = .{ .io = session.io } };
    defer runtime.observations.stop();
    const endpoint = try host.attach_ipc.Desktop.init(std.heap.c_allocator, session.home, &runtime, dispatch, disconnect);
    // Stop and join every worker before the caller flushes the final revision.
    defer endpoint.deinit();
    try host.transport.serve(false, &runtime, dispatch);
}
