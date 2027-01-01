//! Occupy ordinary renderers with non-cooperative calls and fill the queue.
//! The parent process reads plugin markers before releasing this barrier.
const std = @import("std");
const host = @import("session");
const j = host.j;
const observation = @import("lane");
const ui = @import("nanoui").ui;
const expect = std.testing.expect;
const now = host.playback.now;

fn wait(io: std.Io, task: *observation.Request) !j.V {
    const sent = now(io);
    while (!task.ready.load(.acquire)) {
        if (now(io) - sent > 12 * std.time.ns_per_s) return error.Timeout;
        try std.Io.sleep(io, .fromMicroseconds(100), .awake);
    }
    return task.result;
}

fn check(v: j.V) !void {
    try expect((try j.field(try j.field(v, "value"), "result")).integer == 4);
}

fn barrier(byte: u8) !void {
    var b: [1]u8 = undefined;
    if (std.c.read(0, &b, 1) != 1 or b[0] != byte) return error.MissingBarrier;
}

fn blocked(pool: *observation.Pool, session: *host.Session, wanted: host.demand.Request, cancelled: *bool) void {
    var arena = std.heap.ArenaAllocator.init(std.heap.page_allocator);
    defer arena.deinit();
    var detail: ?j.S = null;
    _ = pool.core.waitLatest(session, arena.allocator(), wanted, &detail, null) catch |err| {
        cancelled.* = err == error.Superseded;
        return;
    };
}

fn replacements(io: std.Io, pool: *observation.Pool, session: *host.Session, a: j.A, wanted: host.demand.Request) !void {
    var superseded = [_]bool{ false, false };
    var readers: [2]std.Thread = undefined;
    var started: usize = 0;
    const begin, const done = times: {
        defer for (readers[0..started]) |thread| thread.join();
        // Each replacement has the same observer and view, but switches
        // to a new composition. Neither slow callback checks cancellation.
        for (&readers, 0..) |*thread, i| {
            var args = try j.copy(a, wanted.args);
            try args.object.put(a, "id", j.int(@intCast(7 + i)));
            try args.object.put(a, "request", try j.obj(a, .{ .t = j.int(79) }));
            thread.* = try std.Thread.spawn(.{}, blocked, .{ pool, session, try host.demand.Request.parse(args), &superseded[i] });
            started += 1;
            try barrier(@intCast('1' + i));
        }
        var replacement = try j.copy(a, wanted.args);
        try replacement.object.put(a, "request", try j.obj(a, .{ .t = j.int(4) }));
        var detail: ?j.S = null;
        const sent = now(io);
        try check(try pool.core.waitLatest(session, a, try host.demand.Request.parse(replacement), &detail, null));
        break :times .{ sent, now(io) };
    };
    try expect(superseded[0] and superseded[1]);
    std.debug.print("replace {d} {d}\n", .{ begin, done });
}

pub fn main(init: std.process.Init) !void {
    const a = init.arena.allocator();
    const io = init.io;
    const args = try init.minimal.args.toSlice(a);
    var session = try host.Session.init(io, a, init.environ_map.get("CUTRANS_HOME").?, init.environ_map.get("CUTRANS_RUNTIME").?);
    defer session.deinit();
    var detail: ?j.S = null;
    for (args[1..]) |path| _ = try session.call(a, "install", try j.obj(a, .{ .path = j.string(path) }), &detail);
    const space = try j.str(try session.call(a, "blank", j.empty, &detail), "space");
    for (1..9) |n| {
        const result = try session.call(a, "create", try j.obj(a, .{
            .space = j.string(space),
            .plugin = j.string("test.parallel"),
        }), &detail);
        try expect((try j.field(result, "id")).integer == n);
    }
    var gate = std.Io.Mutex.init;
    session.gate = &gate;
    defer session.gate = null;
    var pool: observation.Pool = undefined;
    try pool.start(io, false);
    defer pool.stop();
    const Lane = observation.Lane;
    var background: [5]Lane = @splat(.{});
    defer for (&background) |*lane| lane.cancel();
    for (&background, 1..) |*lane, id| {
        try lane.submit(&session, "observe", try j.obj(a, .{
            .space = j.string(space),
            .id = j.int(@intCast(id)),
            .request = try j.obj(a, .{ .t = j.int(79) }),
        }), false);
    }
    try barrier('5');
    var queued: [512]Lane = @splat(.{});
    defer for (&queued) |*lane| lane.cancel();
    const exact = try j.obj(a, .{ .space = j.string(space), .id = j.int(6), .request = try j.obj(a, .{ .t = j.int(1) }) });
    const shared = try j.obj(a, .{ .space = j.string(space), .id = j.int(6), .revision = j.int(8), .request = try j.obj(a, .{ .t = j.int(3) }) });
    try queued[0].submit(&session, "observe", shared, true);
    for (queued[1..]) |*lane| try lane.submit(&session, "observe", exact, false);
    var extra = Lane{};
    defer extra.cancel();
    try std.testing.expectError(error.ObservationQueueFull, extra.submit(&session, "observe", exact, false));
    const wanted = try host.demand.Request.parse(try j.obj(a, .{
        .space = j.string(space),
        .id = j.int(6),
        .observer = j.string("live"),
        .viewId = j.string("left"),
        .demand = j.string("latest"),
        .demandTarget = j.string("focus"),
        .request = try j.obj(a, .{ .t = j.int(2) }),
    }));
    const begin = now(io);
    try extra.submit(&session, "read", try j.obj(a, .{ .space = j.string(space), .id = j.int(6), .path = j.string("/input") }), false);
    try expect((try j.field(try wait(io, extra.task.?), "value")).integer == 4);
    const sent = now(io);
    var refused = false;
    const result = pool.core.waitLatest(&session, a, wanted, &detail, null) catch |err| retry: {
        if (err != error.ObservationQueueFull) return err;
        // Measure dispatch separately when admission itself failed.
        refused = true;
        for (&queued) |*lane| lane.cancel();
        break :retry try pool.core.waitLatest(&session, a, wanted, &detail, null);
    };
    const done = now(io);
    try check(result);
    if (!refused) {
        for (&queued) |*lane| try expect(!lane.task.?.started.load(.acquire));
        // Only animationFrame() uses this headless context, never text.
        var context = ui.Context.init(a, undefined);
        defer context.deinit();
        var canvas = Lane{};
        defer canvas.cancel();
        {
            gate.lockUncancelable(io);
            defer gate.unlock(io);
            try expect(try canvas.observe(&context, &session, shared, .latest, 0) == null);
            try expect(canvas.task == queued[0].task);
        }
        try check(try wait(io, canvas.task.?));
        const adopted = canvas.poll(&context) orelse return error.MissingCanvasRequest;
        defer adopted.release();
        try expect(adopted == queued[0].task);
        for (queued[1..]) |*lane| try expect(!lane.task.?.started.load(.acquire));
    }
    const shared_done = now(io);
    for (&queued) |*lane| lane.cancel();
    for (&background) |*lane| try check(try wait(io, lane.task.?));
    std.debug.print("timing {d} {d} {d} {d} {d} {d}\n", .{ begin, sent, done, @intFromBool(refused), pool.core.count, shared_done });
    try replacements(io, &pool, &session, a, wanted);
}
