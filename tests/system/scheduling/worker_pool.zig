//! Real shared desktop Pool. Read progress under its mutex, never infer
//! that a job parked from elapsed time or a simulated UI clock.
const std = @import("std");
const host = @import("session");
const lane = @import("lane");
const j = host.j;
const expect = std.testing.expect;
const now = host.playback.now;
const ms = std.time.ns_per_ms;

fn wait(io: std.Io, task: *lane.Request) !j.V {
    const sent = now(io);
    while (!task.ready.load(.acquire)) {
        if (now(io) - sent > 8 * std.time.ns_per_s) return error.Timeout;
        try std.Io.sleep(io, .fromMilliseconds(1), .awake);
    }
    return task.result catch |err| {
        if (err != error.Cancelled and err != error.StaleInput) std.debug.print("{s} {s}: {s}\n", .{ task.op, @errorName(err), task.detail orelse "" });
        return err;
    };
}

fn count(pool: *lane.Pool) usize {
    pool.core.mutex.lockUncancelable(pool.core.io);
    defer pool.core.mutex.unlock(pool.core.io);
    var n: usize = 0;
    for (&pool.core.slots, pool.core.active) |*row, active| for (row) |*slot| {
        if (slot.task != null and slot.task != active) n += 1;
    };
    return n;
}

fn parked(pool: *lane.Pool, expected: usize) !void {
    const begin = now(pool.core.io);
    while (count(pool) < expected) {
        if (now(pool.core.io) - begin > 900 * ms) {
            std.debug.print("parked {d} of {d}\n", .{ count(pool), expected });
            return error.ParkTimeout;
        }
        try std.Io.sleep(pool.core.io, .fromMilliseconds(1), .awake);
    }
}

const Scene = struct {
    session: *host.Session,
    a: j.A,
    space: j.S,
    fn create(s: Scene, name: j.S, values: j.V) !i64 {
        var detail: ?j.S = null;
        const result = try s.session.call(s.a, "create", try j.obj(s.a, .{
            .space = j.string(s.space),
            .plugin = j.string(name),
            .values = values,
        }), &detail);
        return (try j.field(result, "id")).integer;
    }
    fn tile(s: Scene, hue: i64, delay: i64) !i64 {
        return s.create("demo.tiles34", try j.obj(s.a, .{ .hue = j.int(hue), .delay = j.int(delay), .mode = j.string(if (delay == 0) "direct" else "worker") }));
    }
    fn relay(s: Scene, source: i64) !i64 {
        return s.create("demo.relay34", try j.obj(s.a, .{ .source = j.int(source) }));
    }
    fn evidence(s: Scene, task: *lane.Request) host.ReadStamp.Status {
        const gate = s.session.gate.?;
        gate.lockUncancelable(s.session.io);
        defer gate.unlock(s.session.io);
        const space = s.session.spaces.get(s.space).?;
        return task.stamp.check(space.store.current(), &space.modules);
    }
    fn image(s: Scene, id: i64, w: i64) !j.V {
        return j.obj(s.a, .{ .space = j.string(s.space), .id = j.int(id), .request = try j.obj(s.a, .{ .width = j.int(w), .height = j.int(60) }) });
    }
    fn large(s: Scene, id: i64) !j.V {
        return j.obj(s.a, .{ .space = j.string(s.space), .id = j.int(id), .request = try j.obj(s.a, .{ .width = j.int(3840), .height = j.int(2160) }) });
    }
    fn submit(s: Scene, op: j.S, args: j.V) !j.V {
        var l: lane.Lane = .{};
        defer l.cancel();
        try l.submit(s.session, op, args, j.eq(op, "observe"));
        return j.clone(s.a, try wait(s.session.io, l.task.?));
    }
    fn write(s: Scene, id: i64, name: j.S, value: j.V) !i64 {
        var patches = std.json.Array.init(s.a);
        try patches.append(try j.obj(s.a, .{ .op = j.string("replace"), .path = j.string(name), .value = value }));
        const r = try s.submit("patch", try j.obj(s.a, .{ .space = j.string(s.space), .id = j.int(id), .patches = j.V{ .array = patches } }));
        return (try j.field(r, "revision")).integer;
    }
};

const Chain = struct {
    tile: i64,
    middle: i64,
    outer: i64,
    sibling: i64,

    fn create(s: Scene, hue: i64, delay: i64) !Chain {
        const tile = try s.tile(hue, delay);
        const middle = try s.relay(tile);
        return .{ .tile = tile, .middle = middle, .outer = try s.relay(middle), .sibling = try s.relay(tile) };
    }
};

// Three initially independent call stacks converge on the same pending
// producer. A fourth subscribes after the first has already left.
fn handoff(s: Scene, pool: *lane.Pool, chain: Chain, other: i64, nested_first: bool, cancel_all: bool) !u64 {
    const io = pool.core.io;
    var lanes: [4]lane.Lane = @splat(.{});
    defer for (&lanes) |*l| l.cancel();
    const target = if (nested_first) chain.tile else chain.outer;
    try lanes[0].submit(s.session, "observe", try s.large(if (nested_first) chain.outer else chain.tile), true);
    try parked(pool, 1);
    try lanes[1].submit(s.session, "observe", try s.large(target), true);
    try lanes[2].submit(s.session, "observe", try s.large(chain.sibling), true);
    try parked(pool, 3);
    for (lanes[0..3]) |l| try expect(s.evidence(l.task.?) == .valid);
    const first = lanes[0].task.?;
    _ = first.refs.fetchAdd(1, .monotonic);
    defer first.release();
    lanes[0].cancel();
    // The plugin polls every 5 ms. It must keep its worker after the first
    // subscriber leaves, even when the producer was a nested read.
    try std.Io.sleep(io, .fromMilliseconds(35), .awake);
    try lanes[3].submit(s.session, "observe", try s.large(target), true);
    try parked(pool, 4);
    _ = try s.write(chain.sibling, "/level", j.int(29));
    for (lanes[1..]) |l| try expect(s.evidence(l.task.?) == .valid);
    _ = try s.write(chain.sibling, "/source", j.int(other));
    try expect(s.evidence(lanes[2].task.?) == .stale);
    for ([_]usize{ 1, 3 }) |i| try expect(s.evidence(lanes[i].task.?) == .valid);
    const obsolete = lanes[2].task.?;
    _ = obsolete.refs.fetchAdd(1, .monotonic);
    defer obsolete.release();
    lanes[2].cancel();
    try std.testing.expectError(error.Cancelled, wait(io, obsolete));
    const started = now(io);
    if (cancel_all) {
        lanes[1].cancel();
        try std.Io.sleep(io, .fromMilliseconds(35), .awake);
        try expect(!first.ready.load(.acquire));
        lanes[3].cancel();
    } else {
        const left = lanes[1].task.?;
        const right = lanes[3].task.?;
        _ = try wait(io, left);
        _ = try wait(io, right);
        try expect(std.mem.eql(u8, left.raw.image.?.display(), right.raw.image.?.display()));
        try expect(left.raw.image.?.display().len == 3840 * 2160 * 4);
        try expect(left.raw.image.?.block.? == right.raw.image.?.block.?);
        try expect(left.raw.image.?.display().ptr == right.raw.image.?.display().ptr);
        _ = try s.write(chain.middle, "/source", j.int(other));
        // Only the reader which actually traversed this caller depends on it.
        for ([_]*lane.Request{ left, right }) |task| {
            try expect(s.evidence(task) == (if (nested_first) host.ReadStamp.Status.valid else .stale));
        }
        _ = try s.write(chain.tile, "/hue", j.int(190));
        for ([_]*lane.Request{ left, right }) |task| try expect(s.evidence(task) == .stale);
    }
    try std.testing.expectError(error.Cancelled, wait(io, first));
    const elapsed = now(io) - started;
    if (cancel_all) try expect(elapsed < 1000 * ms);
    return elapsed;
}

fn measure(io: std.Io, a: j.A, session: *host.Session) !void {
    var detail: ?j.S = null;
    const s = Scene{ .session = session, .a = a, .space = try j.str(try session.call(a, "blank", j.empty, &detail), "space") };
    var slow: [9]i64 = undefined;
    for (&slow, 40..) |*id, hue| {
        const tile = try s.tile(@intCast(hue), 1250);
        id.* = try s.create("demo.relay34", try j.obj(a, .{ .source = j.int(tile) }));
    }
    const fast = try s.tile(70, 0);
    const short = try s.tile(71, 10);
    const closer = try s.tile(72, 4000);
    const outer_first = try Chain.create(s, 101, 600);
    const tile_first = try Chain.create(s, 102, 600);
    const abandoned = try Chain.create(s, 103, 4000);
    const tone = try s.create("test.tone", j.empty);

    var gate = std.Io.Mutex.init;
    session.gate = &gate;
    defer session.gate = null;
    var pool: lane.Pool = undefined;
    try pool.start(io, false);
    var running = true;
    defer if (running) pool.stop();
    const stream = try s.submit("playback.start", try j.obj(a, .{ .space = j.string(s.space), .id = j.int(tone), .silent = j.V{ .bool = true } }));
    const audio = try j.obj(a, .{ .session = try j.field(stream, "session") });
    var readers: [11]lane.Lane = @splat(.{});
    defer for (&readers) |*l| l.cancel();
    const started = now(io);
    for (slow, 0..) |id, i| try readers[i].submit(session, "observe", try s.image(id, 96), true);
    try parked(&pool, 9);
    // Two distinct readers of a parked producer. Cancel only one.
    for (readers[9..]) |*l| try l.submit(session, "observe", readers[0].task.?.args, true);
    try parked(&pool, 11);
    const all = now(io);
    const discarded = readers[10].task.?;
    _ = discarded.refs.fetchAdd(1, .monotonic);
    defer discarded.release();
    readers[10].cancel();
    try std.testing.expectError(error.Cancelled, wait(io, discarded));
    const sent = now(io);
    _ = try s.submit("observe", try s.image(fast, 96));
    const done = now(io);
    _ = try s.submit("observe", try s.image(short, 96));
    const small = now(io);
    const revision = try s.write(tone, "/gain", .{ .float = 0.07 });
    // This pending read must not publish an outdated picture after an edit.
    _ = try s.write(slow[8] - 1, "/hue", j.int(80));
    const edited = now(io);
    for (readers[0..10]) |l| try expect(!l.task.?.ready.load(.acquire));
    try std.Io.sleep(io, .fromMilliseconds(180), .awake);
    const live = try s.submit("playback.status", audio);
    try expect((try j.field(live, "outputFrames")).integer > (try j.field(stream, "outputFrames")).integer);
    try expect((try j.field(live, "peak")).float > 0.05);
    try expect(!readers[0].task.?.ready.load(.acquire));
    for (readers[0..10], 0..) |l, i| {
        if (i == 8) {
            try std.testing.expectError(error.StaleInput, wait(io, l.task.?));
            continue;
        }
        _ = try wait(io, l.task.?);
        try expect(l.task.?.raw.image.?.display().len == 96 * 60 * 4);
    }
    try expect(std.mem.eql(u8, readers[0].task.?.raw.image.?.display(), readers[9].task.?.raw.image.?.display()));
    const elapsed = now(io) - started;
    const stopped = try s.submit("playback.stop", audio);
    try expect((try j.field(stopped, "underruns")).integer == 0);
    try expect((try j.field(stopped, "missingFrames")).integer == 0);
    const outer_ns = try handoff(s, &pool, outer_first, fast, true, false);
    const direct_ns = try handoff(s, &pool, tile_first, fast, false, false);
    const abandoned_ns = try handoff(s, &pool, abandoned, fast, true, true);

    // Saturate all regular read slots with followers, then fill the bounded
    // queue. A late independent view still uses the reserve.
    var tail: [540]lane.Lane = @splat(.{});
    defer for (&tail) |*l| l.cancel();
    const input = try s.image(closer, 96);
    try tail[0].submit(session, "observe", input, true);
    try parked(&pool, 1);
    var refused: usize = 0;
    for (tail[1..]) |*l| l.submit(session, "observe", input, true) catch |err| {
        if (err != error.ObservationQueueFull) return err;
        refused += 1;
    };
    try expect(refused > 0);
    try parked(&pool, 16);
    // Withdraw queued work before submitting another request. Even the
    // reserve cannot accept submissions when the queue itself is full.
    for (tail[500..]) |*l| l.cancel();
    _ = try s.submit("observe", try s.image(fast, 97));
    try expect(!tail[0].task.?.ready.load(.acquire));
    for (tail[1..]) |*l| l.cancel();
    const closing = now(io);
    pool.stop();
    running = false;
    const closed = now(io);
    try std.testing.expectError(error.Cancelled, wait(io, tail[0].task.?));
    try expect(pool.core.reads.len == 0 and pool.core.commands.len == 0 and count(&pool) == 0);
    const report = try std.json.Stringify.valueAlloc(a, .{
        .workers = pool.core.workers.len,
        .parked = readers.len,
        .park_ns = all - started,
        .cancel_ns = sent - all,
        .fast_ns = done - sent,
        .short_ns = small - done,
        .edits_ns = edited - small,
        .gain_revision = revision,
        .elapsed_ns = elapsed,
        .outer_first_ns = outer_ns,
        .direct_first_ns = direct_ns,
        .all_cancelled_ns = abandoned_ns,
        .frames_during = (try j.field(live, "outputFrames")).integer - (try j.field(stream, "outputFrames")).integer,
        .callbacks = try j.field(stopped, "callbacks"),
        .missing_frames = try j.field(stopped, "missingFrames"),
        .peak = try j.field(live, "peak"),
        .refused = refused,
        .close_ns = closed - closing,
    }, .{});
    try std.Io.File.stdout().writeStreamingAll(io, report);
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
