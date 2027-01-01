//! Real desktop queue, plugin and session. Scheduling tests deliberately
//! avoid relying on the rate at which a simulation clock advances.
const std = @import("std");
const host = @import("session");
const j = host.j;
const observation = @import("lane");
const expect = std.testing.expect;
const now = host.playback.now;

fn wait(io: std.Io, task: *observation.Request) !j.V {
    const sent = now(io);
    while (!task.ready.load(.acquire)) {
        if (now(io) - sent > 15 * std.time.ns_per_s) return error.Timeout;
        try std.Io.sleep(io, .fromMilliseconds(1), .awake);
    }
    return task.result;
}

fn measure(io: std.Io, a: j.A, session: *host.Session) !void {
    var detail: ?j.S = null;
    const space = try j.str(try session.call(a, "blank", j.empty, &detail), "space");
    for (1..6) |n| {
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
    var readers: [7]observation.Lane = @splat(.{});
    defer for (&readers) |*lane| lane.cancel();
    const remote = try j.obj(a, .{
        .space = j.string(space),
        .environment = j.string("cold"),
        .from = j.string(""),
    });
    const before = now(io);
    const metadata = try session.organize(a, "organize.source", remote, &detail, null);
    const titles = now(io) - before;
    try expect((try j.field(metadata, "comps")).object.count() == 1);
    const first = try j.field(try j.field(metadata, "comps"), "1");
    try expect(j.eq(try j.str(first, "title"), "Sample"));
    try expect(j.get(first, "values") == null);
    // Start four slow reads, then subscribe to one of them twice, and
    // withdraw the original subscriber while the compute remains live.
    for (readers[0..4], 1..) |*lane, id| {
        try lane.submit(session, "observe", try j.obj(a, .{
            .space = j.string(space),
            .id = j.int(@intCast(id)),
            .revision = j.int(5),
            .request = try j.obj(a, .{ .t = j.int(79) }),
        }), false);
    }
    for (readers[4..6]) |*lane| {
        try lane.submit(session, "observe", readers[0].task.?.args, false);
        try expect(lane.task == readers[0].task);
    }
    readers[0].cancel();
    try expect(!readers[4].task.?.cancelled.load(.acquire));
    // The parent writes a byte only after receiving all four begin markers.
    var b: [1]u8 = undefined;
    if (std.c.read(0, &b, 1) != 1 or b[0] != '4') return error.MissingBarrier;
    const sent = now(io);
    try readers[6].submit(session, "observe", try j.obj(a, .{
        .space = j.string(space),
        .id = j.int(5),
        .revision = j.int(5),
        .request = try j.obj(a, .{ .t = j.int(0) }),
    }), false);
    const fast = try wait(io, readers[6].task.?);
    const done = now(io);
    try expect((try j.field(try j.field(fast, "value"), "result")).integer == 4);
    for (readers[1..6]) |lane| try expect(!lane.task.?.ready.load(.acquire));
    for (readers[1..6]) |lane| {
        const result = try wait(io, lane.task.?);
        try expect((try j.field(try j.field(result, "value"), "result")).integer == 4);
    }
    std.debug.print("timing {d} {d} {d}\n", .{ titles, sent, done });
}

pub fn main(init: std.process.Init) !void {
    const a = init.arena.allocator();
    const args = try init.minimal.args.toSlice(a);
    var session = try host.Session.init(init.io, a, init.environ_map.get("CUTRANS_HOME").?, init.environ_map.get("CUTRANS_RUNTIME").?);
    defer session.deinit();
    var detail: ?j.S = null;
    for (args[1..]) |path| _ = try session.call(a, "install", try j.obj(a, .{ .path = j.string(path) }), &detail);
    try measure(init.io, a, &session);
}
