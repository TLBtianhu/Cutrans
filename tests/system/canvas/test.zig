const std = @import("std");
const T = std.testing;
const ui = @import("nanoui").ui;
const host = @import("session");
const canvas = @import("canvas");

const Scene = struct {
    session: host.Session = .{},
    surface: canvas.Canvas = .{},
    editor: ?[]const u8 = "demo/main",
    player: ?[]const u8 = null,
    observer: []const u8 = "window-1",
    revision: i64 = 1,
    time: f64 = 0,
    playing: bool = false,
    preview_fields: bool = false,
    seek: u64 = 0,
    inset: f32 = 10,
    failure: ?anyerror = null,

    fn args(self: *Scene) canvas.Args {
        return .{
            .session = &self.session,
            .space = "s1",
            .id = 1,
            .observer = self.observer,
            .view_id = "left",
            .actor = self.session.gestures.actor,
            .shared = self.session.gestures.actor.len > 0,
            .revision = self.revision,
            .editor = self.editor,
            .player = self.player,
            .t = self.time,
            .playing = self.playing,
            .preview_fields = self.preview_fields,
            .seek_serial = self.seek,
        };
    }

    fn draw(self: *Scene, c: *ui.Context) void {
        const page = ui.div(c).sizeFull().p(self.inset);
        defer page.end();
        const viewport = ui.div(c).sizeFull().clip();
        defer viewport.end();
        const region = ui.div(c).absolute().wFull().h(80);
        defer region.end();
        self.surface.show(c, self.args()) catch |err| {
            self.failure = err;
        };
    }

    fn start(self: *Scene, t: *ui.Tester) !void {
        try t.init(T.allocator, .init(self, draw), .{ .width = 120, .height = 70, .scale = 2 });
        t.settle(0.1);
    }

    fn color(self: *Scene, t: *ui.Tester, red: u8) !void {
        if (self.failure) |err| return err;
        const image = try t.render(T.allocator);
        defer image.deinit(T.allocator);
        const i = (image.width * 40 + 40) * 4;
        try T.expectEqualSlices(u8, &.{ 11, 22, red, 255 }, image.bytes[i..][0..4]);
    }

    fn waitPicture(self: *Scene, t: *ui.Tester, stamp: u8) !void {
        for (0..1000) |_| {
            t.frame();
            if (self.failure) |err| return err;
            if (!self.surface.dirty and self.surface.bound.?.t == @as(f64, @floatFromInt(stamp))) {
                try T.expectEqual(stamp, self.surface.picture.?.rgba[4]);
                try T.expectEqual(stamp, t.ctx.textures.items[0].bgra[6]);
                return;
            }
            try std.Io.sleep(T.io, .fromMilliseconds(1), .awake);
        }
        return error.UnseenPicture;
    }
};

test "a replacement is visible before its synchronous predecessor returns, even after late completion" {
    var gate: host.Barrier = .{};
    var s: Scene = .{ .session = .{ .barrier = &gate } };
    var t: ui.Tester = undefined;
    try s.start(&t);
    defer t.deinit();
    var pool: canvas.ObservationPool = undefined;
    try pool.start(T.io, false);
    defer pool.stop();
    defer gate.release();
    defer s.surface.deinit();

    s.time = 5;
    t.frame();
    try host.Barrier.wait(&gate.started[0]);
    s.revision += 1;
    t.frame();
    try host.Barrier.wait(&gate.started[1]);
    gate.unblock[1].set(T.io);
    try s.waitPicture(&t, 5);
    try T.expectEqual(2, s.surface.picture.?.rgba[5]);
    try T.expect(!gate.finished[0].isSet());
    gate.unblock[0].set(T.io);
    try host.Barrier.wait(&gate.finished[0]);
    t.settle(0.05);
    try s.waitPicture(&t, 5);
    try T.expectEqual(2, s.surface.picture.?.rgba[5]);
    try T.expectEqual(2, gate.count.load(.acquire));
    // Watch only after both tasks have retired. A stale result must not
    // replace the directory belonging to the surviving image.
    var bank: host.frames_api.Store = .{};
    defer bank.deinit();
    var arena = std.heap.ArenaAllocator.init(T.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const j = host.j;
    _ = try bank.call(a, .{}, "frame.watch", try j.obj(a, .{ .space = j.string("s1"), .enabled = j.V{ .bool = true } }));
    const req = try j.obj(a, .{ .t = j.int(5) });
    const id = (try bank.desktop(a, "s1", s.observer, "left", 1, 2, req, s.surface.picture.?, .{
        .watch = bank.watchMark("s1"),
        .directory = s.surface.directory,
    })).?;
    const result = try bank.call(a, .{}, "frame.targets", try j.obj(a, .{ .space = j.string("s1"), .frame = j.int(id) }));
    const items = try j.list(try j.field(result, "targets"));
    try T.expectEqual(1, items.len);
    try T.expectEqualStrings("r2", try j.str(items[0], "label"));
    try T.expectEqual(2, (try j.field(items[0], "value")).integer);
}

test "a view change compares the captured editor position, independently of projection samples" {
    const j = host.j;
    var arena = std.heap.ArenaAllocator.init(T.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const first = try j.obj(a, .{ .station = j.string("West") });
    const other = try j.obj(a, .{ .station = j.string("East") });
    var surface: canvas.Canvas = .{ .dirty = false };
    defer surface.deinit();
    surface.sampled = try j.obj(a, .{ .position = first, .t = j.int(9) });
    surface.checkPosition(1, try j.clone(a, first), false);
    try T.expect(!surface.dirty);
    surface.checkPosition(2, other, false);
    try T.expect(surface.dirty);
    surface.dirty = false;
    surface.sampled = try j.obj(a, .{ .t = j.int(19) });
    surface.checkPosition(3, j.empty, false);
    try T.expect(!surface.dirty);
}

test "a shared inspector repaints for a changed editor at the same position, not for unrelated view activity" {
    var s: Scene = .{ .session = .{ .gestures = .{ .actor = "inspector" } } };
    defer s.surface.deinit();
    var t: ui.Tester = undefined;
    try s.start(&t);
    defer t.deinit();
    try s.color(&t, 77);
    const shown = s.session.draws;
    s.session.views.generation += 1;
    t.frame();
    try T.expectEqual(shown, s.session.draws);
    s.session.gestures.generation += 1;
    s.session.views.generation += 1;
    t.frame();
    try T.expectEqual(shown + 1, s.session.draws);
    t.frame();
    try T.expectEqual(shown + 1, s.session.draws);
}

test "only a time field in the format request makes a canvas time-dependent" {
    const j = host.j;
    var arena = std.heap.ArenaAllocator.init(T.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const fields = try j.obj(a, .{ .t = try j.obj(a, .{ .type = j.string("number") }) });
    const schema = try j.obj(a, .{ .type = j.string("object"), .fields = fields });
    try T.expect(!canvas.Canvas.timed(j.empty));
    try T.expect(!canvas.Canvas.timed(try j.obj(a, .{ .schema = schema })));
    try T.expect(canvas.Canvas.timed(try j.obj(a, .{ .request = schema })));
}

test "clock ticks keep an in-flight observation, seeks coalesce without exhausting the worker pool" {
    var gate: host.Barrier = .{};
    var s: Scene = .{ .session = .{ .barrier = &gate } };
    var t: ui.Tester = undefined;
    try s.start(&t);
    defer t.deinit();
    var pool: canvas.ObservationPool = undefined;
    try pool.start(T.io, false);
    defer pool.stop();
    defer gate.release();
    defer s.surface.deinit();

    s.playing = true;
    s.time = 3;
    t.frame();
    try host.Barrier.wait(&gate.started[0]);
    const first = s.surface.paint.task.?;
    for (0..100) |_| {
        s.time += 1;
        t.frame();
        try T.expectEqual(first, s.surface.paint.task.?);
    }
    s.seek += 1;
    t.frame();
    try host.Barrier.wait(&gate.started[1]);
    s.playing = false;
    s.time += 1;
    t.frame();
    // Both cancelled draws are still running. The newest sample can
    // start in a reserved slot. Hold that slot before flooding the lane.
    try host.Barrier.wait(&gate.started[2]);
    for (1..100) |_| {
        s.time += 1;
        t.frame();
    }
    for (0..100) |_| {
        s.revision += 1;
        t.frame();
        try T.expectEqual(s.revision, (try host.j.field(s.surface.paint.task.?.args, "revision")).integer);
    }
    {
        pool.core.mutex.lockUncancelable(T.io);
        defer pool.core.mutex.unlock(T.io);
        try T.expectEqual(1, pool.core.reads.len);
        try T.expectEqual(3, gate.count.load(.acquire));
        for (&gate.finished) |*done| try T.expect(!done.isSet());
    }
    gate.unblock[2].set(T.io);
    try s.waitPicture(&t, 203);
    try T.expectEqual(101, s.surface.picture.?.rgba[5]);
    try T.expectEqual(4, gate.count.load(.acquire));
    try T.expect(!gate.finished[0].isSet() and !gate.finished[1].isSet());
}

test "native pixels, clipped input, pressure and one release at last visible sample" {
    var s: Scene = .{ .preview_fields = true };
    defer s.surface.deinit();
    var t: ui.Tester = undefined;
    try s.start(&t);
    defer t.deinit();
    try s.color(&t, 77);
    const count = s.session.placements;
    try T.expect(count > 0);
    t.frame();
    try T.expectEqual(count, s.session.placements);
    s.session.library.changes += 1;
    t.frame();
    try T.expectEqual(count + 1, s.session.placements);
    const texture = t.ctx.textures.items[0];
    try T.expectEqual(200, texture.width);
    try T.expectEqual(160, texture.height);
    try T.expectEqualSlices(u8, &.{ 11, 50, 120, 128 }, texture.bgra[0..4]);
    t.click(20, 65);
    t.click(110, 20);
    try T.expectEqual(0, s.session.downs);
    try T.expectEqual(1, s.session.draws);
    t.down(20, 20);
    try s.color(&t, 99);
    try T.expectEqual([3]f64{ 20, 20, 1 }, s.session.analog);
    var tmp = std.heap.ArenaAllocator.init(T.allocator);
    defer tmp.deinit();
    const down = (try s.surface.previewValues(tmp.allocator())).?;
    t.ctx.input.pen = .{ .pressure = 0.25 };
    t.move(70.25, 50.5);
    const drag = (try s.surface.previewValues(tmp.allocator())).?;
    try T.expectEqual([3]f64{ 120.5, 81, 0.25 }, s.session.analog);
    t.frame();
    t.move(100, 65);
    t.ctx.input.pen = .{ .pressure = 0 };
    t.up();
    try s.color(&t, 77);
    try T.expectEqualStrings("down", try host.j.str(down, "phase"));
    try T.expectEqualStrings("drag", try host.j.str(drag, "phase"));
    try T.expectEqual(120.5, (try host.j.field(drag, "x")).float);
    try T.expectEqual(2, s.session.field_previews);
    try T.expect(try s.surface.previewValues(tmp.allocator()) == null);
    try T.expectEqual(1, s.session.downs);
    try T.expectEqual(1, s.session.drags);
    try T.expectEqual(1, s.session.ups);
    try T.expectEqual([3]f64{ 120.5, 81, 0.25 }, s.session.analog);
    try T.expectEqual(4, s.session.draws);
}

test "a stage requests no field data and still previews and commits a stroke" {
    var s: Scene = .{};
    defer s.surface.deinit();
    var t: ui.Tester = undefined;
    try s.start(&t);
    defer t.deinit();
    try s.color(&t, 77);
    t.down(20, 20);
    try s.color(&t, 99);
    t.move(30, 30);
    try T.expect(s.surface.active());
    try T.expect(try s.surface.previewValues(T.allocator) == null);
    t.up();
    try s.color(&t, 77);
    try T.expectEqual(0, s.session.field_previews);
    try T.expectEqual(1, s.session.downs);
    try T.expectEqual(1, s.session.drags);
    try T.expectEqual(1, s.session.ups);
}

test "an asymmetric canvas provider positions both the rendered texture and pointer origin" {
    var s: Scene = .{ .session = .{ .placement = .{ 12.5, 3.5, 45, 21 } } };
    defer s.surface.deinit();
    var t: ui.Tester = undefined;
    try s.start(&t);
    defer t.deinit();
    if (s.failure) |err| return err;
    // Origin at (10 + 12.5, 10 + 3.5) points, or pixel (45, 27).
    const image = try t.render(T.allocator);
    defer image.deinit(T.allocator);
    const inside = (image.width * 28 + 46) * 4;
    try T.expectEqualSlices(u8, &.{ 11, 22, 77, 255 }, image.bytes[inside..][0..4]);
    try T.expect(!std.mem.eql(u8, image.bytes[inside..][0..4], image.bytes[inside - 8 ..][0..4]));
    t.click(22, 14);
    try T.expectEqual(0, s.session.downs);
    t.click(23, 14);
    try T.expectEqual(1, s.session.downs);
    try T.expectEqual([3]f64{ 1, 1, 1 }, s.session.analog);
}

test "the connection owning a shared view accompanies every request and cancellation" {
    var s: Scene = .{ .session = .{ .gestures = .{ .actor = "surface-b" } } };
    defer s.surface.deinit();
    var t: ui.Tester = undefined;
    try s.start(&t);
    defer t.deinit();
    t.down(35, 16);
    if (s.failure) |err| return err;
    try T.expectEqual(1, s.session.downs);
    try T.expect(s.session.gestures.active);
    s.surface.cancel();
    try T.expect(!s.session.gestures.active);
    try T.expectEqual(1, s.session.gestures.cancels);
}

test "escape, lost focus, pointer loss and observer switch cancel the original gesture" {
    var s: Scene = .{};
    defer s.surface.deinit();
    var t: ui.Tester = undefined;
    try s.start(&t);
    defer t.deinit();
    t.down(40, 30);
    t.key(.escape);
    t.up();
    t.down(40, 30);
    t.ctx.window_focused = false;
    t.frame();
    t.ctx.window_focused = true;
    t.up();
    t.down(40, 30);
    t.ctx.input.pointer_cancelled = true;
    t.up();
    t.down(40, 30);
    s.observer = "window-2";
    t.frame();
    t.up();
    try s.color(&t, 77);
    try T.expectEqual(4, s.session.gestures.cancels);
    try T.expectEqual(0, s.session.ups);
    try T.expect(!s.surface.active());
}

test "fractional insets, pen pressure without movement and re-entry after an outside drag" {
    var s: Scene = .{ .inset = 10.25 };
    defer s.surface.deinit();
    var t: ui.Tester = undefined;
    try s.start(&t);
    defer t.deinit();
    t.down(10.5, 10.5);
    try T.expectEqual([3]f64{ 0, 0, 1 }, s.session.analog);
    t.ctx.input.pen = .{ .pressure = 0.625 };
    t.frame();
    try T.expectEqual([3]f64{ 0, 0, 0.625 }, s.session.analog);
    t.move(-100, 400);
    t.move(90, 50);
    t.up();
    if (s.failure) |err| return err;
    try T.expectEqual(2, s.session.drags);
    try T.expectEqual(1, s.session.ups);
    try T.expectEqual([3]f64{ 159, 79, 0.625 }, s.session.analog);
}

test "size is frozen until release, redraw follows revision, time, presentation and view writes" {
    var s: Scene = .{};
    defer s.surface.deinit();
    var t: ui.Tester = undefined;
    try s.start(&t);
    defer t.deinit();
    t.down(40, 30);
    t.resize(220, 70);
    t.move(160, 40);
    try T.expectEqual(200, t.ctx.textures.items[0].width);
    try T.expectEqual([3]f64{ 150, 60, 1 }, s.session.analog);
    t.up();
    try T.expectEqual(400, t.ctx.textures.items[0].width);
    const before = s.session.draws;
    s.revision += 1;
    t.frame();
    s.time = 1.2;
    t.frame();
    var tmp = std.heap.ArenaAllocator.init(T.allocator);
    defer tmp.deinit();
    _ = try s.surface.view(tmp.allocator(), s.args(), null);
    t.frame();
    try T.expectEqual(before + 2, s.session.draws);
    _ = try s.surface.view(tmp.allocator(), s.args(), host.j.empty);
    t.frame();
    try T.expectEqual(before + 3, s.session.draws);
    s.editor = "demo/read-only";
    t.click(45, 40);
    try s.color(&t, 77);
    s.editor = null;
    s.player = "demo";
    t.click(45, 40);
    try s.color(&t, 55);
    s.player = null;
    t.click(45, 40);
    try s.color(&t, 33);
    try T.expectEqual(1, s.session.downs);
    try T.expectEqual(before + 6, s.session.draws);
}

test "a monitor with a cadence requests exact successor times only during playback" {
    var s: Scene = .{ .editor = null, .time = 11.13 };
    var args = s.args();
    args.fps = 29.97;
    try T.expect(try args.cadence() == null);
    args.playing = true;
    const clock = (try args.cadence()).?;
    try T.expectEqual(333.0 / @as(f64, 29.97), clock.t);
    try T.expectEqual(334.0 / @as(f64, 29.97), clock.next_t);
    try T.expectEqual(1.0 / @as(f64, 29.97), clock.step);
    args.t = 11.16;
    try T.expectEqual(clock.next_t, (try args.cadence()).?.t);
    args.fps = null;
    try T.expect(try args.cadence() == null);
    for ([_]f64{ 0, -1, std.math.inf(f64), std.math.floatMax(f64), 0x1p-1074 }) |invalid| {
        args.fps = invalid;
        try T.expectError(error.InvalidFrameRate, args.cadence());
    }
}

test "a fixed-rate monitor keeps signed time before zero" {
    var s: Scene = .{ .editor = null, .playing = true, .time = -0.125 };
    var args = s.args();
    args.fps = 30;
    const before_zero = (try args.cadence()).?;
    try T.expectEqual(@as(f64, -4.0 / 30.0), before_zero.t);
    try T.expectEqual(@as(f64, -3.0 / 30.0), before_zero.next_t);
    args.playing = false;
    try T.expect(try args.cadence() == null);
}

test "each fixed-rate successor starts its own frame even when multiplying back rounds down" {
    var s: Scene = .{ .editor = null, .playing = true };
    var args = s.args();
    // 123 / 30 and 61 / 29.97 both multiply back a little below the index.
    for ([_]f64{ 30, 29.97, 30000.0 / 1001.0, 25 }) |fps| {
        args.fps = fps;
        for ([_]f64{ 123, 61, 29, 1, 0, -1, -29, -61, -123 }) |i| {
            const edge = i / fps;
            args.t = std.math.nextAfter(f64, edge, -std.math.inf(f64));
            const prior = (try args.cadence()).?;
            try T.expectEqual((i - 1) / fps, prior.t);
            try T.expectEqual(edge, prior.next_t);
            for ([_]f64{ prior.next_t, std.math.nextAfter(f64, edge, std.math.inf(f64)) }) |t| {
                args.t = t;
                const clock = (try args.cadence()).?;
                try T.expectEqual(edge, clock.t);
                try T.expectEqual((i + 1) / fps, clock.next_t);
            }
        }
    }
}

test "framing contains the complete projection and centers pillar or letter boxes" {
    const outer = ui.Rect{ .x = 30, .y = 41, .w = 800, .h = 800 };
    const actual = canvas.Canvas.fit(outer, 16.0 / 9.0);
    try T.expectEqual(ui.Rect{ .x = 30, .y = 216, .w = 800, .h = 450 }, actual);
    try T.expectEqual(ui.Rect{ .x = 205, .y = 41, .w = 450, .h = 800 }, canvas.Canvas.fit(outer, 9.0 / 16.0));
    try T.expectEqual(outer, canvas.Canvas.fit(outer, 0));
}
