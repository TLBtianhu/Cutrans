//! The live step uses CUTRANS_TEST_LLVM and CUTRANS_TEST_MODULES_DIR from
//! tests/system/accept.py with the two demos and a separately installed CTI canvas.
const std = @import("std");
const host = @import("session");
const canvas = @import("canvas");
const ui = @import("nanoui").ui;
const j = host.j;
const T = std.testing;

fn env(name: [:0]const u8) !j.S {
    return std.mem.span(std.c.getenv(name) orelse return error.MissingTestEnvironment);
}

const Scene = struct {
    session: *host.Session,
    space: j.S,
    id: i64,
    revision: i64 = 0,
    playing: bool = false,
    time: f64 = 0,
    slots: [3]canvas.Canvas = @splat(.{}),
    problem: ?anyerror = null,

    fn args(s: *Scene, i: usize) canvas.Args {
        return .{
            .session = s.session,
            .space = s.space,
            .id = s.id,
            .revision = s.revision,
            .playing = s.playing,
            .t = s.time,
            .observer = ([_]j.S{ "a", "b", "c" })[i],
            .view_id = "same",
            .editor = if (i < 2) "demo.dial/main" else null,
            .player = if (i == 2) "demo.dial" else null,
        };
    }

    fn draw(s: *Scene, c: *ui.Context) void {
        if (s.session.gate) |g| g.lockUncancelable(T.io);
        defer if (s.session.gate) |g| g.unlock(T.io);
        s.render(c) catch |err| {
            s.problem = err;
        };
    }

    fn render(s: *Scene, c: *ui.Context) !void {
        const a = c.alloc();
        var detail: ?j.S = null;
        const state = try s.session.call(a, "state", try j.obj(a, .{ .space = j.string(s.space) }), &detail);
        s.revision = (try j.field(state, "revision")).integer;
        const page = ui.div(c).sizeFull().row();
        defer page.end();
        for (&s.slots, 0..) |*cell, i| try cell.show(c, s.args(i));
    }

    fn presented(ptr: *anyopaque, c: *ui.Context) void {
        const s: *Scene = @ptrCast(@alignCast(ptr));
        for (&s.slots) |*slot| slot.presented(c);
    }

    fn check(s: *Scene, t: *ui.Tester, revision: i64, x: u32, red: [3]u8) !void {
        if (s.problem) |err| return err;
        try T.expectEqual(revision, s.revision);
        const image = try t.render(T.allocator);
        defer image.deinit(T.allocator);
        for (red, 0..) |channel, i| {
            const px = image.width * 20 + i * 100 + x;
            try T.expectEqual(channel, image.bytes[px * 4 + 2]);
        }
    }
};

test "an editor's private guide and provisional values are invisible to its peer and player" {
    var arena = std.heap.ArenaAllocator.init(T.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const dir = try env("CUTRANS_TEST_MODULES_DIR");
    var nonce: [12]u8 = undefined;
    T.io.random(&nonce);
    const home = try a.print("{s}/canvas-{x}", .{ try env("CUTRANS_SCRATCH_DIR"), nonce });
    const cwd = std.Io.Dir.cwd();
    try cwd.createDir(T.io, home, .default_dir);
    defer cwd.deleteTree(T.io, home) catch @panic("cannot release test home");
    var session = try host.Session.init(T.io, a, home, try env("CUTRANS_TEST_LLVM"));
    defer session.deinit();
    var detail: ?j.S = null;
    const provider = try env("CUTRANS_TEST_CANVAS_CTI");
    _ = try session.call(a, "install", try j.obj(a, .{ .path = j.string(provider) }), &detail);
    for ([_]j.S{ "demo.scale", "demo.dial" }) |name| {
        const path = try a.print("{s}/{s}.cti", .{ dir, name });
        _ = try session.call(a, "install", try j.obj(a, .{ .path = j.string(path) }), &detail);
    }
    const space = try j.str(try session.call(a, "blank", j.empty, &detail), "space");
    const create = try j.obj(a, .{ .space = j.string(space), .plugin = j.string("demo.dial") });
    const item = try session.call(a, "create", create, &detail);
    var scene = Scene{ .session = &session, .space = space, .id = (try j.field(item, "id")).integer };
    defer for (&scene.slots) |*cell| cell.deinit();
    var t: ui.Tester = undefined;
    var view = ui.View.init(&scene, Scene.draw);
    view.after_frame = Scene.presented;
    try t.init(T.allocator, view, .{ .width = 300, .height = 40, .scale = 1 });
    defer t.deinit();
    t.settle(0.1);
    try scene.check(&t, 1, 50, .{ 255, 255, 33 });
    try checkWatch(&scene, a, &t);
    _ = try scene.slots[0].view(a, scene.args(0), try j.obj(a, .{ .guides = j.V{ .bool = false } }));
    t.frame();
    try scene.check(&t, 1, 50, .{ 33, 255, 33 });
    t.down(30, 20);
    t.move(75, 20);
    try scene.check(&t, 1, 60, .{ 22, 33, 33 });
    t.key(.escape);
    t.up();
    try scene.check(&t, 1, 60, .{ 33, 33, 33 });
    t.down(75, 20);
    t.move(160, 20);
    t.up();
    try scene.check(&t, 2, 60, .{ 22, 22, 22 });
    t.click(75, 20);
    try scene.check(&t, 2, 60, .{ 22, 22, 22 });
    _ = try session.call(a, "undo", try j.obj(a, .{ .space = j.string(space) }), &detail);
    t.frame();
    try scene.check(&t, 3, 50, .{ 33, 255, 33 });
    t.click(275, 20);
    try scene.check(&t, 3, 60, .{ 33, 33, 33 });

    // Another writer wins while the first editor is holding a draft. Once
    // the pointer is captured, this editor writes amount from x/span without
    // reading amount. The collision must be reported by the write merge.
    t.down(75, 20);
    const change = try j.obj(a, .{
        .space = j.string(space),
        .id = j.int(scene.id),
        .revision = j.int(3),
        .values = try j.obj(a, .{ .amount = j.V{ .float = 0.375 } }),
    });
    _ = try session.call(a, "write", change, &detail);
    t.up();
    try T.expectEqual(error.Conflict, scene.problem orelse return error.ExpectedConflict);
    try T.expect(!scene.slots[0].active());
    scene.problem = null;
    try scene.check(&t, 4, 30, .{ 22, 22, 22 });
    try scene.check(&t, 4, 60, .{ 33, 33, 33 });

    // Without a GUI pool, only the streaming player has its own worker.
    // The next test below also covers the real GUI scheduling policy.
    scene.playing = true;
    scene.time = 1;
    t.frame();
    try T.expect(scene.slots[0].frames.last == null and scene.slots[1].frames.last == null);
    try T.expect(scene.slots[2].frames.last != null);
    scene.playing = false;
    scene.time = 2;
    t.frame();
    try T.expect(scene.slots[2].frames.last == null);
    try T.expectEqual(2.0, scene.slots[2].bound.?.t);
    try scene.check(&t, 4, 30, .{ 22, 22, 22 });
    try checkStream(&scene, a);
    try checkSlowEdits(&scene, a, &t);
    try checkAsyncViews(&scene, &t);
    try checkForecast(&scene, a);
    try checkLateRevision(&scene, a, &t);
}

fn checkWatch(s: *Scene, a: j.A, t: *ui.Tester) !void {
    const bank = &s.session.frames;
    const args = try j.obj(a, .{ .space = j.string(s.space), .enabled = j.V{ .bool = true } });
    const before = try j.field(try bank.call(a, .{}, "frame.stats", args), "process");
    _ = try bank.call(a, .{}, "frame.watch", args);
    t.frame();
    if (s.problem) |err| return err;
    const list = try j.list(try j.field(try bank.call(a, .{}, "frame.list", args), "frames"));
    try T.expectEqual(s.slots.len, list.len);
    for (list) |entry| {
        const observer = try j.str(entry, "observer");
        const i = observer[0] - 'a';
        const shown = s.slots[i].picture.?;
        try T.expect((try j.field(entry, "desktop")).bool);
        try T.expectEqualStrings("same", try j.str(entry, "viewId"));
        try T.expectEqual(shown.block.?.id.load(.acquire), (try j.field(entry, "sourceId")).integer);
        const lease = try bank.borrow(s.space, (try j.field(entry, "frame")).integer);
        defer lease.release();
        try T.expectEqual(shown.rgba.ptr, lease.image.rgba.ptr);
        try T.expectEqual(shown.display().ptr, t.ctx.textures.items[i].bgra.ptr);
        if (i < 2) {
            try T.expectEqualStrings("demo.dial/main", try j.str(entry, "editor"));
            try T.expectEqualStrings(if (s.slots[i].bound.?.dark) "dark" else "light", try j.str(entry, "appearance"));
        } else try T.expectEqualStrings("demo.dial", try j.str(entry, "player"));
    }
    const after = try j.field(try bank.call(a, .{}, "frame.stats", args), "process");
    for ([_]j.S{ "conversions", "copiedBytes", "readbacks" }) |name|
        try T.expectEqual((try j.field(before, name)).integer, (try j.field(after, name)).integer);
    // The previous publication for this view may lose its last reference.
    try T.expect((try j.field(after, "liveBytes")).integer <= (try j.field(before, "liveBytes")).integer);
    _ = try bank.call(a, .{}, "frame.watch", try j.obj(a, .{ .space = j.string(s.space), .enabled = j.V{ .bool = false } }));
}

// Hold the GUI until all three observations have passed worker-side input
// checks. Then edit before polling the mailbox. Verify reuse or rejection
// by allocation identity as well as pixels, never by elapsed time.
fn checkLateRevision(s: *Scene, a: j.A, t: *ui.Tester) !void {
    var detail: ?j.S = null;
    const other = try s.session.call(a, "create", try j.obj(a, .{
        .space = j.string(s.space),
        .plugin = j.string("demo.dial"),
    }), &detail);
    const id = (try j.field(other, "id")).integer;
    s.slots[2].frames.cancel();
    var gate: std.Io.Mutex = .init;
    s.session.gate = &gate;
    defer s.session.gate = null;
    var pool: canvas.ObservationPool = undefined;
    try pool.start(T.io, false);
    defer pool.stop();
    for ([_]bool{ false, true }) |related| {
        s.time += 1;
        t.frame();
        if (s.problem) |err| return err;
        var offered: [3]host.media.Image = undefined;
        var count: usize = 0;
        defer for (offered[0..count]) |image| image.release();
        for (&s.slots) |*slot| {
            const task = slot.paint.task orelse return error.MissingDemand;
            for (0..3000) |_| {
                if (task.ready.load(.acquire)) break;
                try std.Io.sleep(T.io, .fromMilliseconds(1), .awake);
            } else return error.MissingCompletion;
            _ = try task.result;
            offered[count] = task.raw.image.?.retain();
            count += 1;
        }
        {
            gate.lockUncancelable(T.io);
            defer gate.unlock(T.io);
            try edit(s, a, if (related) s.id else id, 0.25);
        }
        t.frame();
        if (s.problem) |err| return err;
        for (&s.slots, offered) |*slot, image| {
            try T.expectEqual(!related, image.block == slot.picture.?.block);
            try T.expectEqual(related, slot.dirty);
        }
        try awaitCanvas(s, t, s.revision);
        for (&s.slots, offered) |*slot, image| try T.expectEqual(!related, image.block == slot.picture.?.block);
        try s.check(t, s.revision, 60, if (related) .{ 33, 33, 33 } else .{ 22, 22, 22 });
    }
}

fn awaitCanvas(s: *Scene, t: *ui.Tester, revision: i64) !void {
    for (0..5000) |_| {
        t.frame();
        if (s.problem) |err| return err;
        for (&s.slots) |*slot| {
            if (slot.active() or slot.dirty or slot.bound == null or
                slot.bound.?.revision != revision or slot.bound.?.t != s.time) break;
        } else if (s.revision == revision) return;
        try std.Io.sleep(T.io, .fromMilliseconds(1), .awake);
    }
    return error.MissingAsyncCanvas;
}

fn checkAsyncViews(s: *Scene, t: *ui.Tester) !void {
    var gate: std.Io.Mutex = .init;
    s.session.gate = &gate;
    defer s.session.gate = null;
    var pool: canvas.ObservationPool = undefined;
    try pool.start(T.io, false);
    defer pool.stop();
    const before = s.revision;
    s.playing = false;
    s.time = 3;
    try awaitCanvas(s, t, before);
    try s.check(t, before, 60, .{ 33, 33, 33 });

    // Queue all phases without any per-event sleeps. Release outside must
    // commit once at the last valid point, even if down has yet to finish.
    t.down(30, 20);
    t.move(75, 20);
    t.move(160, 20);
    t.up();
    try awaitCanvas(s, t, before + 1);
    try s.check(t, before + 1, 60, .{ 22, 22, 22 });

    // A cancelled in-flight gesture cannot publish into the next paint.
    t.down(40, 20);
    t.move(10, 20);
    t.key(.escape);
    t.up();
    for (0..30) |_| {
        s.time += 0.01;
        t.frame();
    }
    try awaitCanvas(s, t, before + 1);
    try s.check(t, before + 1, 60, .{ 22, 22, 22 });
}

fn edit(s: *Scene, a: j.A, id: i64, value: f64) !void {
    var detail: ?j.S = null;
    const result = try s.session.call(a, "write", try j.obj(a, .{
        .space = j.string(s.space),
        .id = j.int(id),
        .revision = j.int(s.revision),
        .values = try j.obj(a, .{ .amount = j.V{ .float = value } }),
    }), &detail);
    s.revision = (try j.field(result, "revision")).integer;
}

const Display = struct {
    image: ?host.media.Image = null,

    fn bytes(self: *const Display) j.S {
        return self.image.?.display();
    }

    fn deinit(self: *Display) void {
        if (self.image) |image| image.release();
        self.image = null;
    }

    fn update(self: *Display, stream: *host.frame_stream.Stream, a: j.A, session: *host.Session, space: j.S, player: ?j.S, input: host.frame_stream.Input, convert: *const fn ([]u8, []const u8) void) !?f64 {
        const delivery = try stream.update(a, session, space, player, input, convert) orelse return null;
        self.deinit();
        self.image = delivery.image;
        stream.presented();
        return delivery.t;
    }
};

fn slowConvert(dst: []u8, src: []const u8) void {
    std.Io.sleep(T.io, .fromMilliseconds(80), .awake) catch unreachable;
    canvas.bgra(dst, src);
}

fn checkSlowEdits(s: *Scene, a: j.A, t: *ui.Tester) !void {
    var detail: ?j.S = null;
    const other = try s.session.call(a, "create", try j.obj(a, .{
        .space = j.string(s.space),
        .plugin = j.string("demo.dial"),
    }), &detail);
    const id = (try j.field(other, "id")).integer;
    t.frame();
    var stream: host.frame_stream.Stream = .{};
    defer stream.deinit();
    var pixels: Display = .{};
    defer pixels.deinit();
    // A live display may present a completed earlier frame. Exact sampling
    // must never do that, even if an unrelated edit advances the revision.
    var input: host.frame_stream.Input = .{
        .id = s.id,
        .t = 2,
        .width = 100,
        .height = 40,
        .mode = .playing,
        .live_clock = true,
        .step = 0.020,
    };
    const player = "demo.dial";
    var frames: usize = 0;
    s.playing = true;
    s.time += 0.020;
    for (0..5000) |_| {
        t.frame();
        if (s.problem) |err| return err;
        if (s.slots[2].bound.?.t == s.time) break;
        try std.Io.sleep(T.io, .fromMilliseconds(1), .awake);
    } else return error.MissingFirstFrame;
    // Opening and closing observation must not restart playback or replace
    // the most recent lease with a fresh computation of the same time.
    const player_slot = &s.slots[2];
    const worker = player_slot.frames.worker.?;
    const before = player_slot.frames.stats().displayed;
    const actual = player_slot.picture.?.retain();
    defer actual.release();
    try checkWatch(s, a, t);
    t.frame();
    if (s.problem) |err| return err;
    try T.expectEqual(worker, player_slot.frames.worker.?);
    try T.expectEqual(actual.block.?, player_slot.picture.?.block.?);
    try T.expectEqual(before, player_slot.frames.stats().displayed);
    var blanks: usize = 0;
    for (0..20) |i| {
        try edit(s, a, id, if (i % 2 == 0) 0.625 else 0.5);
        s.time += 0.020;
        input.t = s.time;
        if (try pixels.update(&stream, a, s.session, s.space, player, input, slowConvert)) |delivered| {
            try T.expect(delivered <= input.t);
            frames += 1;
            try T.expectEqual(22, pixels.bytes()[30 * 4 + 2]);
        }
        t.frame();
        if (s.problem) |err| return err;
        if (s.slots[2].width == 0) blanks += 1;
        try std.Io.sleep(T.io, .fromMilliseconds(20), .awake);
    }
    if (frames < 2 or blanks != 0) std.debug.print("20 unrelated writes, {d} slow frames, {d} blank ticks\n", .{ frames, blanks });
    try T.expect(frames >= 2);
    try T.expectEqual(0, blanks);
    // A pending result for the old value must never appear.
    try edit(s, a, s.id, 0.125);
    t.frame();
    if (s.problem) |err| return err;
    if (s.slots[2].width != 0) try T.expectEqual(33, s.slots[2].picture.?.display()[30 * 4 + 2]);
    for (0..5000) |_| {
        if (try pixels.update(&stream, a, s.session, s.space, player, input, slowConvert)) |_| {
            try T.expectEqual(33, pixels.bytes()[30 * 4 + 2]);
            break;
        }
        try std.Io.sleep(T.io, .fromMilliseconds(1), .awake);
    } else return error.MissingEditedFrame;

    // The same numeric composition id and clock in a different space form
    // a new source. Cancelling must release both displayed and worker pins.
    const space = try j.str(try s.session.call(a, "blank", j.empty, &detail), "space");
    const fresh = try s.session.call(a, "create", try j.obj(a, .{
        .space = j.string(space),
        .plugin = j.string("demo.dial"),
    }), &detail);
    try T.expectEqual(s.id, (try j.field(fresh, "id")).integer);
    const head = s.session.spaces.get(space).?.store.head;
    const pins = head.refs.load(.acquire);
    try T.expect(try pixels.update(&stream, a, s.session, space, player, input, slowConvert) == null);
    try T.expect(stream.displayed == null);
    for (0..5000) |_| {
        if (try pixels.update(&stream, a, s.session, space, player, input, slowConvert)) |_| {
            try T.expectEqual(22, pixels.bytes()[20 * 4 + 2]);
            break;
        }
        try std.Io.sleep(T.io, .fromMilliseconds(1), .awake);
    } else return error.MissingNewSource;
    stream.cancel();
    for (0..5000) |_| {
        if (head.refs.load(.acquire) == pins) break;
        try std.Io.sleep(T.io, .fromMilliseconds(1), .awake);
    } else return error.SnapshotNotReleased;
}

// Gate pixel conversion to force a seek while the previous frame is still
// rendering, independent of the speed of the machine or its compiler cache.
const Gate = struct {
    var entered: [4]std.Io.Event = @splat(.unset);
    var resume_frame: [4]std.Io.Event = @splat(.unset);
    var count: usize = 0;

    fn convert(dst: []u8, src: []const u8) void {
        const i = count;
        count += 1;
        if (i < entered.len) {
            entered[i].set(T.io);
            resume_frame[i].waitTimeout(T.io, .{ .duration = .{ .clock = .awake, .raw = .fromMilliseconds(5000) } }) catch
                @panic("control thread blocked on pixel conversion");
        }
        canvas.bgra(dst, src);
    }
    fn wait(i: usize) !void {
        try entered[i].waitTimeout(T.io, .{ .duration = .{ .clock = .awake, .raw = .fromMilliseconds(5000) } });
    }

    fn latest(s: *Scene, a: j.A, stream: *host.frame_stream.Stream, input: host.frame_stream.Input, pixels: *Display, expected: usize) !void {
        for (0..5000) |_| {
            if (try pixels.update(stream, a, s.session, s.space, "demo.dial", input, convert)) |time| {
                try T.expectEqual(input.t, time);
                try T.expectEqual(expected, count);
                try T.expectEqual(22, pixels.bytes()[30 * 4 + 2]);
                return;
            }
            try std.Io.sleep(T.io, .fromMilliseconds(1), .awake);
        }
        return error.MissingLatestFrame;
    }
};

fn checkStream(s: *Scene, a: j.A) !void {
    var stream: host.frame_stream.Stream = .{};
    defer stream.deinit();
    defer for (&Gate.resume_frame) |*event| event.set(T.io);
    var pixels: Display = .{};
    defer pixels.deinit();
    const player = "demo.dial";
    var input: host.frame_stream.Input = .{ .id = s.id, .t = 0, .width = 100, .height = 40 };
    _ = try pixels.update(&stream, a, s.session, s.space, player, input, Gate.convert);
    try Gate.wait(0);
    input.seek_serial += 1;
    for (1..101) |i| {
        input.t = @floatFromInt(i);
        try T.expect(try pixels.update(&stream, a, s.session, s.space, player, input, Gate.convert) == null);
    }
    Gate.resume_frame[0].set(T.io);
    try Gate.wait(1);
    try T.expect(try pixels.update(&stream, a, s.session, s.space, player, input, Gate.convert) == null);
    Gate.resume_frame[1].set(T.io);
    try Gate.latest(s, a, &stream, input, &pixels, 2);

    // The projection is a value. Removing its player must surface the worker
    // error, even with no further change in time or revision.
    for (0..5000) |_| {
        _ = pixels.update(&stream, a, s.session, s.space, null, input, Gate.convert) catch |err| {
            try T.expectEqual(error.ExpectedImage, err);
            break;
        };
        try std.Io.sleep(T.io, .fromMilliseconds(1), .awake);
    } else return error.MissingRenderFailure;
    // Reopening the same target at exactly the same position cannot pick
    // up a late frame from the previous use of this canvas.
    _ = try pixels.update(&stream, a, s.session, s.space, player, input, Gate.convert);
    try Gate.wait(2);
    stream.cancel();
    try T.expect(try pixels.update(&stream, a, s.session, s.space, player, input, Gate.convert) == null);
    Gate.resume_frame[2].set(T.io);
    try Gate.wait(3);
    try T.expect(try pixels.update(&stream, a, s.session, s.space, player, input, Gate.convert) == null);
    Gate.resume_frame[3].set(T.io);
    try Gate.latest(s, a, &stream, input, &pixels, 4);
}

fn sampleForecast(s: *Scene, a: j.A, stream: *host.frame_stream.Stream, input: host.frame_stream.Input, pixels: *Display) !void {
    for (0..3000) |_| {
        if (try pixels.update(stream, a, s.session, s.space, "demo.dial", input, canvas.bgra)) |t| {
            try T.expectEqual(input.t, t);
            return;
        }
        try std.Io.sleep(T.io, .fromMilliseconds(1), .awake);
    }
    return error.ForecastDemandTimeout;
}

fn awaitPrediction(stream: *host.frame_stream.Stream, before: u64) !void {
    for (0..3000) |_| {
        if (stream.stats().prefetched > before) return;
        try std.Io.sleep(T.io, .fromMilliseconds(1), .awake);
    }
    return error.ForecastTimeout;
}

// A seek starts a fresh clock. Supply two intervals so the adaptive
// planner can compare actual render cost with steady demand.
fn establishClock(s: *Scene, a: j.A, stream: *host.frame_stream.Stream, input: host.frame_stream.Input, first_step: f64, pixels: *Display) !void {
    for ([_]f64{ input.step + first_step, input.step }) |offset| {
        var warm = input;
        warm.step = first_step;
        warm.t -= offset;
        try sampleForecast(s, a, stream, warm, pixels);
        try std.Io.sleep(T.io, .fromMilliseconds(20), .awake);
    }
}

// Use the actual player, decoder lane and lifetime boundaries. A tiny cache
// allows the requested picture and one neighbour, then forces eviction.
fn checkForecast(s: *Scene, a: j.A) !void {
    const plane = std.mem.alignForward(usize, 100 * 40 * 4, std.heap.pageSize());
    var stream: host.frame_stream.Stream = .{ .config = .{ .depth = 1, .idle_ms = 5, .budget = 4 * plane } };
    defer stream.deinit();
    var pixels: Display = .{};
    defer pixels.deinit();
    var input: host.frame_stream.Input = .{
        .id = s.id,
        .t = 3,
        .width = 100,
        .height = 40,
        .mode = .paused,
        .step = 0.25,
    };
    try sampleForecast(s, a, &stream, input, &pixels);
    const previous = try a.dupe(u8, pixels.bytes());
    try awaitPrediction(&stream, 0);
    input.t = 3.25;
    try sampleForecast(s, a, &stream, input, &pixels);
    try T.expectEqual(1, stream.stats().prefetch_hits);

    // A changed revision alone does not evict the current picture.
    var detail: ?j.S = null;
    const other = try s.session.call(a, "create", try j.obj(a, .{
        .space = j.string(s.space),
        .plugin = j.string("demo.dial"),
    }), &detail);
    s.revision = (try j.field(other, "revision")).integer;
    try sampleForecast(s, a, &stream, input, &pixels);
    try T.expectEqual(1, stream.stats().reused);
    try T.expectEqualSlices(u8, previous, pixels.bytes());
    try edit(s, a, s.id, 0.875);
    try sampleForecast(s, a, &stream, input, &pixels);
    try T.expect(stream.stats().invalidations != 0);
    try T.expect(!std.mem.eql(u8, previous, pixels.bytes()));

    input = .{ .id = s.id, .t = 4, .width = 100, .height = 40, .mode = .playing, .step = 0.25, .live_clock = true };
    try establishClock(s, a, &stream, input, input.step, &pixels);
    try sampleForecast(s, a, &stream, input, &pixels);
    for (0..3000) |_| {
        if (stream.stats().deadline_offers != 0) break;
        try std.Io.sleep(T.io, .fromMilliseconds(1), .awake);
    } else return error.MissingForecastOffer;
    // Publishing at 4.25 must never show a prediction from beyond that
    // instant, or return 4.25 as though the prediction were an exact sample.
    input.t = 4.25;
    const delivered = try pixels.update(&stream, a, s.session, s.space, "demo.dial", input, canvas.bgra);
    try T.expect(delivered != null and input.due(delivered.?) and delivered.? < input.t);
    try T.expectEqual(1, stream.stats().deadline_hits);
    // Audio device clocks advance in whole blocks. A short tick immediately
    // after a long one must not strand a completed forecast in the future.
    input.seek_serial += 1;
    input.t = 7;
    const block = 512.0 / 48000.0;
    input.step = 5 * block;
    try establishClock(s, a, &stream, input, 4 * block, &pixels);
    var before = stream.stats();
    try sampleForecast(s, a, &stream, input, &pixels);
    for ([_]f64{ 4, 5, 4, 5, 4, 6, 5, 4 }) |blocks| {
        for (0..3000) |_| {
            if (stream.stats().deadline_offers > before.deadline_offers) break;
            try std.Io.sleep(T.io, .fromMilliseconds(1), .awake);
        } else return error.MissingClockOffer;
        before = stream.stats();
        input.step = blocks * block;
        input.t += input.step;
        const tick = (try pixels.update(&stream, a, s.session, s.space, "demo.dial", input, canvas.bgra)) orelse return error.StalledQuantizedClock;
        try T.expect(input.due(tick) and tick <= input.t);
        try T.expectEqual(before.deadline_hits + 1, stream.stats().deadline_hits);
        try T.expectEqual(before.empty_ticks, stream.stats().empty_ticks);
    }
    // A sudden one-block tick is outside the learned 4–6-block cadence.
    // The already offered frame is in the future. It must be discarded and
    // the exact requested frame must arrive even with no further clock tick.
    for (0..3000) |_| {
        if (stream.stats().deadline_offers > before.deadline_offers) break;
        try std.Io.sleep(T.io, .fromMilliseconds(1), .awake);
    } else return error.MissingClockOffer;
    before = stream.stats();
    input.step = block;
    input.t += block;
    try T.expect(try pixels.update(&stream, a, s.session, s.space, "demo.dial", input, canvas.bgra) == null);
    try T.expectEqual(before.deadline_early + 1, stream.stats().deadline_early);
    try sampleForecast(s, a, &stream, input, &pixels);
    input.mode = .paused;
    input.live_clock = false;
    input.seek_serial += 1;
    try sampleForecast(s, a, &stream, input, &pixels);
    try T.expect(stream.stats().evictions != 0);
    try T.expect(stream.stats().peak_bytes <= stream.config.budget);
    stream.cancel();
    for (0..3000) |_| {
        if (stream.stats().bytes == 0) return;
        try std.Io.sleep(T.io, .fromMilliseconds(1), .awake);
    }
    return error.CacheNotReleased;
}
